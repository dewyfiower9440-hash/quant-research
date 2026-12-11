import dataclasses
import inspect
import math
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from importlib import resources
from pathlib import Path

import pytest

from quant_research.brain import absence_ledger as al
from quant_research.brain import balance as bl
from quant_research.brain import calibration_curve as cc
from quant_research.brain import calibration_set as cs
from quant_research.brain import hit_ledger as hl
from quant_research.brain import power_statement as ps
from quant_research.brain import review_report as rr
from quant_research.brain.balance import wilson_upper
from quant_research.brain.decisions import RegistrationLimits, RegistrationState, may_register
from quant_research.brain.hypotheses import Hypothesis, HypothesisError, load_library
from quant_research.brain.replay import ReplayResult

# ---------------------------------------------------------------- power statement


def test_wilson_interval_matches_reference_and_the_balance_upper_bound() -> None:
    iv = ps.wilson_interval(0, 111)
    assert iv is not None
    assert iv[0] == 0.0
    assert iv[1] == pytest.approx(wilson_upper(0, 111))
    lo, hi = ps.wilson_interval(8, 10) or (0.0, 0.0)
    assert lo == pytest.approx(0.4902, abs=1e-3) and hi == pytest.approx(0.9433, abs=1e-3)
    assert ps.wilson_interval(0, 0) is None
    with pytest.raises(ValueError):
        ps.wilson_interval(5, 4)


def test_min_detectable_z_needs_every_stronger_point_above_the_power() -> None:
    pts = [ps.DetectionPoint(2.0, 43, 43), ps.DetectionPoint(4.0, 30, 43), ps.DetectionPoint(6.0, 43, 43)]
    # z=2 alone looks perfect but z=4 is below the bar: only z=6 supports the statement
    assert ps.min_detectable_z(pts, power=0.8) == 6.0
    assert ps.min_detectable_z(pts, power=0.95) is None  # 43/43 lower bound is about 0.918
    assert ps.min_detectable_z([], power=0.8) is None
    with pytest.raises(ValueError):
        ps.min_detectable_z(pts, power=1.0)


def test_statement_says_found_absent_with_power_or_undetermined() -> None:
    strong = [ps.DetectionPoint(4.0, 40, 43), ps.DetectionPoint(6.0, 43, 43)]
    st = ps.state("H-001", found=0, points=strong, power=0.8, holdout_days=700)
    assert st.verdict == "absent_with_power"
    assert st.min_detectable_z == 4.0
    assert st.min_detectable_daily_sr == pytest.approx(4.0 / 700**0.5)
    assert st.achieved_lower is not None and st.achieved_lower >= 0.8
    assert "잡았을 것" in st.text and "z ≥ 4" in st.text
    weak = [ps.DetectionPoint(6.0, 5, 8)]
    und = ps.state("H-002", found=0, points=weak, power=0.8, holdout_days=None)
    assert und.verdict == "undetermined" and "판정 불가" in und.text and und.min_detectable_z is None
    assert ps.state("H-003", found=2, points=strong, power=0.8, holdout_days=None).verdict == "found"
    with pytest.raises(ValueError):
        ps.DetectionPoint(6.0, 9, 8)


# ---------------------------------------------------------------- calibration curve


def preds(p: float, n: int, k: int) -> list[cc.Prediction]:
    return [cc.Prediction(p, i < k) for i in range(n)]


def test_calibrated_funnel_has_small_error_and_overconfident_one_is_flagged() -> None:
    good = preds(0.2, 50, 10) + preds(0.8, 50, 40)
    c = cc.calibrate(good, n_bins=10, min_count=10, max_ece_pp=10.0, min_dense_share=0.5)
    assert c.verdict == "calibrated" and c.ece_dense_pp == pytest.approx(0.0)
    over = preds(0.9, 50, 25) + preds(0.1, 50, 5)  # says 90 %, gets 50 %
    o = cc.calibrate(over, n_bins=10, min_count=10, max_ece_pp=10.0, min_dense_share=0.5)
    assert o.verdict == "miscalibrated"
    assert o.ece_dense_pp == pytest.approx(20.0)  # (50 * 40 + 50 * 0) / 100


T5_R1_RECORD: dict[str, object] = {  # the shape of run/precheck-t5-r1.json (2026-12-08), outcome fields only
    "precheck_id": "t5-r1",
    "trial": False,
    "list_sha256": "22fc6b17",
    "ingredients": [
        {"id": "dv-funding-carry", "eligible": False},
        {"id": "fl-taker-share", "eligible": False},
        {"id": "px-momentum", "eligible": False},
    ],
    "combinations": [],
    "judgement": None,
    "predictions": {"eligible": {"dv-funding-carry": 0.1, "fl-taker-share": 0.13, "px-momentum": 0.09}, "r0": 0.005},
}


def test_a_precheck_record_gives_one_point_per_ingredient_and_one_for_r0() -> None:
    """ADR-073 :1117 / ADR-075 (audit §2d-6): the pre-check's registered predictions go into the calibration curve.
    t5-r1: three ingredient points and the R0 point, all failed (no eligible ingredient, so no combination; the
    R0 prediction is unconditional, decisions.md :1615)."""
    points = cc.points_of_precheck(T5_R1_RECORD)
    assert [(p.kind, p.subject, p.prediction) for p in points] == [
        ("eligible", "dv-funding-carry", cc.Prediction(0.1, False)),
        ("eligible", "fl-taker-share", cc.Prediction(0.13, False)),
        ("eligible", "px-momentum", cc.Prediction(0.09, False)),
        ("r0", "t5-r1", cc.Prediction(0.005, False)),
    ]
    assert {(p.precheck_id, p.list_sha256) for p in points} == {("t5-r1", "22fc6b17")}
    passed = T5_R1_RECORD | {
        "ingredients": [{"id": "dv-funding-carry", "eligible": True}, {"id": "px-momentum", "eligible": False}],
        "judgement": {"passed": True},
        "predictions": {"eligible": {"dv-funding-carry": 0.1, "px-momentum": None}, "r0": 0.005},
    }
    got = cc.points_of_precheck(passed)  # an ingredient without a prediction gives no point
    assert [(p.kind, p.prediction.passed) for p in got] == [("eligible", True), ("r0", True)]


