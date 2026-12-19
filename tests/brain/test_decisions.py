import pytest

from quant_research.brain.decisions import (
    AI_ALLOWED,
    CLOSED,
    HUMAN_ONLY,
    NOBODY,
    AbsenceEvidence,
    AreaEvidence,
    CloseRule,
    DirectionDecision,
    ExhaustRule,
    RegistrationLimits,
    RegistrationState,
    SourceState,
    SubmitInput,
    SubmitRule,
    area_state,
    budget_usage,
    closing,
    closing_order,
    direction_change,
    kinds_overview,
    may_register,
    source_states,
    submission,
    time_box,
)
from quant_research.brain.sources import InfoSourceSet
from quant_research.brain.utility import Action, Prices, break_even_p, utility

RULE = SubmitRule(min_p_pass=0.3, reserve_share=0.5, reserve_p_pass=0.6)


def sub(p: float, left: int, days_left: float = 300, economic: bool = True) -> SubmitInput:
    return SubmitInput(p, economic, left, 20, days_left, 600)


def test_submission_rules() -> None:
    assert submission(sub(0.9, 0), RULE)[0] == "hold"
    assert submission(sub(0.9, 20, economic=False), RULE)[0] == "reject"
    assert submission(sub(0.2, 20), RULE)[0] == "hold"
    assert submission(sub(0.4, 20), RULE)[0] == "submit"
    # half the epoch left, reserve = 0.5 * 0.5 * 20 = 5: with 5 left a p_pass 0.4 candidate waits, 0.7 goes
    assert submission(sub(0.4, 5), RULE)[0] == "hold"
    assert submission(sub(0.7, 5), RULE)[0] == "submit"
    # at the end of the epoch the reserve is gone
    assert submission(sub(0.4, 1, days_left=0), RULE)[0] == "submit"


def test_closing_rule() -> None:
    rule = CloseRule(min_batches=30, min_power=0.8, max_detectable_sr=0.12, max_undetermined_share=0.2)
    e = AbsenceEvidence(detectable_sr=0.10, power=0.8, batches=40, candidates=0, undetermined_share=0.05)
    assert closing(e, rule)[0] == "close"
    assert closing(AbsenceEvidence(0.10, 0.8, 40, 1, 0.0), rule)[0] == "keep"
    assert closing(AbsenceEvidence(0.10, 0.8, 10, 0, 0.0), rule)[0] == "keep"
    assert closing(AbsenceEvidence(0.10, 0.8, 40, 0, 0.5), rule)[0] == "undetermined"
    assert closing(AbsenceEvidence(None, 0.8, 40, 0, 0.0), rule)[0] == "undetermined"
    assert closing(AbsenceEvidence(0.20, 0.8, 40, 0, 0.0), rule)[0] == "keep"


EXHAUST = ExhaustRule(max_undetermined_share=0.3, min_power=0.8, rho_bound_usable=True)
UNCONFIRMED = ExhaustRule(max_undetermined_share=0.3, min_power=0.8, rho_bound_usable=False)


def area(
    batches: int = 27, *, cand: int = 0, und: float = 0.1, p: float | None = 0.083, rho: float | None = None
) -> AreaEvidence:
    return AreaEvidence(batches, 27, cand, und, p, rho)


def test_an_area_is_exhausted_only_when_its_budget_is_spent_with_no_r0_candidate() -> None:
    """ADR-072 decision 3 boundaries: budget B - 1 / B, undetermined share 0.3 / just above."""
    assert area_state(area(26), EXHAUST)[0] == "open"
    state, why = area_state(area(27), EXHAUST)
    assert state == "exhausted" and "not an absence" in why and "[0.083, " in why
    assert area_state(area(27, cand=1), EXHAUST)[0] == "open"
    assert area_state(area(27, und=0.3), EXHAUST)[0] == "exhausted"
    assert area_state(area(27, und=0.3001), EXHAUST)[0] == "undetermined"
    assert area_state(area(27, p=None), EXHAUST)[0] == "exhausted"


