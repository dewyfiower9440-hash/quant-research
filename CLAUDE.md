# quant-research

Stack: Python (uv)

## Commands
- Install / sync: `uv sync`
- Run: `uv run quant-research`
- Test: `uv run pytest -q` (coverage gate 80%: `uv run pytest -q --cov -n 4`; four pytest-xdist workers since
  2026-12-03: serial with coverage took 10 to 19 minutes on this PC, four workers about 7 with coverage and
  about 3 without)
- Layout: `domain/` pure logic, `adapters/` I/O behind Protocols, `config.py` validated settings,
  `log.py` structlog setup, `errors.py` error hierarchy, `main.py` composition root
- Lint + format: `uv run ruff check --fix . && uv run ruff format .`
- Types: `uv run pyright`

## Verification
<!-- Read by the discipline hook: the declared gate must pass (run verbatim, from this
     directory, in the foreground) and, with ci: required, the pushed commit's CI must be green. -->
- gate: `uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest -q --cov -n 4`
- ci: required

## Project map
- Design (v2.1 base + v2.2 / v2.3 deltas, reference): `docs/plans/2026-11-08-autonomous-quant-research.md`,
  `docs/plans/2026-11-20-autonomous-quant-research-v2.2.md`, `docs/plans/2026-11-23-autonomous-quant-research-v2.3.md` (ADR-040..055)
- Last execution plan (done): `docs/plans/2026-11-23-v24-feasible-rerun.md` (v2.4: executable spaces v3, funding
  required, model cells, regime gates, campaign c2); earlier: `2026-11-22-v23-never-stop.md`, `2026-11-20-v22-rebuild.md`
- v2.4 code: `strategy/space.py` (`SPACES_V3` = `family@tf/v3` with 90-day lookback caps, `MODEL_SPACES`,
  `REGIME_SPACES`), `strategy/templates.py` (`constituent`, `build_model`, `regime_gate`), `search/model_cells.py`
  (combination and ridge weights fitted on the first 75 % of selection), `search/campaign.py`
  (`preregistered_groups_v3`, causes `below_bar` / `infeasible`); tools `relabel_campaign.py`,
  `measure_combined_null.py`; campaign c2 = `run_campaign.py --run-id c2 --space-version 3`
- v2.5 step 8a (ADR-058 re-examination, ADR-059, ADR-060): `backtest/market.py` (`portfolio_vol_target`: the names
  with a signal share the volatility target, per-name cap 0.10), `strategy/space.py` (`SPACES_V4` = `.../v4`),
  `search/campaign_runner.py` (`space_version=4`, `n_rule="cell"`: pairs instead of judged S3 runs, only a cell
  group's best judgment can be a candidate), `validator/funnel_power.py` + `tools/measure_funnel_power.py` (the
  funnel power measurement; registered runs only, `--trial` for anything else; no pass counts before both state
  files are whole). `tools/run_campaign.py` has no v4 / cell option yet
- v2.5 step 8a, second round (ADR-061, ADR-062): `strategy/space.py` (`SPACES_V5` = `.../v5`: `equal_capped` in place
  of `equal`, cross-sectional families long-short only; `DIRECTIONAL_SPACES` = `<family>~long@tf/v5`, closed in
  campaigns until the residual SR of ADR-057 exists), `validator/null_pipeline.py` (`synthetic_panel(...,
  quote_volume=)`, `median_quote_volume`), `validator/funnel_power.py` (runs `v0p` / `v1`, exact McNemar, `adoption`),
  `tools/measure_funnel_power.py --funnel v0p|v1` (seed 58; V1 needs V0''s `--setup`; report by `--funnel v0p --report-only --v1-state`
  once both state files are whole)
- Integration of 2026-12-03 (plan `docs/plans/2026-12-03-integration-brain-d0.md`): `brain/` (research brain parts:
  failure types, replay, hypotheses and hit ledger, decisions and simulator, balance table, calibration set /
  curve, absence ledger; pure, stdlib + numpy only, copied constants held to their originals by
  `tests/brain/test_repo_alignment.py`; no threshold is a default, `PROPOSED_*` are proposals), tools
  `brain_replay.py`, `brain_weekly_report.py`, docs `docs/brain/`; `d0/` (the D0 rolling-window collector: its own
  package and processes, never imports `capture/`; `python -m quant_research.d0.cli --once 1m|1h|1d|upbit-sec`;
  rules, record format and the user-run switch of the `qr-d0-*` tasks in `docs/d0.md`, script
  `tools/register_d0_task.ps1`, environment `C:\dev\qr-d0-env` as a copied install with `_build_sha.txt`);
  `validator/funnel_power.save_setup` (a setup file is written only when a run changed it, never by V1)
- Data expansion 1 (plan `docs/plans/2026-12-03-data-expansion-1.md`, ADR-063 draft, endpoints
  `docs/measurements/2026-12-03-data-x1-endpoints.md`): Binance bulk `bulk/extras.py` `MARKET_KINDS` (COIN-M
  liquidations / 1m / funding, delivery 1h, BVOLIndex, EOHSummary; folders listed from S3) and 1m bookTicker; tiers
  with `units` and the optional `agg_flow_1m@top30` (`dataset_of`, `total_units`); `bulk/external.py` sources
  (Coinbase, Deribit trades flow / funding / index / realized vol, Bybit trades flow, DefiLlama, announcements;
  `tools/fetch_external.py --sources ...`, months resumed by `run/external-fetched.json`); Upbit 1m backfill market
  rule `backfill/upbit_markets.py`; D0 jobs `bithumb-wallet` (Bithumb cooldown only, never the D0 stop) and
  `binance-contract-ls`. New datasets sit in `catalog/bootstrap.py` `EXPANSION_1_DATASETS`, registered only by
  `bootstrap_expansion_1` (run once 2026-12-05 by `tools/register_expansion_1.py`, "등록 보강" of ADR-063): registered
- Data expansion 2 (plan `docs/plans/2026-12-03-data-expansion-2.md`, ADR-063 addendum 1, endpoints and the
  Coinalyze rate table `docs/measurements/2026-12-03-data-x2-endpoints.md`): keys only through `d0/keys.py`
  (`C:\dev\secrets\upbit.env`, `coinalyze.env`; `Secret`, `redact`, stdlib Upbit JWT; never printed); D0 venues
  Coinalyze / Deribit isolated like Bithumb, the keyed Upbit wallet call cools down `upbit-wallet` only and is never
  retried; D0 bundle `ext` (task `qr-d0-ext` replaces `qr-d0-bithumb-wallet`: bithumb-wallet, upbit-wallet,
  deribit-rv, coinalyze-1m / -5m, `jobs.ext_due`); `fetch_external.py --sources coinalyze` (daily liquidations);
  Bybit day plan from the folder listing (`bybit_month_plan`, month key `<month>/days`); Upbit backfill exit 6
  after 1800 s on D0's lock
- Research plan v3.1 (confirmed 2026-12-04, ADR-064; design, no checkboxes; amendment 1 of 2026-12-07 at its end:
  selection is the main bottleneck, F1b selection-rule work and T5 first, no new registered number): `docs/plans/2026-12-04-autonomous-quant-research-v3.1.md`
  (V0' funnel default, stage-1 bar relaxation via M1, D4 first, T5 = ingredients from different sources; v2.5 closed with
  its carry-over record). Collector-operation and first-setup Gotchas moved to `docs/operations.md` section 22
- Joint calendar (ADR-065, registered once 2026-12-04, `docs/measurements/2026-12-04-d2-calendar-registration.md`): bulk epoch 3
  + T0 epoch 2, R30/H60 to 600 holdout days (2029-06-25); `catalog/calendar.py` `plan_registration(catalog, datasets)` also
  chains the ADR-063 datasets later. The validator still holds epoch-2 constants (T1 change). D1 S4U: `docs/operations.md` 23
- T1 / D4 designs (confirmed 2026-12-04, next to implement): `docs/plans/2026-12-04-t1-design.md` (stage-1 R0~R2, stage 2 =
  1-week mock + 60-day shadow on research-block days only, R0 candidates query directly, M1a..M3 separately) and
  `docs/plans/2026-12-04-d4-design.md` (costs from research windows only: bookTicker bulk lies inside H_hist, unusable)