def test_a_re_run_supersedes_the_points_of_the_precheck_it_repeats() -> None:
    """c3fix2 (ADR-080 addendum 2): the original record judged with the code before funding_rule 2; its re-run
    (rerun_of) replaces it, so the same registered predictions are never counted twice. The table names the
    superseded record."""
    rerun = T5_R1_RECORD | {
        "precheck_id": "t5-r1b",
        "rerun_of": "t5-r1",
        "ingredients": [
            {"id": "dv-funding-carry", "eligible": True},
            {"id": "fl-taker-share", "eligible": False},
            {"id": "px-momentum", "eligible": False},
        ],
    }
    points, superseded = cc.points_of_prechecks([T5_R1_RECORD, rerun])
    assert superseded == {"t5-r1": "t5-r1b"}
    assert {p.precheck_id for p in points} == {"t5-r1b"} and len(points) == 4
    assert [p.prediction.passed for p in points if p.kind == "eligible"] == [True, False, False]
    alone, none = cc.points_of_prechecks([T5_R1_RECORD])
    assert none == {} and alone == cc.points_of_precheck(T5_R1_RECORD)
    with pytest.raises(ValueError, match="two re-runs"):
        cc.points_of_prechecks([T5_R1_RECORD, rerun, rerun | {"precheck_id": "t5-r1c"}])


def test_the_brain_and_the_precheck_tool_agree_on_what_a_re_run_supersedes() -> None:
    """The brain stays a pure module, so it computes the rule itself: it must match `search.precheck.superseded_by`."""
    from quant_research.search.precheck import superseded_by

    rerun = T5_R1_RECORD | {"precheck_id": "t5-r1b", "rerun_of": "t5-r1"}
    other = T5_R1_RECORD | {"precheck_id": "t5-r2"}
    trial = T5_R1_RECORD | {"precheck_id": "x", "trial": True, "rerun_of": "t5-r2"}
    for records in ([T5_R1_RECORD], [T5_R1_RECORD, rerun], [T5_R1_RECORD, rerun, other], [other, trial]):
        assert cc.superseded_by(records) == superseded_by(records)


def test_a_trial_or_unpredicted_precheck_record_is_refused() -> None:
    with pytest.raises(ValueError, match="trial"):
        cc.points_of_precheck(T5_R1_RECORD | {"trial": True})
    with pytest.raises(ValueError, match="predictions"):
        cc.points_of_precheck({k: v for k, v in T5_R1_RECORD.items() if k != "predictions"})


def test_ece_boundary_is_inclusive() -> None:
    xs = preds(0.5, 20, 8)  # 50 % stated, 40 % realised: exactly 10 %p
    assert cc.calibrate(xs, n_bins=10, min_count=5, max_ece_pp=10.0, min_dense_share=0.5).verdict == "calibrated"
    assert cc.calibrate(xs, n_bins=10, min_count=5, max_ece_pp=9.99, min_dense_share=0.5).verdict == "miscalibrated"


def test_sparse_bins_are_marked_and_cannot_carry_the_verdict() -> None:
    xs = preds(0.3, 30, 9) + preds(0.95, 3, 0)  # the 0.9 bin is badly wrong but has 3 predictions
    c = cc.calibrate(xs, n_bins=10, min_count=10, max_ece_pp=10.0, min_dense_share=0.5)
    sparse = [b for b in c.bins if b.sparse and b.n > 0]
    assert [b.lo for b in sparse] == [pytest.approx(0.9)]
    assert c.ece_dense_pp == pytest.approx(0.0)
    assert c.ece_pp is not None and c.ece_pp > 8.0  # the all-bin error still shows it
    mostly_sparse = preds(0.3, 4, 1) + preds(0.7, 4, 3)
    u = cc.calibrate(mostly_sparse, n_bins=10, min_count=10, max_ece_pp=10.0, min_dense_share=0.5)
    assert u.verdict == "undetermined"
    assert cc.calibrate([], n_bins=10, min_count=1, max_ece_pp=10.0, min_dense_share=0.5).verdict == "undetermined"
    assert cc.bins([cc.Prediction(1.0, True)], n_bins=4, min_count=1)[-1].n == 1
    md = cc.to_markdown(c)
    assert "| 0.9~1.0 | 3 |" in md and "예" in md
    with pytest.raises(ValueError):
        cc.Prediction(1.2, True)


# ---------------------------------------------------------------- calibration set


def fake_runner(
    *,
    recovered: Mapping[str, int],
    null_cands: Mapping[str, int],
    missed_defects: int = 0,
    failed: int = 0,
    defect_noncand: int = 0,
) -> cs.Runner:
    """A stand-in harness: the first `recovered[case]` reps of a planted case validate, etc. Like the real harness
    (tools/measure_funnel_power.py:476-492), `insufficient` / `lag_stress_failed` / `validated` are only filled for
    a candidate: the first `defect_noncand` reps of a defect case never become one."""

    def run(case: cs.CalibrationCase, rep: int) -> Mapping[str, object]:
        cause = "error" if rep < failed else "below_bar"
        row: dict[str, object] = {"cause": cause, "stages": {"candidate": False}, "validated": None}
        if case.kind == "planted" and rep < recovered.get(case.id, 0):
            row = {"cause": "candidate", "stages": {"candidate": True}, "validated": True}
        if case.kind == "null" and rep < null_cands.get(case.id, 0):
            row = {"cause": "candidate", "stages": {"candidate": True}, "validated": False}
        if case.defect is not None and rep >= defect_noncand:
            caught = rep - defect_noncand >= missed_defects
            row = {
                "cause": "candidate",
                "stages": {"candidate": True},
                "validated": not caught if case.defect.expected == "not_validated" else False,
                "insufficient": caught and case.defect.expected == "insufficient",
                "lag_stress_failed": caught and case.defect.expected == "lag_stress_failed",
            }
        if rep < failed:
            row["cause"] = "error"
        return row

    return run


SET = cs.PROPOSED_SET


def summary_of(runner: cs.Runner) -> dict[str, cs.CaseSummary]:
    return cs.summarize(SET.cases, cs.run_set(SET.cases, runner))


