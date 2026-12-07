"""analysis/h0009-read/: the step 9b.3 independent recompute and the H-0009
read-day audit helpers.

Tiny synthetic rows and throwaway git repos only: no network, no real data,
and recompute.py's H-0009 mode is never run on the live pipeline's data.
evaluate.py is used here only as a cross-check of recompute.py's own
arithmetic on synthetic rows; recompute.py itself never calls it for a
clause value.
"""
import ast
import importlib.util
import os
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

import evaluate as E
import label
from conftest import ROOT

DIR = ROOT / "analysis" / "h0009-read"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RC = _load("h0009_recompute", DIR / "recompute.py")
AU = _load("h0009_audit", DIR / "audit.py")

T0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
CA = "0x" + "a" * 40


# ------------------------------------------------------------ synthetic rows

def peer(net):
    return {"ret_net_500": net}


def pop_row(net, peers, status="ok", ca=CA, ts="2026-11-20T00:00:00+00:00"):
    ps = [peer(x) for x in peers]
    v = [p["ret_net_500"] for p in ps if p["ret_net_500"] is not None]
    return {"ts": ts, "ca": ca, "status": status, "ret_net_500": net,
            "_peers": ps, "_base": (sorted(v)[len(v) // 2] if len(v) % 2
                                    else (sorted(v)[len(v) // 2 - 1]
                                          + sorted(v)[len(v) // 2]) / 2)
            if v else None}


ROWS = [pop_row(-0.20, [-0.05, -0.02, 0.01]),
        pop_row(-0.12, [-0.03, -0.01]),
        pop_row(-0.08, [0.00, -0.04, -0.06, 0.02], ca="0x" + "b" * 40),
        pop_row(2.50, [-0.02], status="thin", ca="0x" + "c" * 40),
        pop_row(None, [-0.01, 0.00], status="gone_unseen",
                ca="0x" + "d" * 40)]


# ----------------------------------------------------------- own arithmetic

def test_median_odd_even_none_empty():
    assert RC.median([3, 1, 2]) == 2
    assert RC.median([4, 1, 3, 2]) == 2.5
    assert RC.median([None, 5, None]) == 5
    assert RC.median([]) is None and RC.median([None]) is None


def test_mean_skips_none():
    assert RC.mean([1.0, None, 2.0, 3.0]) == 2.0
    assert RC.mean([None]) is None


def test_clause_values_match_the_evaluator_on_synthetic_rows():
    v = RC.clause_values(ROWS)
    _, clauses = E.decide_h0003({"all": ROWS},
                                {"censored_pct": 0, "max_censored_pct": 50})
    ev = [c[2].strip() for c in clauses]
    assert [RC.pp(v[k]) for k in "abc"] == ev
    assert v["a"] == pytest.approx(E.med_net(ROWS))
    assert v["b"] == pytest.approx(E.gap_vs_baseline({"all": ROWS}))
    assert v["c"] == pytest.approx(E.mean_net(ROWS) - E.med_net(ROWS))


def test_baseline_is_recomputed_from_peers():
    assert RC.base_mismatches(ROWS) == 0
    bad = dict(ROWS[0], _base=0.5)
    assert RC.base_mismatches([bad] + ROWS[1:]) == 1
    none_base = dict(ROWS[0], _base=None)
    assert RC.base_mismatches([none_base]) == 1


def test_empty_set_gives_none_and_no_bar_met():
    v = RC.clause_values([])
    assert v["a"] is None and v["b"] is None and v["c"] is None
    assert RC.holds(v) == {"a": False, "b": False, "c": False}


def test_bars_are_inclusive_at_the_registered_values():
    assert RC.holds({"a": -0.05, "b": -0.03, "c": 0.05}) == \
        {"a": True, "b": True, "c": True}
    assert RC.holds({"a": -0.0499, "b": -0.0299, "c": 0.0499}) == \
        {"a": False, "b": False, "c": False}


def test_coverage_counts_tokens_and_censoring_itself():
    g = RC.coverage(ROWS, eff_n=lambda scored: len(scored))
    assert g == {"rows": 5, "scored": 4, "tokens": 3, "censored": 0.2,
                 "eff_n": 4}


def test_reproduces_rounds_to_two_places():
    res = {"all rows": {"a": -0.131249, "b": -0.1059, "c": 32.9438}}
    assert RC.reproduces(res, {"a": -13.12, "b": -10.59, "c": 3294.38})
    assert not RC.reproduces(res, {"a": -13.13, "b": -10.59, "c": 3294.38})
    assert not RC.reproduces({"all rows": {"a": None, "b": 0, "c": 0}},
                             {"a": 0.0, "b": 0.0, "c": 0.0})


# ---------------------------------------------------------- pool switch

def log_row(h, pool, price=1.0, liq=50_000.0):
    dt = T0 + timedelta(hours=h)
    return {"ts": dt.isoformat(), "dt": dt, "ca": CA, "tier": "EMERGING",
            "rms": 0, "price": price, "liq": liq, "txns": 300, "pool": pool,
            "fee": None}


def label_6h(rows):
    rows = sorted(rows, key=lambda r: r["dt"])
    by_ca, times = {CA: rows}, {CA: [r["dt"] for r in rows]}
    o = label.outcome(rows[0], "6h", by_ca, times, rows[-1]["dt"])
    return o, {(r["ts"], r["ca"]): r for r in rows}


def test_classify_switch_same_unknown_no_exit():
    o, ent = label_6h([log_row(0, "0xA"), log_row(6, "0xB", price=9.0)])
    assert RC.classify(o, ent) == "switch"
    o, ent = label_6h([log_row(0, "0xA"), log_row(5.5, "0xB"),
                       log_row(6.25, "0xA")])
    assert RC.classify(o, ent) == "same"
    o, ent = label_6h([log_row(0, None), log_row(6, "0xB")])
    assert RC.classify(o, ent) == "unknown"
    o, ent = label_6h([log_row(0, "0xA"), log_row(10, "0xA")])
    assert o["status"] == "gone_unseen"
    assert RC.classify(o, ent) == "no_exit"


def test_variants_drop_population_rows_only():
    rows = [{"status": s, "k": i} for i, s in
            enumerate(["ok", "thin", "gone_no_liq", "ok", "gone_unseen"])]
    kinds = ["switch", "switch", "switch", "same", "no_exit"]
    cls = {id(o): k for o, k in zip(rows, kinds)}
    v = dict(RC.variants(rows, cls))
    assert [o["k"] for o in v["all rows"]] == [0, 1, 2, 3, 4]
    assert [o["k"] for o in v["without all pool-switch rows"]] == [3, 4]
    assert [o["k"] for o in
            v["without priced (ok/thin) switch rows only"]] == [2, 3, 4]


def test_tail_rows_strictly_above_900pct():
    rows = [{"ts": "b", "ret_net_500": 9.0}, {"ts": "c", "ret_net_500": 9.01},
            {"ts": "a", "ret_net_500": 50.0}, {"ts": "d", "ret_net_500": None}]
    assert [o["ts"] for o in RC.tail_rows(rows)] == ["a", "c"]


# --------------------------------------------------------------- guards

ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(repo, *args):
    p = subprocess.run(["git", "-c", "commit.gpgsign=false",
                        "-c", "init.defaultBranch=main", *args], cwd=repo,
                       env=dict(os.environ, **ENV), capture_output=True,
                       text=True)
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


@pytest.fixture
def repo_pair(tmp_path):
    """A repo whose main has the report one commit after `pin`, and a
    detached worktree at `pin` (which does not contain the report)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-q", "-m", "pin")
    pin = git(repo, "rev-parse", "HEAD")
    (repo / "reports").mkdir()
    rep = repo / "reports" / "eval-confirm.md"
    rep.write_text("# report\n")
    git(repo, "add", "reports/eval-confirm.md")
    git(repo, "commit", "-q", "-m", "report")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "--detach", str(wt), pin)
    return repo, wt, pin, rep


def test_report_committed_on_main_with_cwd_at_the_pin_passes(repo_pair):
    repo, wt, pin, rep = repo_pair
    assert not (wt / "reports" / "eval-confirm.md").exists()
    assert RC.check_report(str(rep), str(wt)) == "reports/eval-confirm.md"
    RC.check_head(str(wt), pin)


def test_report_missing_refuses(repo_pair):
    repo, wt, _, _ = repo_pair
    with pytest.raises(RC.Refused):
        RC.check_report(str(repo / "reports" / "nope.md"), str(wt))
    with pytest.raises(RC.Refused):
        RC.check_report(None, str(wt))


def test_report_untracked_refuses(repo_pair):
    repo, wt, _, _ = repo_pair
    other = repo / "reports" / "untracked.md"
    other.write_text("# not committed\n")
    with pytest.raises(RC.Refused, match="not tracked"):
        RC.check_report(str(other), str(wt))


def test_report_staged_but_not_on_main_refuses(repo_pair):
    repo, wt, _, _ = repo_pair
    other = repo / "reports" / "staged.md"
    other.write_text("# staged\n")
    git(repo, "add", "reports/staged.md")
    with pytest.raises(RC.Refused, match="not tracked"):
        RC.check_report(str(other), str(wt))


def test_report_edited_after_commit_refuses(repo_pair):
    _, wt, _, rep = repo_pair
    rep.write_text("# edited\n")
    with pytest.raises(RC.Refused, match="differs"):
        RC.check_report(str(rep), str(wt))


def test_report_in_another_repository_refuses(repo_pair, tmp_path):
    _, wt, _, _ = repo_pair
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    (other / "r.md").write_text("x\n")
    git(other, "add", "r.md")
    git(other, "commit", "-q", "-m", "x")
    with pytest.raises(RC.Refused, match="repository"):
        RC.check_report(str(other / "r.md"), str(wt))


def test_head_not_at_pin_refuses(repo_pair):
    repo, wt, pin, _ = repo_pair
    with pytest.raises(RC.Refused):
        RC.check_head(str(repo), pin)


def test_h0009_mode_refuses_without_report_and_prints_nothing(repo_pair,
                                                              capsys):
    _, wt, _, _ = repo_pair
    assert RC.main(["--h0009"], cwd=str(wt)) == RC.EXIT_REFUSED
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err.startswith("REFUSED:")


def test_h0009_mode_refuses_untracked_report(repo_pair, capsys):
    repo, wt, _, _ = repo_pair
    other = repo / "reports" / "untracked.md"
    other.write_text("x\n")
    assert RC.main(["--h0009", "--report", str(other)],
                   cwd=str(wt)) == RC.EXIT_REFUSED
    assert capsys.readouterr().out == ""


def test_h0009_mode_refuses_off_the_pin_even_with_committed_report(
        repo_pair, capsys):
    # the report guard passes; the synthetic worktree is not the read pin
    _, wt, _, rep = repo_pair
    assert RC.main(["--h0009", "--report", str(rep)],
                   cwd=str(wt)) == RC.EXIT_REFUSED
    out = capsys.readouterr()
    assert out.out == "" and "not the pin" in out.err


def test_h0003_mode_refuses_off_its_pin(repo_pair, capsys):
    _, wt, _, _ = repo_pair
    assert RC.main(["--h0003"], cwd=str(wt)) == RC.EXIT_REFUSED
    assert capsys.readouterr().out == ""


def test_h0003_mode_refuses_rows_at_or_after_h0009_watermark():
    wm = datetime.fromisoformat(RC.H0009_WATERMARK)
    before = {"dt": wm - timedelta(seconds=1)}
    assert RC.check_before_watermark([before]) == before["dt"]
    with pytest.raises(RC.Refused):
        RC.check_before_watermark([before, {"dt": wm}])
    with pytest.raises(RC.Refused):
        RC.check_before_watermark([])


def test_recompute_never_uses_the_evaluators_clause_functions():
    tree = ast.parse((DIR / "recompute.py").read_text())
    banned = {"decide_h0003", "med_net", "mean_net", "med_base",
              "gap_vs_baseline", "evaluate_confirm", "_nets", "metric_v",
              "h0003_values"}
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names |= {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    imports = {a.name for n in ast.walk(tree)
               if isinstance(n, (ast.Import, ast.ImportFrom))
               for a in n.names}
    imports |= {n.module for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) and n.module}
    assert not names & banned
    assert not imports & banned


# --------------------------------------------------------- audit helpers

def test_audit_scan_flags_h0009_metric_lines_only():
    text = ("H-0009 (from scripts/evaluate_confirm.py):\n"
            "  eff_n: 69  | min_eff_n 100\n"
            "  gone_unseen share: 0.731  | max_censored 0.50\n"
            "\n"
            "H-0010 median -3.2pp\n")
    assert AU.scan_file(text, "status/blind_latest.txt") == ([], [])
    bad = text + "H-0009 (a) -6.10pp\n  H-0009 status pass\n"
    flagged, _ = AU.scan_file(bad, "reports/x.md")
    assert flagged == [6, 7]
    block = "H-0009 (x):\n  median net -4.0pp\n\nother 3%\n"
    assert AU.scan_file(block, "status/blind_latest.txt")[0] == [2]
    runs = AU.scan_file("===== python scripts/evaluate.py --unblind\n",
                        "status/blind_latest.txt")[1]
    assert runs == [1]


def test_audit_frozen_fields_read_from_source():
    src = 'X = 1\nFROZEN = ("uses", "horizon")\n'
    assert AU.frozen_fields(src) == ("uses", "horizon")


BASE = '''
A = 1
def f(x):
    return x
def main():
    open("p", "w").write(render() + "\\n")
'''
PIN_OK = BASE.replace('render() + "\\n")',
                      'render() + "\\n" + read_day_section(1))') + '''
def read_day_section(x):
    return ""
'''


def test_audit_wrapper_ast_accepts_only_the_read_day_addition():
    ok, rows, _ = AU.wrapper_ast(BASE, PIN_OK, {"read_day_section"})
    assert ok
    assert dict((n, s) for n, s, _ in rows)["main"].startswith("yes, after")
    changed = PIN_OK.replace("return x", "return -x")
    assert not AU.wrapper_ast(BASE, changed, {"read_day_section"})[0]
    unlisted = PIN_OK + "\ndef extra():\n    pass\n"
    assert not AU.wrapper_ast(BASE, unlisted, {"read_day_section"})[0]
    leak = PIN_OK.replace("return x", "return read_day_section(x)")
    assert not AU.wrapper_ast(BASE, leak, {"read_day_section"})[0]
