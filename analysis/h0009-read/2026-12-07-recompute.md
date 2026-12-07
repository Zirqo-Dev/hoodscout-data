# H-0009 independent recompute, 2026-12-07 (Layer 3d step 9b item 3)

`analysis/h0009-read/recompute.py --h0009` in a fresh detached worktree at the read pin `6620969a059fd14c291addd4ce88395376acd57f`, with `--report reports/eval-confirm-2026-12-07-19651cd4.md` (committed on main in ecd7ff31, sha256 392a7c3e). Exit code 0, stderr empty, worktree unchanged. Script committed blind in d7caae87.

Commentary only. No status is set here; a person sets it (step 5).

## Output, verbatim

```
recompute H-0009 (rule H-0003)  evaluator 76a3c450d426  labeler 3ba1b3524df9  pile scored
watermark 2026-11-10T12:30:29.042146+00:00, horizon 6h, newest log ts 2026-12-07T07:00:40.107702+00:00: population 742 rows
baseline recomputed from _peers; rows differing from evaluator _base: 0

exit pool vs entry pool, by status (exit row = log row at t_actual):
  gone_no_liq  switch 20  same 60  unknown 0  no_exit 0
  gone_unseen  switch 0  same 0  unknown 0  no_exit 533
  ok           switch 0  same 95  unknown 0  no_exit 0
  thin         switch 29  same 5  unknown 0  no_exit 0
pool-switch rows: 49 all statuses, 29 priced (ok/thin); unknown-pool rows (kept): 0

rows above +900% net500: 2
  2026-11-27T00:00Z 0xba1a2d9783ebe2b76493c5c12eb9813a0e062843  net500 +15923.13pp  status thin  switch
  2026-12-03T09:00Z 0xb862389bf1ad271c70edbc2249bf1b0a6cd8783b  net500 +22843.95pp  status thin  switch

clauses in pp, this file's arithmetic; baseline peers unchanged; [x] = registered bar met; eff_n report-only (label.eff_n)
  set                                           rows scored  tok  cens% eff_n        (a)        (b)         (c)
  all rows                                       742    159   73   71.8   104  -62.89[x]  -60.62[x]  +265.75[x]
  without all pool-switch rows                   693    111   50   76.9    69  -34.16[x]  -31.87[x]   +16.22[x]
  without priced (ok/thin) switch rows only      713    131   63   74.8    85  -46.11[x]  -43.83[x]   +15.65[x]
```

## Against the report's Read-day checks section

| item | report | recompute | match |
|---|---|---|---|
| population rows | 742 | 742 | yes |
| pool-switch rows, all statuses | 49 | 49 | yes |
| pool-switch rows, priced (ok/thin) | 29 | 29 | yes |
| unknown-pool rows | 0 | 0 | yes |
| no_exit rows | 533 | 533 (all gone_unseen) | yes |
| rows above +900% net | 2 | 2 | yes |
| those rows (entry ts, ca, status, class, net) | 2026-11-27T00:00Z 0xba1a2d97… thin switch +15923.13; 2026-12-03T09:00Z 0xb862389b… thin switch +22843.95 | same two rows, same values | yes |
| all rows (a) / (b) / (c) | -62.89 / -60.62 / +265.75 | -62.89 / -60.62 / +265.75 | yes |
| without all pool-switch rows | -34.16 / -31.87 / +16.22, rows 693 | -34.16 / -31.87 / +16.22, rows 693 | yes |
| without priced switch rows only | -46.11 / -43.83 / +15.65, rows 713 | -46.11 / -43.83 / +15.65, rows 713 | yes |
| eff_n per set (report-only here) | 104 / 69 / 85 | 104 / 69 / 85 | yes |
| tokens per set | 73 / 50 / 63 | 73 / 50 / 63 | yes |
| censored % per set | 71.8 / 76.9 / 74.8 | 71.8 / 76.9 / 74.8 | yes |
| registered bars met, per set | all three, on every set | all three, on every set | yes |

No difference at two decimals. The recomputed per-row baseline equals the evaluator's `_base` on all 742 rows.

## Not verified

- The identity of the 49 pool-switch rows: only their counts, by status, are compared; the recompute does not list them.
- Row preparation (prepare_labels, label.outcome) is shared with the evaluator, so this recompute cannot detect a fault there.
- Whether the exit pools of the two rows above +900% really trade those tokens: taken from the log as written, not checked on chain.
- The survive line and the censoring cap are not recomputed here; they are the person's to apply under steps 5 and 9.