TOL = cs.Tolerance(
    max_recovery_drop=0.2, max_false_candidate_rise=0.1, max_failed_share=0.25, min_defect_candidate_share=0.5
)
BASE_REC = {"slow_rev-z6": 8, "cross-z6": 8, "slow_rev-z4": 6}


def test_defect_batches_that_never_became_candidates_are_not_judged() -> None:
    # review finding 1: the harness fills the defect flags only for candidates
    base = summary_of(fake_runner(recovered=BASE_REC, null_cands={}))
    one_early = summary_of(fake_runner(recovered=BASE_REC, null_cands={}, defect_noncand=1))
    rep = cs.detect_regression(base, one_early, TOL)
    assert rep.verdict == "pass"  # a batch the funnel dropped early is no missed defect
    assert rep.defect_detection == 1.0  # 9 / 9 candidate batches caught
    assert one_early["defect-overfit"].hits == 3  # the non-candidate batch is not counted as "not validated"
    none_reach = summary_of(fake_runner(recovered=BASE_REC, null_cands={}, defect_noncand=4))
    vac = cs.detect_regression(base, none_reach, TOL)
    assert vac.verdict == "undetermined"  # a defect that never reaches the validator tests nothing
    assert {f.case_id for f in vac.findings if f.verdict == "undetermined"} == {
        "defect-lookahead",
        "defect-overfit",
        "defect-short-holdout",
    }
    assert vac.defect_detection is None
    few = summary_of(fake_runner(recovered=BASE_REC, null_cands={}, defect_noncand=3))  # 1 / 4 reached: < 0.5
    assert cs.detect_regression(base, few, TOL).verdict == "undetermined"


def test_drops_inside_the_noise_are_not_regressions() -> None:
    # review finding 3: the Wilson guards must matter
    base = summary_of(fake_runner(recovered={**BASE_REC, "slow_rev-z4": 6}, null_cands={"null-low_vol": 2}))
    planted = summary_of(fake_runner(recovered={**BASE_REC, "slow_rev-z4": 4}, null_cands={"null-low_vol": 2}))
    # 6/8 -> 4/8 drops 0.25 > 0.2, but the Wilson upper bound of 4/8 (0.785) is above 0.75
    assert cs.detect_regression(base, planted, TOL).verdict == "pass"
    null = summary_of(fake_runner(recovered=BASE_REC, null_cands={"null-low_vol": 4}))
    # 2/8 -> 4/8 rises 0.25 > 0.1, but the Wilson lower bound of 4/8 (0.215) is below 0.25
    rep = cs.detect_regression(base, null, TOL)
    assert rep.verdict == "pass" and not rep.false_candidates_rising
    base1 = summary_of(fake_runner(recovered=BASE_REC, null_cands={"null-low_vol": 1}))
    up = summary_of(fake_runner(recovered=BASE_REC, null_cands={"null-low_vol": 3}))
    # 1/8 -> 3/8: lower bound 0.137 > 0.125 -> regression
    assert cs.detect_regression(base1, up, TOL).false_candidates_rising


def test_failed_share_at_the_limit_is_still_judged() -> None:
    base = summary_of(fake_runner(recovered=BASE_REC, null_cands={}))
    cur = summary_of(fake_runner(recovered=BASE_REC, null_cands={}, failed=2))  # 2/8 = 0.25 = limit
    by_case = {f.case_id: f.verdict for f in cs.detect_regression(base, cur, TOL).findings}
    assert by_case["null-low_vol"] == "pass"
    assert by_case["defect-overfit"] == "undetermined"  # 2/4 failed > 0.25


def test_unchanged_funnel_passes_and_enables_autonomy() -> None:
    base = summary_of(fake_runner(recovered=BASE_REC, null_cands={}))
    rep = cs.detect_regression(base, summary_of(fake_runner(recovered=BASE_REC, null_cands={})), TOL)
    assert rep.verdict == "pass" and rep.defect_detection == 1.0 and rep.undetermined_share == 0.0
    ok, rising = cs.registration_flags(rep)
    state = RegistrationState(0, 0, calibration_ok=ok, false_candidates_rising=rising)
    assert may_register("param_range", state, RegistrationLimits(3, 10))[0] == "ai"


def test_recovery_drop_is_a_regression_but_noise_is_not() -> None:
    base = summary_of(fake_runner(recovered=BASE_REC, null_cands={}))
    noisy = summary_of(fake_runner(recovered={**BASE_REC, "cross-z6": 7}, null_cands={}))
    assert cs.detect_regression(base, noisy, TOL).verdict == "pass"
    broken = summary_of(fake_runner(recovered={**BASE_REC, "cross-z6": 2}, null_cands={}))
    rep = cs.detect_regression(base, broken, TOL)
    assert rep.verdict == "regression"
    assert [f.case_id for f in rep.findings if f.verdict == "regression"] == ["cross-z6"]
    assert cs.registration_flags(rep) == (False, False)


def test_rising_null_false_candidates_trigger_the_emergency_stop() -> None:
    base = summary_of(fake_runner(recovered=BASE_REC, null_cands={}))
    cur = summary_of(fake_runner(recovered=BASE_REC, null_cands={"null-low_vol": 5}))
    rep = cs.detect_regression(base, cur, TOL)
    assert rep.verdict == "regression" and rep.false_candidates_rising
    ok, rising = cs.registration_flags(rep)
    decision, why = may_register("param_range", RegistrationState(0, 0, ok, rising), RegistrationLimits(3, 10))
    assert decision == "human" and "calibration" in why


def test_one_missed_planted_defect_is_a_regression() -> None:
    base = summary_of(fake_runner(recovered=BASE_REC, null_cands={}))
    cur = summary_of(fake_runner(recovered=BASE_REC, null_cands={}, missed_defects=1))
    rep = cs.detect_regression(base, cur, TOL)
    assert rep.verdict == "regression"
    assert rep.defect_detection == pytest.approx(9 / 12)
    assert {f.case_id for f in rep.findings if f.verdict == "regression"} == {
        "defect-lookahead",
        "defect-overfit",
        "defect-short-holdout",
    }


