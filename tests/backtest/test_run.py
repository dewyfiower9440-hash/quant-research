"""Phase 2 step 8: runner, trial / backtest_run accounting, refusals, templates through the full pipeline."""

from collections.abc import Callable, Generator
from pathlib import Path
from typing import cast

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.costs import CostModel
from quant_research.backtest.market import NAME_CAP, prepare
from quant_research.backtest.panel import (
    Panel,
    PanelConfig,
    assemble,
    decision_grid,
    select_top_liquidity,
    settlement_prices,
    settlements,
)
from quant_research.backtest.run import (
    FUNDING_RULE,
    FundingMode,
    RunConfig,
    evaluation_rules,
    experiment_config,
    run_backtest,
    unblob,
)
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.s0 import check, warmup_bars
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import all_templates, templates

M = 60 * 10**9
H = 60 * M
T0 = 1_767_225_600 * 10**9  # 2026-01-01
DAYS = 21


def _minutes(symbol: str, k: int) -> pl.DataFrame:
    n = DAYS * 1_440
    i = np.arange(n)
    # deterministic, symbol-specific wave + drift (no RNG)
    price = 100.0 * (1 + 0.02 * np.sin(i / (300 + 50 * k)) + 0.00001 * (k - 1) * i)
    return pl.DataFrame(
        {
            "symbol": [symbol] * n,
            "event_ns": T0 + i * M,
            "open": price,
            "high": price * 1.001,
            "low": price * 0.999,
            "close": price * (1 + 0.0002 * np.cos(i)),
            "volume": np.full(n, 10.0),
            "quote_volume": np.full(n, 1_000.0 * (k + 1)),
            "available_ns": T0 + i * M + 2 * M,
        }
    )


@pytest.fixture(scope="module")
def panel() -> Panel:
    syms = ["AAA", "BBB", "CCC"]
    minutes = pl.concat([_minutes(s, k) for k, s in enumerate(syms)])
    cfg = PanelConfig(H)
    decisions = decision_grid(T0, T0 + (DAYS * 24 - 2) * H, cfg)
    funding = pl.DataFrame(
        {
            "symbol": [s for s in syms for _ in range(DAYS * 3)],
            "event_ns": [T0 + j * 8 * H for _ in syms for j in range(DAYS * 3)],
            "last_funding_rate": [0.0001 * (k + 1) for k, _ in enumerate(syms) for _ in range(DAYS * 3)],
        }
    ).with_columns((pl.col("event_ns") + M).alias("available_ns"))
    mark = minutes.select("symbol", "event_ns", "open", "high", "low", "close", "available_ns")
    members = pl.DataFrame(
        {"symbol": syms, "from_ns": [T0] * 3, "to_ns": [None] * 3}, schema_overrides={"to_ns": pl.Int64}
    )
    hours = DAYS * 24  # v2.3 steps 7-8: metrics snapshots and a spot pair, so every template has its inputs
    metrics = pl.DataFrame(
        {
            "symbol": [s for s in syms for _ in range(hours)],
            "event_ns": [T0 + h * H for _ in syms for h in range(hours)],
            "sum_open_interest_value": [
                1e6 * (1 + 0.01 * ((h * (k + 2)) % 17)) for k, _ in enumerate(syms) for h in range(hours)
            ],
            "sum_toptrader_long_short_ratio": [1.0] * (3 * hours),
            "sum_taker_long_short_vol_ratio": [
                0.9 + 0.02 * ((h + 5 * k) % 11) for k, _ in enumerate(syms) for h in range(hours)
            ],
        }
    ).with_columns((pl.col("event_ns") + M).alias("available_ns"))
    spot = minutes.with_columns(
        pl.col(c) * (0.998 + 0.001 * (pl.col("event_ns") // H % 5)) for c in ("open", "high", "low", "close")
    )
    frame = assemble(
        decisions, syms, minutes, cfg, mark=mark, funding=funding, members=members, metrics=metrics, spot=spot
    )
    # real-data settlements (ADR-080 addendum): mark, else index, else last price of the settlement's minute
    return Panel(frame, settlement_prices(funding, mark, None, minutes), [("lake/x.parquet", 1)], cfg)


@pytest.fixture
def env(tmp_path: Path) -> Generator[tuple[Catalog, TrialLedger]]:
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    store = ResearchStore.open(tmp_path / "r.db")
    yield catalog, TrialLedger(store, env_id="ENV-T", code_sha="sha")
    store.close()
    catalog.close()


def _spec(**changes: object) -> StrategySpec:
    body = templates()["trend"].model_dump(mode="json")
    body.update({"universe": {"selector": "pit_top_liquidity", "n": 2, "rebalance": "1d"}})
    body.update(changes)
    return StrategySpec.model_validate(body)


COUNT_SQL = {
    "trial": "select count(*) from trial",
    "backtest_run": "select count(*) from backtest_run",
    "experiment": "select count(*) from experiment",
}


def _count(ledger: TrialLedger, table: str) -> int:
    return int(ledger.store.conn.execute(COUNT_SQL[table]).fetchone()[0])


def test_templates_pass_s0() -> None:
    assert {name: check(s) for name, s in all_templates().items()} == {name: [] for name in all_templates()}


@pytest.mark.parametrize("name", sorted(all_templates()))
def test_each_template_runs_through_the_full_pipeline_and_both_engines_agree(
    name: str, panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    catalog, ledger = env
    body = all_templates()[name].model_dump(mode="json")
    body["universe"] = {"selector": "pit_top_liquidity", "n": 2, "rebalance": "1d"}
    spec = StrategySpec.model_validate(body)
    ev = run_backtest(spec, panel, catalog, ledger, RunConfig(engine="event"))
    vec = run_backtest(spec, panel, catalog, ledger, RunConfig(engine="vector"))
    assert ev.result is not None and vec.result is not None
    np.testing.assert_allclose(ev.result.equity, vec.result.equity, rtol=1e-9, atol=1e-9)
    assert ev.status == vec.status
    runs = ledger.store.conn.execute("select pnl_daily from backtest_run order by trial_id").fetchall()
    np.testing.assert_allclose(unblob(runs[0][0]), unblob(runs[1][0]), rtol=1e-9, atol=1e-12)
    assert _count(ledger, "trial") == 2 == _count(ledger, "backtest_run")


def test_every_evaluation_is_one_trial_with_its_configuration(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    catalog, ledger = env
    out = run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine="event"))
    run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine="event"))  # a re-run is another trial
    assert _count(ledger, "trial") == 2 and _count(ledger, "backtest_run") == 2
    assert _count(ledger, "experiment") == 1  # same experiment key
    config = ledger.store.conn.execute("select config_json from experiment").fetchone()[0]
    assert '"lag_versions": {"binance.um.bulk.klines_1m": 1' in config and '"engine": "event"' in config
    assert set(out.metrics) >= {
        "total_return",
        "sr_daily",
        "max_drawdown",
        "costs",
        "funding",
        "worst_case_total_return",
    }
    assert isinstance(out.metrics["costs"], float) and out.metrics["costs"] > 0
    row = ledger.store.conn.execute("select fidelity, data_version, length(pnl_daily) > 0 from backtest_run").fetchone()
    assert row[0] == "L1" and len(row[1]) == 64 and row[2] == 1


