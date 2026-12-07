"""Harness v2 (t1impl2): the stricter of two nulls (ADR-071 decision 4), the probe's registered verdict (ADR-074
decision 4) and the same-market repetition correlation (ADR-072 decision 5)."""

from __future__ import annotations

import json
import math
import runpy
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast

import numpy as np
import pytest

from quant_research.validator.funnel_power import (
    CALIBRATION_CHECK_DRAWS,
    PROBE_MARGIN,
    PROBE_VARIANTS,
    V2_CALIBRATION_DRAWS,
    V2_COST,
    V2_SEEDS,
    LagOptionTable,
    M4bResult,
    MeanTest,
    NullCount,
    budget_probed,
    calibration_check_record,
    calibration_draws,
    choose_lag_option,
    funnel_columns,
    grid_centre,
    harness_v2_design,
    harness_v2_variant,
    keep_feasible,
    lag_option_pass,
    lag_option_table,
    lag_rule_survival,
    lookahead_doubled_in,
    lookahead_x2_problem,
    m2_regression_lines,
    m2_report,
    m2_reps,
    m4b_judgment,
    m4b_null_keys,
    m4b_pair_keys,
    m4b_power_table,
    m4b_row_problem,
    m4b_unexposed,
    mean_test,
    null_count,
    paired_wald,
    probe_finding,
    probe_summary,
    render_calibration_check,
    render_lag_rule_survival,
    render_m2,
    render_m4b,
    repeat_cells,
    repetition_correlation,
    repetition_summary,
    spearman_rho,
    strength_zero_problem,
    strength_zero_record,
    stricter_null,
    v2_variant_problem,
)
from quant_research.validator.null_pipeline import StrengthZero


def test_a_v1_run_keeps_its_design_and_a_v2_run_names_source_clip_sign_and_cost() -> None:
    """ADR-071 decision 6, ADR-077 decision 8: no v2 option -> None (v1 setups unchanged)."""

    def design(source: str, cost: str) -> dict[str, object] | None:
        return harness_v2_design(source=source, cost=cost, switch=None, budget_probe=False, strength_zero=False)

    assert design("bootstrap", "prior") is None
    assert design("neutral", "prior") == {
        "harness": 2,
        "source": "neutral-v1",
        "cost": "prior",
        "calibration_draws": 32,
        "winsor": 0.99,
        "sign_unit": "day-common",
        "strength_zero_rule": "interval99-4000",
    }
    boot = design("bootstrap", "cost-cal-v1:ecb38effb8f1")
    assert boot == {"harness": 2, "source": "bootstrap", "cost": "cost-cal-v1:ecb38effb8f1", "calibration_draws": 32}
    # review of step 4: the switch and the budget probe are not design keys (the off / on pair shares one setup)
    probe = harness_v2_design(
        source="neutral", cost="prior", switch="s1_exposure", budget_probe=True, strength_zero=False
    )
    assert probe == design("neutral", "prior")
    only_switch = harness_v2_design(
        source="bootstrap", cost="prior", switch="s1_exposure", budget_probe=False, strength_zero=False
    )
    assert only_switch == {"harness": 2, "source": "bootstrap", "cost": "prior", "calibration_draws": 32}  # a v2 run
    with pytest.raises(ValueError):
        design("permute", "prior")
    with pytest.raises(ValueError):
        design("neutral", " ")


def test_the_budget_probe_takes_the_pre_assigned_third_of_the_replications() -> None:
    assert [r for r in range(9) if budget_probed(r)] == [0, 3, 6]
    assert sum(budget_probed(r) for r in range(43)) == 15


def _setup(source: str, zero: Mapping[str, object] | None) -> dict[str, object]:
    out: dict[str, object] = {"design": {"harness": 2, "source": source}}
    if zero is not None:
        out["strength_zero"] = zero
    return out


def test_a_neutral_v2_measurement_needs_a_passed_strength_zero_check() -> None:
    """ADR-071 decision 5 as addendum 4 changed it (harness v2.1): both oracles' 99 % interval inside +-0.2, measured
    with the registered 4,000 draws; a failed check refuses even a trial, and a record of another number of draws
    (the 200-draw records of the old rule) opens nothing."""
    ok = {
        "slow_reversion": {"mean": 0.05, "se": 0.016, "draws": 4000},
        "cross": {"mean": -0.1, "se": 0.016, "draws": 4000},
    }
    bad = ok | {"slow_reversion": {"mean": 0.17, "se": 0.016, "draws": 4000}}  # 0.17 + 2.576 x 0.016 > 0.2
    old = {"slow_reversion": {"mean": 0.0, "se": 0.07, "draws": 200}, "cross": {"mean": 0.0, "se": 0.07, "draws": 200}}
    assert strength_zero_problem(_setup("neutral-v1", ok), trial=False) is None
    for stale in (old, {k: {"mean": 0.0, "se": 0.016} for k in ok}):  # 200 draws; no draw count at all
        refused = strength_zero_problem(_setup("neutral-v1", stale), trial=True)
        assert refused is not None and "4000 draws" in refused
    record = strength_zero_record(StrengthZero("cross", "neutral", 4000, -0.1, 0.016))
    assert record["valid"] is True and record["rule"] == "interval99" and record["draws"] == 4000
    assert record["lower"] == pytest.approx(-0.1 - 2.5758293 * 0.016) and record["upper"] == pytest.approx(
        -0.0588, abs=1e-4
    )
    why = strength_zero_problem(_setup("neutral-v1", bad), trial=True)
    assert why is not None and "slow_reversion" in why
    missing = strength_zero_problem(_setup("neutral-v1", None), trial=False)
    assert missing is not None and "--strength-zero" in missing
    assert strength_zero_problem(_setup("neutral-v1", None), trial=True) is None  # a trial may look first
    assert strength_zero_problem(_setup("neutral-v1", {"cross": ok["cross"]}), trial=False) is not None  # one alpha
    assert strength_zero_problem(_setup("bootstrap", None), trial=False) is None  # the comparison null


def test_a_v2_row_keeps_its_batchs_funnel_and_the_proxy_to_exposure_rank_correlation() -> None:
    """ADR-070 decision 2: the S3 point, the S2 points (point, SR, gross, status), the finite S1 scores, the proxy's
    quantiles, and the rank correlation of the S1 proxy with S2's real gross over the promoted points."""
    inf = float("-inf")
    s1: list[tuple[int, dict[str, object]]] = [
        (1, {"score": 2.0, "exposure_proxy": 0.30}),
        (2, {"score": 1.0, "exposure_proxy": 0.10}),
        (3, {"score": inf, "exposure_proxy": 0.02}),  # no finite score: not counted, its proxy still is
        (4, {"score": 0.5, "exposure_proxy": 0.20}),
        (5, {"score": 0.1, "exposure_proxy": None}),
    ]
    s2: list[tuple[str, dict[str, object]]] = [
        ("done", {"point": {"p": 1}, "sr_daily": 0.11, "gross_exposure": 0.25, "s1_trial_id": 1}),
        ("done", {"point": {"p": 2}, "sr_daily": -0.02, "gross_exposure": 0.05, "s1_trial_id": 2}),
        ("done", {"point": {"p": 4}, "sr_daily": 0.03, "gross_exposure": 0.12, "s1_trial_id": 4}),
        ("rejected", {"point": {"p": 5}, "s1_trial_id": 5}),  # no gross: no pair
    ]
    cols = funnel_columns(s1, s2, {"p": 1})
    assert cols["s3_point"] == {"p": 1} and cols["s1_finite"] == 4 and cols["s1_best_score"] == 2.0
    assert cols["s1_exposure_q"] == pytest.approx([0.044, 0.15, 0.27])  # quantiles 0.1 / 0.5 / 0.9 of 4 proxies
    assert cols["s2_points"] == [
        {"point": {"p": 1}, "sr": 0.11, "gross": 0.25, "status": "done", "proxy": 0.3},
        {"point": {"p": 2}, "sr": -0.02, "gross": 0.05, "status": "done", "proxy": 0.1},
        {"point": {"p": 4}, "sr": 0.03, "gross": 0.12, "status": "done", "proxy": 0.2},
        {"point": {"p": 5}, "sr": None, "gross": None, "status": "rejected", "proxy": None},
    ]
    assert cols["s1_exposure_proxy_vs_s2"] == pytest.approx(1.0)  # 0.30 > 0.20 > 0.10 and 0.25 > 0.12 > 0.05
    assert cols["oracle_distance"] is None  # not registered yet
    empty = funnel_columns([], [], None)
    assert (empty["s1_finite"], empty["s1_best_score"], empty["s1_exposure_q"]) == (0, None, None)
    assert empty["s1_exposure_proxy_vs_s2"] is None and empty["s2_points"] == []


