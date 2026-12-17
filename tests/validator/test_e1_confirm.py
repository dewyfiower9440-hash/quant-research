"""ADR-083 decision 5 (addenda 1 and 2): experiment E1 = the F1b confirmation design judged at the stage-1 rule R0
(seeds 71 / 71 / 72), as a second `Experiment` beside the finished F1b measurement, whose settings must not move."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest

from quant_research.validator.f1b_confirm import (
    ALPHAS,
    E1,
    EXPERIMENTS,
    F1B,
    PAIRS_PER_ALPHA,
    Experiment,
    digest,
    digest_f1b,
    judgment,
    null_key,
    null_result,
    passed,
    registered_keys,
    report_problems,
    settings,
    settings_f1b,
    signal_key,
)
from quant_research.validator.funnel_power import E1_SEEDS, F1B_SEEDS, REGISTERED_SEEDS
from quant_research.validator.null_pipeline import wilson

# the digest of `settings_f1b()` registered with ADR-079 (2026-12-09): the finished measurement's rows carry it
F1B_SETTINGS_SHA256 = "bde76410d10e428be6613e7a30095700b6b6d615fc10f830eab3d775a67c40bb"
# the digest of `settings(E1)`; it is registered with E1's registration document, a change needs a new registration
E1_SETTINGS_SHA256 = "753d2b7809e9884b0a6788f615d97885770be71df58dc49271b416897c2e3820"

Arm = dict[str, object]


def _arm(r0: bool, passed_: bool | None = None, *, r1: bool | None = None) -> Arm:
    """An arm's stage-1 flags (an R0 candidate is an R1 candidate unless `r1` says otherwise) and, when `passed_`
    is given, its validator verdict."""
    arm: Arm = {"r0": r0, "r1": r0 if r1 is None else r1}
    if passed_ is not None:
        arm["verdict"] = {"passed": passed_, "reasons": [], "insufficient": False}
    return arm


HIT, MISS, OUT = _arm(True, True), _arm(True, False), _arm(False)


def _signal(plan: list[tuple[Arm, Arm]]) -> list[dict[str, object]]:
    """Signal pairs under the registered keys, in order: (arm A, arm B) per pair."""
    keys = [signal_key(alpha, k) for alpha in ALPHAS for k in range(PAIRS_PER_ALPHA)]
    assert len(plan) <= len(keys)
    return [{"key": key, "a": a, "b": b} for key, (a, b) in zip(keys, plan, strict=False)]


def _pairs(both: int, b_only: int, a_only: int) -> list[dict[str, object]]:
    """258 pairs by who passes at R0 (the rest: neither arm is a candidate)."""
    plan = [(HIT, HIT)] * both + [(OUT, HIT)] * b_only + [(HIT, OUT)] * a_only
    return _signal(plan + [(OUT, OUT)] * (258 - len(plan)))


def _nulls(kind: str, r0: int, passes: int, *, r1_only: int = 0, n: int = 888) -> list[dict[str, object]]:
    """Null batches: arm B is an R0 candidate in the first `r0` (the first `passes` of them pass), an R1-only
    candidate (judged, failed) in the next `r1_only`."""
    rows: list[dict[str, object]] = []
    for k in range(n):
        if k < r0:
            b = _arm(True, k < passes)
        elif k < r0 + r1_only:
            b = _arm(False, False, r1=True)
        else:
            b = OUT
        rows.append({"key": null_key(kind, "x", k), "a": OUT, "b": b})
    return rows


def _design(exp: Experiment) -> list[dict[str, object]]:
    """The whole registered key set under one provenance, no arm a candidate."""
    prov: dict[str, object] = {"code_sha": "c" * 40, "settings_digest": digest(exp), "registration_sha256": "r"}
    return [{"key": key, "a": OUT, "b": OUT, "trial": False, **prov} for key in sorted(registered_keys())]


def test_the_f1b_settings_digest_is_unchanged() -> None:
    assert digest_f1b() == F1B_SETTINGS_SHA256
    assert settings(F1B) == settings_f1b() and digest(F1B) == F1B_SETTINGS_SHA256
    assert (F1B.id, F1B.adr, F1B.rule, F1B.null_max, F1B.null_max_pass) == ("f1b", "ADR-079", "r1", 3, 1)
    assert (F1B.seeds.signal, F1B.seeds.neutral, F1B.seeds.bootstrap) == (69, 69, 70)
    assert F1B.registration_doc == "docs/measurements/2026-12-09-f1b-confirm-registration.md"
    assert (F1B.state_name(trial=False), F1B.state_name(trial=True)) == ("f1b-confirm", "f1b-confirm-trial")
    assert F1B.reproduction is None
    assert EXPERIMENTS == {"f1b": F1B, "e1": E1}


def test_the_e1_settings_digest_is_pinned() -> None:
    """E1's settings are F1b's with the ADR, the rule, the seeds, the null gate's name and the reproduction check."""
    f1b, e1 = settings_f1b(), settings(E1)
    assert set(e1) == set(f1b) | {"reproduction"}
    changed = {"adr", "stage1_rule", "seeds", "judgment"}
    assert {k: e1[k] for k in f1b if k not in changed} == {k: v for k, v in f1b.items() if k not in changed}
    assert (e1["adr"], e1["stage1_rule"]) == ("ADR-083", "r0")
    assert e1["seeds"] == {"signal": 71, "null_neutral": 71, "null_bootstrap": 72, "trial": 9}
    assert e1["judgment"] == {
        "min_gain": 0.05,
        "mcnemar_alpha": 0.05,
        "null_max_r0": 3,
        "null_max_pass": 1,
        "null_rule": "each null separately (ADR-071 decision 4: the worse decides)",
    }
    assert isinstance(e1["reproduction"], Mapping)
    reproduction = cast(Mapping[str, object], e1["reproduction"])
    assert {k: reproduction[k] for k in ("arm_a_passes", "pairs", "interval")} == {
        "arm_a_passes": 4,
        "pairs": 258,
        "interval": "wilson95",
    }
    assert "post-hoc" in str(reproduction["note"])
    assert digest(E1) == E1_SETTINGS_SHA256
    assert digest(E1) != digest(F1B)


