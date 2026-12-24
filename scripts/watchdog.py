#!/usr/bin/env python3
"""Notice when collection stalls, without depending on the thing that runs it.

Every collector in this repo is started by cron-job.org calling
workflow_dispatch. That is a single point of failure with no alarm on it: if
the job stops, or its token expires around 2027-01-16, `data/latest.json`
simply stops advancing and the only visible symptom is the dashboard's
freshness chips going amber. Nothing in the repository notices.

This script is what notices. It reads two timestamps off disk and reports
which feeds have gone quiet. It never writes to the data, never commits, and
never calls an API -- the whole point is that it can run when the collectors
cannot, so it depends on as little as possible.

check_staleness() is pure: timestamps in, problems out. The CLI is a thin
wrapper that finds the two timestamps and formats the result.

A second, separate check (--followup-out, HS-95) covers the follow-up watch
and feeds its own GitHub issue. The two share nothing but this file: each CLI
call runs one check or the other, never both, so a fault in the follow-up
check cannot stop the collection alert.
"""
import argparse
import glob
import json
import os
import sys
import traceback
from datetime import datetime, timezone

LATEST_PATH = "data/latest.json"
HOLDERS_GLOB = "data/holders/*/*.jsonl"

# `latest.json` is rewritten every 15 minutes, so an hour is four missed runs
# -- comfortably past the delivery noise measured in docs/TECH_NOTES.md and
# still inside the window where a human could notice and act.
LATEST_MAX_S = 60 * 60
# The holders collector runs 3-hourly. Five hours is one missed run plus
# slack, rather than two, because a 3-hourly feed that skips twice has lost
# most of a cross-section's worth of history.
HOLDERS_MAX_S = 5 * 60 * 60

# A timestamp this far ahead of now is a clock or data fault, not freshness.
# Without this a bad clock would read as permanently fresh, which is the one
# failure a dead-man switch must not have.
FUTURE_TOLERANCE_S = 5 * 60

# The follow-up watch (scripts/followup.py) also runs 3-hourly. Only its small
# .meta.json sidecars are read, never the .jsonl.gz watch rows.
FOLLOWUP_GLOB = "data/followup/watch/*/*.meta.json"
FOLLOWUP_MAX_S = 5 * 60 * 60
FOLLOWUP_MIN_COVERAGE = 0.90

FEEDS = (
    ("latest.json", LATEST_MAX_S),
    ("holders", HOLDERS_MAX_S),
)