def test_the_rank_correlation_averages_ties_and_needs_three_varying_pairs() -> None:
    assert spearman_rho([1.0, 2.0, 3.0], [3.0, 2.0, 1.0]) == pytest.approx(-1.0)
    assert spearman_rho([1.0, 2.0, 2.0, 4.0], [1.0, 3.0, 2.0, 4.0]) == pytest.approx(0.9486832980505138)
    assert spearman_rho([1.0, 2.0], [1.0, 2.0]) is None
    assert spearman_rho([1.0, 1.0, 1.0], [1.0, 2.0, 3.0]) is None
    with pytest.raises(ValueError):
        spearman_rho([1.0], [1.0, 2.0])


def _row(cause: str, validated: bool | None, alpha: str = "none") -> dict[str, object]:
    return {"alpha": alpha, "cause": cause, "validated": validated}


def test_a_null_run_counts_its_false_candidates_and_passes() -> None:
    rows = [
        _row("candidate", True),
        _row("candidate", False),
        _row("no_signal", None),
        _row("candidate", True, "cross"),
    ]
    assert null_count("neutral", rows) == NullCount("neutral", 3, 2, 1)


def test_a_state_file_holds_one_harness_variant() -> None:
    """Review of step 4: every v2 row names its source, cost, switch and S1 budget; rows of another variant (or of
    a v1 run) in the same state file are refused, a v1 file with a v1 run is fine."""
    off = harness_v2_variant(source="neutral", cost="prior", switch=None, budget_probe=False)
    on = harness_v2_variant(source="neutral", cost="prior", switch="s1_exposure", budget_probe=False)
    probe = harness_v2_variant(source="neutral", cost="prior", switch=None, budget_probe=True)
    assert off == {
        "v2": {"source": "neutral-v1", "cost": "prior", "switch": None, "s1_count": None, "s1_cost": "prior"}
    }
    priced = harness_v2_variant(source="neutral", cost="cost-cal-v1:ecb38effb8f1", switch=None, budget_probe=False)
    assert cast(dict[str, object], priced["v2"])["s1_cost"] == "calibrated"  # user decision 2026-12-06 (3)
    assert on["v2"] != off["v2"] and probe["v2"] != off["v2"]
    v1_row: dict[str, object] = {"alpha": "none"}
    assert v2_variant_problem([dict(off), dict(off)], off) is None
    assert v2_variant_problem([], on) is None and v2_variant_problem([v1_row], None) is None
    for rows, variant in (([dict(off)], on), ([dict(off)], probe), ([v1_row], off), ([dict(off)], None)):
        why = v2_variant_problem(rows, variant)
        assert why is not None and "another harness variant" in why


def test_the_stricter_null_takes_the_larger_of_each_gate_number() -> None:
    """ADR-071 decision 4 with ADR-070 decision 4 (b): both nulls must stay within both gate numbers."""
    boot, neut = NullCount("bootstrap", 888, 3, 1), NullCount("neutral", 888, 4, 0)
    assert stricter_null([boot, neut]) == NullCount("max(bootstrap, neutral)", 888, 4, 1)
    # review: 3 / 0 must not hide the other null's 2 false passes
    crossed = stricter_null([NullCount("bootstrap", 888, 3, 0), NullCount("neutral", 888, 2, 2)])
    assert (crossed.candidates, crossed.passes) == (3, 2)
    with pytest.raises(ValueError, match="different batch counts"):
        stricter_null([boot, NullCount("neutral", 887, 0, 0)])
    with pytest.raises(ValueError, match="one bootstrap and one neutral"):
        stricter_null([boot, boot])


def test_the_mean_test_reads_the_90_percent_interval_against_zero_and_the_margin() -> None:
    zero = mean_test([-0.1, 0.1] * 222, margin=0.2)  # mean 0, se 0.0047
    assert zero.equivalent_zero and not zero.above_zero and zero.n == 444
    above = mean_test([0.3, 0.5] * 222, margin=0.2)  # mean 0.4
    assert above.above_zero and not above.equivalent_zero
    edge = mean_test([0.19, 0.21] * 222, margin=0.2)  # the interval reaches past +0.2
    assert not edge.equivalent_zero and edge.above_zero
    assert edge.se == pytest.approx(float(np.std([0.19, 0.21] * 222, ddof=1)) / math.sqrt(444))
    with pytest.raises(ValueError):
        mean_test([1.0], margin=0.2)
    with pytest.raises(ValueError):
        mean_test([1.0, float("nan")], margin=0.2)
    with pytest.raises(ValueError):
        mean_test([1.0, 2.0], margin=0.0)


ZERO = MeanTest(0.0, 0.05, 444, False, True)
POS = MeanTest(0.4, 0.05, 444, True, False)
VAGUE = MeanTest(0.1, 0.1, 444, False, False)
SMALL = MeanTest(0.10, 0.048, 444, True, True)  # 90 % interval (0.021, 0.179): above 0 and inside +-0.2


def test_a_small_mean_can_be_above_zero_and_equivalent_to_zero_at_once() -> None:
    small = mean_test([0.10 - 1.0114, 0.10 + 1.0114] * 222, margin=0.2)  # mean 0.10, se about 0.048
    assert small.above_zero and small.equivalent_zero and small.se == pytest.approx(0.048, abs=0.001)


@pytest.mark.parametrize(
    ("i", "ii", "iii", "iv", "finding"),
    [
        (ZERO, POS, POS, POS, "not_reproduced"),
        (SMALL, ZERO, ZERO, SMALL, "H5"),  # (i) both > 0 and = 0: "above zero" wins (user decision 2026-12-06, 2)
        (POS, SMALL, ZERO, POS, "directionless"),  # (ii) both: read as > 0, so not H5
        (SMALL, POS, POS, ZERO, "between_blocks"),
        (POS, ZERO, ZERO, POS, "H5"),
        (POS, POS, POS, ZERO, "between_blocks"),
        (POS, POS, ZERO, POS, "directionless"),  # (ii) > 0 rules H5 out
        (VAGUE, POS, ZERO, POS, "directionless"),
        (POS, VAGUE, ZERO, POS, "unexplained"),  # (ii) neither 0 nor > 0
        (VAGUE, VAGUE, VAGUE, VAGUE, "unexplained"),
    ],
)
def test_the_probe_finding_follows_the_registered_rules(
    i: MeanTest, ii: MeanTest, iii: MeanTest, iv: MeanTest, finding: str
) -> None:
    assert probe_finding(i, ii, iii, iv)[0] == finding


def test_independent_seeds_give_a_repetition_correlation_near_zero_and_one_market_outcome_gives_one() -> None:
    rng = np.random.default_rng(4)
    free = (rng.random((43, 5)) < 0.13).tolist()
    r = repetition_correlation(free)
    assert r is not None and r.upper is not None
    assert abs(r.rho) < 0.1 and r.upper > r.rho and (r.markets, r.seeds) == (43, 5)
    fixed = [[m % 3 == 0] * 5 for m in range(43)]  # each market recovers with every seed or with none
    one = repetition_correlation(fixed)
    assert one is not None and one.rho == pytest.approx(1.0) and one.upper == 1.0  # MSW = 0: the limit, not None


def test_the_rho_upper_bound_is_searles_exact_f_interval_and_is_not_usable_for_an_absence() -> None:
    """User decision 2026-12-06 (1): ICC(1) exact F bound; its measured coverage on binary recoveries is below
    0.95 (docs/measurements/2026-12-06-rho-rep-coverage.md), so `usable_for_absence` is False."""
    from quant_research.brain.power_statement import f_quantile, icc_upper_exact

    table = np.asarray((np.random.default_rng(4).random((43, 5)) < 0.13), dtype=np.float64)
    means = table.mean(axis=1)
    msb = 5 * float(np.sum((means - table.mean()) ** 2)) / 42
    msw = float(np.sum((table - means[:, None]) ** 2)) / (43 * 4)
    f_up = (msb / msw) / f_quantile(0.05, 42, 172)
    r = repetition_correlation(table.astype(bool).tolist())
    assert r is not None and r.upper == pytest.approx((f_up - 1) / (f_up + 4))
    assert r.upper == icc_upper_exact(msb, msw, groups=43, per_group=5)
    assert (r.method, r.usable_for_absence) == ("icc1-exact-F", False)


def test_a_table_without_variation_gives_no_repetition_correlation() -> None:
    """Review of step 4: no recovery at all (or all) is not independence (rho 0): there is no estimate."""
    assert repetition_correlation([[False] * 5 for _ in range(43)]) is None
    assert repetition_correlation([[True] * 5 for _ in range(43)]) is None


