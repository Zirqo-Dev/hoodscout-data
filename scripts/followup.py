#!/usr/bin/env python3
"""HS-95 step 2: follow-up watch.

Keeps observing tokens for 7 days after we first see them, so a token that
falls off our lists is still watched. Raw data only: pool attributes and
hourly candles are stored verbatim, and nothing here computes a return, gap
or outcome. Reads data/history.jsonl for ts, ca and main_pool only (never
tier, scores or hypothesis arms) and writes only under data/followup/.

Each run:
  ENROLL    tokens with >= 4 distinct snapshot ts whose first_seen is within
            the last 7 days go into enrolled.json once. Entries are frozen.
  WATCH     enrolled tokens still inside first_seen + 7 d: one multi-pool
            call per 30 pools, attributes stored verbatim. Pools the previous
            run's sidecar lists as not returned go first (sorted), then the
            rest (sorted).
  BACKFILL  enrolled tokens past first_seen + 7 d + 1 h with no candle file:
            hourly OHLCV up to that point, oldest first, at most 40 per run.

Rate (v2, HS-95 pace + budget): 12 s between calls; every call counts,
429 retries included. The 1st, 2nd and 3rd 429 of a run wait 30, 60 and
120 s and retry the same request; the 4th stops all calls for the rest of
the run. The watch may use at most 50 calls; backfills then get up to 40,
also when the watch ended on its own budget. Hard cap 90 calls per run.
Time budget: no call starts more than 1,410 s after the run started, so
with the 30 s HTTP timeout none runs past 1,440 s and the run always writes
its files well inside the 30-min job timeout. Errors are counted and the run
moves on; a failed backfill is simply still due next run.

The GeckoTerminal base URL and headers are copied from scripts/collect.py,
which is deliberately not imported.

Usage: python scripts/followup.py [--dry-run]
"""
import argparse, gzip, io, json, os, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone, timedelta

NETWORK = "robinhood"
BASE = "https://api.geckoterminal.com/api/v2"
HEADERS = {"Accept": "application/json;version=20230302",
           "User-Agent": "hoodscout-data/0.2"}

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
HISTORY = os.path.join(ROOT, "data", "history.jsonl")
FOLLOWUP = os.path.join(ROOT, "data", "followup")

MIN_SNAPSHOTS = 4                  # decided by the owner 2026-10-23
WINDOW = timedelta(days=7)
BACKFILL_DELAY = timedelta(hours=1)
BATCH = 30
WATCH_CALLS = 50                   # watch budget, retries included
MAX_BACKFILLS = 40                 # backfills per run, and their call budget
MAX_CALLS = 90                     # hard cap per run, retries included
SLEEP_BETWEEN = 12
RETRY_429_WAITS = (30, 60, 120)    # after the 1st, 2nd, 3rd 429; the 4th stops
# urllib's timeout applies per socket operation, so a trickling response can
# outlast it; the 30-min job timeout is the backstop, and a run killed that
# way leaves no sidecar.
HTTP_TIMEOUT = 30
TIME_BUDGET = 1440                 # s since run start; no call runs past it
LAST_CALL_START = TIME_BUDGET - HTTP_TIMEOUT


class Stop(Exception):
    """No more calls in this phase (watch budget) or this run (the rest)."""


def parse_ts(s):
    return datetime.fromisoformat(s)


def iso(dt):
    return dt.isoformat()


# ------------------------------------------------------------------ enroll

def scan_history(path):
    """{ca: {"first", "pool", "snaps"}} from ts, ca and main_pool only.

    pool is main_pool of the token's earliest row that has one; snaps counts
    distinct ts values."""
    seen = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            ts, ca, pool = parse_ts(r["ts"]), r["ca"], r.get("main_pool")
            t = seen.setdefault(ca, {"first": ts, "pool": None, "pool_ts": None,
                                     "tss": set()})
            t["tss"].add(ts)
            t["first"] = min(t["first"], ts)
            if pool and (t["pool_ts"] is None or ts < t["pool_ts"]):
                t["pool"], t["pool_ts"] = pool, ts
    return {ca: {"first": t["first"], "pool": t["pool"], "snaps": len(t["tss"])}
            for ca, t in seen.items()}


