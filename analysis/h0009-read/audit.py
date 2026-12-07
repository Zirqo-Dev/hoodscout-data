#!/usr/bin/env python3
"""H-0009 read-day integrity audit: docs/EVIDENCE_LAYER.md Layer 3d step 3,
adapted to H-0009 in the style of step 9c item 2.

    python analysis/h0009-read/audit.py --repo <full clone on main> \\
        --worktree <detached worktree at the pin> \\
        --out reports/2026-12-07-h0009-audit.md

BLIND BY DESIGN. Everything it writes is a count, a hash, a date, a name or a
boolean, plus the verbatim stdout of ONE blind `scripts/evaluate_confirm.py`
run (counts and coverage only). The git helpers come from
scripts/read_audit.py, whose run() refuses any argument carrying
--unblind, --report or --summary.

Exit code: 0 when every item passes, 1 when any fails, 2 when the audit could
not start (shallow clone, worktree not at the pin).
"""
import argparse, ast, hashlib, json, os, re, subprocess, sys, time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "scripts"))
import read_audit as R  # noqa: E402  (git helpers and the FORBIDDEN guard)

PIN = "6620969a059fd14c291addd4ce88395376acd57f"
PIN_AFTER = "2026-12-07T07:00:00Z"
REG_COMMIT = "71d35c582"            # registers H-0009 and adds the wrapper
HS119 = "7bd773266"                 # report-only read-day checks
H0003_ADDED = "418b0c49"            # the commit that added H-0003
EVALUATOR = "76a3c450d4268dce6b126ff380e1f38e9025bde6"   # Nov 9 read
REGISTRY = "data/hypotheses.jsonl"
WRAPPER = "scripts/evaluate_confirm.py"
SCRIPTS = ("scripts/evaluate.py", "scripts/label.py", WRAPPER)
CUTOFF_HOURS = 5.25                 # watermark + 5.25h, as step 3b
# The blind output of 2026-12-07 morning, fresh clone at the pin
MORNING = """\
evaluator 76a3c450d426  wrapper 19651cd4eddb  labeler 3ba1b3524df9  log 688051 rows  pile scored
confirming: H-0009 -> H-0003 since 2026-11-10T12:30:29Z
blind run: counts and coverage only; --unblind prints the decision outputs
  H-0009  rows 93062  eff_n 104/100  tokens 73/20  weeks 5/4 all-tier, 4/4 on arm rows
          population rows 742  gone_unseen share 0.718  fee_source=name share 0.443
          cumulative eff_n by day, last 7 UTC days: 2026-12-01 71, 2026-12-02 76, 2026-12-03 85, 2026-12-04 91, 2026-12-05 97, 2026-12-06 103, 2026-12-07 104
"""
# an H-0009 line carrying a number with % or pp, or a decision word
H9 = re.compile(r"H-0009\b")
NUM = re.compile(r"[-+]?\d+(?:\.\d+)?\s*(?:%|pp\b)")
WORDS = re.compile(r"\b(median|mean|gap|metric|verdict|pass|fail|"
                   r"inconclusive|ret_net|ret_gross)\b", re.I)
FORBIDDEN_RUN = re.compile(r"^=+ .*(--unblind|--report|--summary)")


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def blob(b):
    return hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()


def line_of(reg_bytes, hid):
    """The raw lines of `hid` in a registry blob (with their newline)."""
    return R.ids_of(reg_bytes).get(hid, [])


def frozen_fields(src):
    """The wrapper's FROZEN tuple, read from source with ast, not imported."""
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "FROZEN"
                for t in node.targets):
            return tuple(ast.literal_eval(node.value))
    raise ValueError("no FROZEN in wrapper")


class _DropReadDay(ast.NodeTransformer):
    """X + read_day_section(...) -> X. The one change HS-119 made to main()."""
    def visit_BinOp(self, node):
        self.generic_visit(node)
        r = node.right
        if (isinstance(node.op, ast.Add) and isinstance(r, ast.Call)
                and isinstance(r.func, ast.Name)
                and r.func.id == "read_day_section"):
            return node.left
        return node


def normalized(src, name):
    """ast.dump of top-level `name`, with read_day_section(...) operands
    removed."""
    for node in ast.parse(src).body:
        if getattr(node, "name", None) == name:
            return ast.dump(_DropReadDay().visit(node))
    return None


def referenced(src, names):
    """{top-level name: set of Names it references} for `names`."""
    out = {}
    for node in ast.parse(src).body:
        n = getattr(node, "name", None)
        if n in names:
            out[n] = {x.id for x in ast.walk(node) if isinstance(x, ast.Name)}
    return out