def test_failed_batches_and_missing_cases_are_undetermined_never_pass() -> None:
    base = summary_of(fake_runner(recovered=BASE_REC, null_cands={}))
    cur = summary_of(fake_runner(recovered=BASE_REC, null_cands={}, failed=4))  # 4/8 and 4/4 failed
    rep = cs.detect_regression(base, cur, TOL)
    assert rep.verdict == "undetermined" and rep.undetermined_share == 1.0
    assert cs.registration_flags(rep)[0] is False
    partial = {k: v for k, v in base.items() if k != "null-low_vol"}
    assert cs.detect_regression(base, partial, TOL).verdict == "undetermined"
    assert cs.detect_regression({}, {}, TOL).verdict == "undetermined"


def test_minimal_set_budget_and_row_parsing() -> None:
    space = cs.minimal_set(SET, "space")
    assert {c.id for c in space} == {"slow_rev-z6", "cross-z6", "slow_rev-z4", "null-mean_reversion", "null-low_vol"}
    assert len(cs.minimal_set(SET, "code")) == len(SET.cases)
    n, hours = cs.budget(SET.cases, seconds_per_batch=12.0)
    assert n == 52 and hours == pytest.approx(52 * 12 / 3600)
    with pytest.raises(cs.CalibrationError):
        cs.outcome_of("x", 0, {"cause": "candidate", "stages": {"candidate": "yes"}})
    with pytest.raises(cs.CalibrationError):
        cs.outcome_of("x", 0, {"stages": {"candidate": True}})
    with pytest.raises(cs.CalibrationError):
        cs.summarize(SET.cases[:1], [cs.outcome_of("ghost", 0, {"cause": "x", "stages": {"candidate": False}})])
    with pytest.raises(cs.CalibrationError):
        cs.CalibrationSet("bad", (SET.cases[0], SET.cases[0]))


# ---------------------------------------------------------------- absence ledger

V1 = al.Versions({"binance.um.bulk.funding": "h1", "binance.um.bulk.klines_1m": "h2"}, "cs-0", "v4")


def entry(i: str = "A-0001") -> al.Entry:
    st = ps.state("H-001", found=0, points=[ps.DetectionPoint(6.0, 43, 43)], power=0.8, holdout_days=700)
    return al.entry_from_statement(
        i, st, scope_kind="hypothesis", tested="c3 cells x 40 batches", batches=40, recorded=date(2026, 12, 1),
        versions=V1,
    )  # fmt: skip


def test_ledger_round_trips_through_json(tmp_path: Path) -> None:
    led = [entry(), entry("A-0002")]
    p = tmp_path / "absence.json"
    al.save(led, p)
    assert al.load(p) == led
    assert al.load(tmp_path / "none.json") == []
    assert al.standing(led, "H-001") == led


def test_only_an_absence_with_power_is_recorded() -> None:
    und = ps.state("H-009", found=0, points=[ps.DetectionPoint(6.0, 4, 8)], power=0.8, holdout_days=None)
    with pytest.raises(al.LedgerError):
        al.entry_from_statement(
            "A-1", und, scope_kind="hypothesis", tested="x", batches=1, recorded=date(2026, 12, 1), versions=V1
        )


@pytest.mark.parametrize(
    ("current", "reason"),
    [
        (al.Versions({**V1.data, "binance.um.bulk.funding": "h9"}, "cs-0", "v4"), "data binance.um.bulk.funding"),
        (al.Versions({"binance.um.bulk.klines_1m": "h2"}, "cs-0", "v4"), "no longer available"),
        (al.Versions(V1.data, "cs-1", "v4"), "harness"),
        (al.Versions(V1.data, "cs-0", "v5"), "space"),
    ],
)
def test_changed_versions_reopen_the_entry(current: al.Versions, reason: str) -> None:
    led = [entry()]
    due = al.due_for_reopening(led, current)
    assert len(due) == 1 and reason in due[0][1][0]
    after = al.reopen(led, current)
    assert after[0].status == "reopened" and reason in after[0].reopen_reason
    assert al.standing(after, "H-001") == []
    d = al.diff(led, after)
    assert d.reopened == (after[0],) and d.added == () and d.removed == ()


def test_unrelated_data_change_does_not_reopen() -> None:
    cur = al.Versions({**V1.data, "upbit.trades": "new"}, "cs-0", "v4")
    assert al.due_for_reopening([entry()], cur) == []
    assert al.reopen([entry()], cur) == [entry()]


def exhausted(i: str = "A-0100", scope: str = "mean_reversion") -> al.Entry:
    return al.exhausted_entry(
        i, scope, scope_kind="family", tested="c3 1d/1h x w1/w2", k_batches=27, strength_z=4.0, holdout_days=700,
        power=ps.aggregate_power(0.083, 27, None), recorded=date(2026, 12, 6), versions=V1,
    )  # fmt: skip


def test_an_exhausted_entry_carries_its_power_interval_and_is_no_absence(tmp_path: Path) -> None:
    """ADR-072 decision 3: budget spent with no R0 candidate is `exhausted`, recorded with [lower, independent
    upper]; `standing` (the absences) does not list it."""
    e = exhausted()
    assert e.status == "exhausted" and (e.k_batches, e.power_lower) == (27, 0.083)
    assert e.power_upper == pytest.approx(1 - (1 - 0.083) ** 27) and e.rho_rep_upper is None
    assert al.standing([e], "mean_reversion") == [] and al.exhausted([e], "mean_reversion") == [e]
    p = tmp_path / "absence.json"
    al.save([entry(), e], p)
    assert al.load(p) == [entry(), e]  # the new fields round-trip
    with pytest.raises(al.LedgerError):
        al.exhausted_entry(
            "A-1", "x", scope_kind="family", tested="x", k_batches=1, strength_z=4.0, holdout_days=700,
            power=ps.aggregate_power(0.0, 1, None), recorded=date(2026, 12, 6), versions=V1,
        )  # fmt: skip


