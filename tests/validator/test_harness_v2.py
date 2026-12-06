"""Harness v2 (t1impl2): the stricter of two nulls (ADR-071 decision 4), the probe's registered verdict (ADR-074
decision 4) and the same-market repetition correlation (ADR-072 decision 5)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import cast

import numpy as np
import pytest

from quant_research.validator.funnel_power import (
    PROBE_MARGIN,
    PROBE_VARIANTS,
    LagOptionTable,
    MeanTest,
    NullCount,
    budget_probed,
    choose_lag_option,
    funnel_columns,
    grid_centre,
    harness_v2_design,
    harness_v2_variant,
    lag_option_pass,
    lag_option_table,
    lookahead_doubled_in,
    lookahead_x2_problem,
    m2_regression_lines,
    m2_report,
    m2_reps,
    mean_test,
    null_count,
    probe_finding,
    probe_summary,
    render_m2,
    repeat_cells,
    repetition_correlation,
    repetition_summary,
    spearman_rho,
    strength_zero_problem,
    stricter_null,
    v2_variant_problem,
)


def test_a_v1_run_keeps_its_design_and_a_v2_run_names_source_clip_sign_and_cost() -> None:
    """ADR-071 decision 6, ADR-077 decision 8: no v2 option -> None (v1 setups unchanged)."""

    def design(source: str, cost: str) -> dict[str, object] | None:
        return harness_v2_design(source=source, cost=cost, switch=None, budget_probe=False, strength_zero=False)

    assert design("bootstrap", "prior") is None
    assert design("neutral", "prior") == {
        "harness": 2,
        "source": "neutral-v1",
        "cost": "prior",
        "winsor": 0.99,
        "sign_unit": "day-common",
    }
    boot = design("bootstrap", "cost-cal-v1:ecb38effb8f1")
    assert boot == {"harness": 2, "source": "bootstrap", "cost": "cost-cal-v1:ecb38effb8f1"}
    # review of step 4: the switch and the budget probe are not design keys (the off / on pair shares one setup)
    probe = harness_v2_design(
        source="neutral", cost="prior", switch="s1_exposure", budget_probe=True, strength_zero=False
    )
    assert probe == design("neutral", "prior")
    only_switch = harness_v2_design(
        source="bootstrap", cost="prior", switch="s1_exposure", budget_probe=False, strength_zero=False
    )
    assert only_switch == {"harness": 2, "source": "bootstrap", "cost": "prior"}  # still a v2 run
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
    """ADR-071 decision 5: both oracles |mean| <= 0.2 and <= 2 se; a failed check refuses even a trial."""
    ok = {"slow_reversion": {"mean": 0.05, "se": 0.07}, "cross": {"mean": -0.1, "se": 0.07}}
    bad = {"slow_reversion": {"mean": 0.16, "se": 0.07}, "cross": {"mean": -0.1, "se": 0.07}}  # 0.16 > 2 se
    assert strength_zero_problem(_setup("neutral-v1", ok), trial=False) is None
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
        {"point": {"p": 1}, "sr": 0.11, "gross": 0.25, "status": "done"},
        {"point": {"p": 2}, "sr": -0.02, "gross": 0.05, "status": "done"},
        {"point": {"p": 4}, "sr": 0.03, "gross": 0.12, "status": "done"},
        {"point": {"p": 5}, "sr": None, "gross": None, "status": "rejected"},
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
    """ADR-076 decision 3: A = both lag SRs >= c x SR_in (inclusive), B = both lag p <= alpha / k (inclusive)."""

    def passes(row: dict[str, object]) -> tuple[bool, bool, bool]:
        a = lag_option_pass(row, "A", alpha_per_query=ALPHA_K)
        b = lag_option_pass(row, "B", alpha_per_query=ALPHA_K)
        return a, b, lag_option_pass(row, "A+B", alpha_per_query=ALPHA_K)

    assert passes(_m2("c", True, (0.08, 0.09), (0.0025, 0.001))) == (True, True, True)  # both at their bounds
    assert passes(_m2("c", True, (0.0799, 0.09), (0.001, 0.001))) == (False, True, False)
    assert passes(_m2("c", True, (0.09, 0.09), (0.0026, 0.001))) == (True, False, False)
    assert passes(_m2("c", False, (0.5, 0.5), (0.0001, 0.0001))) == (False, False, False)  # current rule failed it
    assert passes(_m2("c", None, (0.5, 0.5), (0.0001, 0.0001))) == (False, False, False)  # never judged
    missing = _m2("c", True, (0.09, 0.09), (0.001, 0.001))
    missing["verdict_detail"] = {"c_floor": 0.08, "stress": {"lag+1": {"sr": 0.09, "p": 0.001}}}  # no lagx2
    assert passes(missing) == (False, False, False)
    with pytest.raises(ValueError, match="verdict_detail"):
        lag_option_pass({"validated": True}, "A", alpha_per_query=ALPHA_K)  # a v1 row cannot be recomputed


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