def test_a_repetition_correlation_needs_two_markets_with_the_same_two_or_more_seeds() -> None:
    with pytest.raises(ValueError):
        repetition_correlation([[True, False]])
    with pytest.raises(ValueError):
        repetition_correlation([[True], [False]])


ALPHA_K = 0.0025  # alpha / k of ADR-042 (0.05 / 20)


def _m2(
    case: str, validated: bool | None, lag: tuple[float, float], p: tuple[float, float], **tag: object
) -> dict[str, object]:
    """One M2 row: floor 0.08, the two lag stresses' (SR, p)."""
    detail: dict[str, object] | None = None
    if validated is not None:
        detail = {
            "c_floor": 0.08,
            "stress": {"lag+1": {"sr": lag[0], "p": p[0]}, "lagx2": {"sr": lag[1], "p": p[1]}},
        }
    cause = "candidate" if validated is not None else "no_signal"
    return {"case": case, "defect": None, "cause": cause, "validated": validated, "verdict_detail": detail} | tag


def test_the_lag_options_are_recomputed_from_the_recorded_stress_numbers() -> None:
    """ADR-076 decision 3: A = both lag SRs >= c x SR_in (inclusive), B = both lag p < alpha / k (strict since
    2026-12-07, the comparison of the validator; with 2,000 bootstrap draws the two comparisons agree, below)."""

    def passes(row: dict[str, object]) -> tuple[bool, bool, bool]:
        a = lag_option_pass(row, "A", alpha_per_query=ALPHA_K)
        b = lag_option_pass(row, "B", alpha_per_query=ALPHA_K)
        return a, b, lag_option_pass(row, "A+B", alpha_per_query=ALPHA_K)

    assert passes(_m2("c", True, (0.08, 0.09), (0.0024988, 0.001))) == (True, True, True)  # A at its bound, B below
    assert passes(_m2("c", True, (0.08, 0.09), (0.0025, 0.001))) == (True, False, False)  # p = alpha / k: not below
    # a bootstrap p of `verdict.sr_test` is (count + 1) / (kept reps + 1); with all 2,000 registered reps kept no such
    # value equals alpha / k, so "<" (now) and "<=" (ADR-076 addendum 2's words) agree. `sr_test` drops NaN reps
    # (zero-variance resamples of sparse pnl): a smaller denominator (e.g. 399 kept, p = 1 / 400) can equal it, and
    # then "<" is the validator's own answer (re-review 2026-12-07)
    from quant_research.validator.verdict import DecisionRule

    reps = DecisionRule().bootstrap_reps
    assert reps == 2000 and all((j / (reps + 1) < ALPHA_K) == (j / (reps + 1) <= ALPHA_K) for j in range(1, reps + 2))
    assert passes(_m2("c", True, (0.0799, 0.09), (0.001, 0.001))) == (False, True, False)
    assert passes(_m2("c", True, (0.09, 0.09), (0.0026, 0.001))) == (True, False, False)
    assert passes(_m2("c", False, (0.5, 0.5), (0.0001, 0.0001))) == (False, False, False)  # current rule failed it
    assert passes(_m2("c", None, (0.5, 0.5), (0.0001, 0.0001))) == (False, False, False)  # never judged
    missing = _m2("c", True, (0.09, 0.09), (0.001, 0.001))
    missing["verdict_detail"] = {"c_floor": 0.08, "stress": {"lag+1": {"sr": 0.09, "p": 0.001}}}  # no lagx2
    assert passes(missing) == (False, False, False)
    with pytest.raises(ValueError, match="verdict_detail"):
        lag_option_pass({"validated": True}, "A", alpha_per_query=ALPHA_K)  # a v1 row cannot be recomputed


def _judged(
    lag: tuple[float, float], p: tuple[float, float], sr_h: float, reasons: list[str], **tag: object
) -> dict[str, object]:
    """A planted M2 row the validator judged, with the base holdout SR and the verdict's reasons."""
    row = _m2("slow", not reasons, lag, p, **tag)
    detail = cast(dict[str, object], row["verdict_detail"])
    return row | {"reasons": reasons, "verdict_detail": detail | {"sr_holdout": sr_h}}


def test_the_lag_rule_survival_shows_what_each_rule_alone_drops() -> None:
    """ADR-076 addendum 3: the M2 report counts, among the planted batches whose other conditions all held and that
    the sign rule (OLD) passed, how many survive OLD / B (p < alpha / k) / C4(0.25) (p < 0.05 and SR_lag >= 0.25 x
    SR_holdout), so the cost of the lag rule cannot hide."""
    rows = [
        _judged((0.10, 0.06), (0.01, 0.04), 0.16, []),  # OLD, C4; not B
        _judged((0.05, -0.01), (0.01, 0.6), 0.16, ["stress lagx2: SR not maintained (-0.01)"]),  # not even OLD
        _judged((0.12, 0.11), (0.001, 0.001), 0.20, []),  # all three
        _judged((0.12, 0.11), (0.001, 0.001), 0.20, ["PSR 0.9 <= 1 - alpha/k (skew 0.10, kurtosis 3.00)"]),  # other
        _judged((0.05, 0.05), (0.06, 0.01), 0.15, ["stress lag+1: SR not significant at alpha=0.05 (p=0.0600)"]),
        _judged((0.03, 0.03), (0.001, 0.001), 0.20, []),  # OLD, B; keeps 0.15 < 0.25: not C4
        _judged((0.2, 0.2), (0.001, 0.001), 0.3, [], defect="lookahead"),  # a defect: not counted here
        _m2("slow", None, (0.0, 0.0), (0.5, 0.5)),  # never judged
    ]
    s = lag_rule_survival(rows, {"slow": ("slow_reversion", 120)}, alpha_per_query=ALPHA_K)
    assert s.old_passes == 4
    assert dict(s.survivors) == {"OLD": 4, "B": 2, "C4(0.25)": 2}
    text = render_lag_rule_survival(s)
    assert (
        "| C4(0.25) | 2 | 2 | 0.500 |" in text and "| B | 2 | 2 | 0.500 |" in text and "| OLD | 4 | 0 | 1.000 |" in text
    )
    # the registered rule's name and words come from its numbers (security review L2)
    from quant_research.validator.funnel_power import lag_rule_label, lag_rule_text
    from quant_research.validator.verdict import DecisionRule

    assert lag_rule_label(DecisionRule()) == "C4(0.25)"
    assert lag_rule_text(DecisionRule()) == "C4(0.25) = 그리고 p < 0.05, SR_lag >= 0.25 x SR_h(등록 규칙)"
    other = DecisionRule(lag_stress_alpha=None, lag_retention=0.5)
    assert lag_rule_label(other) == "C4(0.5)" and "p 검사 없음" in lag_rule_text(other)
    empty = lag_rule_survival([], {"slow": ("slow_reversion", 120)}, alpha_per_query=ALPHA_K)
    assert empty.old_passes == 0 and "| OLD | 0 | 0 | - |" in render_lag_rule_survival(empty)


def _table(leaked: list[dict[str, object]], rows: list[dict[str, object]]) -> LagOptionTable:
    planted = {"slow": ("slow_reversion", 120), "cross": ("cross", 120)}
    return lag_option_table([*rows, *leaked], planted, alpha_per_query=ALPHA_K)


def _choice(t: LagOptionTable) -> str:
    return choose_lag_option(t, lookahead_doubled=False)[0]


def test_the_option_table_counts_losses_over_every_planted_batch_and_the_caught_lookaheads() -> None:
    """ADR-076 decision 4: the denominator is every planted batch of the set (240), not the candidates."""
    rows = [
        _m2("slow", True, (0.09, 0.09), (0.001, 0.001)),  # passes A and B
        _m2("slow", True, (0.05, 0.09), (0.001, 0.001)),  # B only
        _m2("cross", True, (0.09, 0.09), (0.01, 0.001)),  # A only
        _m2("cross", False, (0.0, 0.0), (0.5, 0.5)),
        _m2("cross", None, (0.0, 0.0), (0.5, 0.5)),
        _m2("null", True, (0.09, 0.09), (0.001, 0.001)),  # not a planted case: not counted
    ]
    leaked = [
        _m2("look", True, (0.06, 0.05), (0.001, 0.001), defect="lookahead"),  # the current rule passes it; A catches
        _m2("look", False, (0.0, 0.0), (0.5, 0.5), defect="lookahead"),
    ]
    t = _table(leaked, rows)
    assert (t.planted_batches, t.current_passes) == (240, 3)
    assert t.passes == {"A": 2, "B": 2, "A+B": 1}
    assert t.loss == pytest.approx({"A": 1 / 240, "B": 1 / 240, "A+B": 2 / 240})
    assert t.by_alpha["slow_reversion"] == {"batches": 120, "current": 2, "A": 1, "B": 2, "A+B": 1}
    assert t.by_alpha["cross"] == {"batches": 120, "current": 1, "A": 1, "B": 0, "A+B": 0}
    none_passed = _table([], [_m2("slow", True, (0.09, 0.09), (0.001, 0.001))])
    assert none_passed.by_alpha["cross"] == {"batches": 120, "current": 0, "A": 0, "B": 0, "A+B": 0}  # 0 is shown
    assert t.lookahead_reached == 2 and t.lookahead_caught == {"current": 1, "A": 2, "B": 1, "A+B": 2}
    assert _choice(t) == "A"  # only A catches every lookahead


