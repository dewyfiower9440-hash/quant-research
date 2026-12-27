"""fimpl (ADR-084 addendum 2026-12-27, the funding-omission defect): `ArmSpec.funding_defect` "omit" on a harness
whose markets settle funding coupled to the planted tilt. The campaign's S2, own S3 and cross S3 pay no settlement;
the validator's judgment pays them. Every arm and harness of before keeps its settings and its markets."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.backtest.run import run_backtest
from quant_research.search.campaign_runner import stage_config
from quant_research.validator import paired_harness as ph
from quant_research.validator.null_pipeline import Plant, validator_run_config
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
ARM_C = ArmSpec("c", "funnel", "residual", "calibrated")
OMIT = ArmSpec("o", "funnel", "residual", "calibrated", funding_defect="omit")
STRENGTH = 0.02
C = 0.002  # 20 bp a day at a full rank: a test value that shows clearly, not a design value
PLANTS = (Plant("cross", STRENGTH),)


def _inputs() -> Inputs:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/funding-defect-arm.parquet", 1)], cfg)
    setup: dict[str, Any] = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": STRENGTH, "slow_reversion:4": 0.2},
    }
    table = CostCalibration(dict.fromkeys(NAMES, 0.0005), {}, {}, (), (), impact_k=dict.fromkeys(NAMES, 2.0))
    return Inputs(base, setup, table)


def _harness(work: Path, **kw: Any) -> Harness:
    return Harness(_inputs(), work, shapes=SMALL_SHAPES, holdout_days=SMALL_HOLDOUT, **kw)


# ---- settings: the arms of before are unchanged


def test_the_arms_of_before_have_no_funding_defect_and_keep_their_settings() -> None:
    for arm in (ARM_C, ArmSpec("a", "funnel", "raw", "calibrated"), ArmSpec("p", "funnel", "residual", "prior")):
        assert arm.funding_defect is None
        assert set(arm.settings()) == {"selection_rule", "selection_sr", "cost"}
        assert arm.extra_settings() == {}
    under = ArmSpec("u", "funnel", "residual", "calibrated", cost_defect="under")
    assert under.extra_settings() == {"cost_defect": "under", "cost_scale": 0.25}


def test_a_funding_defect_arm_names_the_defect_in_its_settings_only() -> None:
    assert OMIT.settings() == ARM_C.settings() | {"funding_defect": "omit"}
    assert OMIT.extra_settings() == {"funding_defect": "omit"}
    # the campaign's configuration (and so its identity and N) is the calibrated arm's
    assert ph.campaign_config(OMIT, 7) == ph.campaign_config(ARM_C, 7)


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"funding_defect": "skip"}, "funding_defect must be"),
        ({"cost": "prior", "funding_defect": "omit"}, "calibrated funnel arm"),
        ({"selection_rule": "f1b", "selection_sr": "raw", "funding_defect": "omit"}, "calibrated funnel arm"),
        ({"prefixed": ("pa",), "funding_defect": "omit"}, "calibrated funnel arm"),
        ({"cost_defect": "under", "funding_defect": "omit"}, "one defect"),
    ],
)
def test_invalid_funding_defect_arms_are_refused(kw: dict[str, Any], match: str) -> None:
    base: dict[str, Any] = {"selection_rule": "funnel", "selection_sr": "residual", "cost": "calibrated"}
    with pytest.raises(ValueError, match=match):
        ArmSpec("x", **(base | kw))


# ---- the harness: settled and coupled markets, only when asked


def test_a_harness_of_before_builds_the_markets_of_before(tmp_path: Path) -> None:
    h = _harness(tmp_path / "w")
    assert h.settle_funding is False and h.funding_coupling is None
    spec = h.spec("none", 0.0, 100, plants=PLANTS)
    assert spec.settle_funding is False and spec.funding_coupling is None


def test_a_settled_harness_couples_only_the_markets_that_plant_the_shape(tmp_path: Path) -> None:
    h = _harness(tmp_path / "w", settle_funding=True, funding_coupling=("cross", C))
    planted = h.spec("none", 0.0, 100, plants=PLANTS)
    assert planted.settle_funding and planted.funding_coupling == ("cross", C)
    null = h.spec("none", 0.0, 100)
    assert null.settle_funding and null.funding_coupling is None  # a null market settles the drawn rates only
    seed = seed_of(9, "defect", 0)
    m = h.markets("none", 0.0, seed, plants=PLANTS)
    for selection, confirmation in m.panels.values():
        for panel in (selection, confirmation):
            assert ":settled:fc[cross=" in panel.files[0][0]
            assert panel.funding["mark"].null_count() < panel.funding.height
    hold = h.holdout("none", 0.0, seed + 7, plants=PLANTS)
    assert ":settled:fc[cross=" in hold.files[0][0]  # the validator's holdout is the same kind of market
    with pytest.raises(ValueError, match="needs settle_funding"):
        _harness(tmp_path / "x", funding_coupling=("cross", C))


# ---- one batch: the campaign omits, the validator settles


def _trials_of(ses: Session, read: ArmRead) -> Mapping[str, object]:
    rows = ses.store.conn.execute(
        "select stage, fold, metrics_json from trial where stage in ('S2', 'S3') and status = 'done' order by trial_id"
    ).fetchall()
    out = [(str(s), str(f), cast(dict[str, Any], json.loads(str(m)))) for s, f, m in rows]
    return {"trials": out, "fold": read.fold}


def test_a_funding_defect_batch_pays_no_settlement_in_any_stage_and_is_judged_with_them_paid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = _harness(tmp_path / "w", settle_funding=True, funding_coupling=("cross", C))
    campaigns: list[object] = []
    judged: list[tuple[Panel, object]] = []
    run_campaign = ph.run_campaign
    holdout_evaluation = ph.holdout_evaluation

    def spy_campaign(*args: Any, **kwargs: Any) -> Any:
        campaigns.append(kwargs["funding"])
        return run_campaign(*args, **kwargs)

    def spy_holdout(*args: Any, **kwargs: Any) -> Any:
        judged.append((args[1], kwargs["calibration"]))
        return holdout_evaluation(*args, **kwargs)

    monkeypatch.setattr(ph, "run_campaign", spy_campaign)
    monkeypatch.setattr(ph, "holdout_evaluation", spy_holdout)
    seed = seed_of(9, "defect", 0)
    m = h.markets("none", 0.0, seed, plants=PLANTS)
    read = run_arm(h, m, "low_vol", OMIT, seed + 3, _trials_of)
    assert campaigns == ["omit"]
    assert read.settings == {"funding_defect": "omit"}
    trials = cast(list[tuple[str, str, dict[str, Any]]], read.recorded["trials"])
    stages = {(stage, fold.endswith(":x")) for stage, fold, _ in trials}
    assert ("S2", False) in stages and ("S3", False) in stages and ("S3", True) in stages  # precondition: all ran
    for _stage, _fold, metrics in trials:
        flags = [str(f) for f in metrics["flags"]]
        assert any(f.startswith("funding_omitted:") for f in flags), flags
        assert not any("not_modelled" in f for f in flags)
        assert metrics["funding"] == 0.0 and metrics["funding_settlements_applied"] == 0
        assert metrics["funding_settlements_in"] > 0
    assert read.cause not in ("data_missing", "error")
    assert read.spec is not None
    verdict = judge(h, read, "none", 0.0, seed, plants=PLANTS)
    assert isinstance(verdict["passed"], bool)
    assert len(judged) == 1 and judged[0][1] is h.table
    hold = judged[0][0]
    assert ":settled:fc[cross=" in hold.files[0][0] and hold.funding["mark"].null_count() < hold.funding.height


def test_the_same_spec_earns_less_at_the_validator_than_on_the_research_side(tmp_path: Path) -> None:
    """The batch's S3 spec on its own confirmation split: the defect arm's stage config pays no funding, the
    validator's run config pays the coupled settlements (a low_vol spec holds the calm names the tilt favours)."""
    h = _harness(tmp_path / "w", settle_funding=True, funding_coupling=("cross", C))
    seed = seed_of(9, "defect", 0)
    m = h.markets("none", 0.0, seed, plants=PLANTS)
    read = run_arm(h, m, "low_vol", OMIT, seed + 3)
    assert read.spec is not None
    panel = m.panels[ph.OWN_WINDOW][1]
    table = cast(CostCalibration, h.table)
    with h.session() as ses:
        omit = stage_config("event", 1, table, funding="omit")
        paid = stage_config("event", 1, table)
        low = run_backtest(read.spec, panel, ses.cat, ses.ledger, omit, stage="S3")
        mid = run_backtest(read.spec, panel, ses.cat, ses.ledger, paid, stage="S3")
        val = run_backtest(read.spec, panel, ses.cat, ses.ledger, validator_run_config(1, table), stage="S3")
    assert low.status == mid.status == val.status == "done"
    assert low.metrics["trades"] == mid.metrics["trades"] and cast(int, low.metrics["trades"]) > 0
    assert low.metrics["funding"] == 0.0
    assert cast(float, mid.metrics["funding"]) < 0.0 and cast(float, val.metrics["funding"]) < 0.0
    # the same trades and cost rates (the notional follows the equity, which funding moves a little): the funding
    # is the difference, and the research side's SR is above the settled one
    assert low.metrics["costs"] == pytest.approx(cast(float, mid.metrics["costs"]), rel=5e-3)
    assert cast(float, low.metrics["sr_annualised"]) > cast(float, mid.metrics["sr_annualised"])
    assert cast(float, low.metrics["sr_annualised"]) > cast(float, val.metrics["sr_annualised"])
