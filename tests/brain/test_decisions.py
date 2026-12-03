import pytest

from quant_research.brain.decisions import (
    AI_ALLOWED,
    HUMAN_ONLY,
    NOBODY,
    AbsenceEvidence,
    CloseRule,
    RegistrationLimits,
    RegistrationState,
    SubmitInput,
    SubmitRule,
    closing,
    kinds_overview,
    may_register,
    submission,
    time_box,
)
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
