"""powerplan P4b-3 step 2 (ADR-084, the "cost underestimate" defect): `ArmSpec.cost_defect` "under". The campaign's
stages and S1 cost with the harness table scaled by `cost_scale` (a new table id); the validator's judgment keeps the
harness table with the prior floor. Every arm of before keeps its settings (and so every digest that hashes them)."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.cost_calibration import CostCalibration, scaled
from quant_research.backtest.costs import CostModel
from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.backtest.run import run_backtest
from quant_research.search.campaign_runner import s1_round_trips, stage_config
from quant_research.validator import paired_harness as ph
from quant_research.validator.null_pipeline import validator_run_config
from quant_research.validator.paired_harness import (
    SMALL_HOLDOUT,
    SMALL_SHAPES,
    ArmRead,
    ArmSpec,
    Harness,
    Inputs,
    Session,
    judge,
    run_arm,
    seed_of,
)

NAMES = [f"G{k}USDT" for k in range(4)]
ARM_A = ArmSpec("a", "funnel", "raw", "calibrated")
ARM_C = ArmSpec("c", "funnel", "residual", "calibrated")
ARM_P = ArmSpec("p", "funnel", "residual", "prior")
UNDER = ArmSpec("u", "funnel", "residual", "calibrated", cost_defect="under")


def _inputs(table: CostCalibration | None) -> Inputs:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/defect-arm.parquet", 1)], cfg)
    setup: dict[str, Any] = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": 0.02, "slow_reversion:4": 0.2},
    }
    return Inputs(base, setup, table)


def _table() -> CostCalibration:
    """5 bp half spreads (above the 3 bp prior) and impact k 2: the scaled table falls below both priors."""
    return CostCalibration(dict.fromkeys(NAMES, 0.0005), {}, {}, (), (), impact_k=dict.fromkeys(NAMES, 2.0))


def _harness(work: Path, table: CostCalibration | None = None) -> Harness:
    return Harness(_inputs(table), work, shapes=SMALL_SHAPES, holdout_days=SMALL_HOLDOUT)


# ---- settings: the arms of before are unchanged


def test_the_arms_of_before_keep_their_settings_and_have_no_cost_defect() -> None:
    for arm in (ARM_A, ARM_C, ARM_P):
        assert arm.cost_defect is None and arm.cost_scale == 0.25
        assert set(arm.settings()) == {"selection_rule", "selection_sr", "cost"}
        assert arm.extra_settings() == {}
    wide = ArmSpec("w", "funnel", "raw", "calibrated", cross_span="evaluation", cross_defect="own_span")
    assert wide.settings() == ARM_A.settings() | {"cross_span": "evaluation", "cross_defect": "own_span"}


def test_a_cost_defect_arm_names_the_defect_and_its_scale_in_its_settings_only() -> None:
    assert UNDER.settings() == ARM_C.settings() | {"cost_defect": "under", "cost_scale": 0.25}
    assert UNDER.extra_settings() == {"cost_defect": "under", "cost_scale": 0.25}
    half = ArmSpec("h", "funnel", "residual", "calibrated", cost_defect="under", cost_scale=0.5)
    assert half.settings()["cost_scale"] == 0.5
    # the campaign never sees the defect: it gets the calibrated arm's campaign and only another table
    assert ph.campaign_config(UNDER, 7) == ph.campaign_config(ARM_C, 7)


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"cost": "prior", "cost_defect": "under"}, "cost_defect"),  # a prior arm has no table to scale
        ({"cost_defect": "over"}, "cost_defect"),
        ({"cost_defect": "under", "cost_scale": 0.0}, "cost_scale"),
        ({"cost_defect": "under", "cost_scale": 1.0}, "cost_scale"),
        ({"cost_defect": "under", "cost_scale": 1.5}, "cost_scale"),
        ({"cost_defect": "under", "cost_scale": -0.25}, "cost_scale"),
        ({"cost_defect": "under", "cost_scale": math.nan}, "cost_scale"),
        ({"cost_scale": 0.5}, "cost_scale"),  # a scale without the defect would be a silent no-op
    ],
)
def test_invalid_cost_defect_fields_are_refused(kw: dict[str, Any], match: str) -> None:
    fields: dict[str, Any] = {"cost": "calibrated"} | kw
    cost = fields.pop("cost")
    with pytest.raises(ValueError, match=match):
        ArmSpec("x", "funnel", "residual", cost, **fields)


# ---- the research table and S1


def test_the_defect_arm_s_research_table_is_the_harness_table_scaled_with_a_new_id(tmp_path: Path) -> None:
    table = _table()
    h = _harness(tmp_path / "w", table)
    assert ARM_C.table(h) is table and ARM_P.table(h) is None  # the arms of before
    research = UNDER.table(h)
    assert research is not None and research == scaled(table, 0.25)
    assert research.version_id != table.version_id
    assert dict(research.symbol_level) == dict.fromkeys(NAMES, 0.25 * 0.0005)
    assert dict(research.impact_k) == dict.fromkeys(NAMES, 0.25 * 2.0)
    assert h.table is table  # the validator's side keeps the harness table


def test_the_defect_arm_lowers_s1_s_round_trip(tmp_path: Path) -> None:
    table = _table()
    h = _harness(tmp_path / "w", table)
    research = cast(CostCalibration, UNDER.table(h))
    low, full = s1_round_trips(research), s1_round_trips(table)
    assert set(low) == set(full) == set(NAMES)
    fee = CostModel().fee
    for s in NAMES:
        assert low[s] < full[s]
        assert low[s] == pytest.approx(2.0 * (fee + 0.25 * 0.0005))  # the fee is not in the table: it stays


def test_a_defect_arm_on_a_harness_without_a_table_is_refused(tmp_path: Path) -> None:
    h = _harness(tmp_path / "w")
    assert ARM_C.table(h) is None  # a calibrated arm of before runs on the priors there
    with pytest.raises(ValueError, match="table"):
        UNDER.table(h)


def test_one_trade_costs_less_on_the_research_side_than_at_the_validator(tmp_path: Path) -> None:
    """The same trade (symbol, time, volatility, ADV, notional): the campaign's stage cost under the scaled table
    is below the validator's max(calibrated, prior) cost of the harness table."""
    table = _table()
    h = _harness(tmp_path / "w", table)
    research = cast(CostCalibration, UNDER.table(h))
    ts, sigma, adv, notional = T0, 0.04, 2.0e7, 1.0e5
    research_cost = stage_config("event", 1, research).cost
    validator_cost = validator_run_config(1, table).cost
    assert research_cost.calibration == research.version_id and not research_cost.prior_floor
    assert validator_cost.calibration == table.version_id and validator_cost.prior_floor

    def rate(cost: CostModel, t: CostCalibration) -> float:
        return cost.rate(
            notional,
            sigma,
            adv,
            half_spread=t.lookup("G0USDT", ts, sigma_daily=sigma, adv=adv),
            impact_k=t.impact_k.get("G0USDT"),
        )

    assert rate(research_cost, research) < rate(validator_cost, table)
    assert rate(research_cost, research) < rate(stage_config("event", 1, table).cost, table)