def _with_millis(panel: Panel, ms: int) -> Panel:
    """The same settlements stamped like Binance calc_time: some milliseconds past the settlement minute."""
    raw = panel.funding.select("symbol", (pl.col("event_ns") + ms * 10**6).alias("event_ns"), "rate")
    funding = raw.rename({"rate": "last_funding_rate"})
    minutes = pl.concat([_minutes(s, k) for k, s in enumerate(["AAA", "BBB", "CCC"])])
    return Panel(panel.frame, settlement_prices(funding, minutes, None, minutes), panel.files, panel.config)


def test_settlements_with_milliseconds_are_paid_by_both_engines(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """F-027: a settlement at hh:00:00.007 pays exactly what the same settlement at hh:00:00.000 pays."""
    catalog, ledger = env
    stamped = _with_millis(panel, 7)
    for engine in ("event", "vector"):
        exact = run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine=engine))
        late = run_backtest(_spec(), stamped, catalog, ledger, RunConfig(engine=engine))
        assert exact.metrics["funding"] != 0.0
        assert late.metrics["funding"] == pytest.approx(exact.metrics["funding"], rel=1e-12)


def test_a_real_panel_with_marks_keys_the_funding_rule_and_a_synthetic_one_does_not(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """ADR-080: results before and after the settlement fix never share an experiment key; a panel without marks
    (the synthetic harness markets) keeps the key it always had."""
    catalog, _ = env
    _, real = experiment_config(_spec(), panel, catalog, RunConfig(engine="event"))
    raw = panel.funding.select("symbol", "event_ns", pl.col("rate").alias("last_funding_rate"))
    unmarked = Panel(panel.frame, settlements(raw, None), panel.files, panel.config)
    _, synthetic = experiment_config(_spec(), unmarked, catalog, RunConfig(engine="event"))
    assert real["funding_rule"] == 2
    assert "funding_rule" not in synthetic
    assert {k: v for k, v in real.items() if k != "funding_rule"} == synthetic


def test_a_v1_panel_keeps_its_experiment_key(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """c3reg e2: a panel of rule v1 (c1 / c2) or one without a rule (synthetic) has exactly the key it had."""
    from dataclasses import replace

    from quant_research.catalog.universe_load import PIT_RULE_V1

    catalog, _ = env
    assert panel.universe is None  # precondition: the fixture is built without a universe rule
    _, before = experiment_config(_spec(), panel, catalog, RunConfig(engine="event"))
    _, v1 = experiment_config(_spec(), replace(panel, universe=PIT_RULE_V1), catalog, RunConfig(engine="event"))
    # ADR-087: as a real panel it carries the tradable rule (results from before the rule are never reused)
    assert "universe" not in before and "tradable_rule" not in before
    assert "universe" not in v1 and v1 == {**before, "tradable_rule": 2}


def test_the_evaluation_rules_name_a_universe_other_than_v1(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """c3reg review: the absence ledger's rule version of a v2 campaign names the universe the way the v2 experiment
    key does, so v1 and v2 entries never stand for each other; v1 keeps the version written so far."""
    from dataclasses import replace

    from quant_research.catalog.universe_load import PIT_RULE_V2

    catalog, _ = env
    assert evaluation_rules() == evaluation_rules("v1") == f"funding_rule={FUNDING_RULE},tradable_rule=2"
    _, key = experiment_config(_spec(), replace(panel, universe=PIT_RULE_V2), catalog, RunConfig(engine="event"))
    assert evaluation_rules("v2") == f"funding_rule={FUNDING_RULE},tradable_rule=2,universe={key['universe']}"
    with pytest.raises(ValueError, match="universe"):
        evaluation_rules("v9")


def test_v1_and_v2_panels_of_the_same_setting_get_different_keys(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """c3reg e2: the same spec on the same files, window and symbols under rule v2 is another experiment (its member
    flags differ), so no v1 result is ever reused for a v2 campaign."""
    from dataclasses import replace

    from quant_research.catalog.universe_load import PIT_RULE_V1, PIT_RULE_V2

    catalog, _ = env
    h1, v1 = experiment_config(_spec(), replace(panel, universe=PIT_RULE_V1), catalog, RunConfig(engine="event"))
    h2, v2 = experiment_config(_spec(), replace(panel, universe=PIT_RULE_V2), catalog, RunConfig(engine="event"))
    assert h1 == h2 and v2["universe"] == "v2" and v1 != v2
    assert {k: v for k, v in v2.items() if k != "universe"} == v1
    with pytest.raises(ValueError, match="universe"):
        experiment_config(_spec(), replace(panel, universe="some.other.rule"), catalog, RunConfig(engine="event"))


def test_the_evaluation_rules_name_every_rule_value_of_a_real_panels_key(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """c3fix1: `evaluation_rules()` (the absence ledger's rule version) is built from the same values the experiment
    key of a real panel carries, so the two cannot drift apart."""
    from dataclasses import replace

    from quant_research.catalog.universe_load import PIT_RULE_V1

    catalog, _ = env
    real = replace(panel, universe=PIT_RULE_V1)  # a real panel names its universe rule (ADR-087 addendum 1)
    _, key = experiment_config(_spec(), real, catalog, RunConfig(engine="event"))
    rules = {k: v for k, v in key.items() if k.endswith("_rule")}
    assert rules == {"funding_rule": FUNDING_RULE, "tradable_rule": 2}
    assert evaluation_rules() == ",".join(f"{k}={v}" for k, v in sorted(rules.items()))


def test_a_run_records_settlements_in_and_applied(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """ADR-080 recurrence check: every run says how many settlements of its window reached the P&L."""
    catalog, ledger = env
    out = run_backtest(_spec(), _with_millis(panel, 7), catalog, ledger, RunConfig(engine="event"))
    n = out.metrics["funding_settlements_in"]
    assert isinstance(n, int) and n > 0
    assert out.metrics["funding_settlements_applied"] == n
    assert not any("funding_dropped" in str(f) for f in cast(list[object], out.metrics["flags"]))


def test_a_dropped_settlement_is_flagged_on_the_trial(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    catalog, ledger = env
    first = int(panel.funding["event_ns"].sort()[5])  # a settlement inside the window
    holed = Panel(
        panel.frame,
        panel.funding.with_columns(
            pl.when(pl.col("event_ns") == first).then(None).otherwise(pl.col("mark")).alias("mark"),
            pl.when(pl.col("event_ns") == first)
            .then(pl.lit("none"))
            .otherwise(pl.col("price_source"))
            .alias("price_source"),
        ),
        panel.files,
        panel.config,
    )
    out = run_backtest(_spec(), holed, catalog, ledger, RunConfig(engine="event"))
    n_in, applied = out.metrics["funding_settlements_in"], out.metrics["funding_settlements_applied"]
    assert isinstance(n_in, int) and isinstance(applied, int) and n_in - applied == 3  # one per symbol
    flags = [str(f) for f in cast(list[object], out.metrics["flags"])]
    assert any(f.startswith(f"funding_dropped: 3 of {n_in} settlements") for f in flags)
    assert not any("not_modelled" in f for f in flags)  # a dropped settlement is not a missing_data cause


def test_a_run_counts_its_settlements_by_price_source(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """ADR-080 addendum: the trial names how many settlements were priced by the mark, the index and the last price."""
    catalog, ledger = env
    events = panel.funding.sort("event_ns")
    by_index, by_last = int(events["event_ns"][6]), int(events["event_ns"][9])
    mixed = Panel(
        panel.frame,
        panel.funding.with_columns(
            pl.when(pl.col("event_ns") == by_index)
            .then(pl.lit("index"))
            .when(pl.col("event_ns") == by_last)
            .then(pl.lit("last"))
            .otherwise(pl.col("price_source"))
            .alias("price_source")
        ),
        panel.files,
        panel.config,
    )
    out = run_backtest(_spec(), mixed, catalog, ledger, RunConfig(engine="event"))
    m = out.metrics
    assert m["funding_price_index"] == 3 and m["funding_price_last"] == 3  # one row per symbol at each time
    assert m["funding_price_mark"] == cast(int, m["funding_settlements_applied"]) - 6
    assert not any("funding_dropped" in str(f) for f in cast(list[object], m["flags"]))


def test_a_real_panel_that_pays_no_settlement_is_flagged_with_the_cause(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """Review finding: a real panel whose settlement minutes have no mark, index or last price (a whole price
    lake missing) paid nothing and said nothing; it now keeps its key and is flagged."""
    catalog, ledger = env
    unpriced = Panel(
        panel.frame,
        panel.funding.with_columns(pl.lit(None, dtype=pl.Float64).alias("mark"), pl.lit("none").alias("price_source")),
        panel.files,
        panel.config,
    )
    out = run_backtest(_spec(), unpriced, catalog, ledger, RunConfig(engine="event"))
    n_in = out.metrics["funding_settlements_in"]
    assert isinstance(n_in, int) and n_in > 0 and out.metrics["funding_settlements_applied"] == 0
    flags = [str(f) for f in cast(list[object], out.metrics["flags"])]
    assert any(f.startswith(f"funding_dropped: all {n_in} settlements unpaid") for f in flags)
    _, key = experiment_config(_spec(), unpriced, catalog, RunConfig(engine="event"))
    assert key["funding_rule"] == 2


def test_a_panel_without_marks_gets_counts_but_no_new_flag(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """The synthetic harness markets (settlements without marks) keep their flags: their causes must not move."""
    catalog, ledger = env
    raw = panel.funding.select("symbol", "event_ns", pl.col("rate").alias("last_funding_rate"))
    unmarked = Panel(panel.frame, settlements(raw, None), panel.files, panel.config)
    out = run_backtest(_spec(), unmarked, catalog, ledger, RunConfig(engine="event"))
    assert out.metrics["funding_settlements_applied"] == 0
    assert out.metrics["flags"] == []
    assert not any(k.startswith("funding_price_") for k in out.metrics)  # no source counts on synthetic markets


def test_refusals_are_trials_with_reasons(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    catalog, ledger = env
    maker = run_backtest(
        _spec(execution={"style": "maker", "max_participation": 0.01}),
        panel,
        catalog,
        ledger,
        RunConfig(engine="event"),
    )
    l2 = run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine="event", fidelity="L2"))
    stateful = run_backtest(_spec(exit={"time_stop_bars": 24}), panel, catalog, ledger, RunConfig(engine="vector"))
    assert maker.status == l2.status == stateful.status == "rejected"
    assert maker.reason is not None and "paper-trading only" in maker.reason
    assert l2.reason is not None and "aggTrades" in l2.reason
    assert stateful.reason is not None and "path dependent" in stateful.reason
    statuses = [r[0] for r in ledger.store.conn.execute("select status from trial order by trial_id")]
    assert statuses == ["rejected"] * 3 and _count(ledger, "backtest_run") == 0


def test_short_holding_needs_l2_and_is_rejected_after_the_run_is_recorded(env: tuple[Catalog, TrialLedger]) -> None:
    """5m bars and a signal that flips every bar: positions last ~5 minutes -> L2 required (§9-5)."""
    catalog, ledger = env
    cfg = PanelConfig(5 * M)
    syms = ["AAA", "BBB"]
    minutes = pl.concat([_minutes(s, k) for k, s in enumerate(syms)]).filter(pl.col("event_ns") < T0 + 2 * 1_440 * M)
    frame = assemble(decision_grid(T0, T0 + (2 * 288 - 2) * 5 * M, cfg), syms, minutes, cfg)
    fast = Panel(frame, settlements(None, None), [], cfg)
    flip = _spec(
        timeframe="5m",
        features={},
        signal={"op": "delta", "args": [{"op": "close"}], "window": 1},
        entry={"long": {"op": "gt", "args": ["signal", 0.0]}, "short": {"op": "lt", "args": ["signal", 0.0]}},
        sizing={"method": "equal", "max_leverage": 1.0},
    )
    out = run_backtest(flip, fast, catalog, ledger, RunConfig(engine="event"))
    holding = out.metrics["avg_holding_hours"]
    assert isinstance(holding, float) and holding < 1.0
    assert out.status == "rejected" and out.reason is not None and "needs L2 fidelity" in out.reason
    assert _count(ledger, "backtest_run") == 1  # the evaluation happened and is recorded


def test_missing_funding_data_is_flagged_not_silently_ignored(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    catalog, ledger = env
    bare = Panel(panel.frame, panel.funding.clear(), panel.files, panel.config)
    out = run_backtest(_spec(), bare, catalog, ledger, RunConfig(engine="event"))
    flags = out.metrics["flags"]
    assert isinstance(flags, list) and any("funding_not_modelled" in str(f) for f in cast(list[object], flags))
    assert out.metrics["funding"] == 0.0


def test_a_spec_on_a_panel_of_another_timeframe_is_refused(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """v2.2 B5: specs now come in 1h / 4h / 1d; the metrics (holding hours, bars per year) use the spec's
    timeframe, so a spec on a panel of another timeframe would be silently mis-measured."""
    catalog, ledger = env
    out = run_backtest(_spec(timeframe="4h"), panel, catalog, ledger, RunConfig(engine="vector"))
    assert out.status == "rejected" and out.reason is not None and "timeframe" in out.reason


def test_the_rebalance_interval_and_band_reach_both_engines(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """v2.2 B5 (D5): a slower rebalance trades less; vector and event agree on it."""
    catalog, ledger = env
    fast = run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine="vector"))
    slow_exec = {"style": "taker", "max_participation": 0.01, "rebalance_bars": 24, "min_trade_weight": 0.02}
    slow = run_backtest(_spec(execution=slow_exec), panel, catalog, ledger, RunConfig(engine="vector"))
    slow_ev = run_backtest(_spec(execution=slow_exec), panel, catalog, ledger, RunConfig(engine="event"))
    assert fast.status == slow.status == slow_ev.status == "done"
    trades = (fast.metrics["trades"], slow.metrics["trades"])
    assert isinstance(trades[0], int) and isinstance(trades[1], int) and trades[1] < trades[0]
    assert slow.metrics["final_equity"] == pytest.approx(slow_ev.metrics["final_equity"], rel=1e-9)


def _sized(method: str, window: int = 24) -> StrategySpec:
    return _spec(sizing={"method": method, "target_ann_vol": 0.15, "max_leverage": 1.0, "vol_window": window})


def _targets(spec: StrategySpec, panel: Panel) -> tuple[np.ndarray, np.ndarray]:
    frame = select_top_liquidity(panel.frame, spec.universe.n)
    market, targets = prepare(spec, compile_spec(spec, frame), frame, panel.funding, fidelity="L1")
    return targets.weight, market.sigma_daily


def test_the_per_name_volatility_target_is_what_it_was(panel: Panel) -> None:
    """ADR-059 decision 4: specs of the earlier spaces keep their weights (min(target / sigma, leverage) / n)."""
    spec = _sized("vol_target")
    weight, sigma_daily = _targets(spec, panel)
    held = weight != 0
    assert held.any()  # precondition: the fixture trades
    expected = np.minimum(0.15 / (sigma_daily[held] * np.sqrt(365.0)), 1.0) / spec.universe.n
    np.testing.assert_allclose(np.abs(weight[held]), expected, rtol=1e-12)
    assert warmup_bars(spec) == max(24, warmup_bars(_sized("equal")))


def test_the_portfolio_volatility_target_respects_its_caps_and_both_engines_agree(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """ADR-059: the names with a signal share the target; the per-name cap and the gross cap hold on every bar."""
    catalog, ledger = env
    spec = _sized("portfolio_vol_target")
    weight, _sigma = _targets(spec, panel)
    held = weight != 0
    assert held.any()  # precondition: the fixture trades under the new sizing too
    assert float(np.abs(weight).max()) <= NAME_CAP + 1e-12
    assert float(np.abs(weight).sum(axis=1).max()) <= 1.0 + 1e-12
    first = int(np.argmax(held.any(axis=1)))
    assert first >= 24 + 5  # the volatility window, then the minimum bars of the correlation estimate
    # what S0 asks for: vol_window + max(5, vol_window // 4), when that is longer than the signal's windows (96)
    assert warmup_bars(_sized("portfolio_vol_target", 120)) == 150 and warmup_bars(_sized("vol_target", 120)) == 120
    assert warmup_bars(spec) == 96
    ev = run_backtest(spec, panel, catalog, ledger, RunConfig(engine="event"))
    vec = run_backtest(spec, panel, catalog, ledger, RunConfig(engine="vector"))
    assert ev.status == vec.status == "done" and ev.result is not None and vec.result is not None
    np.testing.assert_allclose(ev.result.equity, vec.result.equity, rtol=1e-9, atol=1e-9)
    assert ev.metrics["gross_exposure"] == pytest.approx(vec.metrics["gross_exposure"], rel=1e-9)


def test_the_warmup_check_tool_feeds_the_correlation_what_prepare_feeds_it(
    panel: Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """c3reg step g (review finding 2): tools/check_portfolio_warmup.py rebuilds the standardised returns and the
    member matrix itself; they must be exactly what `market.prepare` hands `mean_pairwise_correlation`, and a bar
    without a correlation must be one where prepare gives every name weight 0."""
    import runpy
    from pathlib import Path

    from quant_research.backtest import market

    tool = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "check_portfolio_warmup.py"))
    seen: list[tuple[np.ndarray, np.ndarray, int]] = []
    real = market.mean_pairwise_correlation

    def spy(x: np.ndarray, member: np.ndarray, window: int) -> np.ndarray:
        seen.append((x.copy(), member.copy(), window))
        return real(x, member, window)

    monkeypatch.setattr(market, "mean_pairwise_correlation", spy)
    spec = _sized("portfolio_vol_target")
    frame = select_top_liquidity(panel.frame, spec.universe.n)
    weight, _sigma = _targets(spec, panel)
    assert len(seen) == 1 and seen[0][2] == 24  # precondition: prepare used the portfolio path once
    standardised = cast(Callable[[pl.DataFrame, int], tuple[list[int], np.ndarray, np.ndarray]], tool["standardised"])
    decisions, x, member = standardised(frame, 24)
    np.testing.assert_allclose(x, seen[0][0], rtol=0, atol=0, equal_nan=True)
    assert np.array_equal(member, seen[0][1]) and len(decisions) == weight.shape[0]
    rho = real(x, member, 24)
    no_rho = ~np.isfinite(rho)
    assert no_rho.any() and (~no_rho).any()  # precondition: both kinds of bars exist
    assert not np.abs(weight[no_rho]).any()  # no correlation: weight 0 on every name, whatever the signal


def test_the_portfolio_volatility_target_never_reads_a_later_bar(panel: Panel) -> None:
    """The weight at decision t is fixed by the bars up to t: cutting the panel after t leaves it as it was."""
    spec = _sized("portfolio_vol_target")
    full, _ = _targets(spec, panel)
    cut_ns = sorted(set(panel.frame["decision_ns"].to_list()))[300]
    short = Panel(panel.frame.filter(pl.col("decision_ns") <= cut_ns), panel.funding, panel.files, panel.config)
    part, _ = _targets(spec, short)
    assert (part != 0).any()  # precondition: there are weights before the cut
    np.testing.assert_allclose(part, full[: part.shape[0]], rtol=1e-12, atol=1e-15)


def test_a_gated_spec_is_rejected_when_the_panel_lacks_the_reference_asset(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """v2.5 P15: without the reference asset the gate is never open, so the run would silently hold nothing;
    it is rejected instead, and recorded."""
    from quant_research.strategy.compile import REFERENCE_SYMBOL
    from quant_research.strategy.space import REGIME_SPACES, Point, build_point

    catalog, ledger = env
    assert REFERENCE_SYMBOL not in set(panel.frame["symbol"].to_list())  # precondition
    space = REGIME_SPACES["momentum~regime@1h/v3"]
    params = {a.name: a.values()[0] for a in space.params}
    struct = {a.name: a.choices[0] for a in space.struct} | {"regime_gate": "trend_up", "smooth": 0}
    spec = build_point(space, Point.of(space.family, params, struct))
    out = run_backtest(spec, panel, catalog, ledger, RunConfig(engine="event"))
    assert out.status == "rejected"
    assert out.reason is not None and "reference" in out.reason


def test_a_run_records_its_residual_sr_beta_and_residual_daily_series(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """ADR-057 (T1-3): beside the raw daily SR, every run keeps the residual against the equal-weight market of
    its universe (one beta over the span) and the residual daily series the pooled residual SR is built from."""
    from quant_research.search.residual import residual_series, sr_of

    catalog, ledger = env
    out = run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine="event"))
    assert out.status == "done"
    row = ledger.store.conn.execute(
        "select pnl_daily, resid_daily from backtest_run where trial_id = ?", (out.trial_id,)
    ).fetchone()
    raw, resid = unblob(bytes(row[0])), unblob(bytes(row[1]))
    assert len(resid) == len(raw) == out.metrics["days"]
    beta = out.metrics["beta"]
    assert isinstance(beta, float)
    assert beta != 0.0  # a trend book on a moving 3-symbol market has some market exposure
    implied_market = (raw - resid) / beta  # e = r - beta b, so b is recovered and must give the same beta back
    assert residual_series(raw, implied_market)[1] == pytest.approx(beta)
    assert out.metrics["sr_residual_daily"] == pytest.approx(sr_of(resid))
    assert out.metrics["sr_residual_daily"] != out.metrics["sr_daily"]


def test_prepare_fills_the_calibrated_arrays_only_when_a_table_is_given(panel: Panel) -> None:
    """D4-1: without a table the market is what it was (no arrays); with one, each decision and symbol gets the
    table's lookup and each symbol its impact k."""
    from quant_research.backtest.cost_calibration import CostCalibration

    spec = _spec()
    frame = select_top_liquidity(panel.frame, spec.universe.n)
    plain, _ = prepare(spec, compile_spec(spec, frame), frame, panel.funding, fidelity="L1")
    assert plain.half_spread is None and plain.impact_k is None
    first = plain.symbols[0]
    table = CostCalibration(
        symbol_level={first: 0.0002},
        cells={},
        vol_edges={},
        adv_edges=(),
        adv_levels=(),
        impact_k={first: 0.5},
    )
    cal, _ = prepare(spec, compile_spec(spec, frame), frame, panel.funding, fidelity="L1", calibration=table)
    assert cal.half_spread is not None and cal.impact_k is not None
    assert cal.half_spread.shape == plain.price.shape
    assert np.all(cal.half_spread[:, 0] == 0.0002) and np.all(np.isnan(cal.half_spread[:, 1:]))
    assert cal.impact_k[0] == 0.5 and np.all(np.isnan(cal.impact_k[1:]))
    np.testing.assert_array_equal(cal.price, plain.price)  # nothing else changes


def _table_for(panel: Panel) -> CostCalibration:
    syms = sorted(set(panel.frame["symbol"].to_list()))
    return CostCalibration({s: 0.002 for s in syms}, {}, {}, (), ())  # 20 bp: far above the 3 bp prior


def test_a_calibration_id_and_its_table_must_come_together(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """D4-1: the key holds the id, the market uses the table; one without the other, or a table whose id is not
    the cost's, is refused before any trial is recorded."""
    catalog, ledger = env
    table = _table_for(panel)
    bad = [
        RunConfig(engine="vector", cost=CostModel(calibration=table.version_id)),
        RunConfig(engine="vector", calibration_table=table),
        RunConfig(engine="vector", cost=CostModel(calibration="cost-cal-v1:000000000000"), calibration_table=table),
    ]
    for cfg in bad:
        with pytest.raises(ValueError, match="calibration"):
            run_backtest(_spec(), panel, catalog, ledger, cfg)
    assert ledger.store.conn.execute("select count(*) from trial").fetchone()[0] == 0


def test_a_calibrated_run_costs_more_here_and_gets_its_own_experiment_key(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    catalog, ledger = env
    table = _table_for(panel)
    plain = run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine="vector"))
    cfg = RunConfig(engine="vector", cost=CostModel(calibration=table.version_id), calibration_table=table)
    cal = run_backtest(_spec(), panel, catalog, ledger, cfg)
    assert plain.status == cal.status == "done"
    costs = (plain.metrics["costs"], cal.metrics["costs"])
    assert isinstance(costs[0], float) and isinstance(costs[1], float) and costs[1] > costs[0]
    keys = ledger.store.conn.execute("select count(distinct experiment_key) from trial").fetchone()[0]
    assert keys == 2


# ---- fimpl (ADR-084 addendum 2026-12-27): the funding-omission switch of a harness defect arm


def _harness_like(panel: Panel) -> Panel:
    """The fixture's settlements without their price source: priced, but not real data (as a settled harness market)."""
    return Panel(panel.frame, panel.funding.drop("price_source"), panel.files, panel.config)


def test_the_funding_omission_switch_pays_nothing_and_says_so(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """Both engines: the settlements are counted in, none is paid, and the trial carries its own flag (never the
    "not_modelled" wording, which makes a missing-data cause)."""
    catalog, ledger = env
    market = _harness_like(panel)
    for engine in ("event", "vector"):
        paid = run_backtest(_spec(), market, catalog, ledger, RunConfig(engine=engine))
        omitted = run_backtest(_spec(), market, catalog, ledger, RunConfig(engine=engine, funding="omit"))
        assert paid.status == omitted.status == "done"
        assert paid.metrics["funding"] != 0.0 and omitted.metrics["funding"] == 0.0
        n = paid.metrics["funding_settlements_in"]
        assert isinstance(n, int) and n > 0 and paid.metrics["funding_settlements_applied"] == n
        assert omitted.metrics["funding_settlements_in"] == n
        assert omitted.metrics["funding_settlements_applied"] == 0
        assert omitted.metrics["trades"] == paid.metrics["trades"]
        flags = [str(f) for f in cast(list[object], omitted.metrics["flags"])]
        assert sum(f.startswith("funding_omitted:") for f in flags) == 1
        assert not any("not_modelled" in f or "funding_dropped" in f for f in flags)
        assert not any("funding_omitted" in str(f) for f in cast(list[object], paid.metrics["flags"]))


def test_the_funding_mode_is_in_the_experiment_key_only_when_omitted(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    catalog, _ = env
    market = _harness_like(panel)
    _, before = experiment_config(_spec(), market, catalog, RunConfig(engine="event"))
    _, named = experiment_config(_spec(), market, catalog, RunConfig(engine="event", funding="settle"))
    _, omitted = experiment_config(_spec(), market, catalog, RunConfig(engine="event", funding="omit"))
    assert "funding" not in before and named == before  # the default keeps every key it had
    assert omitted == {**before, "funding": "omit"}


def test_the_funding_omission_is_refused_on_real_settlements_before_any_trial(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """The omission is a harness arm's defect: a panel whose settlements name their price source is real data."""
    catalog, ledger = env
    assert "price_source" in panel.funding.columns
    before = _count(ledger, "trial")
    with pytest.raises(ValueError, match="never runs on real settlements"):
        run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine="event", funding="omit"))
    with pytest.raises(ValueError, match="'settle' or 'omit'"):
        run_backtest(_spec(), panel, catalog, ledger, RunConfig(engine="event", funding=cast(FundingMode, "skip")))
    assert _count(ledger, "trial") == before


# --- ADR-087 (btfix): the tradable rule of real panels ---------------------------------------------------------------


def _dead_from_a_held_bar(panel: Panel, symbol: str) -> tuple[Panel, int]:
    """The panel with `symbol` trading nothing (zero volume, price fixed) from a bar on which the spec holds it under
    the old rule, so a forced exit must follow; returns that bar's index too."""
    spec = _spec()
    frame = select_top_liquidity(panel.frame, spec.universe.n)
    market, targets = prepare(spec, compile_spec(spec, frame), frame, panel.funding, fidelity="L1")
    i = market.symbols.index(symbol)
    held = np.nonzero(targets.weight[:, i])[0]
    assert len(held) > 0  # precondition: the spec holds the symbol at some bar
    t = int(held[len(held) // 2])
    cut = int(market.decisions[t]) + 1  # dead from the NEXT decision on: the position is open when the bar dies
    last = panel.frame.filter((pl.col("symbol") == symbol) & (pl.col("decision_ns") < cut)).sort("decision_ns").tail(1)
    fixed = float(last["close"][0])
    dying = (pl.col("symbol") == symbol) & (pl.col("decision_ns") >= cut)
    prices = [
        c for c in panel.frame.columns if c in ("open", "high", "low", "close", "exec_open", "exec_high", "exec_low")
    ]
    frame2 = panel.frame.with_columns(
        pl.when(dying).then(0.0).otherwise(pl.col("quote_volume")).alias("quote_volume"),
        *[pl.when(dying).then(fixed).otherwise(pl.col(c)).alias(c) for c in prices],
    )
    return Panel(frame2, panel.funding, panel.files, panel.config), t


def test_a_real_panel_keys_the_tradable_rule_and_a_panel_without_a_universe_does_not(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """ADR-087 decision 5: results before and after the rule never share an experiment key; a panel that names no
    universe rule (every synthetic market) keeps the key it had."""
    from dataclasses import replace

    from quant_research.backtest.run import TRADABLE_RULE, real_panel
    from quant_research.catalog.universe_load import PIT_RULE_V1, PIT_RULE_V2

    catalog, _ = env
    assert TRADABLE_RULE == 2
    assert not real_panel(panel)
    _, plain = experiment_config(_spec(), panel, catalog, RunConfig(engine="event"))
    assert "tradable_rule" not in plain
    for rule in (PIT_RULE_V1, PIT_RULE_V2):
        marked = replace(panel, universe=rule)
        assert real_panel(marked)
        _, key = experiment_config(_spec(), marked, catalog, RunConfig(engine="event"))
        assert key["tradable_rule"] == 2
        assert {k: v for k, v in key.items() if k not in ("tradable_rule", "universe")} == plain
    assert evaluation_rules() == f"funding_rule={FUNDING_RULE},tradable_rule={TRADABLE_RULE}"


@pytest.mark.parametrize("engine", ["event", "vector"])
def test_a_real_panel_closes_a_position_on_a_dead_bar_and_records_it(
    engine: str, panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    from dataclasses import replace

    from quant_research.catalog.universe_load import PIT_RULE_V2

    catalog, ledger = env
    dying, _ = _dead_from_a_held_bar(panel, "CCC")
    config = RunConfig(engine="event" if engine == "event" else "vector")
    old = run_backtest(_spec(), dying, catalog, ledger, config)  # no universe: the rule before ADR-087
    new = run_backtest(_spec(), replace(dying, universe=PIT_RULE_V2), catalog, ledger, config)
    assert "forced_exits" not in old.metrics  # a panel outside the rule records nothing new
    assert new.metrics["forced_exits"] == 1
    assert new.metrics != old.metrics


def test_both_engines_agree_on_a_real_panel_with_a_dead_bar(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    from dataclasses import replace

    from quant_research.catalog.universe_load import PIT_RULE_V2

    catalog, ledger = env
    dying = replace(_dead_from_a_held_bar(panel, "CCC")[0], universe=PIT_RULE_V2)
    ev = run_backtest(_spec(), dying, catalog, ledger, RunConfig(engine="event"))
    vec = run_backtest(_spec(), dying, catalog, ledger, RunConfig(engine="vector"))
    assert ev.metrics["forced_exits"] == vec.metrics["forced_exits"] == 1
    assert vec.metrics["final_equity"] == pytest.approx(ev.metrics["final_equity"], rel=1e-9)


def test_a_combination_on_a_real_panel_records_the_forced_exits_of_all_its_ingredients(
    panel: Panel, env: tuple[Catalog, TrialLedger]
) -> None:
    """ADR-087 decision 2 (review): a combined run sums its ingredients' forced exits, as it sums their settlements."""
    from dataclasses import replace

    from quant_research.catalog.universe_load import PIT_RULE_V2
    from quant_research.strategy.spec import Combiner, combination

    catalog, ledger = env
    dying, _ = _dead_from_a_held_bar(panel, "CCC")
    real = replace(dying, universe=PIT_RULE_V2)
    a = _spec()
    b = _spec(execution={**a.model_dump(mode="json")["execution"], "min_trade_weight": 0.01})
    assert a != b
    config = RunConfig(engine="event")
    single = [run_backtest(s, real, catalog, ledger, config) for s in (a, b)]
    each = [cast("int", o.metrics["forced_exits"]) for o in single]
    assert all(e >= 1 for e in each)  # precondition: EVERY ingredient is closed there, so a sum differs from a max
    combo = combination((a, b), Combiner(kind="equal"))
    assert run_backtest(combo, real, catalog, ledger, config).metrics["forced_exits"] == sum(each)
    assert "forced_exits" not in run_backtest(combo, dying, catalog, ledger, config).metrics


def test_v3_has_its_own_experiment_key_and_rule_version(panel: Panel, env: tuple[Catalog, TrialLedger]) -> None:
    """univ3: a v3 panel is a real panel with its own `universe` in the key; v1 and v2 keys are what they were."""
    from dataclasses import replace

    from quant_research.backtest.run import real_panel
    from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3

    catalog, _ = env
    _, v2 = experiment_config(_spec(), replace(panel, universe=PIT_RULE_V2), catalog, RunConfig(engine="event"))
    _, v3 = experiment_config(_spec(), replace(panel, universe=PIT_RULE_V3), catalog, RunConfig(engine="event"))
    assert v2["universe"] == "v2" and v3 == {**v2, "universe": "v3"}
    assert real_panel(replace(panel, universe=PIT_RULE_V3))
    assert evaluation_rules("v3") == f"funding_rule={FUNDING_RULE},tradable_rule=2,universe=v3"
    assert evaluation_rules("v2") == f"funding_rule={FUNDING_RULE},tradable_rule=2,universe=v2"
