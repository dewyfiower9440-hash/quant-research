import pytest

from quant_research.brain.failure_types import (
    FINE_TYPES,
    MAPPING,
    ExtraEvidence,
    PoolEvidence,
    classify_batch,
    recurrence,
)

BAR = 0.118


def below(pooled: float, cross: float = 0.05, **kw: object) -> dict[str, object]:
    return {"best_sr_net": 0.1, "s3_sr": 0.1, "cross_sr": cross, "pooled_sr": pooled, "pooled_threshold": BAR, **kw}


def test_every_fine_type_is_mapped() -> None:
    assert set(FINE_TYPES) == set(MAPPING)


def test_below_bar_splits_selection_loss_from_weak_signal() -> None:
    sel = classify_batch(
        "below_bar", below(0.10), ExtraEvidence(pool=PoolEvidence(0.16, 0.10, 53)), direction_share_min=0.3
    )
    weak = classify_batch(
        "below_bar", below(0.10), ExtraEvidence(pool=PoolEvidence(0.09, 0.10, 53)), direction_share_min=0.3
    )
    assert sel[0].fine == "selection_loss"
    assert weak[0].fine == "weak_signal"
    assert sel[0].evidence["pool_best"] == 0.16


def test_below_bar_without_pool_says_selection_loss_is_not_excluded() -> None:
    f = classify_batch("below_bar", below(0.10), None, direction_share_min=0.3)
    assert f[0].fine == "weak_signal"
    assert "not re-evaluated" in f[0].detail


def test_window_dependence_and_missing_cross() -> None:
    assert classify_batch("below_bar", below(0.05, cross=-0.02), None, direction_share_min=0.3)[0].fine == (
        "window_dependent"
    )
    no_cross = {"best_sr_net": 0.1, "s3_sr": 0.1, "cross_sr": None, "pooled_sr": None}
    assert classify_batch("below_bar", no_cross, None, direction_share_min=0.3)[0].fine == "no_cross_run"
    dup = below(0.2, not_cell_best=True)
    assert classify_batch("below_bar", dup, None, direction_share_min=0.3)[0].fine == "cell_duplicate"


def test_validator_reasons_are_split_once_each() -> None:
    reasons = [
        "H0 SR<=0 not rejected at alpha/k=0.00250 (p=0.0080)",
        "PSR 0.63 <= 1 - alpha/k (skew -10, kurtosis 151)",
        "stress cost x2: SR not maintained (-0.01)",
        "stress cost x3: SR not maintained (-0.03)",
        "stress lagx2: SR not maintained (-0.004)",
    ]
    f = classify_batch("candidate", {}, ExtraEvidence(validator_reasons=reasons), direction_share_min=0.3)
    assert [x.fine for x in f] == [
        "validator_significance",
        "validator_tail",
        "validator_cost_stress",
        "validator_lag_stress",
    ]
    ok = classify_batch("candidate", {}, ExtraEvidence(validated=True), direction_share_min=0.3)
    assert ok[0].fine == "validated"


def test_direction_dependence_is_added_from_residual_sr() -> None:
    ex = ExtraEvidence(raw_sr=0.2, residual_sr=0.02, validated=True)
    f = classify_batch("candidate", {}, ex, direction_share_min=0.3)
    assert [x.fine for x in f] == ["validated", "direction_dependent"]
    ex2 = ExtraEvidence(raw_sr=0.2, residual_sr=0.15, validated=True)
    assert [x.fine for x in classify_batch("candidate", {}, ex2, direction_share_min=0.3)] == ["validated"]


def test_coarse_causes_and_cost_gross() -> None:
    f = classify_batch(
        "cost_dominated",
        {"best_sr_net": -0.01, "best_total_return": -0.02, "best_cost_fraction": 0.05},
        None,
        direction_share_min=0.3,
    )
    assert f[0].fine == "cost_dominated"
    assert abs(float(str(f[0].evidence["gross"])) - 0.03) < 1e-12
    assert classify_batch("sparse", {"s2_exposed": 0}, None, direction_share_min=0.3)[0].fine == "low_exposure"
    assert classify_batch("whatever", {}, None, direction_share_min=0.3)[0].fine == "error"


def test_capacity_and_recurrence() -> None:
    a = classify_batch("candidate", {}, ExtraEvidence(validated=True, capacity_ok=False), direction_share_min=0.3)
    assert a[-1].fine == "capacity"
    b = classify_batch("sparse", {}, None, direction_share_min=0.3)
    assert recurrence([a, b, b]) == {"validated": 1, "low_exposure": 2}
    assert recurrence([a], key="all") == {"validated": 1, "capacity": 1}


def test_the_five_pre_check_types_are_registered_and_read_from_a_pre_check_record() -> None:
    """ADR-073 decision 6: weak_ingredient and the three combination failures; t5fix1: ingredient_no_data (an
    ingredient or a neighbour whose panel misses an input, recorded instead of stopping the pre-check)."""
    from quant_research.brain.failure_types import PRECHECK_TYPES, precheck_findings

    assert set(PRECHECK_TYPES) == {
        "weak_ingredient",
        "ingredient_no_data",
        "combo_weak_ingredient",
        "combo_correlated",
        "combo_diluted",
    }
    assert set(PRECHECK_TYPES) <= set(FINE_TYPES)
    assert MAPPING["ingredient_no_data"] == ("data_missing", "missing_data")  # the campaigns' input cause
    assert {MAPPING[t][0] for t in PRECHECK_TYPES if t != "ingredient_no_data"} == {"any"}
    assert precheck_findings([{"type": "ingredient_no_data", "subject": "dv-fb", "detail": "w1: no data"}])[0].fine == (
        "ingredient_no_data"
    )
    record: list[dict[str, object]] = [
        {"type": "weak_ingredient", "subject": "px-mr", "detail": "w1: SR after costs -1.4455 is not > 0"},
        {"type": "combo_correlated", "subject": "t", "detail": "residual correlation above 0.2 left 1"},
    ]
    found = precheck_findings(record)
    assert [(f.fine, f.evidence["subject"]) for f in found] == [("weak_ingredient", "px-mr"), ("combo_correlated", "t")]
    assert found[0].detail.startswith("w1: SR after costs")
    assert recurrence([found, found[:1]], key="all") == {"weak_ingredient": 2, "combo_correlated": 1}
    assert precheck_findings([]) == []
    with pytest.raises(ValueError, match="not a pre-check failure type"):
        precheck_findings([{"type": "weak_signal", "subject": "x", "detail": ""}])


def test_the_literal_and_the_tuple_of_fine_types_name_the_same_types() -> None:
    from typing import get_args

    from quant_research.brain.failure_types import FineType

    assert tuple(get_args(FineType)) == FINE_TYPES
