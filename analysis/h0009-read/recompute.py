#!/usr/bin/env python3
"""H-0009 read day, Layer 3d step 9b item 3: an independent recompute of
H-0003's clauses (a), (b) and (c), by code other than evaluate_confirm.py.

Built and tested BLIND on 2026-12-07, before any H-0009 number existed.

Run ONLY from the root of a git worktree checked out at a read pin:

    # self-check on H-0003, already read (allowed by step 7b.6)
    git worktree add --detach <dir> a782e6e59f867d62d9a5b7ab20d89c89574927ab
    cd <dir> && python <repo>/analysis/h0009-read/recompute.py --h0003

    # H-0009, only after the stage 2 report is committed on main
    git worktree add --detach <dir> 6620969a059fd14c291addd4ce88395376acd57f
    cd <dir> && python <repo>/analysis/h0009-read/recompute.py --h0009 \\
        --report <repo>/reports/eval-confirm-2026-12-07-19651cd4.md

What is shared with the evaluator, and what is not:
- ROWS are prepared exactly as analysis/h0003-poolswitch/poolswitch.py
  prepares them: label.load_log(), evaluate.prepare_labels(..., "scored"),
  rows at the line's own horizon with ts after the line's own log_watermark,
  then evaluate.RULES["H-0003"]["arms"] (EMERGING). Both scripts are
  imported from the worktree, unchanged, and hash-checked.
- POOL SWITCH is poolswitch.py's definition: the exit row is the log row at
  (t_actual, ca); a switch is an exit row whose `pool` differs from the entry
  row's. No exit row is no_exit; a null pool on either side is unknown, kept.
- The CLAUSE VALUES are this file's own arithmetic. It does not import
  evaluate_confirm.py and does not call decide_h0003, med_net, mean_net,
  med_base or gap_vs_baseline. Each row's baseline is recomputed from its
  `_peers` with this file's median; the count of rows where that differs
  from the evaluator's `_base` is printed.
- eff_n comes from label.eff_n and is report-only. Tokens and the censored
  share are computed here.

Variants drop population rows only; every remaining row keeps the baseline
peers the evaluator gave it. `[x]` marks a registered bar met. No status is
formed: a person sets it (Layer 3d step 5).

NOTHING HERE HAS BEEN TRADED. Every return is modelled -- see label.py.
"""
import argparse, hashlib, json, math, os, subprocess, sys
from collections import Counter
from datetime import datetime

EVALUATOR = "76a3c450d4268dce6b126ff380e1f38e9025bde6"
LABELER = "3ba1b3524df9d1412ad530e5c35768a9ee92c0ef"
MODES = {
    "H-0003": {"pin": "a782e6e59f867d62d9a5b7ab20d89c89574927ab",
               "as_read": {"a": -13.12, "b": -10.59, "c": 3294.38}},
    "H-0009": {"pin": "6620969a059fd14c291addd4ce88395376acd57f",
               "as_read": None},
}
# data/hypotheses.jsonl, H-0009 line. The H-0003 pin's registry has no
# H-0009 line, so the value is fixed here (as in poolswitch.py).
H0009_WATERMARK = "2026-11-10T12:30:29.042146+00:00"
RULE = "H-0003"                     # H-0009 confirms H-0003's rule
PILE = "scored"
TAIL_NET = 9.0                      # +900% on ret_net_500
PRICED = ("ok", "thin")
# H-0003's registered bars, as fractions: (a) median <= -5.0pp,
# (b) <= -3.0pp vs baseline, (c) mean - median >= +5.0pp
BARS = {"a": (-0.05, "le"), "b": (-0.03, "le"), "c": (0.05, "ge")}
EXIT_REFUSED = 2
EXIT_NO_REPRO = 1


class Refused(Exception):
    pass


# ------------------------------------------------------------ own arithmetic

def median(xs):
    """Median of the non-None values, or None. Mean of the middle two."""
    v = sorted(x for x in xs if x is not None)
    n = len(v)
    if not n:
        return None
    m = n // 2
    return v[m] if n % 2 else (v[m - 1] + v[m]) / 2


def mean(xs):
    v = [x for x in xs if x is not None]
    return math.fsum(v) / len(v) if v else None


def own_base(o):
    """The row's baseline: median of its peers' ret_net_500."""
    return median(q.get("ret_net_500") for q in (o.get("_peers") or []))


def clause_values(rows):
    """(a) median net, (b) (a) minus the median of per-row baselines,
    (c) mean net minus (a). Fractions; None where undefined."""
    nets = [o.get("ret_net_500") for o in rows]
    a = median(nets)
    base = median(own_base(o) for o in rows)
    mn = mean(nets)
    b = None if a is None or base is None else a - base
    c = None if a is None or mn is None else mn - a
    return {"a": a, "b": b, "c": c, "base": base}


def holds(v):
    out = {}
    for k, (bar, how) in BARS.items():
        x = v[k]
        out[k] = x is not None and (x <= bar if how == "le" else x >= bar)
    return out