def wrapper_ast(base_src, pin_src, hs119_names):
    """(ok, rows, notes). Every base name must be AST-identical at the pin,
    except main, which must be identical once read_day_section(...) is
    removed. Names new at the pin must be exactly the HS-119 additions, and
    no base name may reference one except main -> read_day_section."""
    rows, ok, notes = [], True, []
    for n, ia, ib, same in R.ast_table(base_src, pin_src):
        if ia and ib and same:
            rows.append((n, "yes", "verdict path, unchanged"))
        elif ia and ib and n == "main" and \
                normalized(base_src, n) == normalized(pin_src, n):
            rows.append((n, "yes, after removing `+ read_day_section(...)`",
                         "verdict path; report branch gained the section"))
        elif not ia and ib and n in hs119_names:
            rows.append((n, "-", "HS-119 report-only addition (7bd77326), "
                                 "excluded"))
        else:
            ok = False
            rows.append((n, "NO", "unexplained difference"))
    base_names = set(R.top_level(base_src))
    refs = referenced(pin_src, base_names)
    leaks = sorted((b, x) for b, xs in refs.items() for x in xs & hs119_names
                   if not (b == "main" and x == "read_day_section"))
    if leaks:
        ok = False
    notes.append(f"verdict-path names referencing an HS-119 name, other than "
                 f"main -> read_day_section: {len(leaks)}"
                 + (f" ({', '.join(f'{a}->{b}' for a, b in leaks)})"
                    if leaks else ""))
    return ok, rows, notes


def scan_file(text, path):
    """(flagged line numbers, forbidden runs). A line is flagged when it
    names H-0009 and carries a % or pp number or a decision word, or when it
    sits in an H-0009 block of status/blind_latest.txt and does so."""
    flagged, runs, in_block = [], [], False
    for k, line in enumerate(text.splitlines(), 1):
        if FORBIDDEN_RUN.search(line):
            runs.append(k)
        if path.startswith("status/"):
            if H9.search(line):
                in_block = True
            elif not line.strip():
                in_block = False
        hit = (H9.search(line) or in_block) and (NUM.search(line)
                                                 or WORDS.search(line))
        if hit:
            flagged.append(k)
    return flagged, runs


class Item:
    def __init__(self, key, title):
        self.key, self.title, self.ok, self.lines = key, title, True, []
        self.t0, self.secs = time.monotonic(), None

    def done(self):
        self.secs = time.monotonic() - self.t0
        return self

    def add(self, s=""):
        self.lines.append(s)

    def check(self, label, cond):
        self.ok &= bool(cond)
        self.add(f"- {label}: {bool(cond)}")
        return cond

    def render(self):
        return [f"## {self.key} {self.title}: {'PASS' if self.ok else 'FAIL'}",
                "", f"runtime {self.secs or 0:.1f}s", ""] \
            + self.lines + [""]