- T1 M1 / M2 harness (ADR-067 / ADR-068, settings hash pinned by `tools/m1_settings.py` and a test):
  `tools/measure_funnel_power.py --m1 m1a|m1b|m1c` (m1b / m1c read m1a's `--setup`; `--trial` = M1-0) and `--m2 precise`;
  stage-1 switch `CampaignConfig.stage1_rule`, residual selection `selection_sr` (research migration 0004)
- ADR bundle 2026-12-05 (ADR-070..078, registered, not implemented): harness source v2 `neutral` (071), c3 N cap 1000
  and exhausted / absent closing (072), T5 pre-check and R0 combo gate (073), null-cause probe (074), power duty and
  alpha review before the first query (075), lag-stress strengthening required before the first holdout query (076),
  D4-1 cost calibration (077), residual SR as the c3 selection default (078). Verdicts:
  `docs/measurements/2026-12-05-m1c-m2-verdict.md`; the fixed-number table and execution order end the bundle in
  `docs/decisions.md`
- D4-1 cost calibration (ADR-077, addendum 1): `backtest/cost_calibration.py` (`CostCalibration` table, JSON + sha256
  id `cost-cal-v1:<sha12>`), `CostModel.calibration` / `prior_floor` (left out of the experiment key at their defaults),
  `Market.half_spread` / `impact_k`, `RunConfig.calibration_table`, guarded quote reads `PointInTime.load_events`;
  tool `tools/calibrate_costs.py` (dry run by default, `--write` into `qr-data/run/cost-calibration/`, never
  overwrites). Current table `cost-cal-v1:ecb38effb8f1` (`docs/measurements/2026-12-05-cost-calibration.md`); the
  validator judges with the table pinned in `validator/process.py` `VALIDATOR_CALIBRATION` and `tools/run_validator.py`
  refuses (exit 3) without it; `--check-calibration` loads it only (ADR-077 addendum 2)
- Harness v2 and the c3 closing rules (t1impl2, ADR-070..077; implementation note at the end of `docs/decisions.md`):
  nulls `neutral` / `block1` / `blocksign` and `strength_zero` in `validator/null_pipeline.py`; the tool's
  `--source`, `--cost`, `--strength-zero`, `--switch s1_exposure`, `--budget-probe` (all `--trial` only until the v2
  settings hash is registered; `tools/m1_settings.py` `settings_v2()` is a frame, `unregistered_v2()` lists what is
  open); row fields `verdict_detail`, `v2` and the funnel fields; M2 report `m2_report` (ADR-076 options A / B);
  S1 exposure proxy and `min_s1_exposure`; `CampaignConfig.n_cap` / `family_budget`; `brain` `exhausted` entries,
  `aggregate_power`, `switch_power`, `area_state`, `direction_change`. Registered 2026-12-06 (settings v2 hash
  `e4cade98…`, `digest_v2()`; harness v2.1 (ADR-071 addendum 4: strength-0 validity = 4,000 draws, 99 % interval inside +-0.2; strengths fitted on 32 markets, `calibration_check` recorded); seeds M4 66 (62 and 65 failed the old rule; one run only), M2 re-run 63, probe 64; cost `cost-cal-v1:ecb38effb8f1`): only those runs
  go without `--trial`. Tool modes `--probe`, `--repeat`, `--base-window`, `--lookahead-x2`, `--m2-baseline`,
  `--m4b-pairs` (z 4 rule cells to 129 replications, 258 pairs), `--m4b-report` (`m4b_judgment`); no trial with a registered
  seed (56..66), trials use seed 9; `tools/run_campaign.py` `--n-cap` / `--family-budget` / `--cost-calibration` / `--harness-recovery` (exhausted
  areas go to `run/absence-ledger.json`). The rho_rep bound (exact F) is reported, never used for an absence with
  power (`RHO_UPPER_COVERAGE_OK`). Run order and the M4-0 command: `docs/operations.md` §24
- ADR-076 applied (adr076impl, 2026-12-07, addenda 1 and 2; verdict record `docs/measurements/2026-12-07-m2v2-verdict.md`):
  `validator/verdict.py` `DecisionRule.lag_stress_h0` (a lag stress must reject H0 too, `p < alpha / k`; `STRESS_VERSION` 3,
  rule hash `6f442c6d…`); `tools/rebind_validator_rule.py` (user-run once: binds an untouched epoch budget to the new rule,
  dry run by default, backup first; `ValidatorStore.rebind_rule`); harness: M2 seed 67 (63 = the finished re-run),
  `--overfit-x2`, `m2_validity` (the M2 report's first section), `M2_TOLERANCE` (0.10 / 0.05 / 0.10 / 0, `--m2-tolerance`
  for trials only), `brain.power_statement.regression_power`; settings v2 hash `fa42d9e1…` (`--m4b-report` still checks
  the M4b rows against `M4B_SETTINGS_DIGEST` = `e4cade98…`; merge to main only on the user's word, after M4a / M4b / M4c are all measured under the old rule; the re-binding only right after that merge);
  `capture.run.git_sha` reads a linked work tree (`.git` file). Registered seeds are now 56..67. M4 closed 2026-12-07
  (`m4close`, addenda to ADR-070 / 072 / 074): M4b stopped early by the user, the S1 exposure switch is not adopted
  (default off, no `m4b_judgment` verdict); the repetition (`--repeat`) is on hold until after c3; the probe (seed 64)
  runs after the merge to main under the new hash, before c3 is registered; the bootstrap null has not run at v2 cost
- ADR-076 addendum 3 (adr076c4, 2026-12-07, a rule chosen AFTER the results; record
  `docs/measurements/2026-12-07-adr076c4-selection.md`): the lag stress is C4(0.25) in place of option B —
  `DecisionRule.lag_stress_alpha` 0.05 and `lag_retention` 0.25 (each lag stress: SR > 0, p < 0.05, SR_lag >= 0.25 x
  the holdout SR; `lag_stress_h0` is gone), `STRESS_VERSION` 4, rule hash `cd87ba40…` (B `6f442c6d…` replaced); M2
  seed 68 (`M2_SEED_HISTORY` 63, 67), registered seeds 56..68, settings v2 hash `a1ce2b48…`; the M2 report's
  "lag rule survival" section (`funnel_power.lag_rule_survival`: OLD / B / C4 on the same rows);
  `tools/rebind_validator_rule.py` now moves an epoch from B (`6f442c6d…`) to the current rule. The corrections of the
  2026-12-07 audit are "ADR-070~078 정정 보강" at the end of `docs/decisions.md`. Run order: `docs/operations.md` §24 end.
  씨앗 68 확인 완료(C4 생존 0.964, 누출 8/8) (`docs/measurements/2026-12-08-m2v4-verdict.md`)
- T5 pre-check (t5impl, 2026-12-07, ADR-073 and its implementation note at the end of `docs/decisions.md`; nothing
  registered, nothing run on real data): a combination is ONE `StrategySpec` of family `t5` (`spec.components`,
  `spec.combiner`, built by `strategy.spec.combination`; plain specs keep their hash), run by `backtest/run.py`
  (`simulate` per ingredient, `backtest/composite.py` weighs the daily returns; one trial, costs not netted and
  weight moves not charged, `entries` = the smallest ingredient's) and
  re-run by the validator through the outbox path (`submit_candidate(..., kind="precheck")`, judged on all v2
  members since c3reg, v3 since univ3b; no tool submits it) (holdout datasets by `search.pipeline.spec_panel_datasets`);
  `search/combine.py` (causal weight rules equal / inv_vol / ridge, residual correlation, the composition rule),
  `strategy/space.py` `neighbours`, `search/precheck.py` (list format `PrecheckList`, confirmation splits only,
  eligibility, the gate at a pooled N that includes its own trials, cap 43, report), `tools/precheck_ingredients.py`
  (`REGISTERED_LISTS` = the one list `t5-r1`, `docs/precheck-lists/2026-12-08-t5-r1.json`, registered 2026-12-08 by
  "ADR-073 보강: 재료 목록 `t5-r1` 등록", ran 2026-12-08: no eligible ingredient, N 466 -> 479, verdict
  `docs/measurements/2026-12-08-t5-r1-verdict.md`; any other list only `--trial --synthetic`; example
  `docs/examples/t5-precheck-list.example.json`),
  failure types `weak_ingredient` / `ingredient_no_data` / `combo_*`, ledger scope kind `combination`; the pre-check
  trials join every campaign's pooled N (`campaign_runner.PRECHECK_PRIOR`, read by `tools/run_campaign.py`). Runbook:
  `docs/operations.md` §25. t5fix1 (2026-12-08, "ADR-073 구현 메모 보강 (2026-12-08)"): combiners run as `reference`,
  only the judged one again as S3 (`precheck.confirm_judged`); an input-rule miss is a `no_data` run (no trial) and the
  pre-check goes on; records and prior N are read under `run/research.lock`; source check by column
  (`precheck.data_columns`); flow family `taker_share@1d/v5` (klines `taker_buy_quote_volume` / `quote_volume`, long
  the highest share like `taker_flow`; v5 1d only, outside `ALL_FAMILIES`, campaigns never draw it)
- F1b selection rule and its confirmation measurement (f1bimpl, 2026-12-09, ADR-079; registration
  `docs/measurements/2026-12-09-f1b-confirm-registration.md`, runbook `docs/operations.md` §26):
  `CampaignConfig.selection_rule` ("funnel" default; "f1b" for 1d rule cells only: `strategy/space.py`
  `reference_struct` / `signal_grid`, `search/f1b.py` top 5 by S2 SR combined `equal` under the cell's family via
  `combination(..., family=)`, dilution limit 0.5 -> `sparse` + `combo_diluted`, N still +2 per batch);
  `validator/f1b_confirm.py` (design keys, `digest_f1b`, `judgment` 예 / 아니오 / 구분 불가); `tools/measure_f1b_confirm.py`
  (runs only in the fixed work tree `C:/dev/auto/code-f1bconfirm` at the registration commit, `REGISTRATION_SHA256`);
  registered seeds 56..70 (`funnel_power.REGISTERED_SEEDS`, F1b 69 / 70, no trial may use them); 71..90 are
  reserved (ADR-083: E3 75 / 76, E2 73 / 74, E1 71 / 72, registered 2026-12-18; ADR-084: E5 77 / 78, the stablecoin source 79 / 80;
  ADR-085: E7 81..90; the cost-underestimate defect 91, P4b-3): no trial may use them either; the code list holds
  56..92 since fimpl (2026-12-27: 92 = the funding-omission defect; 56..91 since P4b-3, 56..90 since P1a); the ADR-084
  failure path now reserves 93+
- E1 = F1b + R0 (powerplan P2, 2026-12-18, ADR-083 decision 5 with addenda 1..3; registration
  `docs/measurements/2026-12-18-e1-registration.md`, runbook `docs/operations.md` §28): the F1b measurement tool runs
  other experiments of the same paired design (`validator/f1b_confirm.py` `Experiment`, `F1B` / `E1`, `settings(exp)` /
  `digest(exp)`; `tools/measure_f1b_confirm.py --experiment f1b|e1`, default f1b). E1 judges at R0 on seeds 71 / 71 / 72
  (`funnel_power.E1_SEEDS`), state `run/e1-f1b-r0`, fixed tree `/home/csh/dev/auto/code-e1-linux` (re-registered at `5a3778d`, ADR-083 addendum 6), criterion (c) (arm A's passes
  against 4 / 258, no overlap = "판정 보류"), the harness setup file pinned by `SETUP_SHA256`; its verdict is
  provisional until E3. F1b's digest `bde76410…` and report text are pinned by tests and must not move. During the
  run the tool's stdout (it prints each arm's cause) goes to a file nobody reads before `--report`
- E1 verdict (2026-12-21, ADR-083 addendum 4, `docs/measurements/2026-12-21-e1-verdict.md`): **아니오**, provisional
  until E3: the bootstrap null gave arm B 8 / 888 R0 candidates (limit 3) although the gain was +0.136 (A 10 / B 45 of
  258). F1b (A1) is not adopted and E7 drops the A1 arm; next is E3 (E3 ended 2026-12-22: no longer provisional,
  addendum 8)
- E3 registered (e3reg, 2026-12-21, ADR-083 addendum 7, `docs/measurements/2026-12-21-e3-registration.md`, fixed after
  E1's result): `e3_decompose.CANDIDATES_V1` = 50 (m1a z 4), settings digest `11eb1d51…`, `tools/measure_e3.py` pins the
  document and the setup file `70a0df42…`; runs only in the fixed tree `/home/csh/dev/auto/code-e3` as csh with
  `--root /home/csh/dev/qr-data`, stdout to a file nobody reads before `--report`. The lines below that call E3
  unregistered describe the state before this
- E3 record (2026-12-22, ADR-083 addendum 8, `docs/measurements/2026-12-22-e3-record.md`): R0 candidates arm C 51 /
  arm P 51 against 후보_v1 50, so the cost share S is "판정 불가" (recorded as mixed); keep loss shares of L: S3 noise
  selection 0.70, expression 0.29, cost 0.09, residual selection -0.08; neutral null 0 / 0. E1's verdict 아니오 is
  no longer provisional. Next is E2. The measurement tools' `POLARS_MAX_THREADS` setdefault runs after Polars is
  imported and has no effect (E3 ran on 8 threads, measured; E1 has the same defect, not measured; three trial pairs gave equal rows on 2 and 8)
- E2 registered (e2reg, 2026-12-22, ADR-083 addendum 9, `docs/measurements/2026-12-22-e2-registration.md`, fixed after
  E1's and E3's results): `e2_effective_n.RHO_BAR` = 0.09191609165990049 (once from `tools/compute_rho_bar.py` on c1 /
  c2: 466 S3 runs, 54,092 pairs; the M-rho bar is 0.953 x the R0 bar), settings digest `a1cd6d64…`, `tools/measure_e2.py`
  pins the document and the setup file `70a0df42…`; runs only in the fixed tree `/home/csh/dev/auto/code-e2` as csh with
  `--root /home/csh/dev/qr-data`, 2 Polars threads set by the tool itself, stdout to a file nobody reads before
  `--report`. The lines below that call E2 unregistered describe the state before this
- E2 verdict (2026-12-22, ADR-083 addendum 10, `docs/measurements/2026-12-22-e2-verdict.md`): **구분 불가**: over 258
  signal batches M-rho added 6 stage-1 candidates (53 -> 59) and no pass (21 / 21, gain 0); null false candidates
  1 -> 2 in both nulls. Raw N stays, C2 (M-rho) does not enter v6, rho-bar is not re-measured. ADR-083's E1 / E3 / E2
  are done; next is E7 (its `SPEC`'s gain baseline is funnel and `stage1` r0; the candidate arms A2 / A3 / C1 are
  decided at E7's registration). The run took 169 minutes as the csh user unit
  `qr-e2-measure` (script `/home/csh/dev/e2-measure.sh`, outside the repository)
- Forward ledger (fwdledger / fwdadopt, 2026-12-22, ADR-086 **adopted with the scope of its addendum 1**; docs only,
  runbook `docs/operations.md` §37, power statement `docs/measurements/2026-12-22-fwdledger-power.md`): beside the
  trunk (E7 -> v6, unchanged) at most 2 fully fixed literature composites (`PrefixedBundle` form, `source_doc`
  written before the c3 results; no v6 near-miss slot, no post-hoc item, an unfilled slot stays empty) are fixed
  once before 2027-03-08 (target 2027-02-28) and judged once each on the J-block forward holdout after 600 days
  (2029-07-25) by the unchanged rule, inside the one budget of 20 queries (18 left for H_hist); no interim look,
  nobody computes their holdout pnl before the verdict, no paper branch. Fixing = the commit of the ledger
  registration document; SR_in = one research-window run AFTER that commit (a trial, counted in N), its value added
  by a second commit that changes no spec line. Power from assumptions: about 0.40 at a true SR of 2. Exceptions
  that remain, among those ADR-086 lists: both slots get a query without passing R0 (ADR-073 decision 5 / ADR-085
  A2) and bulk strategies get a forward-only verdict (ADR-066, ADR-041). A spec is never in both v6 and the ledger. Fixed after
  2027-01-07 the holdout is exactly 600 days, zero margin (rows per block unverified). No J-block validator path
  exists yet; the composites are not selected yet (own plan)
- Speed without changing results (perf1, 2026-12-22, "perf1 구현 메모" in `docs/decisions.md`, measurement
  `docs/measurements/2026-12-22-perf1-before-after.md`): `backtest/market.py` `prepare` reads a full grid without
  pivots (`_is_grid`, `_matrix(..., grid=)`; the arrays keep their old memory layout, column-major from `_matrix`,
  because numpy's summing order follows it), `backtest/panel.py` `select_top_liquidity` keeps one result per frame
  OBJECT, n and window (`compute_top_liquidity` is the computation, 4 entries, the frame held only by a weak reference; frames are never changed in place),
  `adapters/jobhost.limit_polars_threads(n, program=__file__)` restarts a tool with the variable set (in
  `measure_e2` / `_e7` / `_source5` / `_cost_defect`; `measure_e3` and `measure_f1b_confirm` keep the defect).
  `tests/backtest/test_market_equivalence.py` holds the old implementation as the reference: bit-equal, layout too
- E3 / E2 tools (powerplan P3c, 2026-12-18, "ADR-083 구현 메모: E3·E2 도구" in `docs/decisions.md`, runbook frame
  `docs/operations.md` §29; NOT registered, nothing measured): `validator/paired_harness.py` (the shared paired
  harness: `ArmSpec`, `run_arm(..., record=)`; the registered `tools/measure_f1b_confirm.py` is untouched and a test
  holds both to the same arm-A row), `validator/e3_decompose.py` + `tools/measure_e3.py` (arms C / P = calibrated /
  prior cost under the residual selection, seeds 75 / 76, the keep record t_O / t_G* / t_N(p*) / t_S(raw) / t_S,
  cost share S, `funnel_power.oracle_stage`), `validator/e2_effective_n.py` + `tools/measure_e2.py` (the M-rho bar
  `expected_max_sr(N, 1/days, rho=rho_bar)`, seeds 73 / 73 / 74, verdicts up to rho_bar + 0.1),
  `tools/compute_rho_bar.py` (read-only, `--research-db` and `--state` always named; run once at E2's registration).
  Every non-trial call exits 3 until the registration commit sets `REGISTRATION_SHA256`, `SETUP_SHA256` and
  `CANDIDATES_V1` / `RHO_BAR`
- v6 candidate switches (powerplan P4a, 2026-12-18, "ADR-085 구현 메모: C1·A2·A3" in `docs/decisions.md`, options in
  `docs/operations.md` §30; NOT registered, nothing run on real data, every default leaves identity / hashes / N as
  they were): C1 `CampaignConfig.cross_span` ("evaluation" = the cross S3 on the other window's whole evaluation
  span, `campaign_runner.evaluation_span`, a `cross_panels` provider, `run_campaign.py --cross-span`,
  `paired_harness.ArmSpec.cross_span`); A2 `Combiner(kind="fixed", weights)` and `search/prefixed.py`
  (`PrefixedBundle` with one window, `REGISTERED_BUNDLES` empty, at most 2; cell family `a2.<id>` = one spec as own
  and cross S3, no search, no transition, one batch; `CampaignConfig.prefixed`; not wired into the tool); A3
  `CampaignConfig.ridge_alphas` / `model_terms` / `model_choice_n` ("candidates" adds the points a ridge batch
  compared at S2 to N: `BatchSummary.choice_n`, counted by the `n_cap` stop too; `run_campaign.py --ridge-alphas
  --model-terms --model-choice-n`)
- E7 spec fixed (e7spec, 2026-12-22, "ADR-085 보강: E7 사양 고정" in `docs/decisions.md`; NOT registered, nothing
  measured): `e7_realistic.SPEC` digest `c1ff5404…` (since e7fit; `11dd7e49…` before) = four plants of annual SR 0.75 (slow_reversion, cross,
  xs_momentum, funding_tilt), arms baseline / c1 / c1_defect / a2 / a3 (no f1b arm, gain baseline funnel, stage 1 R0),
  the harness-only bundle `HARNESS_BUNDLE` "mf" (momentum + funding_carry, equal weights, points exactly as the t5-r1 list writes them; per batch the baseline reads 1 plant, a2 2, a3 all, so a gain includes that; not a
  v6 bundle), one ridge alpha 10.0, seeds 81..85 per market group, 12,750 arm-stage batches;
  `HARNESS_SETUP_SHA256` = `70a0df42…`. Setup values `--draws 256 --iters 20 --zero-draws 4000`; always
  `--root /home/csh/dev/qr-data`. The lines below that say `SPEC` is None describe the state before this.
  The first timing trial (`docs/measurements/2026-12-22-e7-timing-trial.md`, digest `11dd7e49…`): time is fine (arm
  stage about 16 to 19 h, setup 20 min), but planted together the xs_momentum oracle was negative (annual SR -4.74 at
  weak-c0) and the others 1.3 to 3.6 instead of 0.75 each (`calibrate_plants_scale` only brings the MEAN ratio to 1;
  slow_reversion works against momentum): that setup is not to be used
- E7 fit and setup tolerances (e7fit, 2026-12-23, "ADR-085 보강: E7 신호별 적합과 setup 허용 폭"; NOT registered):
  `null_pipeline.calibrate_plants_each` fits EVERY plant to its own target in the mixed market (damped steps: the square root of target z /
  mean z held to [1/2, 2], at most the spec's `fit_steps` 80, not `--iters`; undamped the plants cycle; "cannot
  reach" / "did not converge" are a `PlantFitError` carrying the trace of every step, nothing outside the tolerance is
  returned); `E7Spec.fit` "each" | "scale", `fit_tolerance` 0.05, `ratio_tolerance` 0.25 (check sample, every plant
  and weak condition), `zero_tolerance` 0.15 x target z (|mean| + 2.576 se), all in the digest;
  `e7_realistic.setup_fit_problems`; the setup writes `problems` and exits 3 with any (a fit that cannot be made
  writes nothing), and `read_strengths` recomputes them. The tolerances are not widened after a trial; no automatic
  change of the plant mix. The second trial setup (`docs/measurements/2026-12-23-e7-timing-trial-2.md`, commit
  `c2857dc`) could not make the fit and wrote nothing (exit 3): in the correlation 0.5 condition (weak-c0.5; the
  record first said correlation 0, a wrong inference corrected by e7diag) funding_tilt stays at 1.56 x its target with
  its own strength near 0, the other three met theirs; weak-c0 converges in 5 steps. Diagnosis
  (`docs/measurements/2026-12-23-e7-fit-diagnosis.md`): at correlation 0.5 an oracle holds the MIXED tilt, so the
  momentum the slow reversion forces to 3 to 4 x its solo strength pays the other oracles. The setup's failure
  message names its condition since e7diag. This spec is not to be registered either, the plant mix is the next
  decision (own plan). The mix probe (e7mix, `docs/measurements/2026-12-23-e7-mix-probe.md`, oracle fits only, criterion
  fixed before it ran): K1 (without xs_momentum), K2 (without slow_reversion) and K3 (premium_tilt in place of
  xs_momentum) fit in both conditions; K0 (the spec's mix), K4 (xs_short_reversal in place of slow_reversion, so also
  without that pair) and R (the spec's mix at correlation 0.25) do not. In the three fits that converged at correlation
  0.5 funding_tilt's own strength is 0.03 to 0.09 x its solo value (in a mixed market the funding ranks also enter
  through the other tilts' common part, so this is not "no funding signal"),
  and its check ratio is 1.17 to 1.19 everywhere (limit 1.25). The unmixed oracles (e7unmixed,
  `docs/measurements/2026-12-23-e7-unmixed-oracle.md`, K1 and K2 only, no pass criterion): at correlation 0.5 the
  oracle holding the UNMIXED funding ranks makes 0.80 (K1) / 0.67 (K2) x the target, K2's xs_momentum 0.67; in K1 the
  unplanted xs_momentum oracle is at -2.2 / -2.0 x the target in both conditions (the "mf" bundle's reference is
  negative there), in K2 the unplanted slow_reversion is at 0
- E7 plant mix K2 (e7k2, 2026-12-23, "ADR-085 보강: E7 신호 구성 K2"; a post-hoc choice made after E7's oracle fit
  records, no arm result seen; NOT registered): `e7_realistic.SPEC` digest `9b7c9201…` = three plants of annual SR
  0.75 (cross, xs_momentum, funding_tilt; slow_reversion dropped), everything else as e7spec / e7fit fixed it (arms,
  bundle, seeds, tolerances, 12,750 keys; the z 4 control still plants slow_reversion and cross). The lines above
  that give `c1ff5404…` and four plants describe the spec before this. Its price: in the weak conditions the
  mean_reversion batches of baseline / c1 / c1_defect read no plant, so a gain of a2 / a3 over the baseline includes
  that difference, and c1's gain can only come from the low_vol half of the 516 pooled pairs (the same 0.05 is
  that much stricter; inference, no arm run); how both gains are read is an open item the registration plan must decide.
  The third trial setup (`docs/measurements/2026-12-23-e7-timing-trial-3.md`, commit `68a45b5`, seed 9) ended inside
  the tolerances (exit 0, no `problems`; funding_tilt's check ratio 1.18 against the limit 1.25, so a registered seed
  may still exceed it) and the timing trials put the arm stage at about 12 to 16 h (estimate)
- E7 gain reading (e7reg, 2026-12-24, "ADR-085 보강: E7의 이득 읽기"; the user's decision, post hoc like K2, no arm
  result seen; NOT registered yet): `E7Spec.gain_families` (fixed spec `("low_vol",)`, digest `baea3c8f…`; the lines
  above that give `9b7c9201…` describe the spec before this) reads every candidate arm's gain twice, on the 516
  pooled pairs and on the 258 whose baseline batch is low_vol, and BOTH must pass by the unchanged numbers (0.05,
  p <= 0.05 / m; a conjunction, so the limit is not split). It closes the K2 open item for a2 / a3; c1 stays bound by
  the pooled reading. `tools/measure_e7.py` `registered_call_problems` now also refuses a pinned setup file of
  another spec digest or of a trial
- E7 registered (e7reg, 2026-12-24, `docs/measurements/2026-12-24-e7-registration.md`, fixed after c3 / E1 / E3 / E2
  and E7's oracle fit records, no arm result seen): `tools/measure_e7.py` pins the document and E7's own setup file
  `run/e7-realistic.setup.json` (`e3795d67…`, fitted once at commit `f373ac4` on the spec's seeds, inside the
  tolerances; its strength-0 check has xs_momentum at -3 se, disclosed); runs only in the fixed tree
  `/home/csh/dev/auto/code-e7` as csh with `--root /home/csh/dev/qr-data`, stdout to files nobody reads before
  `--report`. Power from assumptions: c1 is adopted with probability 0.52 at a true low_vol gain of 0.10 (80 % at 0.12; a
  screening-level reading), a2 / a3 0.88 to 0.95 at 0.075; the summed null gate passes with probability 0.02 per null (0.0004 in both) at a true rate of 0.0045 per arm, 0.31 in both at 0.002. The lines above that call E7 unregistered describe the state
  before this
- E7 verdict (2026-12-24, "ADR-085 보강: E7 판정", `docs/measurements/2026-12-24-e7-verdict.md`): **채택 없음**. Null
  gate: c1 had 5 / 888 bootstrap R0 false candidates (limit 3) and the three arms' sum was 6 (cap 5), which fails a2
  and a3 too; gain: over the 516 weak-signal pairs NO arm, the baseline included, had a final pass (no arm found the
  planted signals at annual SR 0.75; screening-level for c1 only, by the registration's power statement; a2 / a3's
  0 of 516 does not fit a gain of 0.075 or more, a post-hoc reading); defect arm 0 final passes; no combined round was run. C1, A2 and A3 do
  not enter v6 by this measurement, nothing is re-measured. Post hoc, not a verdict: almost every weak-signal batch
  fell before R0, and the baseline itself had 5 / 888 bootstrap false candidates. The run took 788 minutes as the csh
  user unit `qr-e7-measure` (script `/home/csh/dev/e7-measure.sh`, outside the repository). Next (ADR-084 addendum 2): the stablecoin
  source and cost-defect measurements (neither registered yet), then the v6 start-condition judgment (finding floor
  (i) from the E rows; the failure path of ADR-084 decision 5 if unmet), then the pre-registration check (decision 6) and v6
  registration. v6 holds no A2 bundle (method A2 did not pass E7); the forward ledger is its own path
- Finding floor (i) (findfloor, 2026-12-24, "ADR-084 보강: 찾는 눈 (i) 판정", `docs/measurements/2026-12-24-finding-floor.md`;
  no new measurement, the judging rows chosen by the user AFTER the numbers were known): **충족**. On E3's arm C (the
  rule in force, the only z4 rows that carry the same-bar oracle) recovery 16 / 258 over oracle 107 / 258 = 0.1495
  against 0.12, a margin of three passes (13 / 107 still meets it, 12 / 107 does not; only 9 of the 16 fall in oracle-pass batches: 9 / 107 = 0.084 on that other reading, not the rule). Met by the letter, not evidence that finding improved (0.12 was twice the
  then-current 0.06 and nothing was adopted). Still open of the v6 start conditions: floor (ii) (the stablecoin source
  must pass its measurement), the null requirement, the other floors' re-scoring, the pre-registration check
- Source 5 spec fixed (s5spec, 2026-12-25, "ADR-084 보강: ⑤ 사양 고정"; NOT registered, nothing measured):
  `source5_recovery.SPEC` = the rule in force as one arm (`ArmSpec("current", "funnel", "residual", "calibrated")`,
  stage 1 R0, digest `be83734c…`; not a choice: E1 / E2 / E7 adopted nothing), `tools/measure_source5.py`
  `HARNESS_SETUP_SHA256` = `70a0df42…`. The design numbers of ADR-084 decision 3 are untouched. Trials (seed 9) run;
  every non-trial call but `setup` still exits 3. Always `--root /home/csh/dev/qr-data`, as csh. The line below
  that says `SPEC = None` describes the state before this. The seed-9 trial
  (`docs/measurements/2026-12-25-source5-timing-trial.md`): the seed-9 setup fits (the registered setup
  refits on seed 79 and the tool does not refuse a miss; strength-0 99 % interval -0.027 to
  +0.054, inside +-0.2), about 8 s a batch, so the 1,969 registered batches take about 4.4 h (estimate), peak
  359 MB. Since s5reg (2026-12-25, "ADR-084 보강: ⑤ setup 확인과 등록 setup 가드") a non-trial `setup` runs only
  with `--registered-setup` (once, at the plan's step), every setup records `problems`
  (`source5_recovery.setup_fit_problems`: strengths positive and z6 above z4, strength 0 on 4,000 draws inside
  +-0.2; no new number, the digest stays), a registered setup with any exits 3 and no registered call starts on
  such a pinned file: then stop and report, never refit
- Source 5 registered (s5reg, 2026-12-25, `docs/measurements/2026-12-25-source5-registration.md`, fixed after c3 /
  E1 / E3 / E2 / E7 / the finding floor (i) and the seed-9 trial, no registered row seen): `tools/measure_source5.py`
  pins the document and its own setup file `run/source5-recovery.setup.json` (`a6d08ff9…`, fitted once at commit
  `984237f` on seed 79, no problem: strengths 0.00503 / 0.00769, strength-0 interval -0.037 to +0.045); runs only in
  the fixed tree `/home/csh/dev/auto/code-s5` as csh with `--root /home/csh/dev/qr-data`, stdout to files nobody reads
  before `--report`. Power from assumptions (independent binomials): all three floors pass with probability 0.46 at
  a true oracle rate of 0.51 and recovery of 0.06 (0.77 at 0.08); both null gates 0.80 at a true false-candidate
  rate of 0.002 (1.78 expected of 888), 0.07 at 5 expected. The lines above that call it unregistered describe the state before this
- Source 5 verdict (2026-12-25, "ADR-084 보강: ⑤ 측정 판정", `docs/measurements/2026-12-25-source5-verdict.md`):
  **testable source: yes**. z4 recovery 18 / 129 against oracle 76 / 129: (a) 0.2368 >= 0.12, (b) Wilson low 0.0901 >
  0.01, (c) 0.5891 >= 0.30; both nulls 0 / 888 R0 false candidates and 0 final passes. Finding floor (ii) is met. It
  means the rule in force can find the PLANTED market-level signal in the harness, not that real data holds one;
  `V6_SOURCES` is still None (v6 registration fills it). Nothing is re-measured. The run took 268 minutes as the csh
  user unit `qr-s5-measure` (script `/home/csh/dev/s5-measure.sh`, outside the repository). Still open of the v6
  start conditions: the cost-underestimate defect measurement (not registered), the other floors' re-scoring, the
  null requirement, the pre-registration check
- E7 tool (powerplan P5c, 2026-12-19, "ADR-085 구현 메모: E7 도구" in `docs/decisions.md`, runbook frame
  `docs/operations.md` §31; NOT registered, nothing fitted or measured): `null_pipeline` plants (`Plant`,
  `SyntheticSpec.plants` / `plant_corr`, six shapes `PlantShape`, tilts from the null returns then `slow_reversion`
  last; empty plants = the old markets byte for byte; `calibrate_plant`, `calibrate_plants_scale`, `plant_zero`,
  `planted_check`, `plant_oracle_pnl`, `combined_oracle_pnl`), `paired_harness` arms (`ArmSpec.ridge_alphas` /
  `model_terms` / `model_choice_n` / `prefixed` / `cross_defect` "own_span" = the leakage-defect arm, all left out of
  `settings()` at their defaults; `run_arm(..., bundles=)`, `cross_panels_of`, `arm_family_problem`; plants markets),
  `validator/e7_realistic.py` (`E7Spec`, `SPEC = None`, keys `signal|` / `null|` / `combined|`, `digest`, judgments
  (a) `null_gate` (b) `gain` + `defect_rule` + `z4_control`, (c) `combined_gate` with drop order C1 -> A3 -> A2,
  (d) `finding_floor`, (e) `pass_probability_table` / `power_table`; arm stage at R0, combined gate and (d) at the
  adopted stage-1 rule `stage1` r0 / m_rho), `tools/measure_e7.py` (`--check-only`, `setup`, `signal --condition`,
  `null --kind`, `combined --round n --arms`, `--report`, `--trial` seed 9 / 20 rows; state `run/e7-realistic`,
  `run/e7-combined-<n>`, E7's own setup `run/e7-realistic.setup.json`; stdout keys and seconds only), seeds
  `E7_ARM_SEEDS` 81..85 / `E7_COMBINED_SEEDS` 86..90; every call exits 3 while `SPEC` is None; a non-trial call
  also until the registration commit sets the sha constants (the timing trial runs BEFORE registration, on a
  `SPEC`-only commit: runbook order in §31)
- Pre-registration check, source constants, direction change (powerplan P4b-1, 2026-12-19; "ADR-072 보강" and
  "ADR-084 구현 메모: 등록 전 점검 도구와 정보원 상수" in `docs/decisions.md`, runbook `docs/operations.md` §32):
  `brain/sources.py` (`InfoSourceSet`, `C3_SOURCES` digest `7bdb52fb…`, `V6_SOURCES = None` until the stablecoin
  source is measured, `SOURCES_BY_SPACE` outside the campaign identity); `brain/decisions.py` follows ADR-082
  addendum 1 (closed = exhausted / undetermined / absent_with_power / ended, `direction_change` -> `review` after
  three sources closed since the last R0 candidate, `stop` only at the N cap), wired at the end of a
  `tools/run_campaign.py` tick (`direction_tick`, closing times from research.db own and `:x` cross folds, names
  hidden while an R0 candidate exists); `search/preregistration.py` + `tools/preregistration_check.py
  --registration <json>` (ADR-084 C1..C7 plus A2 / A3 checks; read only, cache shards only, exit 0 all pass / 3 any
  hold or fail; example `docs/examples/preregistration.example.json`); `tools/brain_weekly_report.py --research-db`
- Market-level columns, source 5 family, its harness signal and tool (powerplan P4b-2, 2026-12-19; "ADR-084 구현 메모:
  시장 수준 열 장치와 ⑤ 계열" in `docs/decisions.md`, runbook frame `docs/operations.md` §33; NOT registered, nothing
  measured, no real data read): `backtest/panel.py` `MARKET_DATASETS` (DefiLlama `ALL` -> `stable_usd`, one as-of join
  without a symbol key, registered lag so day D shows from D+3 00:00, gaps older than a day null, read from 7 days
  before the first bar); ops `xs_mean` / `beta`; family `stable_beta@1d/v5` (outside `ALL_FAMILIES`, grid k 7/30,
  z 55, beta 30/60, smoothing 0/3); harness `SyntheticSpec.market_inputs` (rng `[seed, 2]`, regimes 20..60 days, off =
  old markets byte for byte) and plant shape `stable_beta`; `validator/source5_recovery.py` (`SPEC = None`) +
  `tools/measure_source5.py` (seeds 79 / 80, judgments (a) >= 0.12 of the oracle, (b) Wilson low > 0.01, (c) oracle
  >= 0.30, null gates 3 / 888 and 1)
- Cost-underestimate defect (powerplan P4b-3, 2026-12-19; "ADR-084 보강: 비용 과소 결함과 씨앗 91" and its
  implementation note in `docs/decisions.md`, runbook frame `docs/operations.md` §34; NOT registered, nothing
  measured): `cost_calibration.scaled(table, factor)` (half spreads and impact k scaled, the fee is not in the table);
  `paired_harness.ArmSpec.cost_defect` "under" / `cost_scale` (default 0.25, calibrated arms only, left out of
  `settings()` when unset): the campaign's stages and S1 cost with the scaled table, the validator keeps `h.table` +
  prior floor; `validator/defect_cost.py` (`SPEC = None`, keys `defect|k`, `defect_judgment`: 잡음 only when every
  reached batch is caught, none reached = 미판정; reason buckets from `judge`'s reasons) + `tools/measure_cost_defect.py`
  (seed 91 = `funnel_power.DEFECT_COST_SEED`). Funding-omission defect deferred then; built by fimpl (item below)
- Cost-defect probes (cdspec / cdredo / cdmatch, 2026-12-26, `docs/measurements/2026-12-26-cost-defect-probe.md`,
  `-probe-2.md`, `-probe-3.md`; seed 9, one proxy spec per family, no arm or verdict run): no (family, strength, tier)
  meets the pre-fixed criteria (validator-cost SR <= 0, research-cost SR >= 1.0), not even with the table and the fee
  cut to 0.05 (nearest: xs_reversal lookback 3, 0.12 short). `SPEC` stays None, seed 91 unused, the three plans are
  `blocked`; the "doubt >= 8" defect requirement is NOT met. ADR-084 decision 5 (failure path) covers the finding
  floor only, not this. Next (user decision 2026-12-27): the funding-omission defect (the draft
  "ADR-084 보강(초안, 미채택): 펀딩 현금흐름 누락 결함의 설계" in `docs/decisions.md`, adopted by the item below)
- Funding-omission defect (fimpl, 2026-12-27; "ADR-084 보강: 펀딩 현금흐름 누락 결함(채택)과 씨앗 92" and its
  implementation note at the end of `docs/decisions.md`, runbook frame `docs/operations.md` §34.1; chosen AFTER the
  three cost-defect probes; NOT registered, no probe or defect measurement run; the size `c` had to be tied to real
  research-window funding rates before any probe (fcal, end of this item: no evidence, `c` stays unfixed)): every
  switch is off by default and then leaves
  tags, experiment keys, arm settings and digests as they were. `SyntheticSpec.settle_funding` (the settlements carry
  the synthetic bar's open as their price; tag `:settled`) and `funding_coupling=(shape, c)` (the SETTLED rate, never
  the funding input column, gets c x 2 x the planted tilt of the bar the paying position earns; one unmixed
  return-reading tilt, no input-bound plant; tag `:fc[...]`); `RunConfig.funding` "settle" | "omit" (`prepare(...,
  settle_funding=)`: counted in, never paid, flag `funding_omitted`, in the experiment key only when "omit", refused
  on real settlements); `campaign_runner.stage_config(..., funding=)` / `funding_problem` (S2, own S3 and cross S3;
  only with a table, the funnel selection and no pre-fixed bundle; `CampaignConfig` untouched, no
  `tools/run_campaign.py` option); `Harness(settle_funding=, funding_coupling=)` and `ArmSpec.funding_defect` "omit"
  (a calibrated funnel arm; never with `cost_defect`); `DefectSpec` carries exactly one defect (`kind`, `coupling`),
  and `tools/measure_cost_defect.py` takes seed 92 (`funnel_power.DEFECT_FUNDING_SEED`), state `run/funding-defect`
  and the settled harness from a funding spec. Measured on a test market: under the validator's lag stresses the tilt
  holder pays 0.90 (lag+1) / 0.84 (lagx2) of the unlagged coupling (not tuned). fcal (2026-12-27, "ADR-084 보강: 펀딩 연동
  계수 `c`의 근거 측정", `docs/measurements/2026-12-27-funding-coupling.md`): `validator/funding_coupling.py` +
  `tools/measure_funding_coupling.py` measured the real slope once on w1 / w2 (1d, universe v2) under a rule fixed
  before the run (both windows positive with monthly-block t >= 2; c = the smaller, cut to 2 figures): NO shape has
  evidence (w1 t 1.48 / -0.18 / 0.41; w2 alone is large), so `c` is not fixed, no probe is planned, the rule is not
  changed, and the "doubt >= 8" defect requirement stays unmet (user decision). The w2 numbers are post-hoc knowledge
- Value audit of the research-window data (dataval, 2026-12-27, record `docs/measurements/2026-12-27-value-audit.md`,
  runbook `docs/operations.md` §38): `data/value_audit.py` (counts fixed before any value was read) and
  `tools/audit_values.py` (member months of universe v2 inside w1 / w2 only, state `run/value-audit/rows.jsonl`,
  cached panel shards only: it never builds one). Times, prices, OHLC, volumes and funding duplicates are clean.
  Found (F1 and F3 fixed forward only by btfix, the item below; F2 fixed by datafix, the item after it; F4 re-read by datafill, the item after that: not a missed download): **F1, a critical
  candidate**: delisted contracts stayed tradable members with zero-volume fixed-price bars (`backtest/market.py`
  tradable was observed, and complete at L1; `vol_target` gave such a name the per-name maximum,
  `portfolio_vol_target` dropped it; 122 member days in w1, 328 in w2, 22 symbol-months;
  its effect on past results is unmeasured); F2 (medium) building a research-window shard opened the lake
  files of the month after the window (a holdout month; rows are filtered, traced in code only); F3 187 panel rows
  carry a stale close and quote volume on days without 1m rows (the as-of join has no tolerance); F4 41 member months have
  no lake file (klines 8, funding 10, mark 7, index 7, premium 9); first read as the missing last months of delisted
  symbols, the source has none of them (datafill, below)
- Dead-bar and stale-bar rules (btfix, 2026-12-27, ADR-087 with addenda 1 to 3, F-031, runbook `docs/operations.md`
  §39, measurement `docs/measurements/2026-12-27-dead-exposure.md`; fixes F1 and F3 of the value audit, forward only:
  past verdicts and N 738 stay). On a real panel only (`backtest.run.real_panel`: `Panel.universe` is a registered
  rule): `prepare(..., dead_bars=True)` makes a bar with quote volume 0 untradable with target 0 (`Market.dead`), and
  both engines close a held position there at the carried price for stress x (fee + PRIOR half spread)
  (`engines.forced_exit_rate`, metric `forced_exits`, summed over a combination's ingredients); a carried bar is
  marked `bar_stale` by `assemble(..., mark_stale=True)` (`load_panel` only; values are NOT nulled: addendum 2
  replaced decision 4 after the counts were seen), untradable and never dead. On every panel `vol_target` / `equal` /
  `equal_capped` give weight only with a finite annual vol estimate > 0 (synthetic results and digests unchanged,
  warm-up targets differ). Experiment key `tradable_rule: 2` (`backtest/run.py` `TRADABLE_RULE`, also in
  `evaluation_rules()`), `STORE_VERSION` 3: no old shard is read.
  Open: delisted symbols whose files end (stale, the
  position stays), the effect of dead bars on 1h / 4h results (datafill counted the bars from the lake, two items
  below; no 1h / 4h shard was built), the paper side (dead / stale rules applied since tradepath2b, the forced-exit cost
  since tradepath2c; the vol condition is checked before deciding since tradepath1: a vol warm-up of the
  feed's decision span, 139 of its 140 days since tradepath2b, or longer is refused in the tick's `unsupported`), `search/s1.py` `expected_weight` no longer equals `prepare` for
  `equal` / `equal_capped` (its docstring says so since datafix). `tools/measure_dead_exposure.py --root ... [--build] [--write]`
- Research panels open research-window months only (datafix, 2026-12-27, F-032, "ADR-087 보강 3" in
  `docs/decisions.md`; fixes F2 of the value audit): `data/access.py` `months_in_windows` and
  `PointInTime.readable_months` (research role: the months that overlap a research window of THAT dataset; other
  roles unchanged), used by `load_panel`'s reads and by `PanelStore.key`. A left-out month that has files makes
  `load_panel` check the span without opening them (also for the index when a settlement needs it), so a span
  outside a dataset's windows is refused as before, never read as missing data. Panel values are unchanged (tested
  against an unfiltered `PointInTime`); file lists and shard keys changed, so every shard built before commit
  `98637f2` is unreadable. `tools/measure_dead_exposure.py --build` builds missing shards and refuses a panel whose
  files name a month outside the catalog's research windows or its own `WINDOWS`. Built 2026-12-27: 576 1d shards
  (w1 153, w2 423, universe v2); on them the 72 sample rows have dead share 0, tradable dead cells 0, zero-vol share
  0 (recount matched; true almost by construction, not a measure of the effect on past results, which stays
  unmeasured). Old shards (about 3.4 GB) are still on disk, deleting them is the user's decision. Done next: `datafill`
  (the item below)
- Missing member months and dead-bar counts (datafill, 2026-12-28, F-033, "ADR-087 보강 4" in `docs/decisions.md`,
  record `docs/measurements/2026-12-27-datafill.md`, runbook `docs/operations.md` §40; closes F4 of the value audit
  as a wrong reading, nothing downloaded): `data/missing_months.py` (pure) + `tools/reconcile_missing_months.py
  --root ... [--write]` list the universe v2 member months of w1 / w2 without a lake file (names only, five
  datasets) and classify each against the source's S3 listing (`monthly_available` / `daily_only` /
  `source_absent` with `absent` and `after_contract`; a listing that fails, or is empty for a contract the lake
  holds, is exit 3 and never "the source has nothing"). Result: all 41 are absent at the source too: 15 after the
  contract's futures listing ended, 5 in months with futures files but no trade at all, 21 the mark / index /
  premium klines of the two CJK-named contracts (at the source only from 2026-10). The root is F1's: universe
  membership runs on after trading stopped; the rule is NOT changed (options (가)/(나)/(다) in the addendum, the
  user's decision, proposed for before v6 registration, not a new start condition). `value_audit.dead_bar_counts` + `tools/count_dead_bars.py --root ...
  [--write]` (state `run/dead-bars/rows.jsonl`, count AFTER any download) count dead bars from the lake's 1m klines:
  1h w1 2,938 of 2,012,677 (0.15 %), w2 8,001 of 1,353,298 (0.59 %), nearly the same shares at 4h / 1d, all but 2 bars
  tails; an approximation of the panel's count (membership at the bar start, not the decision time), and the
  effect on 1h / 4h results is unmeasured. Recount matched (76 cells). Not done, own plans: resuming the recurring
  bulk downloads on Linux (stopped 2026-12-05; `tools/bulk_universe.py` is not ported), `bulk/s3.py` `listing` can
  raise IndexError on a truncated page without a .zip (both done by bulkport, 2026-12-31: `docs/operations.md` §50)
- Trading path, first of four plans (tradepath1, 2026-12-28, ADR-088, F-034, runbook `docs/operations.md` §41;
  nothing installed or started, no real DB opened, no strategy has passed yet): a PASSED verdict now writes the
  lifecycle (`validator/lifecycle.py` `record_pass`: None -> Candidate signed `research` on research's behalf, then
  -> Validated signed `validator`; `validator/process.py` `judge_and_record`, two transactions; `reconcile_passes`
  in `process_pending` after the gate checks finishes a pass with no state or only Candidate, never revives a later
  state, and runs only in a run that judges). The paper process decides only what it can reproduce
  (`paper/support.py` `unsupported_reasons`, `paper/run.py` `tradable`: 1h, columns open / high / low / close / atr,
  no combination, `rebalance_bars` 1, `min_trade_weight` 0, vol warm-up shorter than the feed's decision span =
  lookback days - 1); the rest is reported in the tick's `unsupported` with reasons, gets no order and is not
  promoted to Paper. `tools/paper_policy.py init-key|sign|show` (user-run; key never printed or replaced, finite
  positive limits only); the process refuses a key under 32 bytes, readable by others or unreadable, and a policy
  with a non-finite limit. Linux unit `deploy/systemd/qr-paper.service`, `tools/build_runtime_env.sh paper`
  (copied install, `/home/csh/dev/qr-paper-env`), `tools/install_systemd_units.sh --expect-paper`. Deferred to
  tradepath4: a finite check inside `risk/limits.py`, policy rollback after a restart. The supported set is wider
  since tradepath2b (two items below: 1h / 4h / 1d, volume columns, 139 of 140 days) and tradepath2c (`rebalance_bars` / `min_trade_weight` no longer refused) and tradepath2d (time stops and ATR stops no longer refused). Next then: `tradepath2` (1d / 4h,
  universe v2 and top-M, dead / stale bars, calibrated cost), `tradepath3` (funding cash flow, extra columns,
  combinations), `tradepath4` (divergence and slippage records, holdout-day guard, shadow stage)
- Data for the paper process (tradepath2a, 2026-12-28, ADR-089, runbook `docs/operations.md` §42, budget table
  `docs/measurements/2026-12-28-tradepath2a-endpoints.md`; the second trading-path plan split into 2a = data and
  2b = the paper process reading it): `tools/export_universe_symbols.py --root ... [--write]` writes the current
  universe v2 members (v3 since univ3b) to `run/universe-symbols.json` (read-only catalog; `stale` when the universe is over 31 days
  old); D0 jobs `binance-klines-1m` (hourly at hh:01:20, the closed 1m bars after each symbol's cursor) and
  `binance-klines-backfill` (every 10 minutes, 150 days before a symbol's first bar, then nothing), sources
  `binance.klines_1m` / `binance.klines_1m_backfill`, **not registered: research and the validator never read
  them**; each job spends only `d0.budget.kline_share` of a minute (the D0 cap 120 is unchanged, a reservation over
  it ends a cycle instead of waiting), asks nothing while `1h` / `1d` / `binance-contract-ls` runs or once the
  minute's shared ledger would pass 100, counts retries against its share and ends after 3 outage failures (5xx, transport) in a row
  (`jobs._KlinePace`); both run by their systemd timers only, never in `--loop`; T0 quotes = the live top `BINANCE_TOP_N` (100 in the unit) plus the file's
  symbols, recomputed daily, while the 5m metrics keep `binance_metrics_top_n` 50. Next: `tradepath2b`
  (the item below)
- The paper process decides on the backtest's data (tradepath2b, 2026-12-29, ADR-090, F-035, runbook
  `docs/operations.md` §43; nothing installed or started, no real DB opened, no strategy has passed yet):
  `paper/klines.py` (`KlineStore.hours`: D0's traded 1m klines as HOURLY bars, each minute once, a bar visible at the
  open of its last minute + 2 min, files read 100,000 bars at a time, `KlineReport` = unreadable files / dropped rows / duplicates),
  `paper/feed.py` (`newest_bar`, `panel_from_klines` = `assemble(..., members=, mark_stale=True)` with universe
  v2, `MarketFeed.klines` / `kline_report` / `members`), `paper/run.py` `tick` (a panel per timeframe 1h / 4h /
  1d with the research decision time = bar end + 1 min, symbols = the catalog's v2 (v3 since univ3b) members of the 140-day
  lookback, `apply_top_m` for a strategy whose passed request was a top-30 cell, dead bar = target 0, stale bar =
  no order; decides nothing on `no_data` / `klines_unreadable` / `no_universe`, waits `settle_ns` 10 min for
  today's members only; a held symbol without a price is named in `held_without_price` and NOT closed: closed since tradepath2c when the window holds a close for it). `tests/paper/test_parity.py` holds the newest row's target weights to
  `prepare(..., dead_bars=True)` on the same bars (OHLC bit-equal, volumes rel 1e-12, weights rel 1e-9).
  `paper/support.py` now also refuses time stops and ATR stops (they were traded WITHOUT the stop; applied, no longer refused, since tradepath2d), signal windows
  that do not fit, and a strategy whose judged universe is unknown (`request_top_m`, held to
  `validator.process.holdout_top_m` by a test). `Market.tradable[-1]` is always False (its execution span is in
  the future): paper never reads it. `d0.run_done` logs `ip_used_1m` / `ip_used_1m_max`. Differences that remain
  are listed in ADR-090 (panel length vs the validator's warm-up for EMA-like values is NOT measured; past members
  have no D0 bars; REST vs bulk klines unverified because the overlap is holdout). `LakeFeed.liquidity` and
  `select_by_liquidity` were unused (removed by tradepath2c). The catalog's universe is stale (2026-11): the bulk universe port comes before
  the paper unit is started (ported by bulkport, 2026-12-31, which writes a download list only: the catalog is still stale, its reload is the universe-rule plan's; univ3 (2027-01-01) loaded rule v3 to 2026-12 and paper reads those v3 rows since univ3b, 2027-01-02). Next: `tradepath2c` (the item below)
- The paper process orders by the engines' rules (tradepath2c, 2026-12-29, ADR-091, runbook `docs/operations.md`
  §44; nothing installed or started, no real DB opened, no strategy has passed yet): `paper/rules.py` (pure:
  `on_schedule` = the engines' `rebalance_schedule` at the newest decision, `strategy_equity` = starting capital +
  the strategy's fills + its positions at the newest close the window holds, `band_holds` = the engines' band
  condition); the tick (`paper/run.py` `newest_decision`) orders only on a rebalance bar (`off_schedule`), sizes
  `weight x equity` (`equity`, `equity_unknown`, `equity_exhausted`), leaves a same-side change inside the band
  (`band_held`), charges `CostModel().fee`. A position that MUST be closed (dead bar, a symbol that left the
  universe, a strategy no longer approved) gets a reduce-only order at quotes first; when that order (the whole position, of this
  decision or the one before) was canceled without a single fill, the next tick closes it in the ledger at the last close the window holds for
  `forced_exit_rate` (`fill.forced` = 1, migration `paper/migrations/0002_fill_forced.sql`, summary
  `forced_exits`; a fictional fill, later than the engines' and also after a mere quote-collection gap). Closing a
  symbol that left the universe is paper's OWN rule (the backtest keeps such a position). `support.py` no longer
  refuses `rebalance_bars` / `min_trade_weight`; stops were still refused (applied since tradepath2d). The rules are held to the engines by
  tests, the whole position path is NOT (quotes vs `exec_open`). The starting capital is `capital / strategies`, so
  it moves when the number of strategies does. `run_health_check` is the loop's health block as a tested function.
  Summary `must_close_pending` names what must be closed and is still held (a lake over a decision late, or under
  `min_notional`, never forces). Summary `capital_each` says the value each deciding tick used (a drop can make a losing strategy `equity_exhausted`).
  Removed: `LakeFeed.liquidity` (with `KLINES_BULK`), `select_by_liquidity`, `panel_from_bars`, `panel_from_quotes`, `DEFAULT_LIMITS`
  (`mid_minute_bars` and `plan_portfolio` stay: tests need them). Next: `tradepath2d` (the item below)
- The paper process applies the engine's stops (tradepath2d, 2026-12-29, ADR-092, runbook `docs/operations.md`
  §45; nothing installed or started, no real DB opened, no strategy has passed yet): `paper/rules.py` (pure:
  `entries` = where each held position began, read from the fills; `unblock`, `time_stop_due`, `stop_price`,
  `atr_stop_hit` = the expressions of `run_event`, held to it by a replay on 160 random markets in
  `tests/paper/test_stop_rules.py`; `stop_step` / `stop_weights` themselves walked against it decision by decision in
  `tests/paper/test_tick_stops.py`), ledger table `stop_state` (migration `paper/migrations/0003_stop_state.sql`;
  `StopState`, `stop_states`, `set_stop_states`; changes journaled as kind `note`, ref `stop:<hash>:<symbol>`:
  the journal's kind has a check constraint, so no new kind), `paper/run.py` `stop_step` / `stop_weights` (only
  for a strategy with a stop; every strategy since tradepath3a: state synced to the fills, the block replayed over the decisions since the last
  one evaluated, the ATR stop on the bars after the entry decision, the time stop at the newest decision also
  between rebalance bars; a fired stop closes by an ordinary reduce-only order at quotes and is NEVER a forced
  exit; each decision is read once, in order: the bar ending at a decision first (ATR stop), then that decision's
  desire against the block; a trailing row whose bar or price has not arrived is left for a later tick, so a late
  bar is still read; summary `stops`, `blocked`, `stop_pending`, `stop_unplaced` (only on the tick that first sees
  the position), `stop_unevaluated`). `support.py` no longer refuses stops.
  Differences that remain (ADR-092): an ATR stop fills at the next decision's quotes, not at the stop price; the
  entry price is the fill's, not the decision's; **the engine's liquidation is NOT reproduced** (reproduced since tradepath3a, the item below) (no mark bars:
  paper keeps a position the backtest would have liquidated; tradepath3); stops are evaluated only on ticks that
  decide. The paper panel's `exec_*` / `tradable` are not the backtest's (hourly input): never read them.
  Next: `tradepath3` (liquidation with mark bars, funding cash flow, extra columns, combinations), `tradepath4`
  (fixed starting capital per strategy, divergence records, the measured basis of the forced-exit bound)
- The paper process follows the engine's liquidation and funding (tradepath3a, 2026-12-29, ADR-093, runbook
  `docs/operations.md` §46, endpoints `docs/measurements/2026-12-29-tradepath3a-endpoints.md`; the paper unit is
  not installed or started, no real DB opened, no strategy has passed yet): D0 jobs `binance-mark-klines-1m`
  (hourly at hh:05:20, closed mark 1m bars after each symbol's cursor, source `binance.mark_klines_1m`) and
  `binance-funding-settled` (hourly at hh:11:20, source `binance.funding_settled`; a weight-0 endpoint, so it
  counts ATTEMPTS against its share; settlements dated over 60 s ahead of the exchange clock are dropped), **not
  registered: research and the validator never read them**, running since 2026-12-29 19:09 KST (ten D0 timers).
  `paper/rules.py` uses the engine's own functions (`liq_price`, `liquidated`, `liquidation_fee`, `funding_cash`;
  held to `run_event` by a replay on 400 random markets, liquidations / stops / entries / held intervals and the
  funding sum); ledger migration `paper/migrations/0004_liquidation_funding.sql` (`stop_state.liq_price` /
  `liq_evaluated_ns`, `fill.liquidated`, table `funding_payment`, one row per settlement); `paper/klines.py`
  `MinuteStore` (mark minutes and settlement records), `MarketFeed.mark_minutes` / `settlements`;
  `paper/run.py`: `stop_step` now runs for EVERY strategy (`stop_state` holds each position's liquidation price
  = the entry order's average fill and the target weight of the entry decision's row; the stop summaries stay
  those of a strategy with a stop rule), `liquidate_positions` at every tick before deciding (mark minutes from
  the entry decision on; a touch closes the position IN THE LEDGER at the liquidation price for the 0.5 % fee,
  cancels the symbol's open orders, blocks the side; a fictional fill, `fill.liquidated`), `book_funding_payments`
  (price = the mark open of the settlement's minute, else the record's own mark price, else it waits), funding in
  `strategy_equity` and `realized_since`. Summary `liquidations`, `liq_unplaced`, `liq_unevaluated` (newest mark
  minute older than 130 min), `funding`, `funding_unpriced`, `funding_missing` (held over 10 h, no record),
  `funding_waiting` (a settlement waits while the strategy has an open order in the symbol decided at or before
  it: fills are written later with earlier times and a booked payment is never corrected), `funding_lapsing`
  (a settlement still waiting or unpriced 6 days after its time: it is lost for good a day later); `blocked` now also
  names sides a liquidation blocked, for strategies without a stop rule too. A liquidation's cancels, order,
  fill and state are one transaction (`PaperLedger.transaction` joins an outer one).
  Differences that remain (ADR-093 and its addendum, sixteen): a liquidation is booked at the tick after its minute was collected (up
  to an hour late, settlements in between are charged); within a bar paper acts on whichever data arrives first
  (engine: liquidation before the ATR stop); `paper/monitor.py` daily returns and the health check do not include
  funding (tradepath4); a process idle over 7 days books no older settlement; the whole path is still not held
  to the backtest. Next: `tradepath3b` (extra columns), `tradepath3c` (combinations), `tradepath4`
- Source inventory, public fetches and new panel columns (srcloop1 / srcloop1b, 2026-12-30, ADR-094 **draft, not
  adopted**, runbook `docs/operations.md` §47; nothing registered, measured or run as a campaign, the fetched VALUES
  were never read, no strategy has passed yet): `data/source_inventory.py` + `tools/source_inventory.py --root ...
  [--write]` count what the lake holds of each dataset from file names (`run/source-inventory/rows-<UTC>.jsonl`):
  **registered in the catalog does not mean files in the lake** (eight datasets were registered only; record
  `docs/measurements/2026-12-30-source-inventory.md`). Fetched with `tools/fetch_external.py` (User-Agent
  `external-fetch`): fng, coinmetrics, dvol, deribit funding / index (both windows; record
  `docs/measurements/2026-12-30-source-fetch.md`); coinbase, bybit flow and deribit trades were still being fetched
  by the csh unit `qr-srcloop-fetch` on 2026-12-30 (of their seven columns the three of coinbase / bybit are in both
  windows, srcaudit; the four of deribit trades are out of the panel, F-041). The fixed column list is `docs/measurements/2026-12-30-source-columns.md`: `backtest/panel.py`
  `MARKET_DATASETS` (5 datasets, 12 columns; 6 and 16 before srcaudit; `MarketSource.series`, `lake_symbols` used by the loader and the shard
  key; backward as-of by decision time, a daily value at most a day old, an hourly one two hours) and
  `SYMBOL_DATASETS` (4 datasets, 8 columns; `_join_symbol_sources` gathers 1m rows into the decision's OWN bar, a
  close or a sum, null without minutes or when not yet known, never carried, never 0; `bulk_source` maps a contract
  to `{base}USD_PERP` / `{base}-USD` with the price multiplier); every column is a data operator of its own name
  (`strategy/ops.py`) and a data need of its own name (`search/pipeline.DATA_COLUMNS`); only the card families
  `fng_beta` / `dfund_beta` / `onchain_beta` read one (srcloop2; existing spec hashes and dataset lists are held by
  `tests/strategy/test_source_columns.py`), and the paper process reports such a strategy as `unsupported`. Any edit
  of `panel.py` / `panel_store.py` / `data/access.py` / `data/lake.py` changes every shard key (`_source_hash`): every
  shard built before the latest such commit is rebuilt on demand (last: srcaudit, 2027-01-02). Open: per-symbol sources cover few symbols (flow 5, Bybit 2,
  Coinbase 10, COIN-M 50; the 0.8 input rule is not relaxed), a 4h / 1d panel gets only the newest HOUR of an hourly
  market value, no freshness condition for a sparse close (Coinbase), name matching by base-asset letters only.
  Next: `srcloop2` (source cards, family frames, harness shapes), `srcloop3` (the loop driver, v6)
- Source cards, the market-level frame and the card measurement tool (srcloop2, 2026-12-30, ADR-094 **adopted** by
  its addendum 1 as a hybrid: sources open in card order and only after their own harness floor, the budget moves
  adaptively only inside conditions 1 to 7, whose numbers are `srcloop3`'s; runbook `docs/operations.md` §48;
  nothing registered, measured or run as a campaign, no fetched value read, no strategy has passed yet):
  `strategy/templates.py` `MARKET_BETA` / `_market_beta` (column, transform `delta` | `level`, direction +1 / -1 /
  None = both signs as grid points of `direction`; -1 swaps the entry sides, never `neg`: S0's depth), `stable_beta`
  is one call of it (spec hashes pinned), new families `fng_beta`, `dfund_beta` (-1), `onchain_beta` with v5 1d
  spaces outside `ALL_FAMILIES`; `search/source_cards.py` (`problems` holds a card list to the code) and the list
  `docs/source-cards/2026-12-30-cards-r1.json` (+ `.md`): open `fng`, `dfund`, `onchain`; blocked `dvol` (w1 22 of 36
  months), `cm_basis` and `um_flow` (the per-symbol frame was NOT built: the 0.8 input rule and its denominator are
  unchanged); only `dfund`'s sign is fixed, on weak literature. Harness: `null_pipeline` `MarketFrame`,
  `SyntheticSpec.market_column` / `market_frame`, `PlantInputs.frame` (defaults = the markets, tags and digests of
  before; E7's and source 5's digests untouched), `paired_harness.Harness(market_column=, market_frame=)`;
  `validator/source_recovery.py` (`draft_spec`, `SPECS` all None, source 5's judgments reused) +
  `tools/measure_source.py --card <id> --trial` (trials only: every other call exits 3, the registered paths come
  with `srcloop2b`); registered seeds now also 101..112 (`funnel_power.CARD_SEEDS`; the ADR-084
  failure path keeps 93..100, the older lines that say 93+ describe the state before this). Seed-9 trials
  (`docs/measurements/2026-12-30-source-cards-trials.md`): all three fit, about 8 to 9.5 s a batch (about 4.3 h a
  card, estimate); `fng` and `onchain` plant the same frame as source 5, so the harness cannot tell them apart.
  Inventory retaken 2026-12-30: coinbase is in the lake for both windows, bybit flow and deribit trades not yet
- Source cards registered (srcloop2b, 2026-12-30, ADR-094 addendum 2, `docs/measurements/2026-12-31-source-cards-registration.md`,
  runbook `docs/operations.md` §49; fixed after c3 / E1 / E3 / E2 / E7 / source 5's verdict and the seed-9 trials, no
  registered row seen): one document registers `fng` (seeds 101 / 102), `dfund` (103 / 104) and `onchain` (105 / 106);
  `source_recovery.SPECS` = what the card list gives (digests `0aa4241a…` / `96ee771b…` / `a26d0f61…`),
  `tools/measure_source.py` pins the document and each card's own setup file `run/source-<card>.setup.json` (fitted
  once at commit `4ebc859`, no problem); design and floors are source 5's, per card, no number across cards; runs only
  in the fixed tree `/home/csh/dev/auto/code-src1` as csh with `--root /home/csh/dev/qr-data` (unit `qr-src-measure`,
  script `/home/csh/dev/src-measure.sh`, about 13 h for the three), stdout to files nobody reads before `--report`,
  which is called only after all three cards are whole. `fng` and `onchain` plant source 5's frame: a pass is not
  independent evidence between cards and not evidence of a signal in real data. The lines above that say `SPECS`
  is all None and every non-trial call exits 3 describe the state before this
- Source cards verdict (srcloop2b, 2026-12-31, ADR-094 addendum 3, `docs/measurements/2026-12-31-source-cards-verdict.md`):
  all three cards are **testable source: yes**. z4 recovery / oracle of 129: `fng` 13 / 70 ((a) 0.1857), `dfund`
  26 / 53 (0.4906), `onchain` 13 / 68 (0.1912); (b) and (c) met; null R0 false candidates 0 / 888 except `onchain`
  1 / 888 in each null, no final pass anywhere. The three are openable sources in ADR-094's sense: not evidence of
  a signal in real data, not independent evidence between cards (`fng` and `onchain` plant source 5's frame), and
  `V6_SOURCES` is still None. Nothing is re-measured. The run took 821 minutes of wall clock as the csh unit
  `qr-src-measure`, with one machine reboot in it (about 02:00 on 2026-12-31, cause unknown; restarted with the same
  `SRC_START`, finished keys skipped; a `systemd-run` unit needs `--setenv=PATH=...` for `uv` and does not survive
  a reboot: `docs/operations.md` §49). The recount from the raw rows matched. Next (the user's direction of
  2026-12-31 in the session, not yet a plan or an ADR: all data work is finished before v6 is registered): the bulk
  port, the universe membership rule (the user chose option (나) of ADR-087 addendum 4, a rule v3; its definition and
  ADR are that plan's), the value audit of the new columns, the registry clean-up, the paper-side data and unattended
  operation, each as its own approved plan, then `srcloop3`
- Bulk and external downloads on Linux (bulkport, 2026-12-31, data plan 1 of 6, closed 2027-01-01 with one check carried to `univ3`: a timer-started fetch run resuming the last; installed with four timers enabled since 2026-12-31 14:41 KST, runbook `docs/operations.md` §50,
  record `docs/measurements/2026-12-31-bulkport.md`): csh user units `qr-bulk-universe` (3rd to 28th, skipped once
  this UTC month's `bulk/universe-<date>.json` exists; a download list only, the catalog's universe is untouched),
  `qr-bulk-download` (daily), `qr-data-queue` (hourly; both behind one flock and the resource gate),
  `qr-external-fetch` (daily; no gate of its own, so the unit has `MemoryMax=5G`, no swap and is the first the
  kernel kills; it fetches the five whole-history sources, then `coinbase`, `bybit` and `deribit-trades`, and pins
  after (`ExecStartPost`, the `vintage` item; until 2027-01-02 only those three). The bound was met once, 2027-01-01, F-037:
  each Bybit day's compressed file was held whole and stayed in memory until a full garbage collection, one file
  per day fetched, and a Deribit month was held whole; both are read in parts since then
  (`bulk/flow.py` `bybit_flow_from_stream`, `bulk/external.py` `fetch_bybit_day` / `fetch_deribit_hours`; the
  same day fetched 40 times stays near 180 MB). Bybit files carry an eleventh column `RPI` from 2025-04-16
  (F-038: `parse_bybit_chunk` takes 10 or 11 columns and only the two known headers; srcaudit found no shift
  over its factor-2 limit in the 30 days on each side, a smaller one cannot be told). `defillama`, `fng`,
  `coinmetrics`, `dvol` and `deribit-funding` ask for their whole history on every run, and the DefiLlama source
  revises old days, so the daily fetch wrote new versions of research-window months, F-036: the five were out until
  2027-01-02 and are fetched again since readers get a pinned version, the `vintage` item). They run from the project's `.venv`: a run is skipped
  while `src`, `tools`, `pyproject.toml` or `uv.lock` have uncommitted changes, and fails when git cannot answer.
  `bulk/s3.py` `listing` and `tools/bulk_universe.py` (`--root`) continue a truncated page by NextMarker / the
  page's last key and raise `httpx.HTTPError` when a marker cannot advance. Stop the external fetch before a
  registered measurement (a gate may run beside it: `docs/operations.md` §50)
- Universe rule v3 (univ3, 2027-01-01, data plan 2 of 6, part 2a; ADR-095, F-039, runbook `docs/operations.md` §51,
  record `docs/measurements/2027-01-01-universe-v3.md`): `binance.um.pit_top100.v3` = the catalog's FROZEN v2 rows
  (to 2026-11; a universe report built again gives another past, so nothing before the edge is recomputed) + later
  months from the report of that time, minus the time after a day whose 1d bar has quote volume 0 (membership ends
  at the next day's start; a return only at a later month start whose eve has a bar with volume; a day without a
  bar never cuts). `catalog/universe_v3.py` (pure: `dead_cut`, `extend_base`, the list check, `rows_sha256`),
  `catalog/universe_load.py` `load_universe_v3` (tail only; any change of who was a member before the last load is
  refused), `tools/universe_v3.py exclusions|daily|spans|load-catalog` (dry runs without their flag; days are fetched
  once; exit 1 refused, 3 a check, 4 the source refused), list `docs/universe/pit_top100-v3-exclusions.json` (v2's 263 + 18,
  pinned by `EXCLUSIONS_SHA256_V3`; a changed list is a new rule version). Loaded 2027-01-01 as of 2026-12-31: 1,466
  rows, 590 symbols, 26 symbols cut by 810 member days (w1 222, w2 318; the zero-volume member days are 122 / 328 as
  the value audit counted), recount matched; record `run/universe-v3-loaded.json`, catalog copy in `qr-backup/catalog/`.
  Readers: `UNIVERSE_RULES["v3"]`, `run_campaign.py --universe v3` (`v3_catalog_problem`), data tools `--rule v3`
  (records under `run/<name>-v3/`); defaults and every v1 / v2 key are unchanged. The validator, the paper process
  and the collectors' symbols file read v3 since univ3b (the item below; until then a v3 campaign submitted nothing
  and the symbol export wrote `run/universe-symbols-v3.json`). No v3 shard exists yet; no monthly refresh unit
  (plan 6). The days file lives in `run/universe-v3/`, never under `bulk/` (F-040: the bulk tools take the newest
  `bulk/universe-*.json` for the universe report). v2's open members are 64 (36 of the top 100 are non-crypto, slots are not refilled)
- The validator and the paper process judge and decide on universe v3 (univ3b, 2027-01-02, data plan 2 of 6, part
  2b; ADR-096, runbook `docs/operations.md` §52, record `docs/measurements/2027-01-02-univ3b.md`; rule hash
  `cd87ba40…`, the budget and the validator.db schema untouched; decided AFTER the results, past verdicts and N 738
  stay): `validator/process.py` `VALIDATOR_UNIVERSE` "v3", `submit_problem` (campaign tick and
  `tools/submit_candidates.py`: only a v3 search submits), `searched_universe` (a request's universe from
  `experiment.config_json`; no key = v1), `gate_universe_problems` (the tool refuses BEFORE the approval is read and
  names every request of another universe; one such pending request blocks the v3 ones, no tool removes it),
  `process_pending(..., universe=)` required by keyword, `UniverseMoved` (the rows changed mid-run: the run stops,
  exit 3, the request stays registered without a verdict). One check for the campaign, the validator and paper:
  `catalog/universe_load.py` `v3_load_problem` = the rows before 2027-01-01 against `universe_v3.V3_PAST_SHA256`
  (`7e7a4190…`; never edit the constant, the J-block forward holdout lies after that point and its plan must move
  it), the tail against the load record, every member a binance instrument; `read_small_json` (1 MB cap).
  `tools/run_validator.py --check-universe` (needs the calibration table and the lock). Paper: `paper/feed.py`
  `LakeFeed.universe_problems` -> tick summary keys `universe_invalid` / `universe_stale` / `universe_symbols_mismatch` (log
  `paper.universe_hold`) and `universe_held`: no NEW decision while
  `universe_stale` (the load's as-of day is before last month's end; the month before is enough through the 10th, a
  first value) or `universe_symbols_mismatch` (the collectors' file names another rule), held positions still
  stopped / closed; `universe_invalid` (the check fails) stops every step that reads members;
  `paper/support.py` `request_universe` (a pass searched elsewhere is `unsupported`).
  `tools/export_universe_symbols.py` defaults to v3 and owns `run/universe-symbols.json` (`--rule v2` ->
  `universe-symbols-v2.json`); switched 2027-01-02 (64 -> 54 symbols, +18 / -28, recount matched). **After every v3
  refresh (§51) run the export again; without a refresh paper stops deciding on the 11th of each month**
- Pinned vintage of the external data (vintage, 2027-01-02, data plan 3 of 6, part 3a; ADR-097, closes F-036's
  root, runbook `docs/operations.md` §53, record `docs/measurements/2027-01-02-vintage.md`; a first design with one
  cutoff time was dropped in review): `<data root>/run/research-vintage.json` (format 2) pins one version per
  (dataset, symbol, month) of the fetch-stamped sources (`write_monthly`'s 24-character versions; Binance bulk is
  never pinned). `data/lake.py` `pinned_versions` / `bulk_files` (the panels' path, every dataset) / `load_dataset`
  (only the `VERSIONED_FILE_PREFIXES` datasets, as before) give a reader the pinned version
  (`VintageError` when that file is gone or the record is unreadable), the newest for a month that is not pinned,
  and `newest=True` is the writer's view. `data/vintage.py` (`plan_pins`, `add_pins`: a pin never moves,
  `campaign_problem`) + `tools/research_vintage.py --root ... [--write]` (exit 3 on a changed pinned file) pin a
  month once `bulk.external.pin_eligible` reads from the fetch log that it is whole and past the pin delay: coinbase /
  deribit-trades / bybit by their whole-month record, any other source by a whole-history fetch noted as
  `<dataset>|<symbol>|all` = min(start, last row) that lies 7 days after the month's end (`SETTLED_AFTER_NS`, a
  first value; noted by `tools/fetch_external.py` `write_all` only when the run had no --start / --end).
  `fetch_external.py --sources` is required; `run_data_queue.py` names fng / coinmetrics / dvol;
  `run_campaign.py` `vintage_problem` refuses a v3 campaign while a fetch-stamped file its panels read inside
  `WINDOWS` is not pinned (market datasets: the series of `lake_symbols` only). `qr-external-fetch` fetches the
  five whole-history sources again and runs the pin tool as `ExecStartPost` (not yet observed in a unit run).
  Pinned 2027-01-02: 2,672 months, 376 waiting (2026-12 from the unit's run of 2027-01-09: a fetch that starts,
  and whose last row lies, after 2027-01-08 00:00 UTC; coinalyze never, it is not fetched by the unit), recount
  matched. The pinned bytes are the union kept up to the pin, not a point-in-time answer. Open
  (ADR-097 limits): the month before each window start is outside the start check, a `VintageError` inside a tick
  retires the cell, the validator and `run_search.py` have no such check; the size of the revisions
  is known for 14 DefiLlama months only (at most 1e-3, addendum 1).
  **Before deleting old version files, check them against the record**
- Value audit of the source columns (srcaudit, 2027-01-02, data plan 3 of 6, part 3b; record
  `docs/measurements/2027-01-02-source-audit.md`, runbook `docs/operations.md` §54): `data/source_audit.py` (counts
  fixed before any value was read) + `tools/audit_sources.py --root ... [--run | --report]` (research-window months
  only, counts only). The four columns the open cards read are clean (on the v3 1d panels at most 0.36 % null);
  recount matched. DefiLlama revises days older than 30 (372 of 426 distinct days, all within 1e-3): the 7 days of
  `SETTLED_AFTER_NS` stay and mean "pinned once", not "settled" (ADR-097 addendum 1, the user's decision after the
  numbers). Open: eight dead COIN-M contracts print zero-volume bars all through w2, so `cm_close` needs a dead-bar
  rule before a family reads it (plan 4). Deribit keeps only two years of public trades since 2026-12-10 (and will
  end them), so `deribit.trades_flow_1h` can never cover w1: its four `deribit_opt_*` columns are out of the panel,
  the operators and `DATA_COLUMNS` (F-041; 20 source columns remain, 12 market level and 8 per symbol)
- c3 preparation (c3prep, 2026-12-10; "c3 준비 보강" at the end of `docs/decisions.md`): `tools/run_campaign.py`
  `--space-version 5`, `--selection-sr` (default residual; c1 / c2 resume with `raw`), `--stage1-rule`,
  `--selection-rule` (f1b: v5 + `--selection-sr raw`), one `campaign_config`, ledger entries with per-area data
  versions (`absence_ledger.area_versions`, `record_exhausted(versions_by_area=)`: a data change reopens);
  trials refuse every registered seed 56..70 (56..90 in the code list since P1a: registered 56..70, reserved 71..90 by ADR-083 / ADR-084 / ADR-085) (`funnel_power.trial_seed_problem`; `measure_funnel_power --seed` has
  no default, trials use 9); funding QA `tools/funding_scan.py` (dry run; `--write` to catalog gaps) over
  `bulk.extras.missing_settlements`; D0 basis `endTime` (F-024) and boot-aware locks (F-025, deploy = reinstall
  `qr-d0-env`); pre-check predictions into the calibration curve (`calibration_curve.points_of_precheck`,
  `brain_weekly_report.py --calibration-*`)
- Funding settlement fix (fundfix, 2026-12-10, ADR-080, F-027; record `docs/measurements/2026-12-10-funding-settlement-join.md`):
  `backtest/panel.py` `settlements` marks a settlement with the 1m mark open of ITS minute (Binance calc_time has
  milliseconds; the old exact-time join left 46 % unpaid), two rows in one minute both settle. Real panels use
  `settlement_prices` (addendum 1, 2026-12-11): the minute's mark open, else index open (`load_panel` reads the index
  files only for such a symbol, but a funded symbol's index files are always in its data version and in the panel
  store's shard key: `price_datasets`), else futures open, never another minute; `price_source` per settlement and
  `funding_price_mark` / `_index` / `_last` per trial. Experiment key `funding_rule: 2` (`backtest/run.py`
  `FUNDING_RULE`) for real panels (`real_settlements` = settlements with a source column; the synthetic markets use
  `settlements` without one, so the harness keys stay; S1 keys never get it: S1 has no funding cash flow); every run
  records `funding_settlements_in` / `_applied` and real-data gaps flag `funding_dropped` (also "all n settlements
  unpaid"; never "not_modelled": that word makes a `missing_data` cause). The synthetic markets settle no funding cash
  flow at all (unless `SyntheticSpec.settle_funding` is on: fimpl, off by default); the paper feed has no settlements (it books funding from D0's settlement records since tradepath3a). 4,362 earlier backtests are affected. Re-evaluation (addendum 2,
  c3fix1): t5-r1 only, as the registered re-run `t5-r1b` (`tools/precheck_ingredients.py --rerun-as`,
  `REGISTERED_RERUNS`, same list and predictions; user-run, operations §25); c1 / c2 S3 are not re-judged and stay in
  N 479. The absence ledger's `Versions.rules` (`backtest.run.evaluation_rules()`) reopens entries on a rule change.
  A re-run record supersedes the one it repeats (c3fix2: `search.precheck.superseded_by`, read-time only): the
  calibration curve (`brain.calibration_curve.points_of_prechecks`) and the pre-check's area batches
  (`area_states`) count the re-run alone; the superseded record's trials stay in the prior N
- c3 registration (c3reg, 2026-12-12, ADR-081; registration `docs/measurements/2026-12-12-c3-registration.md`, runbook
  `docs/operations.md` §27; F1b confirmation "no": ADR-079 addendum 2, c3 = funnel + r0 + residual): universe rule
  `binance.um.pit_top100.v2` = v1 minus non-crypto (`catalog/universe_v2.py`, frozen list
  `docs/universe/pit_top100-v2-exclusions.json` pinned by `EXCLUSIONS_SHA256`, each cut from its onboard date;
  `catalog/universe_load.py` `PIT_RULE_V1` / `PIT_RULE_V2` / `UNIVERSE_RULES` / `load_universe_v2`, tool
  `tools/universe_v2.py exclusions|load-catalog`, dry run by default); `CampaignConfig.universe` (v1 left out of the
  identity) and `run_campaign.py --universe`; the validator judges on v2 (v3 and `v3_load_problem` since univ3b) and refuses (exit 3) unless the catalog's v2
  rows equal what v1 and the list give, logging `validator.universe`; P14 = B (ADR-081 addendum 1): a top-30 cell's
  candidate is judged on the holdout top 30 (`validator.process.holdout_top_m` reads the top from the own S3's fold
  `<run id>:<cell key>:<pull>` only for `validation_request.kind = 'cell'`, research migration 0005; `submit_candidate`
  takes `kind=`; any request naming no universe stops the run, exit 3); `Panel.universe` and the experiment key's
  `universe: v2`; `register_campaign_task.ps1` passes the c3 options (`-Universe -NCap -FamilyBudget
  -CostCalibration -S1Calibrated -HarnessRecovery`, `-Project` = the fixed tree `C:\dev\auto\code-c3`);
  `tools/check_portfolio_warmup.py` (H4), `tools/backup_research_db.py` (H6, never overwrites, never deletes),
  `brain_weekly_report.py --log-file --backups`, `register_weekly_review_task.ps1` (backup, then review)
- Fixed before c3 results (prequeryreg, 2026-12-12, ADR-082; docs only): c3 readout rules, the ADR-075 alpha review
  (two packets, information blackout, 14 days then "keep", seven conditions to re-enable `qr-validator`, which is
  Disabled until then), StepM is a report, not a query gate (ADR-035 addendum), after N 1000 only new sources (B).
  ADR-072 4(b)/(c) are not wired (`brain.decisions.direction_change` has no caller): checked by hand daily,
  `docs/operations.md` §27.4 (interim report at pooled N 726)
- c3 ended (c3readout, 2026-12-17, ADR-082 addendum 4; readout `docs/measurements/2026-12-17-c3readout.md`): stopped by the
  user outside the registered end (212 batches, pooled N 738 of n_cap 957, no candidate, no absence-ledger entry;
  top-30 and regime-gate groups never reached) after the result blackout was lifted for analysis the same day.
  Every later decision that leans on c3 is disclosed as made after the results; hypotheses from c3 are post-hoc and
  are not re-tested on the w1 / w2 research windows. `qr-campaign` stays Disabled, c3 is not resumed, D of the
  ADR-084 schedule = 2026-12-17
- Power plan (powerplan, 2026-12-17, ADR-085; decided AFTER the c3 results, docs only; revised by an adversarial
  review before it was committed): no stage-1 relaxation (R1 / R2) and no change of the validator alpha / k; the R0
  formula, pooled-N accumulation (v6 continues from 738), own / cross SR > 0 and the cost rule stay. Two methods DO
  lower the R0 number and are judged by their own null gates: C1 (more confirmation days: the cross S3 on the other
  window's whole evaluation span, one spec per judgment; fold-swapped stitching is not used) and C2 (effective N, E2).
  Others: A1 = F1b (E1), A2 a pre-fixed composite as ONE test (<= 2 bundles, different sources), A3 a numpy ridge
  ranking model with fixed coefficients (ADR-054 form; walk-forward refit only after a validator-replay ADR). A4, A5
  and a hypothesis hierarchy (C3) do not enter v6 by this ADR. New experiment E7 (realistic-size planted signals;
  per-arm gate <= 3 / 888 plus a summed cap, gain >= 0.05 with Bonferroni, then a COMBINED gate on the whole v6
  configuration with new seeds; seeds 81..90 reserved, 91+ for the ADR-084 failure path; 92+ since P4b-3, which took 91; 93+ since fimpl, which took 92). Order of ADR-083 is now
  E1 -> E3 -> E2 (addendum 2; E1's verdict is provisional until E3), schedule in ADR-084 addendum 2 (D = 2026-12-17,
  v6 registration about D+33..35). c3 effects and anything chosen from c3 numbers are post-hoc: not re-tested on w1 / w2
- Code bundle A, first part (powerplan P1a, 2026-12-17; implementation note at the end of `docs/decisions.md`): the
  validator query gate (`tools/run_validator.py` judges pending requests only under the user's
  `qr-data/run/validator-approval.json`: `requests` = (request id, spec hash) in submission order, the current rule
  hash, `retry_registered`, `approved_at` with an offset; `validator.process.approval_problem` / `gate_requests` /
  `read_approval`, re-checked inside `process_pending(approved=)`; no pending request = exit 0 without opening
  validator.db; `--approval-template` prints the frame; runbook `docs/operations.md` §27.4), registered seeds 56..90
  in code (`funnel_power.REGISTERED_SEEDS`, `registered_seed_problem`; the three null tools refuse them,
  `brain_replay.py` replays them on purpose), `CampaignConfig.harness_recovery` inside the identity when set (a run
  saved without it, c3, refuses a resume with the flag), the below_bar sub-reason per history entry
  (`below_bar_reason`, `campaign.recorded_reason`) and `BatchSummary.cross_missing` for a cross run the other window's
  data kept from starting (causes and N unchanged), the measurement tool's memory stop (exit 3 under 3,000 MB free).
  Still open from bundle A: source constants and the `direction_change` wiring (P1b), the E3 keep record and the
  oracle failure stage (with the E3 tool)
- v6 start conditions (v6prep, 2026-12-13, ADR-084; docs only, fixed before results): ability floors (doubt 8, memory
  8, metacognition 7, judgment 6, self-review 6, finding 4 = funnel z4 recovery >= 0.12 of the same-bar oracle and 4
  testable sources), ADR-083 done, keep-loss decomposition (E3 records; E5 seeds 77 / 78 otherwise), the stablecoin
  source counts only after its harness recovery floor (seeds 79 / 80), E6 / new-space rule at 40 %, failure path,
  pre-registration check C1..C7. The klines taker share is NOT a new source (tested as `fl-taker-share` in t5-r1)
- Autonomous loop (v2.3, ADR-049): `search/campaign.py` (cells, causes, rounds), `search/campaign_runner.py` (driver,
  cross-window confirmation), `catalog/coverage.py`, `bulk/tiers.py` (data queue planning); tools `run_campaign.py`,
  `run_data_queue.py`, `run_validator.py`; user-run tasks `tools/register_campaign_task.ps1`,
  `register_data_queue_task.ps1`, `register_validator_task.ps1` (`docs/operations.md` section 18; on Linux the data queue is the unit `qr-data-queue`: §50). State outside the
  repo: `qr-data/run/campaign-c1.json`, `data-queue.json`, `data-queue-state.json`, report `qr-data/run/campaign-c1.md`
- PowerShell tests are outside the gate and CI: `Invoke-Pester -Path tests/powershell` (the scripts only with `-WhatIf`)
- Execution plan (blocked since 2026-11-11, open steps 4 / 9 / 11 wait on user-run jobs): `docs/plans/2026-11-08-phase0-1-build.md`
- Phase 2 plan (DSL, two engines, cost model, trial accounting): `docs/plans/2026-11-09-phase2-dsl-backtest.md`;
  code in `strategy/` (spec, ops, canonical, s0, compile, templates), `backtest/` (panel, costs, market, engines,
  run), `research/` (research.db, trial ledger); smoke `tools/run_backtest.py`. Every evaluation goes through
  `TrialLedger.evaluate` (one trial per evaluation, refusals included).
- Phase 3 (Director, memory, LLM): `docs/plans/2026-11-10-phase3-director-memory.md`; code in `director/`, `research/memory.py`
- Phase 4 (search): `docs/plans/2026-11-10-phase4-search.md` (steps 1-6) and `docs/plans/2026-11-19-phase4-7-build.md`
  (steps 7-11 and Phases 5-7); code in `strategy/space.py` (pre-registered space), `search/` (s0/s1/s2 stages,
  promotion, cost model, optimizers = Random/TPE on optuna, multiplicity = ONC/DSR, bandit, archive = MAP-Elites,
  pipeline driver); Director `search="space"` mode; real-data batches via `tools/run_search.py`
- Phase 5 (validator): `validator/` (store = validator.db with budget k / 1-bit verdicts / hash-chained access log,
  verdict rule, Romano-Wolf StepM, null pipeline harness, lifecycle + degradation rules, prior-knowledge checks);
  `tools/run_null_pipeline.py`; research outbox `research/migrations/0003_validation.sql`
- Phase 6 (paper): `paper/` (ledger.db hash-chained journal, quote-sample fill engine, feed, divergence, monitor,
  `paper/run.py` process), `risk/` (limits, signed policy); `tools/register_paper_task.ps1` (user-run); Linux: the tradepath1 item
- Phase 7 (live preparation, laptop side only): `live/` (ed25519 signing, order rules, dead-man, testnet request
  formats); `docs/live-rehearsal.md` lists the user-only decisions. No keys, no orders from this machine.
- Phase 1 status: IMPLEMENTED / OPERATIONAL_VALIDATION_PENDING; carry-over issues OPS-001..010 in `docs/operations.md`
- Environment versions (separate from the code version): `docs/environment.md`
- Linux migration (migrate M1, 2026-12-20, plan `docs/plans/2026-12-20-migrate-linux.md`): copies on
  `csh@192.168.200.145:/home/csh/dev` (repos, `qr-data`, `qr-backup`, `archive/`, `_migrate/claude-home` = the
  `~/.claude` copy, not active until M3); the Linux gate passed (ENV-2026.12.20-linux). E1 restarts there from scratch
  (ADR-083 addendum 5: same commit / seeds, `--root /home/csh/dev/qr-data`, fixed tree `/home/csh/dev/auto/code-e1`;
  superseded by addendum 6: re-registered at `5a3778d`, fixed tree `code-e1-linux`; the stopped Windows rows sit
  unread in `run/e1-f1b-r0-win-aborted/`)
- Linux migration M2 / M3 (2026-12-20, plan `docs/plans/2026-12-20-migrate-m2.md`): the Claude hooks run as root from
  `/root/.claude`; the collectors (T0 supervisor, six D0 timers, weekly review) run since 19:04 KST as systemd user
  units of csh with linger (`deploy/systemd/`, `tools/install_systemd_units.sh`, environments by
  `tools/build_runtime_env.sh`, runbook `docs/operations.md` §35); `paths.py` defaults follow `DATA_ROOT`; the
  migration gap `docs/measurements/2026-12-20-m2-collection-gap.md` (`tools/collection_gap.py`). The Windows
  `register_*.ps1` stay for a rollback
- Living records: `docs/progress.md` (per-task status), `docs/decisions.md` (ADR), `docs/failures.md`
  (errors, repro, root cause, attempts), `docs/test-results.md`, `docs/measurements/`
- Data lives OUTSIDE the repo: `C:\dev\qr-data` (raw JSONL, lake, meta SQLite, backups). Never commit data.
- Never modify `C:\Project` (old stack, reference only), VMware VMs or other projects.

## Conventions
- Follow the global rules in ~/.claude/CLAUDE.md (verify before "done", test-first bug fixes, minimal scope).
- Keep this file updated when commands or architecture change.

## Plans
- Multi-step work is planned with `/plan` and saved as `docs/plans/YYYY-MM-DD-<slug>.md`
  (frontmatter `status: draft|in-progress|done`, steps as `- [ ] N. ...` checkboxes).
- `/implement` ticks the boxes and commits per step; after a compaction or a new session,
  re-read the in-progress plan and resume from the first unchecked step.

## Gotchas
Older lines (fixed in code, Windows-only, c3, the migration) were moved verbatim to `docs/operations.md` §36 on 2026-12-22.
- A plan parked as `blocked` (or closed) before the recount and the reviewer reported left their findings unfixable under it (cdmatch: three low errata went into the commit message instead) → order: edits → gate → `result-verifier` / `code-reviewer` → a `task:<id>` line → fixes, then park or close the plan as the last edit (2026-12-27)
- A long measurement beside pytest runs took 4 minutes per replication instead of 35 seconds → run resumable measurements alone, with a JSON-lines state file (2026-11-24)
<!-- One line per verified lesson: `- <trap> → <what to do> (YYYY-MM-DD)`. Propose a cleanup past 40 lines. -->
- `gh run list -L 1` right after a push returned the "Dependabot Updates" run for the same SHA, not CI → filter `event == push` and `workflowName == ci` before citing a run id (2026-11-08)
- The editor format hook runs ruff from outside the project and treated `quant_research` as third-party (stripping the import-group blank line) while the gate wanted it first-party → keep `[tool.ruff.lint.isort] known-first-party` in pyproject (2026-11-08)
- The format hook's `ruff --fix` deletes imports that are unused at the moment of an intermediate edit → add the import in the same edit as its first use, or re-check imports after multi-edit sequences (2026-11-08)
- GNU sed turns `\n` in a replacement into a real newline, and `Ns/...` line addresses go stale once the format hook reflows a file (both corrupted test_extras.py) → use Edit for literal multi-char edits; sed only for single-line patterns without escapes (2026-11-09)
- A session started outside the repository (`C:\dev\auto`, not `C:\dev\auto\code`) does not get its `task:<id>` first line recognised as continuing a lost approval, and editing the plan body revokes the approval too → start sessions in `C:\dev\auto\code`; otherwise re-present the plan (EnterPlanMode / ExitPlanMode), and put plan additions in the plan-mode file before the repository copy (2026-12-06)
- pyright strict reports `np.sum` / `np.where` results as Unknown → use `np.dot`, `np.count_nonzero` and wrap `np.where` in `np.asarray(..., dtype=np.float64)` with an `F64` annotation (2026-11-10)
- The gate's pyright only covers `src` and `tests` (`[tool.pyright] include`); `tools/*.py` are not type-checked by the gate → run `uv run pyright tools/<file>.py` for every tool you touch (2026-11-09)
- Piping the gate's pytest through `| tail` hides its exit status from the verification hook ("다른 테스트 명령만 실행됨") → run the declared gate verbatim, unpiped, before every commit (2026-11-19)
- Editing an approved plan file beyond ticking checkboxes (e.g. appending to its progress log) revokes the approval ("유효한 v2 승인 없음") -> keep the plan file verbatim apart from `[x]`, record progress in `docs/progress.md` (2026-11-20)
- A paper tick test whose strategy never trades still passes every `if open_orders:` block -> assert the precondition (`assert ledger.open_orders()`), and give the fixture enough history for the feature warm-up plus the decision window (2026-11-20)
- A compound command that the commit hook blocks runs nothing: a message-file write chained before `git commit -F` was never written, so the rerun failed with "could not read log file" → write the commit message file in its own call (Write tool) before committing (2026-11-20)
- A scheduled campaign tick wrote its report into `docs/measurements/` and would have rewritten a committed file every hour → scheduled runs write under `qr-data/run/`; copy a report into docs/ only to commit it (2026-11-22)
- `--top N` in `tools/bulk_extras.py` ranks symbols by member months up to today (look-ahead, 41 % of a 2025 month's universe) → tiers a family reads download the whole universe file, never a top-N of it (2026-11-23)
- pyright infers `list[str]` for a list built from `Literal`-returning calls, and `x in set_of_tuples` narrows a loop variable to the set's element type → annotate the list (`nulls: list[NullKind] = [...]`) and compare with an explicit key (2026-11-24)
- A polars join does not promise the left frame's row order: values from `evaluate(order(frame), ...)` attached after a join can be misaligned → attach them to the ordered frame first, then join (2026-11-24)
- A model-cell or S1 fixture with a constant funding rate / premium per symbol has no rolling variance, so `zscore` is null and every combined signal (any null term) disappears → give test inputs movement over time (2026-11-24)
- structlog's JSON tracebacks print frame locals by default → `configure_logging(show_locals=False)` wherever locals can hold holdout results (the validator) (2026-11-22)
- The synthetic panels of `validator/null_pipeline.py` repeat their last closes (the final decisions have no new bar): a tail slice of returns ended on two zero bars → cut windows with `funnel_power.oracle_tail` (it drops the dead tail), not `[-days:]` (2026-11-26)
- A measurement tool that decides "complete" from the row count of its state file wrote its report early when a run was split across calls → decide from the set of keys the registered design names (`funnel_power.report_problems`) (2026-11-26)
- Background shells in a Claude Code session are killed when the whole system runs low on memory (bulk funding download stopped at 280/632) → run long jobs in the foreground (20 min per call, resumable tools) or register a scheduled task (`tools/register_campaign_task.ps1`, user-run) (2026-11-21)
- `uv export --frozen --no-dev --no-hashes` starts its output with `-e .`, so installing that file installs the project editable (the working tree becomes the running code) → add `--no-emit-project` and install the project itself with `uv pip install --no-deps <folder>` (2026-12-03)
- The format hook's `ruff --fix` turned `kind: Literal["option", "future"]` in a signature into `Literal[option, future]` (F821, undefined names) → annotate with a module-level alias (`DeribitKind = Literal["option", "future"]`) (2026-12-03)
- A commit followed by an abnormal shutdown left `.git/refs/heads/main` filled with NUL bytes ("No commits yet") → after every commit run `git fsck --no-dangling` and compare `git rev-parse HEAD` with `origin/main`; restore the ref file from `refs/remotes/origin/main` (2026-12-02)
- Another command chained into the gate with `&&` (a check before or after it) or changed gate options (`--cov-report=`) is not credited by the verification hook ("다른 테스트 명령만 실행됨") → run the declared gate verbatim as its own command (a leading `cd <repo> &&` in Bash was credited) (2026-12-04)
- A test constant named `SECRET` / `*_SECRET` trips ruff S105 (hardcoded password) → name fake credentials `FAKE_*` (e.g. `FAKE_SK`) and keep their values obviously fake (2026-12-04)
- A plan whose `## 변경 범위` names several paths on one bullet (or a bare file name after a full path) had those files counted as out of scope by the approval hook, which stopped the turn at the fifth → one full path per bullet; when it happens, re-present the plan (EnterPlanMode / ExitPlanMode) with the scope rewritten (2026-12-07)
- A plan approved in a session started in `C:/dev/auto/code` whose `## 변경 범위` lists relative paths has them resolved against that folder, so edits in another work tree (`C:/dev/auto/code-t5`) counted as out of scope and the turn stopped at the fifth file → write the scope as absolute paths of the work tree, one per bullet (a folder glob such as `.../tests/search/*.py` is accepted) (2026-12-07)
- `runpy.run_path` returns a COPY of the tool's globals: setting `TOOL["CONSTANT"]` does not change what the tool's functions read → patch through the function (`monkeypatch.setitem(TOOL["main"].__globals__, ...)` after `assert isinstance(TOOL["main"], types.FunctionType)`) (2026-12-07)
- pyright does not narrow `object` to a `Literal` in a `match` / `case "a" | "b"` → pick the typed value out of the registered tuple (`[t for t in TYPES if t == name]`) (2026-12-07)
- `tools/run_campaign.py` ends a tick when its own process memory passes 2,048 MB: on c3's 1h panels every tick hit it after one or two batches (three `gate` exits on 2026-12-17), so the remaining run would have taken a week → before registering a campaign, measure the process memory on its largest panel and size the gate or the batch order to it (2026-12-17)
- A test pinned a backtest's pooled SR with `==` to all 16 digits: it passed on Windows and failed on the Linux CI in the last digits (run 50239743862) → pin SRs computed through polars / numpy with `pytest.approx(..., rel=1e-12)`; closed-form values such as `expected_max_sr` compared equal on both (2026-12-18)
- A `PanelStore.key` digest captured on Windows failed on the Linux CI (run 50459404086): the key hashes the sizes of the parquet files the test wrote, which most likely differed by platform (paths and the other inputs look platform-free; the size difference and its cause, float bits or parquet encoding, are unverified) → never pin a shard-key digest; compare two keys computed in the same run (e.g. with the change switched off) (2026-12-19)
- A "fail first" check ran `tools/run_null_pipeline.py --seed 56` before its refusal existed and the tool started a real measurement on `qr-data` (stopped after 2 minutes, nothing written outside a temp folder) → a test that calls a tool's `main` sets `DATA_ROOT` to an empty temp folder first, also when the call is expected to be refused (2026-12-17)
- Claude Code runs as root but qr-data, the secrets and the collectors belong to csh: a file root writes there cannot be changed by the csh collectors, and `DATA_ROOT` is deliberately not in the Claude settings → run every command that writes to qr-data as `runuser -u csh -- env DATA_ROOT=/home/csh/dev/qr-data ...`, `chown -R csh:csh` the repository after root ran anything in it, and reach csh's units with `runuser -u csh -- env XDG_RUNTIME_DIR=/run/user/1000 HOME=/home/csh systemctl --user ...` (without it the query fails, and `build_runtime_env.sh` refuses) (2026-12-20)
- On Linux `memory_sample()["private"]` is RssAnon + VmSwap (touched pages), not the Windows commit charge the campaign gate (2,048 MB) and the measurement tools' free-memory stop (3,000 MB) were tuned on → re-measure on Linux before trusting those thresholds there (2026-12-20)
- `tools/measure_{f1b_confirm,e2,e3,e7,source5,cost_defect}.py` default their data root to `C:/dev/qr-data` → on Linux always pass `--root /home/csh/dev/qr-data`; `phase0_probe.py` has no `--root` and on Linux writes to a repo-relative `C:/dev/qr-data/...` folder (`Path("C:/...")` is relative there) → do not run it on Linux until ported (`bulk_universe.py` follows `--root` / `DATA_ROOT` since bulkport, 2026-12-31); `fetch_external.py --sources coinalyze` needs `--coinalyze-env /home/csh/dev/secrets/coinalyze.env` (2026-12-20)
- A read-only subagent (`result-verifier`) cannot run `runuser`, so it cannot read qr-data as csh, and the scratchpad is not readable by csh → for a recount on qr-data have it write the script only, read the script, then run it from the main session as csh by piping it to `uv run python -` (say in the record who ran it) (2026-12-27)
- numpy sums a column-major (F) and a row-major (C) array in different orders: a faster `_matrix` that returned equal values in another layout moved SRs in the last digits (perf1's first run, rejected) → a speed change in the research path keeps each array's layout, and its test compares the contiguity flags too (2026-12-22)