def coverage(rows, eff_n=None):
    """Rows, scored rows, tokens, censored share; eff_n is report-only."""
    scored = [o for o in rows if o.get("ret_net_500") is not None]
    cens = sum(1 for o in rows if o.get("status") == "gone_unseen")
    return {"rows": len(rows), "scored": len(scored),
            "tokens": len({o["ca"] for o in scored}),
            "censored": cens / len(rows) if rows else 0.0,
            "eff_n": eff_n(scored) if eff_n else None}


def base_mismatches(rows):
    """Rows whose recomputed baseline differs from the evaluator's _base."""
    n = 0
    for o in rows:
        a, b = own_base(o), o.get("_base")
        if (a is None) != (b is None) or (a is not None
                                          and abs(a - b) > 1e-12):
            n += 1
    return n


# ---------------------------------------------- pool switch (poolswitch.py)

def exit_row(o, entry_of):
    t = o.get("t_actual")
    return entry_of.get((t, o["ca"])) if t else None


def classify(o, entry_of):
    """'switch', 'same', 'unknown' (a pool is null) or 'no_exit'."""
    ex = exit_row(o, entry_of)
    if ex is None:
        return "no_exit"
    en = entry_of.get((o["ts"], o["ca"])) or {}
    p_in, p_out = en.get("pool"), ex.get("pool")
    if not p_in or not p_out:
        return "unknown"
    return "same" if p_in == p_out else "switch"


def variants(pop, cls):
    """The three sets, in print order."""
    sw = {id(o) for o in pop if cls[id(o)] == "switch"}
    sw_priced = {id(o) for o in pop
                 if id(o) in sw and o["status"] in PRICED}
    return [("all rows", pop),
            ("without all pool-switch rows",
             [o for o in pop if id(o) not in sw]),
            ("without priced (ok/thin) switch rows only",
             [o for o in pop if id(o) not in sw_priced])]


def tail_rows(pop):
    return sorted((o for o in pop if (o.get("ret_net_500") or 0) > TAIL_NET),
                  key=lambda o: o["ts"])


def pp(x):
    return "-" if x is None else f"{100 * x:+.2f}"


def render(hid, h, pop, cls, eff_n, newest):
    out = []
    p = out.append
    p(f"recompute {hid} (rule {RULE})  evaluator {EVALUATOR[:12]}  "
      f"labeler {LABELER[:12]}  pile {PILE}")
    p(f"watermark {h['log_watermark']}, horizon {h['horizon']}, newest log ts "
      f"{newest.isoformat()}: population {len(pop)} rows")
    p(f"baseline recomputed from _peers; rows differing from evaluator _base: "
      f"{base_mismatches(pop)}")
    p("")
    by = Counter((o["status"], cls[id(o)]) for o in pop)
    p("exit pool vs entry pool, by status (exit row = log row at t_actual):")
    for st in sorted({s for s, _ in by}):
        p(f"  {st:12s} " + "  ".join(f"{k} {by[(st, k)]}" for k in
                                     ("switch", "same", "unknown", "no_exit")))
    n_sw = sum(1 for o in pop if cls[id(o)] == "switch")
    n_pr = sum(1 for o in pop if cls[id(o)] == "switch"
               and o["status"] in PRICED)
    n_unk = sum(1 for o in pop if cls[id(o)] == "unknown")
    p(f"pool-switch rows: {n_sw} all statuses, {n_pr} priced (ok/thin); "
      f"unknown-pool rows (kept): {n_unk}")
    p("")
    tail = tail_rows(pop)
    p(f"rows above {TAIL_NET:+.0%} net500: {len(tail)}")
    for o in tail:
        p(f"  {o['ts'][:16]}Z {o['ca']}  net500 {pp(o['ret_net_500'])}pp  "
          f"status {o['status']}  {cls[id(o)]}")
    p("")
    p("clauses in pp, this file's arithmetic; baseline peers unchanged; "
      "[x] = registered bar met; eff_n report-only (label.eff_n)")
    p(f"  {'set':44s} {'rows':>5s} {'scored':>6s} {'tok':>4s} {'cens%':>6s} "
      f"{'eff_n':>5s} {'(a)':>10s} {'(b)':>10s} {'(c)':>11s}")
    res = {}
    for name, rs in variants(pop, cls):
        v, g = clause_values(rs), coverage(rs, eff_n)
        ok = holds(v)
        res[name] = v
        m = lambda k: "[x]" if ok[k] else "[ ]"
        p(f"  {name:44s} {g['rows']:5d} {g['scored']:6d} {g['tokens']:4d} "
          f"{100 * g['censored']:6.1f} {g['eff_n']:5d} "
          f"{pp(v['a']):>7s}{m('a')} {pp(v['b']):>7s}{m('b')} "
          f"{pp(v['c']):>8s}{m('c')}")
    return out, res


def reproduces(res, as_read):
    v = res["all rows"]
    return all(v[k] is not None and round(100 * v[k], 2) == as_read[k]
               for k in as_read)


# ------------------------------------------------------------------ guards