def test_a_ledger_written_before_the_new_fields_still_loads() -> None:
    old = al.to_json([entry()])
    for key in ("k_batches", "rho_rep_upper", "power_lower", "power_upper"):
        old = old.replace(f'"{key}": null,', "").replace(f',\n  "{key}": null', "")
    assert "k_batches" not in old  # precondition: the file has none of the new keys
    assert al.from_json(old) == [entry()]
    with pytest.raises(al.LedgerError, match="k_batches"):
        al.from_json(al.to_json([exhausted()]).replace('"k_batches": 27', '"k_batches": -1'))


def test_a_new_n_budget_reopens_only_the_exhausted_entries() -> None:
    """ADR-072 decision 6: an absence with power reopens only on a version change."""
    led = [entry(), exhausted()]
    after = al.reopen_for_new_budget(led, "ADR-0xx N 1500")
    assert after[0] == led[0]
    assert after[1].status == "reopened" and "ADR-0xx N 1500" in after[1].reopen_reason
    with pytest.raises(al.LedgerError):
        al.reopen_for_new_budget(led, " ")
    changed = al.Versions(V1.data, "cs-1", "v4")  # a version change reopens both kinds
    assert [e.status for e in al.reopen(led, changed)] == ["reopened", "reopened"]
    assert len(al.due_for_reopening(led, changed)) == 2


def test_an_exhausted_entry_shows_in_the_ledger_diff_and_the_report_as_what_it_is() -> None:
    """Re-review of cd7469a: a reopened exhausted entry was missing from the diff ("no change" in the weekly
    report), and a new one read like an absence with 8 % power."""
    e = exhausted()
    again = al.reopen_for_new_budget([e], "ADR-0xx N 1500")
    d = al.diff([e], again)
    assert d.reopened == (again[0],)
    assert al.diff([e], al.reopen([e], al.Versions(V1.data, "cs-1", "v4"))).reopened != ()
    text = "\n".join(rr.absence_lines(al.diff([], [e])))
    assert "| A-0100 | 소진 | mean_reversion |" in text and "검정력 [8%, 90%], 27배치 (없음 결론 아님)" in text
    assert "추가" in "\n".join(rr.absence_lines(al.diff([], [entry()])))  # an absence with power: as before
    assert "new N budget" in "\n".join(rr.absence_lines(d))


def test_a_campaign_tick_records_each_spent_area_once_with_its_power_interval() -> None:
    """ADR-072 decision 3: budget spent, no R0 candidate, few undetermined batches -> one `exhausted` entry; an open
    area, an undetermined one and one without a harness power are not recorded; a second tick adds nothing."""
    from quant_research.brain.decisions import AreaEvidence, ExhaustRule

    rule = ExhaustRule(max_undetermined_share=0.3, min_power=0.8, rho_bound_usable=False)
    areas = {
        "momentum": AreaEvidence(27, 27, 0, 0.1, 0.083, None),  # spent
        "low_vol": AreaEvidence(20, 27, 0, 0.0, 0.083, None),  # budget left
        "xs_reversal": AreaEvidence(27, 27, 0, 0.5, 0.083, None),  # too many undetermined batches
        "models": AreaEvidence(27, 27, 0, 0.0, None, None),  # no harness power: not recorded
        "breakout": AreaEvidence(27, 27, 1, 0.0, 0.083, None),  # it found a candidate
    }

    def tick(ledger: list[al.Entry]) -> list[al.Entry]:
        return al.record_exhausted(
            ledger, areas, rule, strength_z=4.0, holdout_days=700, tested="c3", recorded=date(2026, 12, 6), versions=V1
        )

    first = tick([entry()])
    added = [e for e in first if e.status == "exhausted"]
    assert [(e.scope, e.id, e.k_batches, e.power_lower) for e in added] == [("momentum", "X-0002", 27, 0.083)]
    assert added[0].power_upper == pytest.approx(1 - (1 - 0.083) ** 27) and first[0] == entry()
    assert tick(first) == first  # the entry stands: nothing is added twice
    reopened = al.reopen_for_new_budget(first, "ADR-0xx N 1500")
    assert [e.scope for e in tick(reopened) if e.status == "exhausted"] == ["momentum"]  # reopened, spent again

    # review of step 14: the budget grows with the measured N growth, so a recorded area can open again (or find a
    # candidate); its entry is then reopened with the reason, never left saying "exhausted"
    areas["momentum"] = AreaEvidence(27, 40, 0, 0.1, 0.083, None)
    grown = tick(first)
    was = next(e for e in grown if e.scope == "momentum")
    assert was.status == "reopened" and was.reopen_reason.startswith("open: 27 of 40")
    areas["momentum"] = AreaEvidence(40, 40, 1, 0.1, 0.083, None)
    assert next(e for e in tick(first) if e.scope == "momentum").reopen_reason.startswith("open: 1 R0 candidates")

    # re-review: the ledger file is shared by every campaign. Another campaign's first tick (nothing spent yet)
    # must leave this campaign's standing entry alone, and later records its own exhaustion next to it
    def other(evidence: AreaEvidence) -> list[al.Entry]:
        return al.record_exhausted(
            first, {"momentum": evidence}, rule, strength_z=4.0, holdout_days=700, tested="c4",
            recorded=date(2026, 12, 20), versions=V1,
        )  # fmt: skip

    assert other(AreaEvidence(0, math.inf, 0, 0.0, 0.083, None)) == first
    both = [e for e in other(AreaEvidence(30, 30, 0, 0.0, 0.083, None)) if e.scope == "momentum"]
    assert [(e.tested, e.status) for e in both] == [("c3", "exhausted"), ("c4", "exhausted")]


def test_area_versions_name_each_dataset_with_its_coverage_lag_and_seal() -> None:
    """c3 to-do (1) (ADR-072 decision 6): a campaign's entry carries the version of every dataset its area reads."""
    v = al.area_versions(
        ["binance.um.bulk.funding", "binance.um.bulk.klines_1m"],
        coverage={"binance.um.bulk.funding": "120:1700", "binance.um.bulk.klines_1m": "900:1800", "other": "1:1"},
        lags={"binance.um.bulk.funding": 2},
        seals={"binance.um.bulk.funding": 2, "binance.um.bulk.klines_1m": 2},
        harness="harness-v2.1",
        space="v5",
    )
    assert v.data == {
        "binance.um.bulk.funding": "120:1700|lag2|seal2",
        "binance.um.bulk.klines_1m": "900:1800|lagnone|seal2",
    }
    assert (v.harness, v.space) == ("harness-v2.1", "v5")