def test_the_registered_rule_picks_the_option() -> None:
    """ADR-076 decision 4 rules 1-4."""
    good = _m2("slow", True, (0.09, 0.09), (0.001, 0.001))
    a_only = _m2("slow", True, (0.09, 0.09), (0.01, 0.01))
    caught_by_both = _m2("look", True, (0.05, 0.05), (0.01, 0.01), defect="lookahead")
    caught_by_b = _m2("look", True, (0.09, 0.09), (0.01, 0.01), defect="lookahead")
    caught_by_a = _m2("look", True, (0.05, 0.05), (0.001, 0.001), defect="lookahead")
    missed = _m2("look", True, (0.09, 0.09), (0.001, 0.001), defect="lookahead")
    # both catch all, losses 0 vs 4/240 = 0.0167 (within 0.02): the stricter B
    assert _choice(_table([caught_by_both], [good] + [a_only] * 4)) == "B"
    # both catch all, losses 0 vs 5/240 = 0.0208 (past 0.02): A loses less
    assert _choice(_table([caught_by_both], [good] + [a_only] * 5)) == "A"
    assert _choice(_table([caught_by_b], [good])) == "B"
    # A misses one leak, B misses the other, together they catch both
    assert _choice(_table([caught_by_a, caught_by_b], [good])) == "A+B"
    assert _choice(_table([missed], [good])) == "stop"


def test_without_a_leaked_candidate_the_lookahead_case_is_doubled_once_then_b_is_the_default() -> None:
    """User decision 2026-12-06 (4), registered before the M2 re-run."""
    none_leaked = _table([], [_m2("slow", True, (0.09, 0.09), (0.001, 0.001))])
    first, why = choose_lag_option(none_leaked, lookahead_doubled=False)
    assert first == "extend_lookahead" and "double" in why
    second, why = choose_lag_option(none_leaked, lookahead_doubled=True)
    assert second == "B" and "registered default" in why


def test_the_choice_says_when_the_current_rule_already_drops_every_leak() -> None:
    """Re-review of bdeb28c: such rows hold no evidence that separates A and B; the reason says so."""
    dropped = _m2("look", False, (0.0, 0.0), (0.5, 0.5), defect="lookahead")
    choice, why = choose_lag_option(
        _table([dropped], [_m2("slow", True, (0.09, 0.09), (0.001, 0.001))]), lookahead_doubled=False
    )
    assert choice == "B" and "no evidence that separates A and B" in why


def test_the_m2_report_shows_the_cases_the_options_and_the_rules_result() -> None:
    t = _table(
        [_m2("look", True, (0.05, 0.05), (0.01, 0.01), defect="lookahead")],
        [_m2("slow", True, (0.09, 0.09), (0.001, 0.001))],
    )
    text = render_m2(
        "M2", [("slow", "planted", 120, 30, 0, 0), ("look", "defect", 1, 0, 59, 0)], t, alpha_per_query=ALPHA_K
    )
    assert "| slow | planted | 120 | 30 | 0.250 | 0 | 0 |" in text
    assert "| A | 1 | 0.0000 | 0.000 | 1 / 1 |" in text and "현 규칙의 lookahead: 0 / 1" in text
    assert "**B**" in text and "계산이다" in text


def test_the_m2_report_of_a_run_parses_its_rows_with_the_calibration_sets_own_summary() -> None:
    """The feedback path of ADR-076's connection: M2 rows -> `outcome_of` / `summarize` -> the report."""
    from quant_research.brain.calibration_set import CalibrationCase, ChangeKind, PlantedDefect

    on: frozenset[ChangeKind] = frozenset({"code"})
    cases = [
        CalibrationCase("slow", "slow_reversion", 4.0, "mean_reversion", "expressible", 2, on),
        CalibrationCase("null", "none", 0.0, "momentum", "null", 1, on),
        CalibrationCase(
            "look", "slow_reversion", 6.0, "mean_reversion", "expressible", 1, on,
            PlantedDefect("lookahead", "next bar leaked", "lag_stress_failed"),
        ),
    ]  # fmt: skip

    def row(case: str, rep: int, validated: bool | None, **more: object) -> dict[str, object]:
        base = _m2(case, validated, (0.09, 0.09), (0.001, 0.001))
        return base | {"rep": rep, "stages": {"candidate": validated is not None}} | more

    rows = [
        row("slow", 0, True),
        row("slow", 1, None),
        row("null", 0, None),
        row("look", 0, False, defect="lookahead", lag_stress_failed=True),
    ]
    text = m2_report(rows, cases, title="M2 test", alpha_per_query=ALPHA_K)
    assert "| slow | planted | 2 | 1 | 0.500 | 0 | 0 |" in text
    assert "| null | null | 1 | 0 | 0.000 | 0 | 0 |" in text
    assert "| look | defect | 1 | 1 | 1.000 | 0 | 0 |" in text  # the leak reached the validator and was caught
    assert "심은 알파 배치(분모): 2, 현 규칙 통과: 1" in text
    # ADR-076 addendum 3: the lag-rule survival section (the fixture row has no holdout SR: C4 cannot keep it)
    assert "## ADR-076 lag 규칙별 생존" in text and "| OLD | 1 | 0 | 1.000 |" in text
    assert "- C4(0.25) = 그리고 p < 0.05, SR_lag >= 0.25 x SR_h(등록 규칙)" in text
    assert "- 안 B의 기준: 스트레스 p < 0.0025(검증기와 같은 비교)" in text
    assert "| C4(0.25) | 0 | 1 | 0.000 |" in text
    old = [row("slow", 0, True) | {"verdict_detail": None}]
    with pytest.raises(ValueError, match="verdict_detail"):
        m2_report(old, cases, title="M2 test", alpha_per_query=ALPHA_K)

    # user decision 2026-12-06 (4) and its review: the doubling is read from the rows, allowed once, and only after
    # the whole registered set ran without a leaked batch at the validator
    quiet = [row("slow", 0, True), row("slow", 1, None), row("null", 0, None), row("look", 0, None, defect="lookahead")]
    assert [m2_reps(c, lookahead_doubled=True) for c in cases] == [2, 1, 2]
    assert [m2_reps(c, lookahead_doubled=False) for c in cases] == [2, 1, 1]
    assert not lookahead_doubled_in(quiet, cases)
    assert lookahead_x2_problem(quiet, cases, alpha_per_query=ALPHA_K) is None
    assert "extend_lookahead" in m2_report(quiet, cases, title="M2", alpha_per_query=ALPHA_K)
    incomplete = lookahead_x2_problem(quiet[:-1], cases, alpha_per_query=ALPHA_K)
    assert incomplete is not None and "not complete" in incomplete
    leaked = lookahead_x2_problem(rows, cases, alpha_per_query=ALPHA_K)
    assert leaked is not None and "reached the validator" in leaked
    extended = [*quiet, row("look", 1, None, defect="lookahead")]
    assert lookahead_doubled_in(extended, cases)
    assert lookahead_x2_problem(extended, cases, alpha_per_query=ALPHA_K) is None  # a doubled run may continue
    again = m2_report(extended, cases, title="M2", alpha_per_query=ALPHA_K)  # no flag: the rows say it was doubled
    assert "**B**" in again and "extend_lookahead" not in again