def blob_hash(path):
    data = open(path, "rb").read()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def git(cwd, *args):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                       text=True)
    if p.returncode != 0:
        raise Refused(f"git {' '.join(args)} failed: {p.stderr.strip()}")
    return p.stdout.strip()


def check_head(cwd, want):
    head = git(cwd, "rev-parse", "HEAD")
    if head != want:
        raise Refused(f"HEAD is {head[:12]}, not the pin {want[:12]}")


def check_scripts(cwd):
    for path, want in (("scripts/evaluate.py", EVALUATOR),
                       ("scripts/label.py", LABELER)):
        got = blob_hash(os.path.join(cwd, path))
        if got != want:
            raise Refused(f"{path} is {got[:12]}, expected {want[:12]}")


def check_report(path, cwd, ref="main"):
    """The stage 2 report must exist, sit in the same repository as the
    worktree `cwd`, be tracked at `ref`'s tip, and match it byte for byte."""
    if not path:
        raise Refused("--h0009 needs --report <path of the committed stage 2 "
                      "report>")
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise Refused(f"report {path} does not exist")
    top = git(os.path.dirname(path), "rev-parse", "--show-toplevel")
    common = lambda d: os.path.realpath(os.path.join(
        d, git(d, "rev-parse", "--git-common-dir")))
    if common(top) != common(cwd):
        raise Refused("report is not in the worktree's repository")
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(top))
    p = subprocess.run(["git", "cat-file", "-e", f"{ref}:{rel}"], cwd=cwd,
                       capture_output=True)
    if p.returncode != 0:
        raise Refused(f"{rel} is not tracked at {ref}'s tip")
    if git(cwd, "rev-parse", f"{ref}:{rel}") != blob_hash(path):
        raise Refused(f"{rel} on disk differs from {ref}'s tip")
    return rel


def check_before_watermark(rows, watermark=H0009_WATERMARK):
    if not rows:
        raise Refused("no log rows")
    newest = max(r["dt"] for r in rows)
    if newest >= datetime.fromisoformat(watermark):
        raise Refused(f"newest log ts {newest.isoformat()} is not before "
                      f"H-0009's log_watermark {watermark}")
    return newest


# -------------------------------------------------------------------- run

def run(L, E, hid, h):
    rows, by_ca, times, pile_idx, _ = L.load_log()
    if hid == "H-0003":
        newest = check_before_watermark(rows)
    else:
        if not rows:
            raise Refused("no log rows")
        newest = max(r["dt"] for r in rows)
    labels, _ = E.prepare_labels(rows, by_ca, times, pile_idx, PILE)
    sel = [o for o in labels
           if o["h"] == h["horizon"] and o["ts"] > h["log_watermark"]]
    pop = E.RULES[RULE]["arms"](sel)["all"]
    entry_of = {(r["ts"], r["ca"]): r for r in rows}
    cls = {id(o): classify(o, entry_of) for o in pop}
    hours = L.HORIZONS[h["horizon"]][0]
    eff_n = lambda scored: L.eff_n(scored, hours)
    return render(hid, h, pop, cls, eff_n, newest)


def main(argv=None, cwd=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    m = ap.add_mutually_exclusive_group(required=True)
    m.add_argument("--h0003", action="store_true",
                   help="self-check, worktree at a782e6e5 only")
    m.add_argument("--h0009", action="store_true",
                   help="the read, worktree at 6620969a only")
    ap.add_argument("--report", default=None,
                    help="H-0009: path of the stage 2 report, committed on "
                         "main")
    a = ap.parse_args(argv)
    hid = "H-0003" if a.h0003 else "H-0009"
    root = os.path.abspath(cwd or os.getcwd())
    try:
        if hid == "H-0009":
            check_report(a.report, root)
        check_head(root, MODES[hid]["pin"])
        check_scripts(root)
        sys.path.insert(0, os.path.join(root, "scripts"))
        import label as L
        import evaluate as E
        if os.path.dirname(os.path.abspath(E.__file__)) != \
                os.path.join(root, "scripts"):
            raise Refused("evaluate.py was not imported from the worktree")
        hyps = [json.loads(l) for l in open(os.path.join(root, E.REGISTRY))
                if l.strip()]
        h = next((x for x in hyps if x["id"] == hid), None)
        if h is None:
            raise Refused(f"{hid} is not in the registry at this pin")
        if hid == "H-0009" and h.get("confirms") != RULE:
            raise Refused(f"H-0009 does not confirm {RULE}")
        out, res = run(L, E, hid, h)
    except (Refused, OSError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return EXIT_REFUSED
    as_read = MODES[hid]["as_read"]
    if as_read:
        ok = reproduces(res, as_read)
        out += ["", f"reproduces the read ({as_read['a']:+.2f} / "
                    f"{as_read['b']:+.2f} / {as_read['c']:+.2f}): "
                    f"{'yes' if ok else 'NO'}"]
    print("\n".join(out))
    return EXIT_NO_REPRO if as_read and not ok else 0


if __name__ == "__main__":
    sys.exit(main())