def test_a_data_change_reopens_the_campaigns_exhausted_area_and_records_it_once() -> None:
    """ADR-072 decision 6: an `exhausted` entry of this campaign whose area's data changed is reopened with the
    reason (before the tick records), an unchanged tick adds nothing twice, and another area's data change leaves
    the entry alone."""
    from quant_research.brain.decisions import AreaEvidence, ExhaustRule

    rule = ExhaustRule(max_undetermined_share=0.3, min_power=0.8, rho_bound_usable=False)
    spent = {"momentum": AreaEvidence(27, 27, 0, 0.1, 0.083, None), "carry": AreaEvidence(27, 27, 0, 0.1, 0.083, None)}
    mom = al.Versions({"klines": "100:1"}, "h", "v5")
    car = al.Versions({"klines": "100:1", "funding": "50:1"}, "h", "v5")

    def tick(ledger: list[al.Entry], versions_of: Mapping[str, al.Versions]) -> list[al.Entry]:
        return al.record_exhausted(
            ledger, spent, rule, strength_z=4.0, holdout_days=700, tested="c3", recorded=date(2026, 12, 10),
            versions=al.Versions({}, "h", "v5"), versions_by_area=versions_of,
        )  # fmt: skip

    first = tick([], {"momentum": mom, "carry": car})
    assert sorted((e.scope, e.versions.data == (mom if e.scope == "momentum" else car).data) for e in first) == [
        ("carry", True),
        ("momentum", True),
    ]
    assert tick(first, {"momentum": mom, "carry": car}) == first  # unchanged: nothing twice
    funding_new = al.Versions({"klines": "100:1", "funding": "60:2"}, "h", "v5")
    second = tick(first, {"momentum": mom, "carry": funding_new})
    carry = [e for e in second if e.scope == "carry"]
    assert [e.status for e in carry] == ["reopened", "exhausted"]  # the old one reopened, spent again on new data
    assert "data funding: 50:1 -> 60:2" in carry[0].reopen_reason
    assert [e.status for e in second if e.scope == "momentum"] == ["exhausted"]  # its data did not change
    # an area this tick has no versions for (a T5 pre-check records one combination area at a time under one
    # `tested`) keeps its entry: no versions known is not a data change
    only_momentum = al.record_exhausted(
        first, {"momentum": spent["momentum"]}, rule, strength_z=4.0, holdout_days=700, tested="c3",
        recorded=date(2026, 12, 10), versions=al.Versions({}, "h", "v5"), versions_by_area={"momentum": mom},
    )  # fmt: skip
    assert only_momentum == first


def test_a_changed_evaluation_rule_reopens_the_entry_and_the_same_rule_keeps_it(tmp_path: Path) -> None:
    """c3fix1 (ADR-080 addendum 2): an entry holds for the backtest evaluation rules it was judged under
    (`backtest.run.evaluation_rules`, e.g. funding_rule); a rule change reopens it like a data change."""
    ruled = al.Versions(V1.data, "cs-0", "v4", "funding_rule=2")
    e = al.entry_from_statement(
        "A-0009", ps.state("H-001", found=0, points=[ps.DetectionPoint(6.0, 43, 43)], power=0.8, holdout_days=700),
        scope_kind="hypothesis", tested="c3", batches=40, recorded=date(2026, 12, 11), versions=ruled,
    )  # fmt: skip
    assert al.reopen_reasons(e, ruled) == []
    assert al.reopen_reasons(e, al.Versions(V1.data, "cs-0", "v4", "funding_rule=3")) == [
        "rules: funding_rule=2 -> funding_rule=3"
    ]
    p = tmp_path / "ledger.json"
    al.save([e], p)
    assert al.load(p) == [e]  # the rules round-trip


def test_an_entry_written_before_the_rules_field_reopens_under_a_rule() -> None:
    """An entry saved without `rules` loads with "" (judged before any recorded rule): a run under a rule reopens it,
    a run without one does not."""
    import json

    rows = json.loads(al.to_json([entry()]))
    del rows[0]["versions"]["rules"]  # as written before c3fix1
    [e] = al.from_json(json.dumps(rows))
    assert e.versions.rules == ""
    assert al.reopen_reasons(e, V1) == []
    assert al.reopen_reasons(e, al.Versions(V1.data, "cs-0", "v4", "funding_rule=2")) == ["rules:  -> funding_rule=2"]


def test_area_versions_carry_the_evaluation_rules() -> None:
    v = al.area_versions(
        ["k"], coverage={"k": "1:1"}, lags={}, seals={}, harness="h", space="v5", rules="funding_rule=2"
    )
    assert v.rules == "funding_rule=2"
    assert al.area_versions(["k"], coverage={}, lags={}, seals={}, harness="h", space="v5").rules == ""


def test_bad_ledger_files_are_refused() -> None:
    good = al.to_json([entry()])
    with pytest.raises(al.LedgerError):
        al.from_json(good.replace('"power": 0.8', '"power": 1.5'))
    with pytest.raises(al.LedgerError):
        al.from_json(good.replace('"recorded": "2026-12-01"', '"recorded": "yesterday"'))
    with pytest.raises(al.LedgerError):
        al.from_json(good.replace('"scope_kind": "hypothesis"', '"scope_kind": "mood"'))
    with pytest.raises(al.LedgerError):
        al.from_json(al.to_json([entry(), entry()]))
    with pytest.raises(al.LedgerError):
        al.from_json("[1]")


# ---------------------------------------------------------------- no hidden numbers


def test_proposed_numbers_are_never_defaults() -> None:
    for fn in (cc.calibrate, ps.state, ps.min_detectable_z, cs.detect_regression):
        for p in inspect.signature(fn).parameters.values():
            assert p.default is inspect.Parameter.empty or p.name == "z", f"{fn.__name__}.{p.name} has a default"


# ---------------------------------------------------------------- calibration set families


