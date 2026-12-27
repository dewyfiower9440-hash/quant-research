"""Phase 5 step 11: lifecycle transition table (who may sign what), append-only recorder, pre-registered
degradation rules (CUSUM, slippage ratio, gap ratio), and the prior-knowledge helpers."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.validator.lifecycle import (
    STATES,
    TRANSITIONS,
    DegradationRule,
    IllegalLifecycleTransition,
    LifecycleLedger,
    StrategyState,
    Transition,
    check_transition,
    cusum_lower,
    gap_degraded,
    slippage_degraded,
)
from quant_research.validator.prior_knowledge import (
    anonymization_difference,
    cutoffs_of,
    final_judgement_from,
    parse_cutoff,
)
from quant_research.validator.store import ValidatorStore


def test_every_state_is_reachable_and_the_return_path_goes_through_the_validator() -> None:
    reachable = {dst for _src, dst in TRANSITIONS}
    assert set(STATES) <= reachable
    assert TRANSITIONS[("Degraded", "Validated")] == frozenset({"validator"})
    assert TRANSITIONS[("Suspended", "Validated")] == frozenset({"validator"})
    assert ("Degraded", "Active") not in TRANSITIONS and ("Suspended", "Active") not in TRANSITIONS
    check_transition("Candidate", "Validated", "validator")
    check_transition("Paper", "Approved", "user:owner")
    with pytest.raises(IllegalLifecycleTransition):
        check_transition("Candidate", "Active", "user")  # not a transition
    with pytest.raises(IllegalLifecycleTransition):
        check_transition("Candidate", "Validated", "research")  # wrong signer
    with pytest.raises(IllegalLifecycleTransition):
        check_transition("Approved", "Active", "risk")  # only the user turns a strategy live


def test_recorder_enforces_current_state_signer_and_evidence(tmp_path: Path) -> None:
    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        led = LifecycleLedger(store.conn, now_ns=lambda: 7)
        assert led.state("h1") is None
        led.move(Transition("h1", None, "Candidate", "search produced it", "trial:1", "research"))
        led.move(Transition("h1", "Candidate", "Validated", "holdout bit 1", "verdict:1", "validator"))
        with pytest.raises(IllegalLifecycleTransition):
            led.move(Transition("h1", "Candidate", "Validated", "stale", "verdict:1", "validator"))  # wrong from
        with pytest.raises(IllegalLifecycleTransition):
            led.move(Transition("h1", "Validated", "Paper", "no evidence", "", "paper"))
        led.move(Transition("h1", "Validated", "Paper", "paper started", "paper:run-1", "paper"))
        assert led.state("h1") == "Paper"
        assert [h[1] for h in led.history("h1")] == ["Candidate", "Validated", "Paper"]
        with pytest.raises(sqlite3.IntegrityError):
            store.conn.execute("delete from strategy_transition")
    finally:
        store.close()


def test_cusum_alarms_on_a_sustained_shortfall_and_not_on_noise() -> None:
    rule = DegradationRule()
    rng = np.random.default_rng(1)
    noise = 0.001 + 0.01 * rng.standard_normal(200)
    _, alarm = cusum_lower(noise, 0.001, 0.01, rule)
    assert alarm is None
    bad = np.concatenate([noise[:100], -0.015 + 0.01 * rng.standard_normal(100)])  # 1.6 sigma shortfall
    path, alarm_bad = cusum_lower(bad, 0.001, 0.01, rule)
    assert alarm_bad is not None and 100 <= alarm_bad < 130 and path.max() > rule.cusum_h
    with pytest.raises(ValueError):
        cusum_lower(noise, 0.0, 0.0, rule)
    assert DegradationRule().hash() != DegradationRule(cusum_h=6.0).hash()
    with pytest.raises(ValueError):
        DegradationRule(gap_ratio_max=1.5)


def test_slippage_and_gap_ratios() -> None:
    rule = DegradationRule()
    assert slippage_degraded([10.0, 12.0], [5.0, 5.0], rule) == (True, pytest.approx(2.2))
    assert slippage_degraded([8.0], [5.0], rule) == (False, pytest.approx(1.6))
    assert slippage_degraded([1.0], [0.0], rule)[0] is False
    assert gap_degraded(100, 11, rule) == (True, pytest.approx(0.11))
    assert gap_degraded(100, 10, rule) == (False, pytest.approx(0.10))
    assert gap_degraded(0, 0, rule)[0] is False


def test_final_judgement_starts_after_the_latest_known_cutoff() -> None:
    # a month cutoff covers the whole month (review: "2025-03" must not open the window on 2025-03-02)
    assert parse_cutoff("2025-03") == date(2025, 3, 31) and parse_cutoff("2025-03-15") == date(2025, 3, 15)
    assert parse_cutoff("2024-02") == date(2024, 2, 29) and parse_cutoff("2025-12") == date(2025, 12, 31)
    assert parse_cutoff("garbage") is None and parse_cutoff(None) is None
    assert final_judgement_from(["2025-03", "2025-01-10"]) == date(2025, 4, 1)
    assert final_judgement_from(["2025-03", None]) is None  # an unknown cutoff forbids any claim
    assert final_judgement_from([]) is None


def test_anonymization_difference_splits_by_the_hypothesis_flag(tmp_path: Path) -> None:
    store = ResearchStore.open(tmp_path / "r.db")
    try:
        ledger = TrialLedger(store, env_id="E", code_sha="s")
        conn = store.conn
        for hid, flag in ((1, 1), (2, 0)):  # one hypothesis per cycle (unique constraint)
            conn.execute(
                "insert into cycle(cycle_id, run_id, seq, state, status, config_json, started_ns, updated_ns) "
                "values (?, 'r', ?, 'DONE', 'done', '{}', 1, 1)",
                (hid, hid),
            )
            conn.execute(
                "insert into hypothesis(hypothesis_id, cycle_id, family, statement, falsification_test, "
                "required_data_json, required_features_json, prior, anonymized, struct_key, created_ns) "
                "values (?, ?, 'trend', 's', 'f', '[]', '[]', 0.5, ?, ?, 1)",
                (hid, hid, flag, f"k{hid}"),
            )
        from quant_research.research.ledger import TrialOrigin

        for hid, sr, cutoff in ((1, 0.1, "2025-01"), (1, 0.3, "2025-01"), (2, 0.5, None)):
            key = ledger.register_experiment(f"h{hid}{sr}", "{}", {"x": sr})
            with ledger.evaluate(
                key, key, "S3", origin=TrialOrigin(model_id="m", llm_cutoff=cutoff, hypothesis_id=hid, cycle_id=1)
            ) as t:
                t.metrics = {"sr_daily": sr}
        diff = anonymization_difference(ledger)
        assert (diff.n_anonymized, diff.n_real) == (2, 1)
        assert diff.mean_anonymized == pytest.approx(0.2) and diff.mean_real == pytest.approx(0.5)
        assert diff.difference == pytest.approx(0.3)
        ids = [int(r[0]) for r in conn.execute("select trial_id from trial")]
        assert set(cutoffs_of(ledger, ids)) == {"2025-01", None} and cutoffs_of(ledger, []) == []
        assert final_judgement_from(cutoffs_of(ledger, ids)) is None
    finally:
        store.close()


# ------------------------------------------------------------------ tradepath1: a passed verdict reaches the lifecycle
def _judged(store: ValidatorStore, request_id: int, spec_hash: str, passed: bool) -> int:
    from quant_research.validator.store import Submission, rule_hash

    rh = rule_hash({"r": 1})
    store.ensure_budget(1, 20, rule_hash=rh)
    sid = store.register(Submission(request_id, spec_hash, rh, f"k{request_id}", 0.1, ("d",), 1))
    store.judge(sid, passed, {"rule_hash": rh})
    return sid


def test_record_pass_writes_candidate_for_research_and_validated_for_the_validator(tmp_path: Path) -> None:
    from quant_research.validator.lifecycle import record_pass

    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        led = LifecycleLedger(store.conn, now_ns=lambda: 7)
        assert record_pass(led, "h1", request_ref="request:4", verdict_ref="verdict:9") == "Validated"
        assert led.state("h1") == "Validated"
        rows = store.conn.execute(
            "select from_state, to_state, evidence_ref, signer from strategy_transition where spec_hash = 'h1' "
            "order by transition_id"
        ).fetchall()
        assert rows == [
            (None, "Candidate", "request:4", "research"),
            ("Candidate", "Validated", "verdict:9", "validator"),
        ]
        # a second call changes nothing
        assert record_pass(led, "h1", request_ref="request:4", verdict_ref="verdict:9") == "Validated"
        assert store.conn.execute("select count(*) from strategy_transition").fetchone()[0] == 2
    finally:
        store.close()


@pytest.mark.parametrize(
    ("moves", "after"),
    [
        ((), "Validated"),  # Candidate
        ((("Candidate", "Validated", "validator"), ("Validated", "Paper", "paper")), "Paper"),  # already past it
        (
            (("Candidate", "Validated", "validator"), ("Validated", "Paper", "paper"), ("Paper", "Degraded", "paper")),
            "Validated",  # a NEW passed verdict brings a degraded strategy back
        ),
        ((("Candidate", "Retired", "user"),), "Retired"),  # never revived
    ],
)
def test_record_pass_follows_the_transition_table_from_every_state(
    tmp_path: Path, moves: tuple[tuple[StrategyState, StrategyState, str], ...], after: StrategyState
) -> None:
    from quant_research.validator.lifecycle import record_pass

    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        led = LifecycleLedger(store.conn, now_ns=lambda: 7)
        led.move(Transition("h", None, "Candidate", "s", "request:1", "research"))
        for frm, to, signer in moves:
            led.move(Transition("h", frm, to, "t", "e:1", signer))
        assert record_pass(led, "h", request_ref="request:2", verdict_ref="verdict:2") == after
        assert led.state("h") == after
    finally:
        store.close()


def test_reconcile_passes_fills_only_passed_verdicts_without_a_state(tmp_path: Path) -> None:
    from quant_research.validator.lifecycle import reconcile_passes

    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        sid_pass = _judged(store, 1, "passed", True)
        _judged(store, 2, "failed", False)
        _judged(store, 3, "degraded", True)
        led = LifecycleLedger(store.conn, now_ns=lambda: 7)
        path: list[tuple[StrategyState | None, StrategyState, str]] = [
            (None, "Candidate", "research"),
            ("Candidate", "Validated", "validator"),
            ("Validated", "Paper", "paper"),
            ("Paper", "Degraded", "paper"),
        ]
        for frm, to, signer in path:
            led.move(Transition("degraded", frm, to, "t", "e:1", signer))
        assert reconcile_passes(led) == ["passed"]
        assert led.state("passed") == "Validated" and led.state("failed") is None
        assert led.state("degraded") == "Degraded"  # an OLD verdict never revives a degraded strategy
        refs = store.conn.execute(
            "select evidence_ref from strategy_transition where spec_hash = 'passed' order by transition_id"
        ).fetchall()
        assert refs == [("request:1",), (f"verdict:{sid_pass}",)]
        assert reconcile_passes(led) == []  # nothing left to do
    finally:
        store.close()


def test_a_pass_whose_second_lifecycle_write_failed_is_finished_by_reconcile(tmp_path: Path) -> None:
    """Review finding: `record_pass` is two transactions. When only the Candidate row was written, the strategy sat
    at Candidate for ever: reconcile looked for strategies WITHOUT a state and skipped it."""
    from quant_research.validator.lifecycle import reconcile_passes, record_pass

    store = ValidatorStore.open(tmp_path / "v.db")
    try:
        sid = _judged(store, 1, "stuck", True)
        _judged(store, 2, "plain-candidate", False)  # a Candidate without a passed verdict is never promoted
        led = LifecycleLedger(store.conn, now_ns=lambda: 7)
        led.move(Transition("plain-candidate", None, "Candidate", "s", "request:2", "research"))

        class SecondMoveFails(LifecycleLedger):
            moves = 0

            def move(self, t: Transition) -> int:
                self.moves += 1
                if self.moves == 2:
                    raise sqlite3.OperationalError("database is locked")
                return super().move(t)

        failing = SecondMoveFails(store.conn, now_ns=lambda: 7)
        with pytest.raises(sqlite3.OperationalError):
            record_pass(failing, "stuck", request_ref="request:1", verdict_ref=f"verdict:{sid}")
        assert led.state("stuck") == "Candidate"
        assert reconcile_passes(led) == ["stuck"]
        assert led.state("stuck") == "Validated" and led.state("plain-candidate") == "Candidate"
        rows = store.conn.execute(
            "select to_state, evidence_ref from strategy_transition where spec_hash = 'stuck' order by transition_id"
        ).fetchall()
        assert rows == [("Candidate", "request:1"), ("Validated", f"verdict:{sid}")]
    finally:
        store.close()