def parse_ts(value):
    """-> an aware datetime, or None if it is missing or not a timestamp."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_max_age_minutes(raw):
    """-> an override for latest.json's threshold, in seconds, or None.

    Absent or empty means no override, which is what a scheduled run passes.
    Anything else must be a whole number of minutes >= 0; a bad value RAISES
    rather than being quietly dropped, because this input exists to prove the
    alert path works and an operator who typed it wrongly needs to be told,
    not handed a run that looks like an ordinary clean check.

    Zero is ALLOWED and is the intended forcing value: the staleness rule is
    "older than", so a threshold of zero makes latest.json stale at any
    positive age, whatever the data's real age. The one age it does not fire
    on is exactly zero -- a timestamp equal to `now` to the microsecond --
    which no written-then-read file ever is, but which is worth knowing
    rather than claiming the rule is absolute. Negative is rejected: there is
    no reading of it that means anything.
    """
    if raw is None:
        return None
    raw = str(raw).strip()
    if not raw:
        return None
    try:
        minutes = int(raw)
    except ValueError:
        raise ValueError("max-age-minutes must be a whole number of minutes, "
                         "got %r" % raw)
    if minutes < 0:
        raise ValueError("max-age-minutes cannot be negative, got %d"
                         % minutes)
    return minutes * 60


def human(seconds):
    if seconds is None:
        return "unknown"
    seconds = int(seconds)
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    h, m = divmod(seconds // 60, 60)
    if h:
        return "%s%dh %dm" % (sign, h, m)
    return "%s%dm" % (sign, m)


def check_staleness(latest_generated_at, latest_holders_ts, now,
                    latest_max_s=None):
    """-> a list of problems, each a dict; empty means everything is fresh.

    Pure. The two timestamps are whatever was found on disk -- a string, None
    if the file was missing, or garbage if it was unreadable -- and `now` is
    passed in rather than read, so a test can place itself either side of a
    threshold exactly.

    `latest_max_s` overrides the threshold for latest.json ONLY, and only
    when a manual run asks for it. The holders threshold is never
    overridable: the input exists to prove the alert path end to end, and one
    feed is enough to do that.

    A problem is one of three kinds: `missing` (no timestamp at all),
    `unreadable` (there was a value and it is not a timestamp) and `stale`
    (older than the feed's threshold). A timestamp in the future is reported
    as `ahead`, because a clock fault that reads as fresh would hide a stall
    for as long as the fault lasts.
    """
    limits = dict(FEEDS)
    if latest_max_s is not None:
        limits["latest.json"] = latest_max_s
    out = []
    for (feed, _default), value in zip(FEEDS,
                                       (latest_generated_at,
                                        latest_holders_ts)):
        limit = limits[feed]
        if value is None:
            out.append({"feed": feed, "kind": "missing", "age_s": None,
                        "limit_s": limit, "value": None,
                        "message": "%s: no timestamp found" % feed})
            continue
        dt = parse_ts(value)
        if dt is None:
            out.append({"feed": feed, "kind": "unreadable", "age_s": None,
                        "limit_s": limit, "value": str(value)[:64],
                        "message": "%s: timestamp is not readable (%r)"
                                   % (feed, str(value)[:64])})
            continue
        age = (now - dt).total_seconds()
        if age < -FUTURE_TOLERANCE_S:
            out.append({"feed": feed, "kind": "ahead", "age_s": age,
                        "limit_s": limit, "value": value,
                        "message": "%s: timestamp is %s in the future (%s)"
                                   % (feed, human(-age), value)})
        elif age > limit:
            out.append({"feed": feed, "kind": "stale", "age_s": age,
                        "limit_s": limit, "value": value,
                        "message": "%s: %s old, over the %s limit (%s)"
                                   % (feed, human(age), human(limit), value)})
    return out


# ------------------------------------------------------------ reading disk

def read_latest(path=LATEST_PATH):
    """-> generated_at, or None if the file is missing or not readable JSON.

    A missing file is a problem for check_staleness to report, not an
    exception: a watchdog that crashes is a watchdog that says nothing.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    return d.get("generated_at") if isinstance(d, dict) else None


def newest_holders_ts(pattern=HOLDERS_GLOB):
    """-> the ts of the newest holders snapshot, or None.

    The path sorts chronologically (YYYY-MM-DD/HHMMSS.jsonl), so the last one
    is the newest. The row's own ts is used rather than the filename: it is
    what every other consumer of this log reads.
    """
    paths = sorted(glob.glob(pattern))
    if not paths:
        return None
    try:
        with open(paths[-1], encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    row = json.loads(line)
                    return row.get("ts") if isinstance(row, dict) else None
    except (OSError, ValueError):
        return None
    return None


def render(problems, now, latest_max_s=None):
    """The issue body. One line per problem, plus when it was checked."""
    lines = ["Collection has gone quiet. Checked at %s."
             % now.isoformat(timespec="seconds"), ""]
    for p in problems:
        lines.append("- %s" % p["message"])
    if latest_max_s is not None:
        # Said loudly, so a forced test alert is never mistaken for a real
        # stall by whoever reads the issue.
        lines += ["",
                  "**THIS IS A TEST RUN.** latest.json's threshold was "
                  "overridden to %s by a manual dispatch, so this alert says "
                  "nothing about whether collection is actually stale."
                  % human(latest_max_s)]
    lines += ["",
              "Thresholds: latest.json %s, holders %s."
              % (human(latest_max_s if latest_max_s is not None
                       else LATEST_MAX_S), human(HOLDERS_MAX_S)),
              "",
              "Collection is started by cron-job.org calling "
              "workflow_dispatch. Check that job first, then the token "
              "expiry. This check runs on GitHub's own schedule and is "
              "deliberately independent of it."]
    return "\n".join(lines) + "\n"


# --------------------------------------------- follow-up coverage (HS-95)

def read_followup_sidecars(pattern=None):
    """-> [(path, dict or None)] for the two newest sidecars, newest first.

    The path sorts chronologically (YYYY-MM-DD/HHMMSS.meta.json). None stands
    for a file that is not a readable JSON object.
    """
    out = []
    for path in sorted(glob.glob(pattern or FOLLOWUP_GLOB))[-2:][::-1]:
        try:
            with open(path, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            d = None
        out.append((path, d if isinstance(d, dict) else None))
    return out


def _counts(sidecar, *keys):
    """-> the named counts, or None if any is missing or not a count."""
    values = [(sidecar or {}).get(k) for k in keys]
    if all(type(v) is int and v >= 0 for v in values):
        return values
    return None


def bad_coverage(sidecar):
    """True if this run crashed, returned under 90% of its pools, or cannot
    be judged. A run with no pools to request is not bad: nothing was missed.

    A crash counts because followup.py writes its sidecar even then, and one
    that dies before the watch phase leaves every count at 0, which would
    otherwise look like a quiet, healthy run.
    """
    counts = _counts(sidecar, "pools_requested", "pools_returned")
    if counts is None or "crashed" not in sidecar:
        return True
    if sidecar["crashed"] is not None:
        return True
    requested, returned = counts
    return requested > 0 and returned / requested < FOLLOWUP_MIN_COVERAGE


def bad_backfill(sidecar):
    """True if this run finished no backfill while some were pending, or
    cannot be judged."""
    counts = _counts(sidecar, "backfills_done", "backfills_pending")
    if counts is None:
        return True
    done, pending = counts
    return done == 0 and pending > 0


def check_followup(sidecars, now):
    """-> a list of problems, each {"kind", "message"}; empty means healthy.

    Pure. `sidecars` is the newest runs, newest first, each a parsed sidecar
    or None if the file was unreadable.

    The messages are fixed text with no ages or counts: the workflow edits an
    open issue only when its problem lines change, so a number in one would
    rewrite the issue on every check. render_followup() carries the numbers.
    """
    out = []

    def problem(kind, message):
        out.append({"kind": kind, "message": "follow-up " + message})

    value = (sidecars[0] or {}).get("run_ts") if sidecars else None
    dt = parse_ts(value)
    if value is None:
        problem("missing", "stale: no run timestamp found")
    elif dt is None:
        problem("unreadable", "stale: the newest run timestamp is not "
                              "readable")
    elif (now - dt).total_seconds() < -FUTURE_TOLERANCE_S:
        problem("ahead", "stale: the newest run timestamp is in the future")
    elif (now - dt).total_seconds() > FOLLOWUP_MAX_S:
        problem("stale", "stale: the newest run is over the %s limit"
                % human(FOLLOWUP_MAX_S))

    # Two in a row, so one rate-limited run is not an alert.
    newest = sidecars[:2]
    if len(newest) == 2:
        if all(bad_coverage(s) for s in newest):
            problem("coverage", "coverage: the two newest runs each crashed, "
                                "returned under %d%% of their pools, or have "
                                "unreadable counts"
                    % round(FOLLOWUP_MIN_COVERAGE * 100))
        if all(bad_backfill(s) for s in newest):
            problem("backfill", "backfill: the two newest runs each finished "
                                "no backfills while some were pending, or "
                                "have unreadable counts")
    return out


def parse_followup_test(raw):
    """-> True to force the follow-up alert. Absent, empty or "false" is off,
    which is what a scheduled run passes; anything but "true" raises."""
    raw = (raw or "").strip().lower()
    if raw in ("", "false"):
        return False
    if raw == "true":
        return True
    raise ValueError("followup-test must be true or false, got %r" % raw)


def describe_sidecar(path, sidecar, now):
    """One line of numbers for the issue body and the log. Values go through
    %r and are cut short, so an odd one cannot break the body's layout."""
    if sidecar is None:
        return "%s: not a readable JSON object" % path

    def show(key):
        return repr(sidecar.get(key))[:64]

    dt = parse_ts(sidecar.get("run_ts"))
    # The exception text stays in the sidecar; the issue only says it exists.
    crashed = ("unknown" if "crashed" not in sidecar
               else "no" if sidecar["crashed"] is None else "YES")
    return ("%s: run_ts %s (age %s), pools returned/requested %s/%s, "
            "backfills done %s, pending %s, crashed %s"
            % (path, show("run_ts"),
               human((now - dt).total_seconds() if dt else None),
               show("pools_returned"), show("pools_requested"),
               show("backfills_done"), show("backfills_pending"), crashed))


def render_followup(problems, sidecars, now, test=False):
    """The follow-up issue body. Only problem lines may start with "- "."""
    lines = ["The follow-up watch needs a look. Checked at %s."
             % now.isoformat(timespec="seconds"), ""]
    lines += ["- %s" % p["message"] for p in problems]
    if test:
        lines += ["",
                  "**THIS IS A TEST RUN.** The alert was forced by a manual "
                  "dispatch, so the \"forced\" line above says nothing about "
                  "the follow-up watch. The next normal run clears it."]
    lines += ["", "Newest runs, as of the check time above. This text is "
                  "only rewritten when the problem lines change, so these "
                  "numbers can be older than the problem:", ""]
    lines += ["    " + describe_sidecar(path, s, now) for path, s in sidecars]
    if not sidecars:
        lines.append("    no sidecar found under %s" % FOLLOWUP_GLOB)
    lines += ["",
              "Limits: newest run at most %s old; at least %d%% of pools "
              "returned, and at least one backfill done while any are "
              "pending, in one of the two newest runs."
              % (human(FOLLOWUP_MAX_S), round(FOLLOWUP_MIN_COVERAGE * 100)),
              "",
              "If stale, check the follow-up job on cron-job.org first, then "
              "the token expiry. Otherwise open the latest followup workflow "
              "run and the sidecars named above."]
    return "\n".join(lines) + "\n"


def run_followup(out, now, test=False):
    """Check the follow-up watch and write or clear its issue body.

    -> 0, or 1 if the check itself broke. A broken check is loud twice: it
    still writes a body, so an issue opens, and the non-zero exit turns the
    run red and stops the workflow from closing an open alert on no evidence.
    """
    code = 0
    try:
        sidecars = read_followup_sidecars()
        problems = check_followup([s for _path, s in sidecars], now)
        if test:
            problems.append({"kind": "test", "message":
                             "follow-up alert forced by a manual test run"})
        body = render_followup(problems, sidecars, now, test)
        print("follow-up checked at %s" % now.isoformat(timespec="seconds"))
        for path, s in sidecars:
            print("  %s" % describe_sidecar(path, s, now))
        if test:
            print("  TEST RUN: the alert is forced")
    except Exception:
        traceback.print_exc()
        problems = [{"kind": "broken",
                     "message": "follow-up check itself failed"}]
        body = ("The follow-up check could not run, so the state of the "
                "follow-up watch is unknown. Checked at %s.\n\n- %s\n\n"
                "See the log of the latest watchdog workflow run.\n"
                % (now.isoformat(timespec="seconds"),
                   problems[0]["message"]))
        if test:
            body += "\n**THIS IS A TEST RUN**, started by hand.\n"
        code = 1

    if problems:
        print("%d problem(s):" % len(problems))
        for p in problems:
            print("  %s" % p["message"])
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(body)
        print("wrote %s" % out)
    else:
        print("no problems: the follow-up watch is inside its limits")
        if os.path.exists(out):
            os.remove(out)
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", metavar="PATH", default=None,
                    help="write the issue body here IF there are problems, "
                         "and remove any stale copy if there are none")
    ap.add_argument("--now", metavar="TS", default=None,
                    help="override the clock, for a dry run")
    ap.add_argument("--max-age-minutes", metavar="N", default=None,
                    help="override latest.json's staleness threshold, in "
                         "minutes, for a manual run that is proving the "
                         "alert path works. Empty means no override. 0 "
                         "forces the alert.")
    ap.add_argument("--followup-out", metavar="PATH", default=None,
                    help="run ONLY the follow-up coverage check, and write "
                         "or clear its issue body here")
    ap.add_argument("--followup-test", metavar="BOOL", default=None,
                    help="with --followup-out: true forces the follow-up "
                         "alert, to prove its path works. Empty or false "
                         "means off.")
    a = ap.parse_args(argv)
    if a.followup_out:
        if a.out or a.max_age_minutes is not None:
            ap.error("--followup-out runs only the follow-up check; it does "
                     "not take --out or --max-age-minutes")
    elif a.followup_test is not None:
        ap.error("--followup-test needs --followup-out")

    now = parse_ts(a.now) if a.now else datetime.now(timezone.utc)
    if now is None:
        print("--now is not a readable timestamp: %r" % a.now)
        return 2
    if a.followup_out:
        try:
            test = parse_followup_test(a.followup_test)
        except ValueError as e:
            print("bad --followup-test: %s" % e)
            return 2
        return run_followup(a.followup_out, now, test)
    try:
        latest_max_s = parse_max_age_minutes(a.max_age_minutes)
    except ValueError as e:
        print("bad --max-age-minutes: %s" % e)
        return 2

    latest = read_latest()
    holders = newest_holders_ts()
    problems = check_staleness(latest, holders, now, latest_max_s)

    print("checked at %s" % now.isoformat(timespec="seconds"))
    print("  latest.json generated_at : %s" % (latest or "MISSING"))
    print("  holders newest ts        : %s" % (holders or "MISSING"))
    if latest_max_s is not None:
        print("  OVERRIDE: latest.json threshold set to %s (test run)"
              % human(latest_max_s))
    if not problems:
        print("no problems: both feeds are inside their thresholds")
    else:
        print("%d problem(s):" % len(problems))
        for p in problems:
            print("  %s" % p["message"])

    if a.out:
        if problems:
            with open(a.out, "w", encoding="utf-8") as fh:
                fh.write(render(problems, now, latest_max_s))
            print("wrote %s" % a.out)
        elif os.path.exists(a.out):
            os.remove(a.out)
    # Always 0. The workflow decides what to do from the presence of --out,
    # so a non-zero exit would only turn a real alert into a red run that
    # nobody can tell apart from the script itself being broken.
    return 0


if __name__ == "__main__":
    sys.exit(main())