def test_proposed_set_uses_real_family_names() -> None:
    assert cs.unknown_families(cs.PROPOSED_SET, cs.KNOWN_FAMILIES) == []
    typo = cs.CalibrationSet("t", (dataclasses.replace(cs.PROPOSED_SET.cases[0], family="meanreversion"),))
    assert cs.unknown_families(typo, cs.KNOWN_FAMILIES) == ["meanreversion"]


# ---------------------------------------------------------------- balance: undetermined share


def test_undetermined_share_of_brain_verdicts() -> None:
    assert bl.undetermined_share(["close", "keep", "undetermined", "undetermined"]) == 0.5
    assert bl.undetermined_share(["pass", "calibrated"]) == 0.0
    assert bl.undetermined_share([]) is None


@pytest.mark.parametrize(
    ("funnel", "brain", "status", "value"),
    [
        (0.1, 0.3, "too_strong", 0.3),  # the brain's do-not-know share is over the cap even if the funnel's is not
        (0.3, 0.1, "too_strong", 0.3),
        (0.1, 0.2, "ok", 0.2),  # the cap is inclusive
        (0.1, None, "ok", 0.1),
        (None, None, "too_weak", None),  # the weak side alone (calibration error 0.15 > 10 %p) still decides
    ],
)
def test_metacognition_row_reads_the_larger_undetermined_share(
    funnel: float | None, brain: float | None, status: str, value: float | None
) -> None:
    f = bl.FunnelFacts(None, None, None, funnel)
    o = bl.OtherFacts(calibration_error=0.15 if funnel is None else 0.05, undetermined_share=brain)
    row = {r.capability: r for r in bl.table(f, o, bl.PROPOSED_LIMITS)}["메타인지"]
    assert row.strong.value == (None if value is None else pytest.approx(value))
    assert row.status == status


def test_proposed_limits_only_apply_when_passed() -> None:
    f = bl.FunnelFacts(None, None, None, 0.9)
    row = {r.capability: r for r in bl.table(f, bl.OtherFacts(), {})}["메타인지"]
    assert row.status == "no_limit"


# ---------------------------------------------------------------- hypotheses <-> hit ledger

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def library() -> dict[str, Hypothesis]:
    path = Path(str(resources.files("quant_research.brain").joinpath("hypotheses_seed.json")))
    return {h.id: h for h in load_library(path)}


def h001() -> hl.Registration:
    return hl.register(library()["H-001"], hit_stage="candidate", at=T0)


OBS = hl.Observation(
    observed_at=T0 + timedelta(days=3),
    reached_hit_stage=True,
    falsifiers_seen=(),
    mechanism_seen="정산 30분 전 롱 미결제약정 감소, 정산 뒤 회복",
    trials=12,
)


def test_registered_hypothesis_records_an_attempt_with_its_mechanism() -> None:
    reg = h001()
    assert reg.falsifiers == library()["H-001"].falsifiers and reg.mechanism.startswith("펀딩비")
    a = hl.record(reg, OBS)
    assert a.hit and a.origin == "human" and a.trials == 12 and "롱 미결제약정" in a.mechanism_seen
    miss = hl.record(reg, dataclasses.replace(OBS, falsifiers_seen=(1,)))
    assert miss.falsifier_seen and not miss.hit
    assert hl.hit_rates([a, miss], base_rate=0.1, min_attempts=2)[0].hits == 1


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (dataclasses.replace(OBS, observed_at=T0), "after the registration"),
        (dataclasses.replace(OBS, observed_at=T0 - timedelta(hours=1)), "after the registration"),
        (dataclasses.replace(OBS, observed_at=datetime(2026, 12, 5)), "after the registration"),  # naive time
        (dataclasses.replace(OBS, falsifiers_seen=(2,)), "unknown falsifier"),
        (dataclasses.replace(OBS, mechanism_seen="  "), "registered actors"),
        (dataclasses.replace(OBS, trials=-1), "trials"),
    ],
)
def test_record_refuses_observations_that_break_the_order_or_the_record(bad: hl.Observation, message: str) -> None:
    with pytest.raises(HypothesisError, match=message):
        hl.record(h001(), bad)


def test_falsifiers_edited_after_registration_are_refused() -> None:
    reg = dataclasses.replace(h001(), falsifiers=("다른 반증 조건으로 바꿔치기",))
    with pytest.raises(HypothesisError, match="changed after"):
        hl.record(reg, OBS)


def test_only_valid_testable_hypotheses_can_be_registered() -> None:
    lib = library()
    waiting = next(h for h in lib.values() if h.status == "waiting_data")
    with pytest.raises(HypothesisError, match="cannot be tested"):
        hl.register(waiting, hit_stage="candidate", at=T0)
    no_falsifier = dataclasses.replace(lib["H-001"], falsifiers=())
    with pytest.raises(HypothesisError, match="falsifier"):
        hl.register(no_falsifier, hit_stage="candidate", at=T0)
    with pytest.raises(HypothesisError, match="timezone"):
        hl.register(lib["H-001"], hit_stage="candidate", at=datetime(2026, 12, 1))


# ---------------------------------------------------------------- review report order


def replay_result(eff: float | None) -> ReplayResult:
    return ReplayResult(30, 12, 3, 0.9, None if eff is None else 0.9 * eff, 2, 0.5, False, 0.1, 0.2, eff)


def test_report_opens_with_the_balance_table_then_review_ledgers() -> None:
    text = rr.build_report(
        week="2026-W49",
        campaigns=[rr.CampaignView("c2", 10, 0, {}, {})],
        measurements=[],
        recurring_types=[rr.Recurring("weak_signal", 3, 2)],
        generated=T0,
        replays=[("c2#1", replay_result(0.5)), ("c2#2", replay_result(0.9)), ("c2#3", replay_result(None))],
        absence_changes=al.diff([], [entry()]),
    )
    first_table = next(line for line in text.splitlines() if line.startswith("|"))
    assert first_table.startswith("| 능력 |")
    order = [
        text.index(h)
        for h in ("## 균형표", "## 되풀이된 실패", "## 반사실 재생", "## 없음의 근거", "## 캠페인", "## 측정")
    ]
    assert order == sorted(order)
    assert "| 의심 | 1 - 최종 거짓양성 상한 | 미측정 |" in text  # no balance rows given: printed unmeasured
    assert "선택 효율 중앙값: 0.70 (재생 3건, 값 있는 2건)" in text
    assert "| A-0001 | 추가 | H-001 | z ≥ 6, 검정력 80% | 2026-12-01 |" in text