def audit(repo, wt):
    git = lambda *a, **k: R.git(repo, *a, **k)
    show = lambda rev, p: R.show(repo, rev, p)
    items = []

    # a. shallow + pin
    a = Item("a", "SHALLOW AND PIN")
    a.check("`git rev-parse --is-shallow-repository` prints false",
            R.check_shallow(repo) == "false")
    a.check("worktree HEAD is the pin",
            R.git(wt, "rev-parse", "HEAD").strip() == PIN)
    found = R.find_pin(repo, "main", R.ts(PIN_AFTER))
    a.add(f"- rule: first collector commit on main whose data/latest.json "
          f"generated_at is at or after {PIN_AFTER}")
    if found:
        a.add(f"- data/latest.json generated_at at pin: "
              f"{found['gen_at'].isoformat()}")
        a.add(f"- message: `{found['subject']}`")
        parent = git("log", "--first-parent", "-2", "--format=%H%x00%s",
                     PIN).splitlines()[1].split("\x00")
        pg = R.generated_at(repo, parent[0])
        a.add(f"- previous commit {parent[0][:10]} `{parent[1]}`: generated_at "
              f"{pg.isoformat() if pg else None}")
        a.check("previous commit's generated_at is before the cutoff",
                pg is not None and pg < R.ts(PIN_AFTER))
    a.check("rule finds the pin", bool(found) and found["pin"] == PIN)
    items.append(a.done())

    # b. registry
    b = Item("b", "REGISTRY")
    reg_at = show(PIN, REGISTRY)
    h9_at = line_of(reg_at, "H-0009")
    h9_reg = line_of(show(REG_COMMIT, REGISTRY), "H-0009")
    rows = git("log", "--full-history", "--reverse",
               "--format=%H%x00%cI%x00%P%x00%s",
               f"{REG_COMMIT}^..{PIN}", "--", REGISTRY).splitlines()
    b.add(f"Commits touching {REGISTRY} from {REG_COMMIT[:8]} (inclusive) to "
          "the pin:")
    b.add("")
    b.add("| commit | committed (UTC) | lines | append-only | subject |")
    b.add("|---|---|---|---|---|")
    app_all = True
    for r in rows:
        h, cd, parents, subj = r.split("\x00", 3)
        new = show(h, REGISTRY) or b""
        olds = [show(p, REGISTRY) or b"" for p in parents.split()] or [b""]
        app = all(new.startswith(o) for o in olds)
        app_all &= app
        n = len([l for l in new.splitlines() if l.strip()])
        b.add(f"| {h[:10]} | {R.iso(R.ts(cd))} | {n} | "
              f"{'yes' if app else 'NO'} | {subj} |")
    b.add("")
    b.check(f"every commit above only appended lines ({len(rows)} commits)",
            app_all and rows)
    b.check("exactly one H-0009 line at the pin", len(h9_at) == 1)
    if h9_at:
        raw = h9_at[0].rstrip(b"\n")
        b.add(f"- H-0009 line sha256 (without trailing newline): "
              f"{sha256(raw)[:8]}")
    b.check(f"H-0009 line byte-identical to its version in {REG_COMMIT[:8]}",
            h9_at and h9_at == h9_reg)
    h9 = json.loads(h9_at[0]) if h9_at else {}
    wm = R.ts(h9["log_watermark"]) if h9 else None
    cutoff = wm + timedelta(hours=CUTOFF_HOURS) if wm else None
    ad, cd = git("log", "-1", "--format=%aI%x00%cI", REG_COMMIT).strip() \
        .split("\x00")
    b.add(f"- H-0009 log_watermark {R.iso(wm)}; + {CUTOFF_HOURS}h = "
          f"{R.iso(cutoff)}")
    b.add(f"- {REG_COMMIT[:8]} authored {R.iso(R.ts(ad))}, committed "
          f"{R.iso(R.ts(cd))}")
    b.check(f"{REG_COMMIT[:8]} committed before watermark + {CUTOFF_HOURS}h",
            R.ts(cd) < cutoff and R.ts(ad) < cutoff)
    h3_at = line_of(reg_at, "H-0003")
    h3_add = line_of(show(H0003_ADDED, REGISTRY), "H-0003")
    h3_before = line_of(show(H0003_ADDED + "^", REGISTRY), "H-0003")
    b.add(f"- H-0003 added in {H0003_ADDED} (absent in its parent: "
          f"{not h3_before})")
    if h3_at:
        raw3 = h3_at[0].rstrip(b"\n")
        b.add(f"- H-0003 line sha256 (without trailing newline): "
              f"{sha256(raw3)[:8]}")
    b.check("H-0003 line unchanged since it was added (byte-identical, one "
            "line)", len(h3_at) == 1 and h3_at == h3_add and not h3_before)
    frozen = frozen_fields(show(PIN, WRAPPER).decode())
    h3 = json.loads(h3_at[0]) if h3_at else {}
    b.add(f"- wrapper FROZEN fields at the pin: {', '.join(frozen)}")
    for k in frozen:
        b.add(f"  - {k}: equal {h9.get(k) == h3.get(k)}")
    b.check("all FROZEN fields equal between H-0009 and H-0003",
            all(h9.get(k) == h3.get(k) for k in frozen))
    items.append(b.done())

    # c. evaluator
    c = Item("c", "EVALUATOR")
    rows = git("log", "--full-history", "--reverse", "--format=%H%x00%cI%x00%s",
               f"{REG_COMMIT}..{PIN}", "--", *SCRIPTS).splitlines()
    c.add(f"Commits touching {', '.join(SCRIPTS)} after {REG_COMMIT[:8]}, up "
          "to the pin:")
    c.add("")
    c.add("| commit | committed (UTC) | files | subject |")
    c.add("|---|---|---|---|")
    for r in rows:
        h, cd, subj = r.split("\x00", 2)
        files = git("diff-tree", "--no-commit-id", "--name-only", "-r", h,
                    "--", *SCRIPTS).split()
        c.add(f"| {h[:10]} | {R.iso(R.ts(cd))} | {', '.join(files)} | "
              f"{subj} |")
    c.add("")
    c.check("the only such commit is HS-119 (7bd77326)",
            [r.split("\x00")[0][:9] for r in rows] == [HS119])
    ev = blob(show(PIN, "scripts/evaluate.py"))
    c.add(f"- scripts/evaluate.py at the pin: {ev}")
    c.check("evaluate.py at the pin is 76a3c450 (the 2026-11-09 read's "
            "evaluator)", ev == EVALUATOR)
    c.check("evaluate.py unchanged since 71d35c58 (same blob)",
            blob(show(REG_COMMIT, "scripts/evaluate.py")) == ev)
    pre, post = (show(HS119 + "^", WRAPPER).decode(),
                 show(HS119, WRAPPER).decode())
    hs119_names = set(R.top_level(post)) - set(R.top_level(pre))
    base_src = show(REG_COMMIT, WRAPPER).decode()
    pin_src = show(PIN, WRAPPER).decode()
    ok, table, notes = wrapper_ast(base_src, pin_src, hs119_names)
    c.add(f"- {WRAPPER}: {blob(base_src.encode())[:12]} at {REG_COMMIT[:8]}, "
          f"{blob(pin_src.encode())[:12]} at the pin")
    c.add(f"- names added by 7bd77326: {len(hs119_names)}")
    c.add("")
    c.add(f"{WRAPPER}, {REG_COMMIT[:8]} vs the pin, top level, ast.dump "
          "without attributes:")
    c.add("")
    c.add("| name | AST-identical | role |")
    c.add("|---|---|---|")
    for n, same, role in table:
        c.add(f"| {n} | {same} | {role} |")
    c.add("")
    for s in notes:
        c.add(f"- {s}")
    c.check("wrapper verdict path AST-identical, HS-119 additions excluded",
            ok)
    items.append(c.done())

    # d. labeler
    d = Item("d", "LABELER")
    lv = blob(show(PIN, "scripts/label.py"))
    d.add(f"- scripts/label.py at the pin: {lv}")
    d.add(f"- H-0009 labeler_version: {h9.get('labeler_version')}")
    d.check("equal", lv == h9.get("labeler_version"))
    items.append(d.done())

    # e. earlier files
    e = Item("e", "EARLIER FILES")
    files = git("ls-tree", "-r", "--name-only", PIN, "--", "reports",
                "status").split()
    e.add("| file | first committed | last committed | before H-0009 "
          "watermark | H-0009 metric lines | unblinded runs logged |")
    e.add("|---|---|---|---|---|---|")
    for f in files:
        dates = git("log", "--format=%cI", "--full-history", PIN, "--",
                    f).split()
        first, last = R.ts(dates[-1]), R.ts(dates[0])
        flagged, runs = scan_file(show(PIN, f).decode("utf-8", "replace"), f)
        pre_wm = last < wm
        e.ok &= not flagged and not runs
        e.add(f"| {f} | {R.iso(first)} | {R.iso(last)} | {pre_wm} | "
              f"{len(flagged)} | {len(runs)} |")
    e.add("")
    e.add(f"- files: {len(files)}. A file last committed after the H-0009 "
          "watermark may carry only blind H-0009 counts; a flagged line names "
          "H-0009 (or sits in its block of status/) with a % or pp number or "
          "a decision word.")
    e.check("no file carries an H-0009 metric line or a logged unblinded run",
            e.ok)
    items.append(e.done())

    # f. one blind run
    f = Item("f", "BLIND RUN")
    before = R.git(wt, "status", "--porcelain")
    p = R.run([sys.executable, "scripts/evaluate_confirm.py"], wt, check=False)
    after = R.git(wt, "status", "--porcelain")
    f.add("`python scripts/evaluate_confirm.py` at the pin (blind, the "
          "default):")
    f.add("")
    f.add("```")
    f.add(p.stdout.rstrip("\n"))
    f.add("```")
    f.add("")
    f.add(f"- exit code: {p.returncode}")
    f.add(f"- stderr lines: {len(p.stderr.splitlines())}")
    f.check("exit code 0", p.returncode == 0)
    f.check("worktree unchanged by the run", before == after)
    f.check("stdout identical to the 2026-12-07 morning blind run "
            "(eff_n 104/100, tokens 73/20, rows 93062, population rows 742, "
            "gone_unseen 0.718)", p.stdout == MORNING)
    items.append(f.done())
    return items


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--worktree", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    repo, wt = os.path.abspath(a.repo), os.path.abspath(a.worktree)
    try:
        if R.check_shallow(repo) != "false":
            raise R.Stop("shallow clone: run git fetch --unshallow")
        if R.git(wt, "rev-parse", "HEAD").strip() != PIN:
            raise R.Stop("worktree is not at the pin")
        items = audit(repo, wt)
    except R.Stop as e:
        print(f"STOPPED: {e}", file=sys.stderr)
        return 2
    bad = [i.key for i in items if not i.ok]
    total = "PASS" if not bad else f"FAIL ({', '.join(bad)})"
    me = blob(open(os.path.abspath(__file__), "rb").read())
    out = ["# H-0009 read-day integrity audit", "",
           "Layer 3d step 3, adapted to H-0009 in the style of step 9c item 2 "
           "(docs/EVIDENCE_LAYER.md). Counts, hashes, dates and booleans only.",
           "",
           f"- run at: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
           f"- pin: {PIN}",
           f"- generator: analysis/h0009-read/audit.py ({me[:12]})", ""]
    for i in items:
        out += i.render()
    out += [f"## g TOTAL: {total}", ""]
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w") as fh:
        fh.write("\n".join(out))
    print(f"TOTAL: {total} -> {a.out}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