def test_the_grid_centre_takes_the_lower_middle_of_every_axis_and_the_probes_sizing() -> None:
    """User decision 2026-12-06 (6): the probe point is the centre of the low_vol v5 grid with equal_capped."""
    from quant_research.strategy.space import space_of

    space = space_of("low_vol@1d/v5")
    point = grid_centre(space, sizing="equal_capped")
    assert point.family == "low_vol@1d/v5"
    assert point.params_dict() == {"quantile": 0.75, "window": 48.0}  # 8 quantiles: the lower middle; 3 windows
    assert point.struct_dict() == {
        "band": 200,
        "rebalance": 3,
        "side": "long_short",
        "sizing": "equal_capped",
        "smooth": 3,
        "time_stop": 5,
        "universe_n": 50,
    }
    assert grid_centre(space).struct_dict()["sizing"] == "portfolio_vol_target:40"  # the axis's own centre
    with pytest.raises(ValueError, match="no sizing"):
        grid_centre(space, sizing="kelly")
    assert repeat_cells() == {"slow_reversion": "mean_reversion", "cross": "low_vol"}


def _probe_rows(z_of: Mapping[str, list[float | None]]) -> list[dict[str, object]]:
    return [
        {"mode": "probe", "null": v, "rep": rep, "probe_z": z, "z": 0.0}
        for v, zs in z_of.items()
        for rep, z in enumerate(zs)
    ]


def test_the_probe_summary_waits_for_every_pair_and_drops_a_replication_with_a_failed_variant() -> None:
    """ADR-074 decision 3: the four variants are paired by replication; a failed run takes its whole replication
    out, so the means compare the same markets."""
    full = {v: [0.5, 0.7, None if v == "block1" else 0.6, 0.4] for v in PROBE_VARIANTS}
    s = probe_summary(_probe_rows(full), reps=4, margin=PROBE_MARGIN)
    assert s["complete"] is True and (s["paired"], s["dropped"]) == (3, 1)
    variants = cast(dict[str, dict[str, object]], s["variants"])
    assert variants["bootstrap"]["mean"] == pytest.approx((0.5 + 0.7 + 0.4) / 3)
    assert s["finding"] in ("H5", "between_blocks", "directionless", "not_reproduced", "unexplained")
    short: dict[str, list[float | None]] = {v: [0.5, 0.7] for v in PROBE_VARIANTS}
    assert probe_summary(_probe_rows(short), reps=4, margin=PROBE_MARGIN) == {"complete": False, "missing": 8}
    # review of step 13: fewer than 2 complete pairs (a smoke run, or every probe failed) is reported, not a crash
    smoke = probe_summary(_probe_rows({v: [0.5] for v in PROBE_VARIANTS}), reps=1, margin=PROBE_MARGIN)
    assert (smoke["paired"], smoke["dropped"], smoke["finding"]) == (1, 0, None)
    failed: dict[str, list[float | None]] = {v: [None, None, None] for v in PROBE_VARIANTS}
    dead = probe_summary(_probe_rows(failed), reps=3, margin=PROBE_MARGIN)
    assert (dead["complete"], dead["paired"], dead["dropped"], dead["finding"]) == (True, 0, 3, None)


def test_a_probe_row_can_be_resumed_under_the_runs_own_variant_checks() -> None:
    """Review of step 13: a probe row carries the run's variant keys (so a restarted run's `variant_problem` accepts
    it) and names its null under `null`, not under the key the run variant uses."""
    from quant_research.validator.funnel_power import variant_problem

    run_variant: dict[str, object] = {"space_version": 5, "n_rule": "raw", "trial": True}
    row: dict[str, object] = {"mode": "probe", "alpha": "none", "z": 0.0, "family": "low_vol", "rep": 0}
    row |= {"null": "neutral", "probe_z": 0.3, "seed": 61} | run_variant
    assert variant_problem([row], "trial", run_variant) is None
    assert variant_problem([{k: v for k, v in row.items() if k not in run_variant}], "trial", run_variant) is not None


def test_the_repetition_summary_reads_recoveries_per_market_and_search_seed() -> None:
    """ADR-072 decision 5: recovery = the validator passed; the bound is reported with the stop level 0.15 and with
    whether it may be used for an absence with power (it may not: its coverage is unconfirmed)."""

    def rows(alpha: str, table: list[list[bool]]) -> list[dict[str, object]]:
        return [
            {"alpha": alpha, "rep": m, "search_seed": k, "validated": hit}
            for m, row in enumerate(table)
            for k, hit in enumerate(row)
        ]

    stuck = [[m % 3 == 0] * 5 for m in range(43)]  # a market recovers under every seed or under none
    quiet = [[False] * 5 for _ in range(43)]
    s = repetition_summary([*rows("slow_reversion", stuck), *rows("cross", quiet)], markets=43, seeds=5)
    slow = cast(dict[str, object], s["slow_reversion"])
    assert slow["rho"] == pytest.approx(1.0) and slow["upper"] == 1.0 and slow["above_stop"] is True
    assert slow["usable_for_absence"] is False and slow["method"] == "icc1-exact-F"
    assert cast(dict[str, object], s["cross"])["rho"] is None  # no recovery at all: no estimate
    partial = repetition_summary(rows("slow_reversion", stuck[:40]), markets=43, seeds=5)
    assert partial["slow_reversion"] == {"complete": False, "missing": 15}
    assert partial["cross"] == {"complete": False, "missing": 215}


def test_the_calibration_feedback_compares_an_m2_run_with_its_baseline_case_by_case() -> None:
    """ADR-076's connection: M2 rows -> summarize -> detect_regression. A planted case whose recovery fell from
    20/20 to 5/20 is a regression under a tolerance of 0.2; the same rows against themselves pass."""
    from quant_research.brain.calibration_set import CalibrationCase, ChangeKind, Tolerance

    on: frozenset[ChangeKind] = frozenset({"code"})
    cases = [CalibrationCase("slow", "slow_reversion", 4.0, "mean_reversion", "expressible", 20, on)]

    def run(hits: int) -> list[dict[str, object]]:
        return [
            _m2("slow", rep < hits, (0.09, 0.09), (0.001, 0.001)) | {"rep": rep, "stages": {"candidate": True}}
            for rep in range(20)
        ]

    tol = Tolerance(0.2, 0.1, 0.25, 0.5)
    same = "\n".join(m2_regression_lines(run(20), run(20), cases, tol))
    worse = "\n".join(m2_regression_lines(run(20), run(5), cases, tol))
    assert "판정: **pass**" in same and "| slow | pass |" in same
    assert "판정: **regression**" in worse and "| slow | regression |" in worse


def _defect_set() -> tuple[list[object], Callable[..., dict[str, object]]]:
    """A small M2 set with the three defects (2 replications each) and a row maker for it."""
    from quant_research.brain.calibration_set import CalibrationCase, ChangeKind, PlantedDefect

    on: frozenset[ChangeKind] = frozenset({"code"})
    cases: list[object] = [
        CalibrationCase("slow", "slow_reversion", 4.0, "mean_reversion", "expressible", 1, on),
        CalibrationCase(
            "look", "none", 0.0, "momentum", "null", 2, on,
            PlantedDefect("lookahead", "next bar leaked", "lag_stress_failed"),
        ),
        CalibrationCase(
            "over", "none", 0.0, "mean_reversion", "null", 2, on,
            PlantedDefect("overfit", "research-only alpha", "not_validated"),
        ),
        CalibrationCase(
            "short", "cross", 6.0, "low_vol", "expressible", 2, on,
            PlantedDefect("short_holdout", "holdout too short", "insufficient"),
        ),
    ]  # fmt: skip
    defect_of = {"look": "lookahead", "over": "overfit", "short": "short_holdout"}

    def row(case: str, rep: int, validated: bool | None, **more: object) -> dict[str, object]:
        base = _m2(case, validated, (0.09, 0.09), (0.001, 0.001), defect=defect_of.get(case))
        return base | {"rep": rep, "stages": {"candidate": validated is not None}} | more

    return cases, row