# ---- one batch: the campaign gets the scaled table, the judgment the harness table


def _cost_of(ses: Session, read: ArmRead) -> Mapping[str, object]:
    rows = ses.store.conn.execute(
        "select b.cost_json from backtest_run b join trial t on t.trial_id = b.trial_id where t.stage in ('S2', 'S3')"
    ).fetchall()
    return {"costs": [cast(dict[str, Any], json.loads(str(r[0]))) for r in rows], "fold": read.fold}


def test_a_defect_batch_costs_its_stages_with_the_scaled_table_and_is_judged_with_the_harness_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _table()
    h = _harness(tmp_path / "w", table)
    campaigns: list[tuple[object, object]] = []
    judged: list[object] = []
    run_campaign = ph.run_campaign
    holdout_evaluation = ph.holdout_evaluation

    def spy_campaign(*args: Any, **kwargs: Any) -> Any:
        campaigns.append((kwargs["calibration"], kwargs["s1_calibrated"]))
        return run_campaign(*args, **kwargs)

    def spy_holdout(*args: Any, **kwargs: Any) -> Any:
        judged.append(kwargs["calibration"])
        return holdout_evaluation(*args, **kwargs)

    monkeypatch.setattr(ph, "run_campaign", spy_campaign)
    monkeypatch.setattr(ph, "holdout_evaluation", spy_holdout)
    seed = seed_of(9, "signal", "cross", 0)
    strength = h.strengths["cross:4"]
    m = h.markets("cross", strength, seed)
    read = run_arm(h, m, "low_vol", UNDER, seed + 3, _cost_of)
    research = scaled(table, 0.25)
    assert campaigns == [(research, True)]
    costs = cast(list[dict[str, Any]], read.recorded["costs"])
    assert costs and all(c.get("calibration") == research.version_id for c in costs)
    assert all(not c.get("prior_floor") for c in costs)
    assert read.settings == {"cost_defect": "under", "cost_scale": 0.25}
    assert read.spec is not None  # precondition: the batch reached its S3
    verdict = judge(h, read, "cross", strength, seed)
    assert judged == [table] and isinstance(verdict["passed"], bool)


def test_the_research_side_cost_of_a_batch_s_spec_is_below_the_validator_s(tmp_path: Path) -> None:
    """One batch's S3 spec on its own confirmation split: the total cost under the defect arm's stage config is
    below the total cost under the validator's run config (the same trades, a lower rate)."""
    table = _table()
    h = _harness(tmp_path / "w", table)
    seed = seed_of(9, "signal", "cross", 0)
    m = h.markets("cross", h.strengths["cross:4"], seed)
    read = run_arm(h, m, "low_vol", UNDER, seed + 3)
    assert read.spec is not None
    panel = m.panels[ph.OWN_WINDOW][1]
    with h.session() as ses:
        low = run_backtest(read.spec, panel, ses.cat, ses.ledger, stage_config("event", 1, UNDER.table(h)), stage="S3")
        val = run_backtest(read.spec, panel, ses.cat, ses.ledger, validator_run_config(1, table), stage="S3")
    assert low.status == val.status == "done"
    assert low.metrics["trades"] == val.metrics["trades"] and cast(int, low.metrics["trades"]) > 0
    assert 0 < cast(float, low.metrics["costs"]) < cast(float, val.metrics["costs"])