def enroll(enrolled, hist, now):
    """Append newly qualifying tokens; never edits or removes an entry.
    Returns the list of new entries."""
    known = {e["ca"] for e in enrolled}
    new = []
    for ca in sorted(hist, key=lambda c: (hist[c]["first"], c)):
        t = hist[ca]
        if ca in known or t["snaps"] < MIN_SNAPSHOTS or not t["pool"]:
            continue
        if now - t["first"] >= WINDOW:
            continue
        new.append({"ca": ca, "main_pool": t["pool"], "first_seen": iso(t["first"]),
                    "enrolled_at": iso(now)})
    enrolled.extend(new)
    return new


def active(enrolled, now):
    return [e for e in enrolled if now < parse_ts(e["first_seen"]) + WINDOW]


def candle_path(pool):
    return os.path.join(FOLLOWUP, "candles", f"{pool}.json")


def due_backfills(enrolled, now):
    """Past first_seen + 7 d + 1 h with no candle file, oldest first, one per pool."""
    seen, due = set(), []
    for e in sorted(enrolled, key=lambda e: (parse_ts(e["first_seen"]), e["ca"])):
        p = e["main_pool"]
        if p in seen or now < parse_ts(e["first_seen"]) + WINDOW + BACKFILL_DELAY:
            continue
        seen.add(p)
        if not os.path.exists(candle_path(p)):
            due.append(e)
    return due


def previous_not_returned(now):
    """pools_not_returned from the newest watch sidecar older than this run.

    Reads that one .meta.json only (never watch rows). Missing, unreadable or
    malformed -> [], so the run falls back to plain sorted order."""
    try:
        stamp = now.strftime("%Y-%m-%d/%H%M%S")
        root = os.path.join(FOLLOWUP, "watch")
        metas = sorted(f"{d}/{f[:-len('.meta.json')]}"
                       for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))
                       for f in os.listdir(os.path.join(root, d)) if f.endswith(".meta.json"))
        metas = [m for m in metas if m < stamp]
        if not metas:
            return []
        with open(os.path.join(root, metas[-1] + ".meta.json"), encoding="utf-8") as f:
            pools = json.load(f)["pools_not_returned"]
        return [p for p in pools if isinstance(p, str)] if isinstance(pools, list) else []
    except Exception:
        return []


def watch_order(pools, carry):
    """Carried-over pools first (sorted), then the rest (sorted)."""
    first = sorted(set(pools) & set(carry))
    taken = set(first)
    return first, first + [p for p in sorted(pools) if p not in taken]


def batches(pools, n=BATCH):
    return [pools[i:i + n] for i in range(0, len(pools), n)]


# ------------------------------------------------------------------ network