def test_m2_validity_follows_the_registered_rule_for_a_defect_that_never_reaches_the_validator() -> None:
    """ADR-076 addendum 2 (user decision 2026-12-07, 3): a missed defect makes the M2 invalid; an overfit case with
    no batch at the validator is doubled once, and if it still has none it is closed as unconfirmed while the M2 is
    judged by the lookahead and the short holdout, each of which must reach the validator at least once."""
    from quant_research.brain.calibration_set import CalibrationCase
    from quant_research.validator.funnel_power import (
        OVERFIT_EXTENSION,
        m2_validity,
        overfit_doubled_in,
        overfit_x2_problem,
    )

    made, row = _defect_set()
    cases = cast(list[CalibrationCase], made)
    caught = [
        row("slow", 0, True),
        row("look", 0, False, lag_stress_failed=True),
        row("look", 1, None),
        row("short", 0, False, insufficient=True),
        row("short", 1, None),
    ]
    over_quiet = [row("over", 0, None), row("over", 1, None)]
    assert OVERFIT_EXTENSION == 2
    assert [m2_reps(c, lookahead_doubled=False, overfit_doubled=True) for c in cases] == [1, 2, 4, 2]
    assert [m2_reps(c, lookahead_doubled=True, overfit_doubled=False) for c in cases] == [1, 4, 2, 2]

    v = m2_validity([*caught, *over_quiet], cases)
    assert v.verdict == "extend_overfit" and v.defects["overfit"] == (0, 0, 2)  # (caught, reached, ran)
    assert v.defects["lookahead"] == (1, 1, 2) and v.defects["short_holdout"] == (1, 1, 2)
    assert overfit_x2_problem([*caught, *over_quiet], cases) is None and not overfit_doubled_in(over_quiet, cases)
    incomplete = overfit_x2_problem([*caught, over_quiet[0]], cases)
    assert incomplete is not None and "not complete" in incomplete
    assert m2_validity([*caught, over_quiet[0]], cases).verdict == "incomplete"

    doubled = [*caught, *over_quiet, row("over", 2, None)]
    assert overfit_doubled_in(doubled, cases) and overfit_x2_problem(doubled, cases) is None  # may be continued
    assert m2_validity(doubled, cases).verdict == "incomplete"  # replication 3 of the doubled case is missing
    closed = m2_validity([*doubled, row("over", 3, None)], cases)
    assert closed.verdict == "valid_overfit_unconfirmed" and closed.defects["overfit"] == (0, 0, 4)

    reached = [*caught, row("over", 0, False), row("over", 1, None)]
    assert m2_validity(reached, cases).verdict == "valid"
    refused = overfit_x2_problem(reached, cases)
    assert refused is not None and "reached the validator" in refused
    passed_overfit = [*caught, row("over", 0, True), row("over", 1, None)]
    assert m2_validity(passed_overfit, cases).verdict == "invalid"  # ADR-067 decision 6: a defect got through
    leaked = [row("slow", 0, True), row("look", 0, True), row("look", 1, None), *caught[3:], *over_quiet]
    assert m2_validity(leaked, cases).verdict == "invalid"  # a miss outranks the doubling

    no_leak = [row("slow", 0, True), row("look", 0, None), row("look", 1, None), *caught[3:], *over_quiet]
    assert m2_validity(no_leak, cases).verdict == "extend_lookahead"  # the older rule comes first
    still_none = [*no_leak, row("look", 2, None), row("look", 3, None)]
    assert m2_validity(still_none, cases).verdict == "undetermined"
    no_short = [*caught[:3], row("short", 0, None), row("short", 1, None), *over_quiet]
    assert m2_validity(no_short, cases).verdict == "undetermined"  # the judging defects must reach the validator

    text = m2_report([*doubled, row("over", 3, None)], cases, title="M2", alpha_per_query=ALPHA_K)
    assert "## M2 유효 판정" in text and "**valid_overfit_unconfirmed**" in text
    assert "| overfit | 0 | 0 | 4 |" in text and "| lookahead | 1 | 1 | 2 |" in text


def test_the_m2_recheck_is_registered_with_its_own_seed_and_tolerance() -> None:
    """ADR-076 addendum 2 / 3: the M2 after the validator change runs on seed 68 (63 was the re-run that chose option
    B, 67 the re-check under B), with the tolerance registered before its rows exist (user decision 2026-12-07)."""
    from quant_research.brain.calibration_set import Tolerance
    from quant_research.validator.funnel_power import (
        M2_SEED_HISTORY,
        M2_TOLERANCE,
        M4B_SETTINGS_DIGEST,
        v2_registered_problem,
    )

    # ADR-076 addendum 3: the M2 after the change to C4(0.25) runs on seed 68; 67 (the re-check under B) is history
    assert V2_SEEDS == {"m4": 66, "m2": 68, "probe": 64}
    assert M2_SEED_HISTORY == {"rerun_v21": 63, "recheck_b": 67}
    assert Tolerance(0.10, 0.05, 0.10, 0.0) == M2_TOLERANCE

    def problem(seed: int) -> str | None:
        return v2_registered_problem(
            m2=True, probe=False, source="neutral", cost=V2_COST, seed=seed, reps=None, base_window=False
        )

    assert problem(68) is None
    for done in (63, 67):  # the finished re-run and re-check are not registered runs any more
        old = problem(done)
        assert old is not None and f"seed {done}" in old
    # the M4b files were measured under the settings hash of 2026-12-06 and stay judged under it
    assert M4B_SETTINGS_DIGEST == "e4cade98532c95955da420f8d5e53437ad1e83e5af2e233bff75e33770ff0241"


# ---- M4b: the S1 exposure switch off against on (ADR-070 decision 4)

# a small design: 2 rule cells x 12 replications judged, 10 base replications (z 3, model cells), 4 null families x 3
M4B_N, M4B_BASE, M4B_NULL_N = 12, 10, 3
RULE = (("slow_reversion", "mean_reversion"), ("cross", "low_vol"))
Row = dict[str, object]


def _points(rep: int, *, sign: float = 1.0) -> list[Row]:
    """Three finished S2 points whose S1 proxy orders them as (sign > 0) or against (sign < 0) their exposure."""
    return [{"proxy": 0.01 * (rep + k), "gross": 0.5 + sign * 0.02 * (rep + k), "status": "done"} for k in range(3)]


def _signal(hits: int, *, sparse: int = 0, empty: int = 0, model_hits: int = 0, z3_hits: int = 0) -> list[Row]:
    """One run's signal rows. Rule cells at z 4: `M4B_N` replications, the first `hits` recovered; of the base
    mean_reversion batches the last `sparse` ended sparse and the `empty` before them sent nothing to S2
    (`no_signal`). Model cells at z 4 and every cell at z 3: the base replications."""
    rows: list[Row] = []
    for alpha, family in RULE:
        for rep in range(M4B_N):
            mr = family == "mean_reversion" and rep < M4B_BASE
            is_sparse = mr and rep >= M4B_BASE - sparse
            is_empty = mr and not is_sparse and rep >= M4B_BASE - sparse - empty
            row: Row = {"alpha": alpha, "z": 4.0, "family": family, "rep": rep}
            row |= {"cause": "sparse" if is_sparse else "no_signal" if is_empty else "candidate"}
            row |= {"validated": rep < hits and not (is_sparse or is_empty)}
            rows.append(row | {"s2_points": [] if is_empty else _points(rep)})
        for rep in range(M4B_BASE):
            for model in ("combo", "ridge"):
                cell: Row = {"alpha": alpha, "z": 4.0, "family": model, "rep": rep, "cause": "candidate"}
                rows.append(cell | {"validated": rep < model_hits, "s2_points": _points(rep)})
            for family3 in (family, "combo", "ridge"):
                low: Row = {"alpha": alpha, "z": 3.0, "family": family3, "rep": rep, "cause": "candidate"}
                rows.append(low | {"validated": rep < z3_hits, "s2_points": _points(rep, sign=-1.0)})
    return rows


def _nulls(candidates: int, passes: int) -> list[Row]:
    rows: list[Row] = []
    for f in ("mean_reversion", "low_vol", "combo", "ridge"):
        for rep in range(M4B_NULL_N):
            row: Row = {"alpha": "none", "z": 0.0, "family": f, "rep": rep, "cause": "no_signal", "validated": None}
            rows.append(row | {"s2_points": _points(rep, sign=-1.0)})
    for i in range(candidates):
        rows[i] |= {"cause": "candidate", "validated": i < passes}
    return rows


def _m4b(off: list[Row], on: list[Row], boot: list[Row]) -> M4bResult:
    return m4b_judgment(off, on, boot, reps=M4B_N, base_reps=M4B_BASE, null_reps=M4B_NULL_N)


def _judge(
    off_hits: int = 6,
    on_hits: int = 6,
    *,
    sparse: int = 2,
    empty: int = 1,
    neutral: tuple[int, int] = (3, 1),
    boot: tuple[int, int] = (2, 0),
    model_on: int = 0,
) -> M4bResult:
    off = [*_signal(off_hits, model_hits=5, z3_hits=1), *_nulls(0, 0)]
    on = [*_signal(on_hits, sparse=sparse, empty=empty, model_hits=model_on), *_nulls(*neutral)]
    return _m4b(off, on, _nulls(*boot))


