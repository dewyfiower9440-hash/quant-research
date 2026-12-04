"""T1 design §B.2 / §F.2 (M1 harness, pure part): which stage-1 rules a batch passes, the validator run on every
batch the loosest rule passes, and the rows re-scored under each rule (the relaxed rules use that verdict)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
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


def test_an_m1_command_line_is_the_registered_run_or_refused() -> None:
    from quant_research.validator.funnel_power import m1_run_kind, m1_variant

    def kind(
        m1: str = "m1a",
        *,
        trial: bool = False,
        seed: int = 59,
        reps: int | None = None,
        null_reps: int | None = None,
        zs: tuple[float, ...] = (2.0, 3.0, 4.0),
        space_version: int = 5,
        n_rule: str = "raw",
    ) -> str:
        return m1_run_kind(
            m1=m1,
            seed=seed,
            reps=reps,
            null_reps=null_reps,
            zs=zs,
            space_version=space_version,
            n_rule=n_rule,
            trial=trial,
        )

    assert kind() == "m1a" and kind("m1b", zs=(3.0,)) == "m1b"
    assert kind(trial=True, seed=7, reps=2) == "trial"  # M1-0
    for refused in (
        lambda: kind(seed=58),
        lambda: kind(reps=10),
        lambda: kind(null_reps=111),
        lambda: kind(zs=(6.0,)),
        lambda: kind(space_version=4),
        lambda: kind(n_rule="cell"),
    ):
        with pytest.raises(ValueError, match="m1a"):
            refused()
    with pytest.raises(ValueError, match="m1x"):
        kind("m1x")
    assert m1_variant("m1c") == {"space_version": 5, "n_rule": "raw", "m1": "m1c"}


def test_the_holdout_tail_stats_are_the_equal_weight_kurtosis_and_crash_days() -> None:
    import numpy as np

    from quant_research.validator.funnel_power import holdout_tail

    days = 200
    rng = np.random.default_rng(5)
    hourly = rng.normal(0.0, 0.002, (days * 24, 3))  # daily sd about 1 %: a -5 % day is 5 sd away
    calm = 100.0 * np.exp(np.vstack([np.zeros((1, 3)), np.cumsum(hourly, axis=0)]))
    kurt, crashes = holdout_tail(calm, crash=-0.05)
    assert crashes == 0 and abs(kurt) < 1.0  # normal days: no excess kurtosis to speak of
    shocked = calm.copy()
    shocked[24 * 100 :, :] *= 0.8  # one day falls 20 %
    kurt2, crashes2 = holdout_tail(shocked, crash=-0.05)
    assert crashes2 == 1 and kurt2 > kurt


def test_the_m1_report_rescores_every_rule_and_states_the_null_against_k() -> None:
    from quant_research.validator.funnel_power import render_m1

    s_loose = _summary(pooled_sr=0.11)
    s_r0 = _summary(pooled_sr=0.20)
    rows = [
        row_of(Condition("none", 0.0, "low_vol", "null"), 0, "below_bar", s_loose, validated=None)
        | m1_fields(s_loose, "below_bar", validated_loose=False),
        row_of(Condition("cross", 3.0, "low_vol", "expressible"), 0, "candidate", s_r0, validated=True)
        | m1_fields(s_r0, "candidate", validated_loose=True),
        row_of(Condition("cross", 3.0, "low_vol", "expressible"), 1, "below_bar", s_loose, validated=None)
        | m1_fields(s_loose, "below_bar", validated_loose=True),
    ]
    text = render_m1(rows, kind="m1a", start_n={"w2": 220, "w1": 219}, seconds_per_batch=12.0)
    assert "m1a" in text and "시드 59" in text
    assert "| r0 | cross | 3 | 2 | 1 | 1 |" in text and "| r2 | cross | 3 | 2 | 2 | 2 |" in text
    assert "| r2 | 1 | 1 |" in text  # the null: batches, candidates under R2
    assert "k = 20" in text


def test_the_tail_stats_read_daily_bars_after_the_warm_up_and_skip_missing_values() -> None:
    """Review of the tool wiring, finding 1: the harness panels are daily (one row a day), so no 24-row stride;
    the warm-up rows are not the holdout, and a missing close does not silence the crash count."""
    import numpy as np

    from quant_research.validator.funnel_power import crash_level_of, holdout_tail

    rng = np.random.default_rng(9)
    daily = 100.0 * np.exp(np.vstack([np.zeros((1, 3)), np.cumsum(rng.normal(0.0, 0.01, (300, 3)), axis=0)]))
    daily[200:, :] *= 0.8  # day 200 falls 20 %
    kurt, crashes = holdout_tail(daily, crash=-0.05, skip=0)
    assert crashes == 1 and kurt > 3.0
    assert holdout_tail(daily, crash=-0.05, skip=250)[1] == 0  # the crash is in the skipped warm-up
    holed = daily.copy()
    holed[50, 1] = np.nan
    assert holdout_tail(holed, crash=-0.05, skip=0)[1] == 1
    base = daily[:150].copy()
    base[10, 0] = np.nan
    level = crash_level_of(base)
    assert np.isfinite(level) and level < 0


def test_the_m1_report_waits_for_the_whole_registered_design_once() -> None:
    """Review of the tool wiring, finding 2: a run without --null or with fewer z must not write the table."""
    from quant_research.validator.funnel_power import (
        M1_KINDS,
        m1_design_keys,
        m1_report_problems,
        m1_variant,
        paired_conditions,
        paired_null_conditions,
    )

    keys = m1_design_keys("m1a")
    nulls = len(paired_null_conditions("v0p")) * M1_NULL_REPS
    signals = len(paired_conditions("v0p", M1_KINDS["m1a"].zs)) * M1_REPS
    assert len(keys) == nulls + signals and len(set(keys)) == len(keys) and nulls == 888

    def rows_of(ks: list[tuple[str, float, str, int]]) -> list[dict[str, object]]:
        return [{"alpha": a, "z": z, "family": f, "rep": r, **m1_variant("m1a")} for a, z, f, r in ks]

    assert m1_report_problems(rows_of(keys), "m1a", seed=59) == []
    signal_only = [k for k in keys if k[0] != "none"]
    assert any("missing" in p for p in m1_report_problems(rows_of(signal_only), "m1a", seed=59))
    doubled = rows_of(keys) + rows_of(keys[:1])
    assert any("more than once" in p for p in m1_report_problems(doubled, "m1a", seed=59))
    assert any("seed" in p for p in m1_report_problems(rows_of(keys), "m1a", seed=58))
    trial = [r | {"trial": True} for r in rows_of(keys)]
    assert any("trial" in p for p in m1_report_problems(trial, "m1a", seed=59))


def test_m1b_and_m1c_only_read_the_setup_m1a_fixed(tmp_path: Path) -> None:
    """Review of the tool wiring, finding 3: one setup for the three runs, so their N and strengths agree."""
    from quant_research.validator.funnel_power import save_setup

    path = tmp_path / "m1.setup.json"
    fixed = {"design": {"seed": 59}, "start_n": {"w2": 1}}
    assert save_setup(path, fixed, loaded=None, kind="m1a") is True
    assert save_setup(path, fixed, loaded=fixed, kind="m1b") is False  # unchanged: read only
    for kind in ("m1b", "m1c"):
        with pytest.raises(ValueError, match="m1a"):
            save_setup(path, fixed | {"start_n": {"w2": 2}}, loaded=fixed, kind=kind)


def test_a_trial_never_writes_the_shared_m1_setup(tmp_path: Path) -> None:
    """User decision (a): M1-0 is a trial; pointed at m1a's setup it may read it but not change it."""
    from quant_research.validator.funnel_power import save_setup

    path = tmp_path / "m1.setup.json"
    shared = {"design": {"seed": 59, "measurement": "t1-m1"}, "start_n": {"w2": 1}}
    assert save_setup(path, shared, loaded=None, kind="m1a") is True
    with pytest.raises(ValueError, match="trial"):
        save_setup(path, shared | {"strengths": {"cross:2": 0.1}}, loaded=shared, kind="trial")
    own = {"design": {"seed": 7, "measurement": "t1-m1"}}
    assert save_setup(tmp_path / "own.json", own, loaded=None, kind="trial") is True  # its own file: fine