def test_e1_seeds_are_71_71_72() -> None:
    assert E1_SEEDS == {"signal_neutral": 71, "bootstrap": 72}
    assert set(E1_SEEDS.values()) <= REGISTERED_SEEDS
    assert not set(E1_SEEDS.values()) & set(F1B_SEEDS.values())
    assert (E1.seeds.signal, E1.seeds.neutral, E1.seeds.bootstrap) == (71, 71, 72)
    assert (E1.seeds.null("neutral"), E1.seeds.null("bootstrap")) == (71, 72)
    assert (E1.id, E1.adr, E1.rule, E1.null_max, E1.null_max_pass) == ("e1", "ADR-083", "r0", 3, 1)
    assert E1.registration_doc == "docs/measurements/2026-12-18-e1-registration.md"
    assert (E1.state_name(trial=False), E1.state_name(trial=True)) == ("e1-f1b-r0", "e1-f1b-r0-trial")
    assert E1.reproduction == (4, 258)


def test_e1_counts_a_pass_at_r0_not_r1() -> None:
    """An R1 candidate whose verdict passed but that is no R0 candidate: a pass for F1b, not for E1."""
    r1_only = _arm(False, True, r1=True)
    assert passed(r1_only, "r1") and not passed(r1_only, "r0")
    assert passed(HIT, "r0") and passed(HIT, "r1") and not passed(MISS, "r0") and not passed(OUT, "r0")
    assert not passed({"r0": True, "r1": True}, "r0")  # a candidate without a verdict has not passed
    rows = _signal([(OUT, r1_only)] * 20 + [(OUT, HIT)] * 3 + [(OUT, OUT)] * 235)
    e1, f1b = judgment(rows, E1, check=False), judgment(rows, F1B, check=False)
    assert (e1.pass_a, e1.pass_b, e1.b_only) == (0, 3, 3)
    assert (f1b.pass_a, f1b.pass_b, f1b.b_only) == (0, 23, 23)
    assert e1.r0 == {"a": 0, "b": 3} and e1.r1 == {"a": 0, "b": 23}  # both counts stay reported


@pytest.mark.parametrize(
    ("r0", "passes", "holds", "verdict"),
    [(4, 0, False, "아니오"), (3, 2, False, "아니오"), (3, 1, True, "예"), (0, 0, True, "예")],
)
def test_e1_null_gate_counts_arm_b_r0(r0: int, passes: int, holds: bool, verdict: str) -> None:
    """(a): arm B's false R0 candidates <= 3 of 888 and its passes <= 1, each null separately. R1-only false
    candidates (10 here) do not count for E1; they would break the gate at R1."""
    null = _nulls("bootstrap", r0, passes, r1_only=10)
    result = null_result(null, E1)
    assert (result.batches, result.candidates, result.passes, result.holds) == (888, r0, passes, holds)
    assert result.r1 == r0 + 10 and result.rule == "r0"
    assert result.wilson_upper == pytest.approx(wilson(r0 / 888, 888)[1])
    assert not null_result(null, F1B).holds and null_result(null, F1B).candidates == r0 + 10
    rows: list[Mapping[str, object]] = [*_pairs(0, 13, 0), *_nulls("neutral", 0, 0), *null]
    j = judgment(rows, E1, check=False)
    assert j.gate_a is holds and j.gate_b and j.gate_c is True
    assert j.verdict == verdict
    assert judgment(rows, F1B, check=False).verdict == "아니오"


