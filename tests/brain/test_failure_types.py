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
