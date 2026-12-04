"""T1 design §F.2-5 / §F.3 (memo 3 of task t1d4): the precise calibration set M2 runs (344 batches) and the three
planted defects the harness must catch (lookahead -> lag stress, overfit -> not validated, short holdout ->
insufficient). Whether the funnel catches them is what M1-0 / M2 measure; here the plantings themselves."""

from __future__ import annotations

from typing import cast

import polars as pl
import pytest
from search_fixtures import DAYS, NAMES, T0, H, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.brain import calibration_set as cs
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.validator import funnel_power as fp
from quant_research.validator.null_pipeline import leak_next_bar


def test_the_precise_set_is_344_batches_with_every_defect_and_z_2_3() -> None:
    s = cs.PRECISE_SET
    assert s.version == "cs-1-precise"
    assert sum(c.reps for c in s.cases) == 344
    assert {c.defect.id for c in s.cases if c.defect is not None} == {"lookahead", "overfit", "short_holdout"}
    planted_z = {(c.alpha, c.z) for c in s.cases if c.kind == "planted"}
    assert {("slow_reversion", 2.0), ("slow_reversion", 3.0), ("cross", 2.0), ("cross", 3.0)} <= planted_z
    assert any(c.kind == "null" for c in s.cases)
    for c in s.cases:  # the expressible family of each planted alpha, as in the proposal
        if c.alpha != "none":
            assert fp.PAIRS[c.alpha][0] == c.family, c


@pytest.mark.parametrize(
    ("defect", "plan"),
    [
        (None, fp.DefectPlan()),
        ("lookahead", fp.DefectPlan(leak=True)),
        ("overfit", fp.DefectPlan(research_alpha="slow_reversion")),
        ("short_holdout", fp.DefectPlan(holdout_days=599)),
    ],
)
def test_each_defect_has_its_market_plan(defect: str | None, plan: fp.DefectPlan) -> None:
    assert fp.defect_plan(defect) == plan


def test_an_unknown_defect_is_refused() -> None:
    with pytest.raises(ValueError, match="defect"):
        fp.defect_plan("typo")


def test_the_short_holdout_is_below_the_validators_minimum() -> None:
    from quant_research.validator.verdict import DecisionRule

    assert fp.defect_plan("short_holdout").holdout_days < DecisionRule().min_holdout_days


def _panel() -> Panel:
    cfg = PanelConfig(H)
    frame = assemble(decision_grid(T0, T0 + (DAYS * 24 - 2) * H, cfg), NAMES, walk_klines(NAMES, DAYS, drift=0.0), cfg)
    return Panel(frame, settlements(None, None), [("lake/rw.parquet", 1)], cfg)


def test_the_leak_shows_each_decision_the_next_bar_and_keeps_execution() -> None:
    panel = _panel()
    leaked = leak_next_bar(panel)
    for sym in NAMES:
        before = panel.frame.filter(pl.col("symbol") == sym).sort("decision_ns")
        after = leaked.frame.filter(pl.col("symbol") == sym).sort("decision_ns")
        assert after["close"].to_list()[:-1] == before["close"].to_list()[1:]  # one bar ahead
        assert after["exec_open"].to_list() == before["exec_open"].to_list()  # fills unchanged
    assert leaked.files != panel.files and leaked.files[0][0].endswith(":leak")


def test_the_lookahead_case_is_a_null_market_read_by_a_family_that_bets_with_the_leak() -> None:
    """Review of the defects, finding 1: a volatility rank cannot use a one-bar price leak; a family that reads
    the last returns' direction can, and on a null market the leak is its only edge (the lag stress removes it)."""
    for s in (cs.PRECISE_SET, cs.PROPOSED_SET):
        case = next(c for c in s.cases if c.defect is not None and c.defect.id == "lookahead")
        assert (case.alpha, case.z, case.family) == ("none", 0.0, "momentum")


def test_the_overfit_alpha_is_one_its_family_expresses_and_only_the_research_markets_carry_it() -> None:
    """Review of the defects, finding 2: mean_reversion expresses slow_reversion, not cross."""
    s = cs.PRECISE_SET
    case = next(c for c in s.cases if c.defect is not None and c.defect.id == "overfit")
    plan = fp.defect_plan("overfit")
    assert plan.research_alpha == "slow_reversion" and fp.PAIRS["slow_reversion"][0] == case.family
    strengths = {"slow_reversion:6": 0.4}
    assert fp.market_alpha(case.alpha, 0.0, plan, strengths, research=True) == ("slow_reversion", 0.4)
    assert fp.market_alpha(case.alpha, 0.0, plan, strengths, research=False) == ("none", 0.0)  # the holdout
    plain = fp.defect_plan(None)
    assert fp.market_alpha("cross", 0.2, plain, strengths, research=True) == ("cross", 0.2)


def test_the_leak_pays_a_momentum_book_at_latency_0_and_not_once_the_fill_is_a_bar_later(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    """Review of the defects (second pass): the lookahead case must be a family that bets WITH the leaked move
    (momentum ranks winners long; xs_reversal is contrarian and loses on it). On a null market the leak is its
    only edge: positive with the fill at latency 0, gone when the fill moves a bar later (the lag stress)."""
    from quant_research.backtest.run import RunConfig, run_backtest
    from quant_research.strategy.space import Point, build_point, space_of
    from quant_research.validator.null_pipeline import SyntheticSpec, synthetic_panel

    catalog, ledger = env
    space = space_of("momentum@1h/v5")
    params = {a.name: a.values()[0] for a in space.params} | {"lookback": 24.0, "quantile": 0.6}
    struct = {a.name: a.choices[0] for a in space.struct} | {
        "smooth": 0,
        "sizing": "equal_capped",
        "time_stop": 0,
        "rebalance": 1,
    }
    point = Point.of(space.family, params, struct)
    spec = build_point(space, point)

    def sr(latency_ns: int, *, leak: bool) -> float:
        market = synthetic_panel(panels[0], SyntheticSpec(block_len=24), seed=3, latency_ns=latency_ns)
        whole = Panel(market.frame, market.funding, market.files, market.config)  # no warm-up boundary here
        out = run_backtest(spec, leak_next_bar(whole) if leak else whole, catalog, ledger, RunConfig(engine="event"))
        return float(cast(float, out.metrics["sr_daily"]))

    plain, leaked, lagged = sr(0, leak=False), sr(0, leak=True), sr(H, leak=True)
    # measured 2026-12-04: plain -0.84, leaked -0.04, lagged -0.87 (hourly rebalancing pays heavy costs; the
    # leak's edge is the difference, about +0.8 daily SR, and one bar of lag takes all of it back)
    assert leaked - plain > 0.5
    assert lagged < leaked - 0.5