def test_e1_reproduction_check_holds_the_verdict_when_arm_a_does_not_overlap_4_of_258() -> None:
    """(c), ADR-083 addendum 1: the Wilson 95 % interval of arm A's R0 passes / 258 must overlap that of 4 / 258
    (0.0060 .. 0.0392). 0..16 passes overlap (the low side always does: 0 / 258 reaches 0.0147), 17 and more do not;
    then the verdict is held whatever (a) and (b) say."""
    lo, hi = wilson(4 / 258, 258)
    assert wilson(0 / 258, 258)[1] >= lo  # no count is too low
    assert wilson(16 / 258, 258)[0] <= hi < wilson(17 / 258, 258)[0]
    nulls = [*_nulls("neutral", 0, 0), *_nulls("bootstrap", 0, 0)]
    for both in (0, 4, 16):
        j = judgment([*_pairs(both, 30, 0), *nulls], E1, check=False)
        assert j.pass_a == both and j.gate_c is True and j.verdict == "예"
        assert j.reproduction is not None and j.reproduction.overlap
    held = judgment([*_pairs(17, 30, 0), *nulls], E1, check=False)
    assert held.gate_a and held.gate_b and held.gate_c is False
    assert held.verdict == "판정 보류"
    assert held.reproduction is not None
    assert (held.reproduction.passes, held.reproduction.pairs) == (17, 258)
    assert (held.reproduction.reference_passes, held.reproduction.reference_pairs) == (4, 258)
    assert (held.reproduction.reference_lo, held.reproduction.reference_hi) == pytest.approx((lo, hi))
    assert (held.reproduction.lo, held.reproduction.hi) == pytest.approx(wilson(17 / 258, 258))
    # held also when (a) fails or (b) fails: a reproduction miss is never read as "no" or "indistinguishable"
    assert judgment([*_pairs(17, 30, 0), *_nulls("neutral", 4, 0)], E1, check=False).verdict == "판정 보류"
    assert judgment(_pairs(17, 0, 0), E1, check=False).verdict == "판정 보류"
    assert judgment(_pairs(16, 0, 0), E1, check=False).verdict == "구분 불가"
    # F1b has no (c): the same rows are judged as before
    f1b = judgment([*_pairs(17, 30, 0), *nulls], F1B, check=False)
    assert f1b.gate_c is None and f1b.reproduction is None and f1b.verdict == "예"


def test_e1_reports_the_b_only_and_arm_a_pass_shares() -> None:
    """ADR-083 addendum 2's inputs (reported, not judged): among the pairs where ONLY arm B is an R0 candidate, the
    share of arm B's C4 passes; and the share of arm A's R0 candidates that pass."""
    r1_only = _arm(False, True, r1=True)
    plan = (
        [(HIT, HIT)] * 2  # both candidates
        + [(OUT, HIT)] * 3  # B only, passes
        + [(OUT, MISS)] * 5  # B only, fails
        + [(MISS, OUT)] * 4  # A only
        + [(MISS, HIT)] * 1  # both candidates, only B passes
        + [(r1_only, HIT)] * 1  # A is an R1 candidate only: at R0 this pair is "B only"
    )
    rows = _signal(plan + [(OUT, OUT)] * (258 - len(plan)))
    j = judgment(rows, E1, check=False)
    assert (j.share_b_only.passes, j.share_b_only.n) == (4, 9)
    assert (j.share_a.passes, j.share_a.n) == (2, 7)
    assert j.share_b_only.rate == pytest.approx(4 / 9) and j.share_a.rate == pytest.approx(2 / 7)
    none = judgment(_pairs(0, 0, 0), E1, check=False)
    assert (none.share_b_only.n, none.share_a.n) == (0, 0) and none.share_a.rate is None


def test_a_candidate_without_a_verdict_is_a_report_problem() -> None:
    """Only R1 candidates are judged, and an R0 candidate is an R1 candidate; a row that says otherwise (a candidate
    at the experiment's rule without a verdict) cannot be counted as a pass or a fail."""
    for exp, other in ((E1, "r1"), (F1B, "r0")):
        rows = _design(exp)
        assert report_problems(rows, exp) == []
        rows[5] = rows[5] | {"b": {exp.rule: True, other: False}}
        problems = report_problems(rows, exp)
        assert len(problems) == 1 and "no verdict" in problems[0] and str(rows[5]["key"]) in problems[0]
        with pytest.raises(ValueError, match="cannot be judged"):
            judgment(rows, exp)
        rows[5] = rows[5] | {"b": {exp.rule: False, other: True}}  # a candidate at the other rule only: not this one's
        assert report_problems(rows, exp) == []
        rows[7] = rows[7] | {"a": {exp.rule: True, other: True, "verdict": {"passed": False}}}
        assert report_problems(rows, exp) == []


def test_the_e1_design_is_judged_only_under_its_own_digest() -> None:
    """The finished F1b rows (seeds 69 / 70, digest bde76410...) are never E1's rows, and the other way round."""
    assert report_problems(_design(F1B)) == []  # the default experiment is F1b
    assert any("settings digest" in p for p in report_problems(_design(F1B), E1))
    assert any("settings digest" in p for p in report_problems(_design(E1), F1B))
    with pytest.raises(ValueError, match="cannot be judged"):
        judgment(_design(F1B), E1)
    assert judgment(_design(E1), E1).verdict == "구분 불가"
    assert any("no row yet" in p for p in report_problems(_design(E1)[:-1], E1))
