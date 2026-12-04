"""T1 design §B.2 / §F.2 (M1 harness, pure part): which stage-1 rules a batch passes, the validator run on every
batch the loosest rule passes, and the rows re-scored under each rule (the relaxed rules use that verdict)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest

from quant_research.validator.funnel_power import (
    M1_KINDS,
    M1_NULL_REPS,
    M1_REPS,
    M1_SEED,
    Condition,
    loose_candidate,
    m1_fields,
    rescore,
    row_of,
    rule_candidates,
)


def _summary(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "s1_finite": 10,
        "s2_done": 5,
        "s2_exposed": 5,
        "best_sr_net": 0.05,
        "s3_sr": 0.04,
        "cross_sr": 0.03,
        "pooled_sr": 0.11,
        "pooled_threshold": 0.14,  # R0
        "bar_r1": 0.12,
        "bar_r2": 0.10,
        "pooled_days": 454,
        "pooled_p": 0.01,
    }
    return base | changes


def test_the_registered_m1_numbers() -> None:
    assert M1_SEED == 59 and M1_REPS == 43 and M1_NULL_REPS == 222
    assert M1_KINDS["m1a"].zs == (2.0, 3.0, 4.0) and M1_KINDS["m1a"].confirm == 1
    assert M1_KINDS["m1b"].zs == (3.0,) and M1_KINDS["m1b"].confirm == 2
    assert M1_KINDS["m1c"].zs == (3.0,) and M1_KINDS["m1c"].selection_sr == "residual"
    assert all(k.prefix_stable for k in M1_KINDS.values())


def test_a_batch_below_r0_can_pass_the_fixed_n_rules() -> None:
    between = _summary(pooled_sr=0.11)  # above R2 (0.10), below R1 (0.12) and R0 (0.14)
    assert rule_candidates(between, "below_bar") == {"r0": False, "r1": False, "r2": True}
    assert loose_candidate(between, "below_bar")
    over_all = _summary(pooled_sr=0.20)
    assert rule_candidates(over_all, "candidate") == {"r0": True, "r1": True, "r2": True}


@pytest.mark.parametrize(
    ("changes", "cause"),
    [
        ({"cross_sr": -0.01}, "below_bar"),  # sign mismatch: no rule passes it
        ({"cross_sr": None, "pooled_sr": None}, "below_bar"),  # no cross step
        ({"s3_sr": -0.01}, "unstable"),
        ({"best_sr_net": -0.01}, "no_signal"),
    ],
)
def test_only_the_pooled_bar_is_relaxed(changes: Mapping[str, object], cause: str) -> None:
    s = _summary(**changes)
    assert rule_candidates(s, cause) == {"r0": False, "r1": False, "r2": False}
    assert not loose_candidate(s, cause)


def _row(pooled: float, cause: str, validated_loose: bool | None) -> dict[str, object]:
    s = _summary(pooled_sr=pooled)
    validated = validated_loose if cause == "candidate" else None
    return row_of(
        Condition("cross", 3.0, "low_vol", "expressible"),
        0,
        cause,
        s,
        validated=validated,
    ) | m1_fields(s, cause, validated_loose=validated_loose)


def test_rescoring_promotes_with_the_loose_verdict_and_demotes_under_a_stricter_rule() -> None:
    r0_pass = _row(0.20, "candidate", True)
    r2_only_pass = _row(0.11, "below_bar", True)
    r2_only_fail = _row(0.11, "below_bar", False)
    none = _row(0.05, "below_bar", None)
    rows = [r0_pass, r2_only_pass, r2_only_fail, none]

    def stage(rs: list[dict[str, object]], name: str) -> list[bool]:
        return [cast(Mapping[str, bool], r["stages"])[name] for r in rs]

    assert stage(rescore(rows, "r0"), "validated") == [True, False, False, False]
    assert rescore(rows, "r0") == rows  # R0 is what the runner judged: nothing changes
    r2 = rescore(rows, "r2")
    assert [r["cause"] for r in r2] == ["candidate", "candidate", "candidate", "below_bar"]
    assert stage(r2, "validated") == [True, True, False, False]
    assert stage(rescore(rows, "r1"), "candidate") == [True, False, False, False]


def test_rows_without_the_m1_fields_cannot_be_rescored() -> None:
    plain = row_of(Condition("cross", 3.0, "low_vol", "expressible"), 0, "candidate", _summary(), validated=True)
    with pytest.raises(ValueError, match="rule_candidates"):
        rescore([plain], "r2")


def test_m1_fields_carry_the_days_the_p_and_every_rule() -> None:
    s = _summary(pooled_sr=0.11)
    fields = m1_fields(s, "below_bar", validated_loose=None, s3_sr_gross=0.06, holdout_kurtosis=4.2, crash_days=3)
    assert fields == {
        "pooled_days": 454,
        "pooled_p": 0.01,
        "bar_r1": 0.12,
        "bar_r2": 0.10,
        "rule_candidates": {"r0": False, "r1": False, "r2": True},
        "validated_loose": None,
        "insufficient_loose": False,
        "reasons_loose": [],
        "s3_sr_gross": 0.06,
        "holdout_kurtosis": 4.2,
        "crash_days": 3,
    }


def test_the_rule_flags_assume_a_raw_r0_runner_and_refuse_cell_rule_rows() -> None:
    """Review of step 5, finding 1: R0 is the runner's cause only under n_rule raw and stage1_rule r0 (the
    registered M1 kinds), and a batch the cell rule set below the bar as not_cell_best passes no relaxed rule."""
    assert all((k.n_rule, k.stage1_rule) == ("raw", "r0") for k in M1_KINDS.values())
    with pytest.raises(ValueError, match="cell"):
        rule_candidates(_summary(pooled_threshold_raw=0.14, cell_judged=2), "below_bar")
    beaten = _summary(pooled_sr=0.20, not_cell_best=True)
    assert rule_candidates(beaten, "below_bar") == {"r0": False, "r1": False, "r2": False}


def test_rescoring_takes_the_loose_verdicts_insufficient_and_lag_flags() -> None:
    """Review of step 5, finding 2: a promoted row carries the loose verdict's insufficient / lag flags and
    reasons, a demoted one none (no verdict under that rule), so the relaxed tables do not show R0's."""
    s = _summary(pooled_sr=0.11)
    promoted = row_of(Condition("cross", 3.0, "low_vol", "expressible"), 0, "below_bar", s, validated=None) | m1_fields(
        s,
        "below_bar",
        validated_loose=None,
        insufficient_loose=True,
        reasons_loose=("stress lag+1: sr below zero",),
    )
    r2 = rescore([promoted], "r2")[0]
    assert (r2["insufficient"], r2["lag_stress_failed"], r2["validated"]) == (True, True, False)
    s0 = _summary(pooled_sr=0.20)
    r0_row = row_of(
        Condition("cross", 3.0, "low_vol", "expressible"),
        0,
        "candidate",
        s0,
        validated=False,
        insufficient=True,
        reasons=("stress lag+1: sr below zero",),
    ) | m1_fields(s0, "candidate", validated_loose=False, insufficient_loose=True, reasons_loose=("x",))
    demoted = rescore([replace_flags(r0_row, r1=False)], "r1")[0]
    assert (demoted["insufficient"], demoted["lag_stress_failed"], demoted["reasons"]) == (False, False, [])


def replace_flags(row: dict[str, object], **flags: bool) -> dict[str, object]:
    current = dict(cast(Mapping[str, bool], row["rule_candidates"]))
    return row | {"rule_candidates": current | flags}