def test_m4b_adopts_only_when_all_four_registered_conditions_hold() -> None:
    """ADR-070 decision 4 at its bounds: 3 unexposed batches, 3 false candidates and 1 false pass, a recovery
    difference of 0, a proxy that orders the judged batches' S2 points as their exposure does."""
    r = _judge()
    assert r.verdict == "adopt" and r.waiting == ()
    assert [bool(r.conditions[k]["ok"]) for k in "abcd"] == [True, True, True, True]
    assert r.conditions["a"] == {"ok": True, "sparse": 3, "of": M4B_BASE}
    assert (r.conditions["b"]["candidates"], r.conditions["b"]["passes"]) == (3, 1)
    assert r.conditions["c"]["pairs"] == 2 * M4B_N and r.conditions["c"]["difference"] == 0.0
    assert r.conditions["d"]["rho"] == pytest.approx(1.0)


def test_m4b_condition_a_counts_a_batch_the_switch_only_relabelled() -> None:
    """With the switch on, a batch whose S1 points all miss the bar sends nothing to S2 and is `no_signal`, not
    `sparse` (`campaign.classify`): (a) counts it all the same, so the label alone cannot meet the condition."""
    assert m4b_unexposed({"cause": "sparse", "s2_points": _points(0)})
    assert m4b_unexposed({"cause": "no_signal", "s2_points": []})
    assert m4b_unexposed({"cause": "no_signal", "s2_points": [{"status": "rejected"}]})
    assert not m4b_unexposed({"cause": "no_signal", "s2_points": _points(0)})  # judged, and found nothing
    relabelled = _judge(sparse=0, empty=4)
    assert relabelled.verdict == "reject" and relabelled.conditions["a"] == {"ok": False, "sparse": 4, "of": M4B_BASE}
    assert relabelled.report_only["sparse_family_causes"] == {
        "off": {"candidate": M4B_BASE},
        "on": {"candidate": M4B_BASE - 4, "no_signal": 4},
    }


def test_m4b_judges_only_the_rule_cells_and_reports_the_rest_apart() -> None:
    """User decisions 2026-12-06: the switch never touches a model cell, so the model cells' recoveries do not move
    (c); z 3 is reported; (d) reads the S2 points of the judged batches only (the z 3, model and null rows of the
    off run order their points against the proxy here and change nothing)."""
    r = _judge(model_on=0)
    assert r.conditions["c"]["pairs"] == 2 * M4B_N
    assert r.report_only["model_cells_z4"] == {"pairs": 4 * M4B_BASE, "off": 20, "on": 0}
    assert r.report_only["z3"] == {"pairs": 2 * M4B_BASE, "off": 2, "on": 0}
    assert r.conditions["d"] == {"ok": True, "rho": pytest.approx(1.0), "points": 2 * M4B_N * 3}


def test_m4b_rejects_when_one_condition_misses() -> None:
    cases = [
        (_judge(sparse=4, empty=0), "a"),
        (_judge(neutral=(4, 0)), "b"),
        (_judge(neutral=(3, 0), boot=(2, 2)), "b"),  # the other null's passes: the larger of each number
        (_judge(on_hits=2), "c"),
    ]
    for r, failed in cases:
        assert r.verdict == "reject"
        assert [k for k in "abcd" if not r.conditions[k]["ok"]] == [failed]
    off = [*_signal(6), *_nulls(0, 0)]
    for row in off:  # no S2 point with a proxy: no estimate is not a pass
        row["s2_points"] = [{"status": "done", "gross": 0.2, "proxy": None}]
    blind = _m4b(off, [*_signal(6), *_nulls(0, 0)], _nulls(0, 0))
    assert blind.verdict == "reject" and blind.conditions["d"] == {"ok": False, "rho": None, "points": 0}


def test_m4b_waits_for_every_judged_batch_and_judges_nothing_before() -> None:
    """The design is read as a set of batches: a missing one is `waiting`, whatever the row count."""
    off, on = [*_signal(6), *_nulls(0, 0)], [*_signal(6), *_nulls(0, 0)]
    short = [r for r in off if not (r["family"] == "low_vol" and r["z"] == 4.0 and cast(int, r["rep"]) >= M4B_BASE)]
    r = _m4b(short, on, _nulls(0, 0)[:-1])
    assert r.verdict == "waiting" and r.conditions == {}
    assert r.waiting == (
        f"off: {M4B_N - M4B_BASE} of {2 * M4B_N} z 4 rule-cell batches are missing",
        f"on-boot: 1 of {4 * M4B_NULL_N} bootstrap null batches are missing",
    )
    assert "판정하지 않는다" in render_m4b(r)
    only_z4 = [x for x in off if x["z"] == 4.0 and x["family"] not in ("combo", "ridge")]
    assert _m4b(only_z4, on, _nulls(0, 0)).verdict == "adopt"  # the reported rows are not part of the judgment


def test_m4b_refuses_a_batch_written_twice_or_outside_the_design() -> None:
    """A doubled batch is never overwritten silently and a batch of another design is never counted: both mean the
    file is not the run it is given as (two processes on one state file, another family, more replications)."""
    off, on, boot = [*_signal(6), *_nulls(0, 0)], [*_signal(6), *_nulls(0, 0)], _nulls(0, 0)
    twice = [*off, off[0] | {"validated": False}]
    with pytest.raises(ValueError, match="off: 1 batches are there more than once"):
        _m4b(twice, on, boot)
    padded = [*boot[:-1], boot[0]]  # 12 rows again, one batch doubled and one missing
    with pytest.raises(ValueError, match="on-boot: 1 batches are there more than once"):
        _m4b(off, on, padded)
    other: list[Row] = [*on, {"alpha": "none", "z": 0.0, "family": "breakout", "rep": 0, "cause": "no_signal"}]
    with pytest.raises(ValueError, match="on: 0 batches are there more than once, 1 outside the design"):
        _m4b(off, other, boot)
    beyond: list[Row] = [*off, {"alpha": "cross", "z": 4.0, "family": "low_vol", "rep": M4B_N, "cause": "candidate"}]
    with pytest.raises(ValueError, match="outside the design"):
        _m4b(beyond, on, boot)


def test_the_registered_m4b_design_is_258_pairs_and_888_null_batches() -> None:
    pairs = m4b_pair_keys()
    assert len(pairs) == len(set(pairs)) == 258 and {k[2] for k in pairs} == {"mean_reversion", "low_vol"}
    assert {k[1] for k in pairs} == {4.0} and max(k[3] for k in pairs) == 128
    assert len(set(m4b_null_keys())) == 888


def test_an_m4b_row_must_be_of_the_registered_run_its_file_is_given_as() -> None:
    """Review finding 1: source and switch are not enough. A trial row, another M1 kind, other settings, seed or
    cost table, or a budget-probe row would judge another comparison."""
    v2 = {"source": "neutral-v1", "switch": "s1_exposure", "cost": "cost-cal-v1:x", "s1_count": None}
    key: Row = {"alpha": "cross", "z": 4.0, "family": "low_vol", "rep": 0}
    row: Row = key | {"m1": "m1a", "settings_digest": "d1", "seed": 62, "v2": v2}

    def problem(r: Row, *, switch: str | None = "s1_exposure", source: str = "neutral") -> str | None:
        return m4b_row_problem(r, source=source, switch=switch, digest="d1", seed=62, cost="cost-cal-v1:x")

    assert problem(row) is None
    bad: list[Row] = [
        row | {"trial": True},
        row | {"m1": "m1b"},
        row | {"settings_digest": "d0"},
        row | {"seed": 9},
        {k: v for k, v in row.items() if k != "seed"},
        {k: v for k, v in row.items() if k != "v2"},
        row | {"v2": v2 | {"cost": "prior"}},
        row | {"v2": v2 | {"s1_count": 120}},
        row | {"v2": v2 | {"source": "bootstrap"}},
    ]
    for r in bad:
        assert problem(r) is not None, r
    for name, value in (("rep", None), ("rep", 1.5), ("rep", True), ("z", "4"), ("alpha", 3), ("family", None)):
        broken = {k: v for k, v in row.items() if k != name} | ({} if value is None else {name: value})
        assert problem(broken) == "no batch key (alpha, z, family, rep)", (name, value)
    assert problem(row | {"z": 4}) is None  # JSON may hold a whole-number strength as an int
    assert problem(row, switch=None) == "v2.switch 's1_exposure', not None"
    assert problem(row, source="bootstrap") == "v2.source 'neutral-v1', not 'bootstrap'"


def test_the_paired_bound_and_the_m4b_report() -> None:
    mean, se, lower = paired_wald([True, True, False, False], [True, False, False, False])
    assert mean == pytest.approx(-0.25) and se == pytest.approx(0.25)
    assert lower == pytest.approx(-0.25 - 1.6448536 * 0.25)
    assert paired_wald([True, False], [True, False]) == (0.0, 0.0, 0.0)
    with pytest.raises(ValueError):
        paired_wald([True], [True])
    text = render_m4b(_judge(), sims=200, seed=1)
    assert "판정: **채택**" in text and "(a) mean_reversion" in text and "| KEEP 0.6 |" in text
    assert "모델 셀 z 4 회수" in text and "원인 분포" in text and "계산이다" in text
    assert "판정: **기각**" in render_m4b(_judge(sparse=4, empty=0), sims=200, seed=1)


