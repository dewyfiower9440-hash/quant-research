"""ADR-079 decision 5: the F1b confirmation measurement's design, row checks and judgment."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from quant_research.validator.f1b_confirm import (
    NULL_MARKETS,
    PAIRS_PER_ALPHA,
    digest_f1b,
    judgment,
    null_key,
    registered_keys,
    report_problems,
    settings_f1b,
    signal_key,
    t_cdf,
    t_interval,
    t_quantile,
)

# the digest of `settings_f1b()` registered with ADR-079 (2026-12-09); a change needs a new registration
F1B_SETTINGS_SHA256 = "bde76410d10e428be6613e7a30095700b6b6d615fc10f830eab3d775a67c40bb"


def _arm(r1: bool, passed: bool | None = None, r0: bool = False) -> dict[str, object]:
    arm: dict[str, object] = {"r0": r0, "r1": r1}
    if passed is not None:
        arm["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return arm


def _signal(k: int, a: bool, b: bool, *, ta: float = 0.08, tb: float = 0.12) -> dict[str, object]:
    return {
        "key": signal_key("slow_reversion" if k % 2 == 0 else "cross", k),
        "a": _arm(a, a),
        "b": _arm(b, b),
        "true_a": ta,
        "true_b": tb + 0.001 * k,
        "oracle_true_sr": 0.16,
    }


def _pairs(both: int, b_only: int, a_only: int, neither: int) -> list[dict[str, object]]:
    plan = [(True, True)] * both + [(False, True)] * b_only + [(True, False)] * a_only + [(False, False)] * neither
    return [_signal(k, a, b) for k, (a, b) in enumerate(plan)]


def _nulls(kind: str, r1: int, passes: int, n: int = 888) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for k in range(n):
        hit = k < r1
        rows.append({"key": null_key(kind, "x", k), "a": _arm(False), "b": _arm(hit, hit and k < passes)})
    return rows


def test_the_registered_design_names_258_pairs_and_two_nulls_of_888() -> None:
    keys = registered_keys()
    assert PAIRS_PER_ALPHA * 2 == 258 and NULL_MARKETS * 2 == 888
    assert len(keys) == 258 + 2 * 888
    assert signal_key("cross", 128) in keys and signal_key("cross", 129) not in keys
    assert null_key("bootstrap", "low_vol", 443) in keys and null_key("neutral", "mean_reversion", 0) in keys


def test_settings_digest_is_pinned_and_names_the_registered_numbers() -> None:
    s = settings_f1b()
    assert s["seeds"] == {"signal": 69, "null_neutral": 69, "null_bootstrap": 70, "trial": 9}
    assert s["judgment"] == {
        "min_gain": 0.05,
        "mcnemar_alpha": 0.05,
        "null_max_r1": 3,
        "null_max_pass": 1,
        "null_rule": "each null separately (ADR-071 decision 4: the worse decides)",
    }
    assert digest_f1b() == F1B_SETTINGS_SHA256


def test_t_distribution_matches_known_quantiles() -> None:
    assert t_quantile(0.975, 23) == pytest.approx(2.068658, abs=1e-6)
    assert t_quantile(0.975, 11) == pytest.approx(2.200985, abs=1e-6)
    assert t_cdf(0.0, 5) == pytest.approx(0.5)
    assert t_quantile(0.025, 23) == pytest.approx(-2.068658, abs=1e-6)
    iv = t_interval([1.0, 2.0, 3.0])
    assert (iv.mean, iv.lo, iv.hi) == pytest.approx((2.0, 2.0 - 4.302653 / 3**0.5, 2.0 + 4.302653 / 3**0.5), abs=1e-5)
    with pytest.raises(ValueError):
        t_interval([1.0])


def test_the_pre_registration_test_counts_are_indistinguishable() -> None:
    # f1bdesign 2-1: both 2, B only 4, A only 1, neither 17 -> p 0.1875, gain 3 / 24
    j = judgment(_pairs(2, 4, 1, 17), check=False)
    assert (j.pass_a, j.pass_b, j.b_only, j.a_only) == (3, 6, 4, 1)
    assert j.p_b_more == pytest.approx(0.1875)
    assert j.gain == pytest.approx(0.125)
    assert j.verdict == "구분 불가"


def test_yes_needs_the_gain_and_the_mcnemar_p_and_both_nulls() -> None:
    # 258 pairs: B only 13, A only 0 -> gain 13 / 258 = 0.0504, p = 2^-13
    rows: list[Mapping[str, object]] = [*_pairs(0, 13, 0, 245), *_nulls("neutral", 3, 1), *_nulls("bootstrap", 0, 0)]
    j = judgment(rows, check=False)
    assert j.gain >= 0.05 and j.p_b_more <= 0.05 and j.gate_a
    assert j.verdict == "예"
    # one discordant pair fewer: gain 12 / 258 < 0.05 -> not yes
    assert judgment([*_pairs(0, 12, 0, 246), *_nulls("neutral", 0, 0)], check=False).verdict == "구분 불가"


@pytest.mark.parametrize(("r1", "passes"), [(4, 0), (3, 2)])
def test_a_null_over_its_gate_is_no(r1: int, passes: int) -> None:
    rows: list[Mapping[str, object]] = [
        *_pairs(0, 30, 0, 228),
        *_nulls("neutral", 0, 0),
        *_nulls("bootstrap", r1, passes),
    ]
    j = judgment(rows, check=False)
    assert not j.gate_a and j.nulls["bootstrap"].r1 == r1
    assert j.verdict == "아니오"


def test_arm_a_passing_significantly_more_is_no() -> None:
    j = judgment(_pairs(0, 0, 6, 252), check=False)
    assert j.p_a_more == pytest.approx(1 / 64)
    assert j.verdict == "아니오"


def test_the_ratio_interval_is_reported_beside_the_verdict() -> None:
    j = judgment(_pairs(2, 4, 1, 17), check=False)
    diffs = [((0.12 + 0.001 * k) - 0.08) / 0.16 for k in range(24)]
    assert j.ratio_diff is not None and j.ratio_excluded == 0
    assert j.ratio_diff.n == 24 and j.ratio_diff.mean == pytest.approx(sum(diffs) / 24)
    assert j.ratio_diff.lo < j.ratio_diff.mean < j.ratio_diff.hi


def test_a_pair_without_a_true_sr_is_left_out_of_the_reported_interval_and_counted() -> None:
    """Registration §4: an arm without an S3 spec has no true SR; that pair is left out of the (reported, not
    judged) interval and the count of such pairs is reported. The verdict is unaffected."""
    rows = _pairs(2, 4, 1, 17)
    rows[0] = rows[0] | {"true_a": None}
    rows[1] = rows[1] | {"true_b": float("nan")}
    j = judgment(rows, check=False)
    assert j.ratio_diff is not None and j.ratio_diff.n == 22 and j.ratio_excluded == 2
    assert j.verdict == judgment(_pairs(2, 4, 1, 17), check=False).verdict


def test_null_wilson_upper_of_zero_of_888() -> None:
    j = judgment([*_pairs(1, 1, 0, 2), *_nulls("neutral", 0, 0)], check=False)
    assert j.nulls["neutral"].wilson_upper == pytest.approx(1.96**2 / (888 + 1.96**2), rel=1e-6)


def test_report_problems_refuse_partial_trial_duplicated_and_mixed_rows() -> None:
    row: dict[str, object] = {"key": signal_key("cross", 0), "code_sha": "x", "settings_digest": digest_f1b()}
    problems = report_problems([row])
    assert any("no row yet" in p for p in problems)
    assert any("trial" in p for p in report_problems([row | {"trial": True}]))
    assert any("more than once" in p for p in report_problems([row, row]))
    assert any("outside the registered design" in p for p in report_problems([row | {"key": "signal|cross|999"}]))
    assert any("code_sha" in p for p in report_problems([row, row | {"key": signal_key("cross", 1), "code_sha": "y"}]))
    assert any("settings digest" in p for p in report_problems([row | {"settings_digest": "old"}]))
    with pytest.raises(ValueError, match="cannot be judged"):
        judgment([row])