def test_only_a_measured_correlation_with_enough_effective_batches_is_an_absence_with_power() -> None:
    """ADR-072: p 0.083 needs K_eff 18.6; 27 batches at rho 0.01 give K_eff 21.3 (power about 0.84), at rho 0.054
    about 11.1 (0.62); without rho the independent bound 0.90 never counts."""
    assert area_state(area(27, rho=0.01), EXHAUST)[0] == "absent_with_power"
    assert area_state(area(27, rho=0.054), EXHAUST)[0] == "exhausted"
    assert area_state(area(27, rho=None), EXHAUST)[0] == "exhausted"


def test_an_unconfirmed_rho_bound_never_gives_an_absence_with_power() -> None:
    """User decision 2026-12-06 (1): without a simulated coverage >= 0.95 the bound is not used for that verdict;
    the area stays exhausted and the reason says the absence with power is undetermined."""
    state, why = area_state(area(27, rho=0.01), UNCONFIRMED)
    assert state == "exhausted" and "undetermined" in why and "not an absence" in why
    assert area_state(area(27, rho=0.054), UNCONFIRMED)[0] == "exhausted"


def _decide(
    closed_at: dict[str, int],
    *,
    cap: bool = False,
    used: float = 0.2,
    candidates: int = 0,
    last_candidate_ns: int | None = None,
) -> DirectionDecision:
    return direction_change(
        closed_at,
        last_candidate_ns=last_candidate_ns,
        n_cap_reached=cap,
        budget_used=used,
        candidates=candidates,
        run_of_closed=3,
        interim_share=0.5,
    )[0]


def test_only_the_n_cap_stops_the_run() -> None:
    """ADR-072 decision 4(a), kept by ADR-082 addendum 1: the N cap is the one automatic stop."""
    assert _decide({}, cap=True) == "stop"
    assert _decide({"a": 1, "b": 2, "c": 3}, cap=True, used=0.9) == "stop"  # a stop wins over review and report


def test_three_sources_closed_in_a_row_ask_for_a_human_review_and_never_stop() -> None:
    """ADR-082 addendum 1 decision 4 replaces ADR-072 4(b)'s stop (user decision 2026-12-19): a review signal; the
    campaign tick goes on."""
    decision, why = direction_change(
        {"price_volume": 30, "perp_spot_gap": 10, "positioning": 20},
        last_candidate_ns=None,
        n_cap_reached=False,
        budget_used=0.2,
        candidates=0,
        run_of_closed=3,
        interim_share=0.5,
    )
    assert decision == "review"
    assert why.index("perp_spot_gap") < why.index("positioning") < why.index("price_volume")  # closing order
    assert _decide({"a": 1, "b": 2}) == "continue"
    assert _decide({"a": 1, "b": 2, "c": 3}, used=0.9) == "review"  # a review wins over the interim report


def test_only_sources_closed_after_the_last_r0_candidate_count() -> None:
    """ADR-082 addendum 1 decision 4: an R0 candidate anywhere resets the run to 0."""
    closed = {"a": 10, "b": 20, "c": 30}
    assert _decide(closed, candidates=1, last_candidate_ns=15) == "continue"  # b, c after it: 2
    assert _decide({**closed, "d": 40}, candidates=1, last_candidate_ns=15) == "review"  # b, c, d
    assert _decide(closed, candidates=1, last_candidate_ns=30) == "continue"  # closed at the same time: not after
    assert _decide(closed, candidates=1, last_candidate_ns=5) == "review"


def test_half_the_campaign_s_usage_with_no_candidate_gives_an_interim_report_only() -> None:
    """ADR-072 decision 4(c) with ADR-082 addendum 3's usage: (N - start N) / (cap - start N), 0.5 included."""
    assert budget_usage(750, start_n=500, n_cap=1000) == pytest.approx(0.5, rel=1e-12)
    assert _decide({}, used=budget_usage(750, start_n=500, n_cap=1000)) == "interim_report"
    assert _decide({}, used=budget_usage(749, start_n=500, n_cap=1000)) == "continue"
    assert _decide({}, used=0.9, candidates=1, last_candidate_ns=1) == "continue"  # a candidate: no report
    assert budget_usage(726, start_n=494, n_cap=957) >= 0.5 > budget_usage(725, start_n=494, n_cap=957)  # c3's 726
    with pytest.raises(ValueError, match="cap"):
        budget_usage(500, start_n=500, n_cap=500)