def test_report_shows_given_balance_rows_and_empty_sections() -> None:
    rows = bl.table(bl.FunnelFacts(0.03, None, None, None), bl.OtherFacts(), {"의심.weak": 0.95})
    text = rr.build_report(week="w", campaigns=[], measurements=[], recurring_types=[], generated=T0, balance_rows=rows)
    assert "| 의심 | 1 - 최종 거짓양성 상한 | 0.970 | 0.950 |" in text
    assert "이번 주 반사실 재생 없음." in text and "변경 없음." in text
    reopened = al.reopen([entry()], al.Versions(V1.data, "cs-1", "v4"))
    assert "| A-0001 | 재개 | H-001 | harness: cs-0 -> cs-1 |" in "\n".join(
        rr.absence_lines(al.diff([entry()], reopened))
    )


# ---------------------------------------------------------------- review findings 2 and 4


def test_calibration_error_reaches_the_balance_row_as_a_fraction() -> None:
    cal = cc.calibrate(preds(0.9, 50, 25) + preds(0.1, 50, 5), n_bins=10, min_count=10, max_ece_pp=10.0,
                       min_dense_share=0.5)  # fmt: skip
    err = bl.calibration_error_fraction(cal)
    assert err == pytest.approx(0.20)  # ECE 20 %p
    o = bl.OtherFacts(calibration_error=err)
    row = {r.capability: r for r in bl.table(bl.FunnelFacts(None, None, None, None), o, bl.PROPOSED_LIMITS)}["메타인지"]
    assert row.weak.value == pytest.approx(0.80) and row.status == "too_weak"
    good = cc.calibrate(preds(0.5, 20, 10), n_bins=10, min_count=5, max_ece_pp=10.0, min_dense_share=0.5)
    assert bl.calibration_error_fraction(good) == pytest.approx(0.0)
    empty = cc.calibrate([], n_bins=10, min_count=5, max_ece_pp=10.0, min_dense_share=0.5)
    assert bl.calibration_error_fraction(empty) is None  # undetermined: no value, the row stays unmeasured


def test_points_of_the_same_strength_are_pooled() -> None:
    pts = [ps.DetectionPoint(6.0, 2, 43), ps.DetectionPoint(6.0, 43, 43)]  # pooled 45 / 86
    assert ps.min_detectable_z(pts, power=0.8) is None
    st = ps.state("H-001", found=0, points=pts, power=0.8, holdout_days=700)
    assert st.verdict == "undetermined"
    ok = [ps.DetectionPoint(6.0, 42, 43), ps.DetectionPoint(6.0, 43, 43)]  # pooled 85 / 86
    s2 = ps.state("H-001", found=0, points=ok, power=0.8, holdout_days=700)
    assert s2.verdict == "absent_with_power"
    lo = ps.wilson_interval(85, 86)
    assert lo is not None and s2.achieved_lower == pytest.approx(lo[0])


# ---------------------------------------------------------------- second review follow-up


def test_reaching_the_validator_is_read_from_the_cause_not_the_cumulative_stage() -> None:
    lookahead = next(c for c in SET.cases if c.id == "defect-lookahead")
    # the harness judged this batch (cause candidate) although an earlier stage was not positive
    caught = {"cause": "candidate", "stages": {"candidate": False}, "validated": False, "lag_stress_failed": True}
    missed = {"cause": "candidate", "stages": {"candidate": False}, "validated": True, "lag_stress_failed": False}
    o = cs.outcome_of(lookahead.id, 0, caught)
    assert o.candidate and not o.stage_candidate
    s = cs.summarize([lookahead], [o, cs.outcome_of(lookahead.id, 1, missed)])[lookahead.id]
    assert (s.measured, s.hits, s.not_reached) == (2, 1, 0)  # the miss is judged, not hidden as "not reached"
    rep = cs.detect_regression({lookahead.id: s}, {lookahead.id: s}, TOL)
    assert rep.verdict == "regression"
    dropped = {"cause": "below_bar", "stages": {"candidate": True}, "validated": None}  # stage says yes, cause no
    s2 = cs.summarize([lookahead], [cs.outcome_of(lookahead.id, 0, dropped)])[lookahead.id]
    assert (s2.measured, s2.not_reached) == (0, 1)


def test_undetermined_curve_gives_no_calibration_value_even_with_dense_bins() -> None:
    xs = preds(0.3, 10, 3) + preds(0.7, 4, 3) + preds(0.9, 4, 4)  # one dense bin, 10/18 dense
    c = cc.calibrate(xs, n_bins=10, min_count=10, max_ece_pp=10.0, min_dense_share=0.8)
    assert c.verdict == "undetermined" and c.ece_dense_pp == pytest.approx(0.0)  # a value exists...
    assert bl.calibration_error_fraction(c) is None  # ...but a do-not-know curve must not fill the row


@pytest.mark.parametrize("field", ["max_recovery_drop", "max_false_candidate_rise", "max_failed_share",
                                   "min_defect_candidate_share"])  # fmt: skip
@pytest.mark.parametrize("bad", [-0.01, 1.01, float("nan")])
def test_tolerance_shares_must_be_in_the_unit_interval(field: str, bad: float) -> None:
    with pytest.raises(cs.CalibrationError, match=field):
        dataclasses.replace(TOL, **{field: bad})


def test_tolerance_accepts_the_interval_ends() -> None:
    assert cs.Tolerance(0.0, 0.0, 0.0, 0.0).max_failed_share == 0.0
    assert cs.Tolerance(1.0, 1.0, 1.0, 1.0).min_defect_candidate_share == 1.0


@pytest.mark.parametrize("week", ["2026<W49", 'a"b', "a|b", "a?b", "a*b", "a>b", "a\tb", "주49"])
def test_write_copy_refuses_characters_windows_cannot_store(tmp_path: Path, week: str) -> None:
    dest = tmp_path / "vault"
    with pytest.raises(ValueError, match="week"):
        rr.write_copy("# x", dest, week=week)
    assert not dest.exists()
