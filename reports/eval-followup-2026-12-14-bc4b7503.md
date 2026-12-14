# H-0010 evaluation — 2026-12-14T22:17:38Z

| | |
|---|---|
| evaluator | `scripts/evaluate_followup.py` `bc4b7503a547` |
| registry line 10 sha256 | `e8b44cb7d3c11c39` (checked, without its newline) |
| data/latest.json generated_at | 2026-12-14T07:00:45.474629+00:00 |
| last watch run | 2026-12-14T06:05:42.624124+00:00 |
| log | 784955 rows |
| label.py | `3ba1b3524df9` (registered `3ba1b3524df9`; used for load_log only, information only) |

Nothing here has been traded. This counts pool deaths; no return or cost is modelled.

> Among tokens newly enrolled in the follow-up watch, those with at least 50,000 USD of liquidity at entry are dead within 72 h materially less often than those below 50,000 USD: a liquidity floor works as a rug filter at the owner's holding horizon of days. No prior from this repo supports it. The pre-watermark backtest (67bcffac) showed the opposite sign (+8.2pp, the >= 50k arm dying more) but could not see deaths of tokens that left the collector's lists (90.4% of its below-50k arm censored), so it is disclosed and not used.

## Status — `inconclusive`

Clause: (a) more than 20% of an arm's mature tokens are censored.

**Gap** — rate(ABOVE) minus rate(BELOW): **+44.2pp**.

| arm | kept | mature | immature | censored | censored share | evaluable | DEAD_72H | rate |
|---|---|---|---|---|---|---|---|---|
| ABOVE | 313 | 300 | 13 | 77 | 77/300 = 0.257 | 223 (min 60) | 168 | 75.3% |
| BELOW | 1044 | 912 | 132 | 276 | 276/912 = 0.303 | 636 (min 60) | 198 | 31.1% |

**Population** — enrolled 3663, duplicate ca 0, bad timestamps 0, before start 153, lag over 96 h 6, population 3504. Entry row found 3495/3504 = 0.997 (clause b floor 0.800). Drops: no_entry 9, bad_liq 2138, bad_price 0. Kept 1357.

- bad_liq by main pool id length: 66 chars 2127, 42 chars 11, other 0.
- kept by main pool id length: ABOVE 66 chars 256, 42 chars 57, other 0; BELOW 66 chars 772, 42 chars 272, other 0.

Entry liq is the log's liquidity summed over the token's pools; the (L) bar compares it with the frozen main pool's reserve only, as registered.

### Reporting only: none of this affects the status

- Floor 25,000 USD: ABOVE 222/321 = 69.2%, BELOW 144/538 = 26.8%; gap +42.4pp.
- Floor 100,000 USD: ABOVE 72/101 = 71.3%, BELOW 294/758 = 38.8%; gap +32.5pp.
- Deaths by clause, ABOVE (first dead pair): L only 134, P only 3, both 27, mixed 4.
- Deaths by clause, BELOW (first dead pair): L only 174, P only 13, both 10, mixed 1.
- DEAD_72H tokens whose first dead pair is more than 3.5 h apart: ABOVE 80, BELOW 103.
- Censored share per arm: ABOVE 77/300 = 0.257, BELOW 276/912 = 0.303.
- 95% interval for the gap (Newcombe hybrid score): +37.1pp to +50.5pp.

Disclosure: the follow-up watch changed during the observation period in 9c41e182 (2026-11-16: batch 20 -> 30 pools, spacing 6 s -> 8 s, carry-over of pools not returned), and between 2026-11-13 and 2026-11-16 GeckoTerminal 429s stopped every run early and dropped the same high-address pools.

Entry liquidity: scripts/collect.py stores a missing reserve_in_usd as 0.0 and sums it over pools (HS-102), so entry liq 0 can mean unknown. As registered, tokens with entry liq 0 are dropped (clause (b) does not count them), so this read covers only tokens with a measured entry liquidity. Zero-liquidity drops are mostly tokens whose main pool id is 66 characters long.

<details><summary>registered clauses</summary>

- **pass_if** once both arms have at least min_eff_n evaluable tokens, the gap is at or below -10.0pp -- tokens above the floor die at least 10 points less often within 72 h
- **fail_if** the gap is above -10.0pp once both arms have at least min_eff_n evaluable tokens
- **inconclusive_if** (a) more than max_censored_pct of either arm's mature tokens are censored, or the two arms' censored shares differ by more than 10.0pp; or (b) fewer than 80% of the population tokens that pass the 96 h lag rule find an entry row, which would make the split a statement about log coverage rather than liquidity

</details>