@pytest.mark.parametrize("state", ["exhausted", "undetermined", "absent_with_power", "ended"])
def test_each_of_the_four_closed_family_states_closes_a_source(state: SourceState) -> None:
    """ADR-082 addendum 1 decision 3: exhausted, undetermined, absent_with_power and ended (budget left) are closed."""
    assert state in CLOSED
    sources = InfoSourceSet(groups={"s": ("a", "b")}, incomplete={}, partial={}, source_doc="t")
    assert source_states({"a": state, "b": "exhausted"}, sources) == {"s": "closed"}
    assert source_states({"a": state, "b": "open"}, sources) == {"s": "open"}
    assert source_states({"a": state}, sources) == {"s": "open"}  # a family the campaign never ran is not closed


def test_incomplete_families_are_left_out_of_their_source_and_a_source_of_only_them_is_excluded() -> None:
    """ADR-082 addendum 2 decision 3."""
    sources = InfoSourceSet(
        groups={"gap": ("funding_basis", "spot_basis"), "flow": ("taker_flow",)},
        incomplete={"spot_basis": "no spot", "taker_flow": "no taker"},
        partial={},
        source_doc="t",
    )
    states: dict[str, SourceState] = {"funding_basis": "exhausted", "spot_basis": "open", "taker_flow": "exhausted"}
    assert source_states(states, sources) == {"gap": "closed", "flow": "excluded"}
    assert "open" not in CLOSED


def test_closing_order_is_by_closing_time_then_name() -> None:
    assert closing_order({"c": 5, "a": 7, "b": 5}) == ["b", "c", "a"]


def test_time_box() -> None:
    assert time_box(10, 14) == "ok"
    assert time_box(15, 14) == "decide"


def test_registration_scope_matches_the_brain_review() -> None:
    assert not (AI_ALLOWED & HUMAN_ONLY) and not (AI_ALLOWED & NOBODY) and not (HUMAN_ONLY & NOBODY)
    ok = RegistrationState(this_cycle=0, this_week=0, calibration_ok=True, false_candidates_rising=False)
    lim = RegistrationLimits(per_cycle=3, per_week=10)
    assert may_register("new_cell", ok, lim)[0] == "ai"
    assert may_register("new_family", ok, lim)[0] == "human"
    assert may_register("validator_rule", ok, lim)[0] == "never"
    assert may_register("hard_limit", ok, lim)[0] == "never"
    no_cal = RegistrationState(0, 0, calibration_ok=False, false_candidates_rising=False)
    assert may_register("new_cell", no_cal, lim)[0] == "human"
    rising = RegistrationState(0, 0, calibration_ok=True, false_candidates_rising=True)
    assert "emergency" in may_register("new_cell", rising, lim)[1]
    full = RegistrationState(3, 3, calibration_ok=True, false_candidates_rising=False)
    assert may_register("param_range", full, lim)[0] == "human"
    assert len(kinds_overview()) == len(AI_ALLOWED) + len(HUMAN_ONLY) + len(NOBODY)


def test_utility_and_break_even() -> None:
    prices = Prices(trial=0.001, query=0.05, compute_hour=0.002)
    a = Action(p_true=0.5, value_if_true=1.0, loss_if_false=0.2, trials=10, queries=1, compute_hours=5)
    assert utility(a, prices) == pytest.approx(0.5 - 0.1 - 0.01 - 0.05 - 0.01)
    p = break_even_p(a, prices)
    assert p is not None
    assert utility(Action(p, 1.0, 0.2, 10, 1, 5), prices) == pytest.approx(0.0, abs=1e-12)
    with pytest.raises(ValueError):
        utility(Action(1.5, 1, 0, 0, 0, 0), prices)
    with pytest.raises(ValueError):
        utility(Action(0.5, -1, 0, 0, 0, 0), prices)
    assert break_even_p(Action(0.5, 0.01, 0.0, 100, 1, 0), prices) is None