class Client:
    """Every request goes through here: spacing, budgets, 429 rule, clock.

    A phase (watch, then backfill) gets its own call limit via phase(); the
    run-wide stops (4th 429, time budget, hard cap) set halted, which ends
    every later phase too. stop_reason: None, "watch_budget", "call_cap",
    "http_429" or "time_budget"; a run-wide reason replaces "watch_budget"."""

    def __init__(self, max_calls=MAX_CALLS, clock=time.monotonic):
        self.max_calls = max_calls
        self.clock = clock
        self.t0 = clock()
        self.calls = 0
        self.http_429 = 0
        self.errors = 0
        self.halted = False
        self.stop_reason = None
        self.limit = max_calls
        self.limit_reason = None
        self.backoff = 0            # 429 wait owed before the next call

    def phase(self, n, reason=None):
        """At most n more calls (never past max_calls). reason is recorded as
        stop_reason if the phase runs out with work left; None = not a stop.
        A phase whose n would pass max_calls is cut there, and running into
        that cut is the hard cap: "call_cap"."""
        want = self.calls + n
        self.limit = min(want, self.max_calls)
        self.limit_reason = reason if want <= self.max_calls else "call_cap"

    def _halt(self, reason):
        self.halted = True
        self.stop_reason = reason
        raise Stop(reason)

    def _elapsed(self):
        return self.clock() - self.t0

    def _open(self, path):
        req = urllib.request.Request(BASE + path, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return json.load(r)

    def get(self, path):
        """Parsed body, or None on a counted error. Raises Stop when no more
        calls may be made in this phase or this run."""
        while True:
            if self.halted:
                raise Stop(self.stop_reason)
            # Phase limit first: a phase that ends exactly on max_calls (50 + 40
            # = 90) keeps its own reason; "call_cap" is only for a limit cut.
            if self.calls >= self.limit:
                if self.limit_reason == "call_cap":
                    self._halt("call_cap")
                if self.limit_reason and self.stop_reason is None:
                    self.stop_reason = self.limit_reason
                raise Stop(self.limit_reason)
            if self.calls >= self.max_calls:      # guard; phase() never allows it
                self._halt("call_cap")
            spacing = SLEEP_BETWEEN if self.calls else 0
            if self._elapsed() + self.backoff + spacing > LAST_CALL_START:
                self._halt("time_budget")
            if self.backoff:
                time.sleep(self.backoff)
                self.backoff = 0
            if spacing:
                time.sleep(spacing)
            if self._elapsed() > LAST_CALL_START:
                self._halt("time_budget")
            self.calls += 1
            try:
                return self._open(path)
            except urllib.error.HTTPError as e:
                if e.code != 429:
                    self.errors += 1
                    return None
                self.http_429 += 1
                if self.http_429 > len(RETRY_429_WAITS):
                    self._halt("http_429")
                self.backoff = RETRY_429_WAITS[self.http_429 - 1]
            except Exception:   # network, timeout, malformed JSON
                self.errors += 1
                return None


# ------------------------------------------------------------------ run

def atomic_write(path, data):
    """Write bytes to a temp file in the same directory, then os.replace, so
    a crash mid-write leaves the previous file (or none) in place."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def json_bytes(obj, **kw):
    return (json.dumps(obj, **kw) + "\n").encode()


def load_enrolled():
    p = os.path.join(FOLLOWUP, "enrolled.json")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_enrolled(enrolled):
    atomic_write(os.path.join(FOLLOWUP, "enrolled.json"), json_bytes(enrolled, indent=1))


def watch(client, act, run_ts, lines, meta, carry=()):
    """Multi-pool calls for active pools; appends verbatim rows to lines.
    carry: pools to request first (the previous run's not-returned)."""
    by_pool = {}
    for e in act:
        by_pool.setdefault(e["main_pool"], []).append(e["ca"])
    first, pools = watch_order(by_pool, carry)
    meta["pools_requested"] = len(pools)
    meta["carried_over"] = len(first)
    returned = set()
    try:
        for chunk in batches(pools):
            body = client.get(f"/networks/{NETWORK}/pools/multi/{','.join(chunk)}")
            if body is None:
                continue
            wanted = {p.lower(): p for p in chunk}
            for item in body.get("data") or []:
                attrs = (item or {}).get("attributes") or {}
                pool = wanted.get(str(attrs.get("address", "")).lower())
                if pool is None:
                    continue
                returned.add(pool)
                for ca in by_pool[pool]:
                    lines.append({"ts": run_ts, "ca": ca, "pool": pool,
                                  "attributes": attrs})
    finally:
        meta["pools_returned"] = len(returned)
        meta["pools_not_returned"] = [p for p in pools if p not in returned]


def backfill(client, due, now, meta):
    for e in due[:MAX_BACKFILLS]:
        pool = e["main_pool"]
        before = int((parse_ts(e["first_seen"]) + WINDOW + BACKFILL_DELAY).timestamp())
        try:
            body = client.get(f"/networks/{NETWORK}/pools/{pool}/ohlcv/hour"
                              f"?limit=200&before_timestamp={before}")
        except Stop:
            break
        try:
            ohlcv = body["data"]["attributes"]["ohlcv_list"]
        except (KeyError, TypeError):
            meta["backfills_failed"] += 1
            continue
        atomic_write(candle_path(pool), json_bytes(
            {"ca": e["ca"], "pool": pool, "first_seen": e["first_seen"],
             "fetched_at": iso(datetime.now(timezone.utc)),
             "before_timestamp": before, "ohlcv_list": ohlcv}))
        meta["backfills_done"] += 1


def write_watch(lines, meta, now):
    stem = os.path.join(FOLLOWUP, "watch", now.strftime("%Y-%m-%d"), now.strftime("%H%M%S"))
    if lines:
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
            for row in lines:
                gz.write(json_bytes(row, separators=(",", ":")))
        atomic_write(stem + ".jsonl.gz", buf.getvalue())
    atomic_write(stem + ".meta.json", json_bytes(meta, indent=1))
    return stem


def plan(now=None):
    """What a run would do, with no network and no writes."""
    now = now or datetime.now(timezone.utc)
    enrolled = load_enrolled()
    new = enroll(enrolled, scan_history(HISTORY), now)
    act = active(enrolled, now)
    due = due_backfills(enrolled, now)
    n_watch = min(len(batches(sorted({e["main_pool"] for e in act}))), WATCH_CALLS)
    n_back = min(len(due), MAX_BACKFILLS, max(0, MAX_CALLS - n_watch))
    return {"enrolled_total": len(enrolled), "newly_enrolled": len(new),
            "active_in_window": len(act), "active_pools": len({e["main_pool"] for e in act}),
            "backfills_due": len(due), "planned_calls": n_watch + n_back}


def run(now=None, client=None):
    """One follow-up run. Returns the exit code."""
    t0 = time.monotonic()
    now = now or datetime.now(timezone.utc)
    client = client or Client()
    lines = []
    meta = {"run_ts": iso(now), "enrolled_total": 0, "active_in_window": 0,
            "newly_enrolled": 0, "calls": 0, "http_429": 0, "errors": 0,
            "pools_requested": 0, "pools_returned": 0, "pools_not_returned": [],
            "carried_over": 0,
            "backfills_done": 0, "backfills_failed": 0, "backfills_pending": 0,
            "stopped_early": False, "crashed": None, "runtime_s": None,
            "watch_calls_planned": 0, "watch_calls_made": 0,
            "backfill_calls_made": 0, "stop_reason": None}
    code = 0
    try:
        enrolled = load_enrolled()
        new = enroll(enrolled, scan_history(HISTORY), now)
        if new:
            save_enrolled(enrolled)
        act = active(enrolled, now)
        meta.update(enrolled_total=len(enrolled), newly_enrolled=len(new),
                    active_in_window=len(act))
        due = due_backfills(enrolled, now)
        meta["watch_calls_planned"] = min(
            len(batches(sorted({e["main_pool"] for e in act}))), WATCH_CALLS)
        start = client.calls
        client.phase(WATCH_CALLS, "watch_budget")
        try:
            watch(client, act, iso(now), lines, meta, previous_not_returned(now))
        except Stop:
            pass
        finally:
            meta["watch_calls_made"] = client.calls - start
        start = client.calls
        client.phase(MAX_BACKFILLS)     # used up with backfills pending: not a stop
        try:
            backfill(client, due, now, meta)
        finally:
            meta["backfill_calls_made"] = client.calls - start
        meta["backfills_pending"] = len(due_backfills(enrolled, now))
    except Exception as e:
        meta["crashed"] = f"{type(e).__name__}: {e}"
        code = 1
    finally:
        meta.update(calls=client.calls, http_429=client.http_429,
                    errors=client.errors, stop_reason=client.stop_reason,
                    stopped_early=client.stop_reason is not None,
                    runtime_s=round(time.monotonic() - t0, 1))
        stem = write_watch(lines, meta, now)
    print(json.dumps({k: v for k, v in meta.items() if k != "pools_not_returned"}))
    print(f"wrote {os.path.relpath(stem, ROOT)}.*")
    return code


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="print the plan; no network calls, no writes")
    args = ap.parse_args()
    if args.dry_run:
        print(json.dumps(plan(), indent=1))
        return 0
    return run()


if __name__ == "__main__":
    sys.exit(main())