def test_the_m4b_power_table_leaves_out_what_the_keep_assumption_cannot_hold() -> None:
    """Review finding 4: at a high base rate the paired model cannot give the new arm the asked rate, and the
    simulated difference would be another one. Those cells are None ("-"), never a number."""
    assert keep_feasible(0.5, 0.5, 0.6) and keep_feasible(0.5, 0.55, 0.8)
    assert not keep_feasible(0.9, 0.9, 0.6)  # 0.9 - 0.54 = 0.36 from the 0.1 baseline failures
    assert keep_feasible(0.0, 0.0, 0.6) and keep_feasible(0.0, 0.05, 0.8)  # base 0: nothing to keep, any rate holds
    assert not keep_feasible(1.0, 1.0, 0.6) and not keep_feasible(0.98, 1.03, 0.8)
    table = m4b_power_table(pairs=40, base=0.9, sims=50, seed=1)
    assert len(table) == 2 and all(len(r) == 4 for r in table) and table[0][2] is None
    # base 0: a negative difference cannot exist (the rate would fall below 0), 0 and +0.05 are computed
    assert [[p is None for p in r] for r in m4b_power_table(pairs=40, base=0.0, sims=50, seed=1)] == [
        [True, True, False, False],
        [True, True, False, False],
    ]
    mid = m4b_power_table(pairs=40, base=0.5, sims=200, seed=1)
    assert all(p is not None and 0.0 <= p <= 1.0 for r in mid for p in r)
    assert cast(float, mid[1][3]) >= cast(float, mid[1][0])  # more pass at +0.05 than at -0.05


def test_the_m4b_report_tool_refuses_a_wrong_file_and_writes_the_waiting_report(tmp_path: Path) -> None:
    """`--m4b-report` reads finished state files: every row must be of the registered run its option names, and an
    incomplete design is written as waiting, never judged."""
    tool = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "measure_funnel_power.py"))
    report = cast(Callable[[Path | None, Path | None, Path | None, Path | None, Path | None], int], tool["m4b_report"])
    from quant_research.validator.funnel_power import M4B_SETTINGS_DIGEST

    # the hash the M4b runs were measured under, not the current one (ADR-076 addendum 2 changed the current one)
    digest = M4B_SETTINGS_DIGEST
    current = cast(Callable[..., str], tool["settings_digest"])(v2=True)
    assert current != digest

    def state(name: str, source: str, switch: str | None, rows: list[Row], **extra: object) -> Path:
        path = tmp_path / name
        v2 = {"source": source, "switch": switch, "cost": V2_COST, "s1_count": None}
        base: Row = {"m1": "m1a", "settings_digest": digest, "seed": V2_SEEDS["m4"], "v2": v2}
        lines = [json.dumps(r | base | extra) for r in rows]
        path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        return path

    off = state("off.jsonl", "neutral-v1", None, [*_signal(6), *_nulls(0, 0)])
    on = state("on.jsonl", "neutral-v1", "s1_exposure", [*_signal(6), *_nulls(0, 0)])
    boot = state("boot.jsonl", "bootstrap", "s1_exposure", _nulls(0, 0))
    with pytest.raises(SystemExit, match="needs --off-state"):
        report(off, on, None, None, None)
    with pytest.raises(SystemExit, match="no such state file"):
        report(off, on, tmp_path / "missing.jsonl", None, None)
    with pytest.raises(SystemExit, match="switch None, not 's1_exposure'"):
        report(off, off, boot, None, None)  # the unswitched run given as the switched one
    trial = state("trial.jsonl", "neutral-v1", "s1_exposure", _signal(6), trial=True)
    with pytest.raises(SystemExit, match="a trial row"):
        report(off, trial, boot, None, None)
    old = state("old.jsonl", "bootstrap", "s1_exposure", _nulls(0, 0), settings_digest="abb55d3b")
    with pytest.raises(SystemExit, match="settings hash"):
        report(off, on, old, None, None)
    newer = state("newer.jsonl", "bootstrap", "s1_exposure", _nulls(0, 0), settings_digest=current)
    with pytest.raises(SystemExit, match="settings hash"):  # rows measured under the new validator rule: another run
        report(off, on, newer, None, None)
    doubled = state("doubled.jsonl", "bootstrap", "s1_exposure", [*_nulls(0, 0), _nulls(0, 0)[0]])
    with pytest.raises(SystemExit, match="more than once"):
        report(off, on, doubled, None, None)
    keyless = state("keyless.jsonl", "bootstrap", "s1_exposure", [{"alpha": "none", "z": 0.0, "family": "combo"}])
    with pytest.raises(SystemExit, match=r"keyless\.jsonl:1: no batch key"):  # which file, which line
        report(off, on, keyless, None, None)
    for name, text, why in (
        ("list.jsonl", "[1]\n", r"list\.jsonl:1: not a JSON object"),
        ("cut.jsonl", '{"alpha": "none", "z"\n', r"cut\.jsonl:1: not JSON"),
    ):
        (tmp_path / name).write_bytes(text.encode("utf-8"))
        with pytest.raises(SystemExit, match=why):
            report(off, on, tmp_path / name, None, None)
    late = state("late.jsonl", "bootstrap", "s1_exposure", _nulls(0, 0))
    late.write_bytes(late.read_bytes() + b'{"alpha": "none"}\n')
    with pytest.raises(SystemExit, match=rf"late\.jsonl:{4 * M4B_NULL_N + 1}: no batch key"):
        report(off, on, late, None, None)
    out = tmp_path / "m4b.md"
    assert report(off, on, boot, None, out) == 0
    assert "판정: **대기**" in out.read_text(encoding="utf-8")  # 12 replications are not the registered 129
    assert "목표 z와 실측 z" not in out.read_text(encoding="utf-8")
    # with the setup: the calibration check (target against measured z) is appended, never judged
    setup = tmp_path / "m4.setup.json"
    check = {"cross:4": calibration_check_record(4.0, 3.71, 0.045, 500)}
    setup.write_bytes(json.dumps({"calibration_check": check}).encode("utf-8"))
    with_setup = cast(Callable[..., int], tool["m4b_report"])
    assert with_setup(off, on, boot, None, out, setup) == 0
    text = out.read_text(encoding="utf-8")
    assert (
        "판정: **대기**" in text
        and "## 목표 z와 실측 z" in text
        and "| cross | 4 | 3.710 | 0.045 | -0.290 | 500 |" in text
    )


def test_the_calibration_check_records_the_measured_z_beside_its_target() -> None:
    """User decision 2026-12-06 (m4zero-v21, 3): the strength a calibration found is measured again on 500 fresh
    markets and written beside its target. It is a record for the reports, not a gate."""
    assert (V2_CALIBRATION_DRAWS, CALIBRATION_CHECK_DRAWS) == (32, 500)
    record = calibration_check_record(4.0, 3.71, 0.045, 500)
    assert record == {"target": 4.0, "mean": 3.71, "se": 0.045, "draws": 500, "gap": pytest.approx(-0.29)}
    lines = render_calibration_check(
        {"calibration_check": {"cross:4": record, "slow_reversion:3": calibration_check_record(3.0, 3.1, 0.04, 500)}}
    )
    assert lines[0] == "## 목표 z와 실측 z (보정 점검, 판정에 쓰지 않는다)"
    assert "| cross | 4 | 3.710 | 0.045 | -0.290 | 500 |" in lines
    assert "| slow_reversion | 3 | 3.100 | 0.040 | +0.100 | 500 |" in lines
    assert render_calibration_check({}) == [] and render_calibration_check({"calibration_check": "x"}) == []


def test_only_a_harness_v2_run_calibrates_with_32_draws() -> None:
    """The v1 runs (ADR-056..068) keep their 8 calibration draws: their strengths must stay what they were."""
    v1 = harness_v2_design(source="bootstrap", cost="prior", switch=None, budget_probe=False, strength_zero=False)
    assert v1 is None and calibration_draws(v1) == 8
    v2 = harness_v2_design(source="neutral", cost="prior", switch=None, budget_probe=False, strength_zero=True)
    assert v2 is not None and v2["calibration_draws"] == 32 and v2["strength_zero_rule"] == "interval99-4000"
    assert calibration_draws(v2) == 32
