# H-0009 read day (2026-12-07)

Two tools for the H-0009 read, docs/EVIDENCE_LAYER.md Layer 3d steps 3, 7b and 9b. Both were written and tested blind on 2026-12-07, before any H-0009 number existed. Pin: `6620969a059fd14c291addd4ce88395376acd57f` (data/latest.json generated_at 2026-12-07T07:00:40Z). The blind gates were met there (step 7b.2).

## audit.py: the integrity audit (step 3, adapted)

```
git worktree add --detach <wt> 6620969a059fd14c291addd4ce88395376acd57f
python analysis/h0009-read/audit.py --repo . --worktree <wt> \
    --out reports/2026-12-07-h0009-audit.md
```

Items a to f in the style of step 9c item 2:
- a: shallow and pin;
- b: registry append-only since 71d35c58, H-0009 and H-0003 lines unchanged, FROZEN fields equal;
- c: evaluator commits, evaluate.py blob 76a3c450, wrapper verdict path AST-identical to 71d35c58 with the HS-119 additions (7bd77326) excluded;
- d: labeler;
- e: earlier files under reports/ and status/;
- f: one blind `scripts/evaluate_confirm.py` run.

It writes counts, hashes, dates and booleans only. Its git calls go through scripts/read_audit.py's `run()`, which refuses `--unblind`, `--report` and `--summary`. Needs a full clone. Exit 0 PASS, 1 FAIL, 2 could not start.

## recompute.py: the independent recompute (step 9b item 3)

The clauses (a) median, (b) gap vs the scored baseline and (c) mean minus median, on three sets: all rows; without all pool-switch rows; without priced (ok/thin) switch rows only. It also prints the count of rows above +900% net, the pool-switch counts by status, and the count of rows whose baseline, recomputed here from `_peers`, differs from the evaluator's `_base`.

- **Rows** as analysis/h0003-poolswitch/poolswitch.py prepares them: `label.load_log()`, `evaluate.prepare_labels(..., "scored")`, the line's own horizon and `ts` after its own log_watermark, then `evaluate.RULES["H-0003"]["arms"]`. Both scripts are imported from the worktree and must hash to 76a3c450 and 3ba1b352.
- **Pool switch** as poolswitch.py defines it: exit row = the log row at `(t_actual, ca)`; a switch is a different `pool`; no exit row is no_exit; a null pool is unknown and kept.
- **Clause values** are this file's own arithmetic (median, `math.fsum` mean). It does not import evaluate_confirm.py and does not call `decide_h0003`, `med_net`, `mean_net`, `med_base` or `gap_vs_baseline`. A test checks this on the source.
- **eff_n** comes from `label.eff_n` and is report-only. Tokens and the censored share are computed here.
- No status is formed. A person sets it (step 5).

### Modes

`--h0003`, self-check: only in a worktree at `a782e6e5` (step 7b.6). Refuses unless HEAD is that pin, the scripts hash as above, and the newest log row is before H-0009's watermark. Exit 1 if it does not reproduce the 2026-11-09 read's -13.12 / -10.59 / +3294.38.

`--h0009 --report <path>`, the read: only in a worktree at `6620969a`. Refuses (exit 2, nothing on stdout, one REFUSED line on stderr) unless:
- `<path>` exists, is in the same repository as the worktree, is tracked at `main`'s tip (`git cat-file -e main:<path>`), and matches that blob byte for byte;
- the worktree's HEAD is the pin, and the scripts hash as above.

The stage 2 report lives on main, not in the pin's tree, so the report is checked against main and HEAD against the worktree.

### Self-check, 2026-12-07, worktree at a782e6e5

```
recompute H-0003 (rule H-0003)  evaluator 76a3c450d426  labeler 3ba1b3524df9  pile scored
watermark 2026-10-18T13:30:25.020204+00:00, horizon 6h, newest log ts 2026-11-09T07:00:31.020954+00:00: population 462 rows
baseline recomputed from _peers; rows differing from evaluator _base: 0

exit pool vs entry pool, by status (exit row = log row at t_actual):
  gone_no_liq  switch 7  same 9  unknown 0  no_exit 0
  gone_unseen  switch 0  same 0  unknown 0  no_exit 149
  ok           switch 0  same 273  unknown 0  no_exit 0
  thin         switch 16  same 8  unknown 0  no_exit 0
pool-switch rows: 23 all statuses, 16 priced (ok/thin); unknown-pool rows (kept): 0

rows above +900% net500: 1
  2026-10-27T20:00Z 0x8fc98b871678f9749d17d968a476386f2da6f831  net500 +1005405.07pp  status thin  switch

clauses in pp, this file's arithmetic; baseline peers unchanged; [x] = registered bar met; eff_n report-only (label.eff_n)
  set                                           rows scored  tok  cens% eff_n        (a)        (b)         (c)
  all rows                                       462    305   69   32.3   142  -13.12[x]  -10.59[x] +3294.38[x]
  without all pool-switch rows                   439    283   61   33.9   127  -11.57[x]   -9.03[x]    +2.31[ ]
  without priced (ok/thin) switch rows only      446    290   66   33.4   133  -12.24[x]   -9.69[x]    +0.79[ ]

reproduces the read (-13.12 / -10.59 / +3294.38): yes
```

The two reduced sets also match poolswitch.py's published output (analysis/h0003-poolswitch/README.md), which used evaluate.py's functions.

## Not verified

- recompute.py's H-0009 mode has never been run on real data; that is stage 3, after the stage 2 report is committed.
- The arithmetic is checked against evaluate.py on synthetic rows and against the H-0003 read; it shares the row preparation (prepare_labels, label.outcome) with the evaluator, so a fault there would be shared too.

Tests: tests/test_h0009_read.py (synthetic rows and throwaway git repos only).
