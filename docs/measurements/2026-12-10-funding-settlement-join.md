# Funding settlements left unpaid by the exact-time mark join (F-027, ADR-080)

Date: 2026-12-10. Task `fundfix`, plan `docs/plans/2026-12-10-fundfix.md`. Lake and research.db were read only
(research.db `mode=ro`). validator.db was not opened. No value was recomputed and nothing was re-evaluated.

## 1. The defect

- `backtest/panel.py` `settlements()` joined the 1m mark bars on `(symbol, event_ns)` exactly.
- The bulk funding `event_ns` is Binance `calc_time`, which carries milliseconds past the settlement (for example
  `...00:00:00.001`).
- A row off the minute got no mark. `backtest/market.py` then skipped it (`rate is None or mark is None`), and both
  engines paid nothing for it.
- The test `tests/backtest/test_panel.py:110` used a settlement on the minute only, so it never saw this.

## 2. Size (lake, read only)

**All bulk funding files** (newest version of every symbol and month, 632 symbols):

| rows | on the exact minute | off the minute |
|---|---|---|
| 1,244,799 | 672,117 (54.0 %) | 572,682 (46.0 %) |

**Through the real `settlements()`, BTC / ETH / SOL / DOGE / XRP, every month in the lake:**

| year | settlements | unmarked before | unmarked after the fix |
|---|---|---|---|
| 2020 | 4,130 | 1,527 | 0 |
| 2021 | 5,475 | 3,613 | 45 |
| 2022 | 5,550 | 3,743 | 18 |
| 2023 | 5,475 | 2,025 | 15 |
| 2024 | 5,490 | 850 | 0 |
| 2025 | 5,475 | 2,395 | 0 |
| 2026 | 4,560 | 2,405 | 15 |
| total | 36,155 | 16,558 (45.8 %) | 93 (0.26 %) |

The 93 settlements still unmarked after the fix fall in minutes where the mark 1m bar is missing in the lake.

## 3. Fix

- The mark of a settlement is the open of the 1m mark bar of the minute the settlement falls in
  (`event_ns // 60 s * 60 s`).
- That open is at or before the settlement, so there is no look-ahead. A later minute is never used.
- A minute without a mark bar: first left unpaid and counted. Addendum 1 (2026-12-11, ADR-080) prices it by the same
  minute's index open, then the same minute's futures open, never another minute; only a minute with none of the
  three stays unpaid (section 6). Each settlement names its source (`price_source`).
- The experiment key gains `funding_rule: 2` on real panels (settlements with a source column). S1 is the exception:
  S1's own experiment key (`search/s1_stage.py`, from `s1_config`, plus data version, window and fold) has no
  `funding_rule`. It stays so (ADR-080 addendum 1, decision 2): the S1 label has no funding cash flow
  (`search/s1.py:12`, `:277-278`); a resumed campaign may still reuse S1 results computed with the old funding
  feature, which the re-evaluation scope covers. The synthetic harness markets keep their key.

## 4. Two rows inside one minute (18 pairs)

**The pairs.** All 18 are 2026 equity / ETF token perpetuals with a 1-hour interval:

- AAPL, GOOGL ×2, META ×2, MRVL ×2, MU ×2, NVDA ×2, QQQ ×2, SAMSUNG ×2, SKHYNIX, SPY ×2;
- 2026-06-04 to 2026-10-03;
- the two rows are 1 to 1,001 ms apart.

**Source checks.** The lake rows match both sources:

- every Binance monthly zip (`data.binance.vision`, sha256 equal to `.CHECKSUM`, 18 of 18);
- REST `GET /fapi/v1/fundingRate` (18 of 18).

Both sources list both rows as separate funding records.

**Decision (user, 2026-12-10, from the source and not from any result).** Both rows are settlements and both are
paid, each at the mark of that minute.

**Effect by pair:**

| kind | pairs |
|---|---|
| first row rate 0.0 (no effect either way) | 12 |
| both rates non-zero | 6: MU 07, NVDA 09, QQQ 06, SAMSUNG 06, SAMSUNG 09, SPY 06 |

Whether an account was really charged twice in those 6 pairs is **[미확인]**. That needs an account's income history,
and no keys are used.

## 5. Sweep: other joins on an exact event time

Scope: `src/quant_research` `backtest`, `search`, `validator`, `strategy`, `data`, `paper`, `brain`. Polars joins,
`join_asof`, `searchsorted`, dict keys.

| place | how it matches | time carries ms? | rows lost |
|---|---|---|---|
| `backtest/panel.py` `settlements` (was :385) | exact `(symbol, event_ns)` | yes (calc_time) | 46 % of settlements; **fixed** |
| `backtest/panel.py:95` `_asof` (mark, premium, funding feature, metrics, spot) | backward as-of on `available_ns` | irrelevant | 0 by construction |
| `backtest/panel.py:252` liquidity ranking | as-of on the day | no | 0 |
| `backtest/panel.py:157/163/188`, `market.py:160`, `search/s1.py`, `search/model_cells.py` | `decision_ns` grid with grid | no (generated grid) | 0 |
| `backtest/market.py:249` settlement to interval | `searchsorted` on interval starts | tolerant | 0 |
| `data/access.py:186` `PointInTime.join_asof` | as-of | irrelevant | 0 |
| `backtest/cost_calibration.py:66` | floor to the hour | yes (bookTicker) | 0 |
| `paper/feed.py:92` | floor to the minute | yes | 0 |