def test_a_raw_pooled_sr_of_zero_is_a_value_not_a_missing_one() -> None:
    """User decision (b): the in-sample SR for the validator is the raw pooled SR whenever it is there."""
    from quant_research.validator.funnel_power import in_sample_sr_of

    assert in_sample_sr_of({"pooled_sr": 0.3, "pooled_sr_raw": 0.0}) == 0.0
    assert in_sample_sr_of({"pooled_sr": 0.3, "pooled_sr_raw": None}) == 0.3
    assert in_sample_sr_of({"pooled_sr": 0.3}) == 0.3


M1_SETTINGS_SHA256 = "d815194db74ff1810436d51b39be5aa6d9489b3f9213d6be0be3daa5d265b56e"  # ADR-067 / ADR-068


def test_the_registered_m1_settings_still_hash_to_the_adr_value() -> None:
    """Invariant 5: the numbers M1 / M2 are judged by were fixed with a hash before the run (ADR-067 / ADR-068);
    changing any of them in code fails here, so a change needs a new ADR (and a new hash) first."""
    import runpy

    tool = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "m1_settings.py"))
    assert tool["digest"]() == M1_SETTINGS_SHA256


def test_the_settings_carry_every_value_the_adrs_register() -> None:
    """Review of step 6: values the ADRs list as registered must be inside the hashed JSON, so changing one of
    them after M1a fails the hash test (invariant 5)."""
    import runpy

    tool = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "m1_settings.py"))
    s = cast(Mapping[str, Mapping[str, object]], tool["settings"]())
    m1 = s["m1"]
    kinds = cast(Mapping[str, Mapping[str, object]], m1["kinds"])
    assert all(k["prefix_stable"] is True and k["stage1_rule"] == "r0" for k in kinds.values())
    assert (m1["space_version"], m1["n_rule"], m1["holdout_days"]) == (5, "raw", 700)
    assert m1["shapes"] == {"w2": [330, 149], "w1": [700, 305]}
    assert m1["crash_quantile"] == 0.01
    cases = cast(Mapping[str, Mapping[str, object]], s["m2"]["cases"])
    assert (
        cases["defect-lookahead"]["family"] == "momentum"
        and cases["defect-lookahead"]["expected"] == "lag_stress_failed"
    )
    assert s["m2"]["overfit_z"] == 6.0
    assert tool["digest"]() == M1_SETTINGS_SHA256  # one serialization, the tool's own