There is no other exact-time join. Separate finding: the paper feed builds its panel with no settlements at all
(`paper/feed.py:140`, `paper/run.py` `_empty_funding`), so paper P&L carries no funding. It is recorded, not
changed.

## 6. Recurrence check

- Every backtest (a t5 combination: the sum over its ingredients) records `funding_settlements_in` (settlements of the panel's symbols inside the simulated
  intervals) and `funding_settlements_applied` (those with a rate and a mark).
- Real-data runs also record `funding_price_mark` / `_index` / `_last` (addendum 1).
- A real-data run with a difference gets the flag `funding_dropped: k of n settlements had no mark, index or last
  price in their minute, or no rate`; one that paid none of them gets `funding_dropped: all n settlements unpaid
  (...): check the panel's price lake files` (review finding, 2026-12-11).
- The flag is worded without `not_modelled`: `director/failures.py` turns that word into a `missing_data` cause.
- Panels without marks (the synthetic markets) get the counts but no new flag, so harness causes do not move.

## 7. The running F1b confirmation measurement

It is not affected:

- its base panel reads klines and mark only (`tools/measure_f1b_confirm.py:161-169`);
- every P&L panel is synthetic and settles without marks (`validator/null_pipeline.py:592`).

So the synthetic funding cash flow has always been 0: before this bug, through it and after the fix. As a
consequence, the harness cannot catch a funding cash-flow defect. This is a follow-up (ADR-080).

## 8. Impact on recorded research (research.db `mode=ro`, counts only)

**Scope.**

- Backtest runs (`backtest_run`): 6,080.
- Of these, 1,718 carry `funding_not_modelled` (no funding loaded, before 2026-11-22). They paid no funding at all
  and are outside this defect.
- **Affected:** 4,362 runs. All are L1 USD-M with funding loaded, and they paid about half of their settlements.
- S0 / S1 trials (79,410) have no backtest P&L, so no funding cash flow.

**Affected runs by stage and start day (UTC)** (`S2 r` = S2 rejected):

| day | S2 done | S2 r | S3 done | reference |
|---|---|---|---|---|
| 2026-11-22 | 225 | 0 | 59 | 0 |
| 2026-11-24 | 1,122 | 11 | 163 | 0 |
| 2026-11-25 | 289 | 1 | 49 | 0 |
| 2026-11-26 | 887 | 4 | 137 | 0 |
| 2026-11-27 | 580 | 6 | 87 | 0 |
| 2026-12-01 | 377 | 1 | 61 | 0 |
| 2026-12-02 | 160 | 0 | 22 | 0 |
| 2026-12-03 | 80 | 0 | 15 | 0 |
| 2026-12-08 | 0 | 0 | 0 | 26 |
| total | 3,720 | 23 | 593 | 26 |

**Campaign attribution.** Trials carry no run id, so attribution is by date only and is **[미확인]**:

- 11-22: campaign c1;
- 11-24 to 12-03: campaign c2 (its state file was last written 12-03);
- 12-08: the T5 pre-check `t5-r1`.

**By family.** Every family of those campaigns is affected; the full table is in the impact script output. The funding
families (`funding_carry` 352 runs, `funding_basis` 418 runs) are the most exposed.

**What it touches:**

- The SR of every affected S2 / S3 run, and through it each stage's judgment: candidate, below_bar, cell causes,
  absence ledger entries, and t5-r1 eligibility.
- **Not N:** the trial count is unchanged.
- **Validator:** no verdict. `validation_request` has 0 rows, so nothing was ever submitted.
- **The 18 pairs:** 296 affected runs have a window that covers 2026-06-04..10-03. Under the defect both rows of every
  pair were unmarked and unpaid.

## 9. The remaining funding gaps outside 2026-06-24 (c3prep follow-up 8-d)

`tools/funding_scan.py` (dry run) on AIAUSDT, PUMPUSDT and KORUUSDT finds 5 gaps. Two of them are the 06-24 04:00
hole of F-026. The other three were checked against two sources:

- the Binance monthly zip of every month each gap touches (sha256 equal to `.CHECKSUM`): no row inside any gap;
- REST `/fapi/v1/fundingRate` strictly inside each gap: 0 records.

| symbol | after | before | missing settlements | verdict |
|---|---|---|---|---|
| AIAUSDT | 2025-12-11 12:00 | 2026-01-20 07:00 | 954 | source gap |
| PUMPUSDT | 2025-06-19 08:00 | 2025-07-10 08:00 | 125 | source gap |
| KORUUSDT | 2026-07-15 00:00 | 2026-07-15 16:00 | 1 | source gap |

The rows are missing at Binance itself, so a re-download cannot fill them. Why the long holes exist (for example a
trading halt) is **[미확인]**.

The scan's 112 in-month gaps (109 on 2026-06-24 and these 3) are recorded in the catalog `gap` table with
`funding_scan --write` (user decision 2026-12-10), after a backup of `catalog.db`.

Scripts (outside the repository, read only): `dup_scan.py`, `mark_join.py`, `src18.py`, `impact.py` in the session
scratchpad.
