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
        # ADR-067 addendum 2: raw selection (m1a / m1b) has no separate raw SR; the main columns are raw
        "best_sr_net_raw": None,
        "s3_sr_raw": None,
        "cross_sr_raw": None,
        "pooled_sr_raw": None,
        "cause_raw": None,
    }


def test_m1_fields_carry_the_raw_srs_and_cause_of_a_residual_selection() -> None:
    """ADR-057 decision 3 / ADR-067 addendum 2: under the residual selection (m1c) every row also records the raw
    SRs and the cause judged on them; the runner's summary has them, the row must not drop them."""
    s = _summary(best_sr_net_raw=0.07, s3_sr_raw=0.05, cross_sr_raw=0.02, pooled_sr_raw=0.09, cause_raw="below_bar")
    fields = m1_fields(s, "candidate", validated_loose=True)
    assert {k: fields[k] for k in ("best_sr_net_raw", "s3_sr_raw", "cross_sr_raw", "pooled_sr_raw", "cause_raw")} == {
        "best_sr_net_raw": 0.07,
        "s3_sr_raw": 0.05,
        "cross_sr_raw": 0.02,
        "pooled_sr_raw": 0.09,
        "cause_raw": "below_bar",
    }
    zero = m1_fields(_summary(s3_sr_raw=0.0, cause_raw="unstable"), "unstable", validated_loose=None)
    assert zero["s3_sr_raw"] == 0.0 and zero["cause_raw"] == "unstable"  # 0.0 is a value, not a missing one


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
    text = render_m1(rows, kind="m1a", start_n={"w2": 220, "w1": 219}, seconds_per_batch=12.0, own_days=149)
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


def test_the_m1_report_of_a_registered_v2_seed_is_checked_and_titled_by_that_seed() -> None:
    """c3 to-do (3) (decisions.md, ADR-070..077 registration addendum 2): a registered harness v2 M1 run (seed 66)
    is judged against ITS registered seed, not seed 59, and the report says which seed it ran on."""
    from quant_research.validator.funnel_power import (
        V2_SEEDS,
        m1_design_keys,
        m1_report_problems,
        m1_variant,
        render_m1,
    )

    keys = m1_design_keys("m1a")
    rows = [{"alpha": a, "z": z, "family": f, "rep": r, **m1_variant("m1a")} for a, z, f, r in keys]
    v2 = V2_SEEDS["m4"]
    assert m1_report_problems(rows, "m1a", seed=v2, registered_seed=v2) == []
    assert any("seed 59" in p for p in m1_report_problems(rows, "m1a", seed=59, registered_seed=v2))
    assert any(f"seed {v2}" in p for p in m1_report_problems(rows, "m1a", seed=v2))  # the v1 default stays 59
    one = [_null_row("low_vol", "equal_capped", 0, 0.10)]  # an M1 row (rule columns) for the renderer
    text = render_m1(one, kind="m1a", start_n={"w2": 1}, seconds_per_batch=None, own_days=100, seed=v2)
    assert text.startswith(f"# T1 측정 m1a (시드 {v2})")


def test_a_v2_design_is_refused_by_the_v1_design_check_with_its_reason() -> None:
    """Only the seed is aligned for v2 (decisions.md :1445 "필요하면 그때 맞춘다"): a v2 design (z 4 only, as M4b)
    is still refused by the v1 M1 design check, and the refusal names the missing batches."""
    from quant_research.validator.funnel_power import V2_SEEDS, m1_design_keys, m1_report_problems, m1_variant

    z4 = [k for k in m1_design_keys("m1a") if k[0] == "none" or k[1] == 4.0]
    rows = [{"alpha": a, "z": z, "family": f, "rep": r, **m1_variant("m1a")} for a, z, f, r in z4]
    v2 = V2_SEEDS["m4"]
    problems = m1_report_problems(rows, "m1a", seed=v2, registered_seed=v2)
    assert problems and all("seed" not in p for p in problems)
    assert any("batches are missing" in p for p in problems)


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


def test_the_rows_code_sha_is_the_commit_git_names() -> None:
    """ADR-067 addendum 2: the measuring tool asks git itself for the rows' `code_sha`, so the value is HEAD in a
    plain clone and in a linked work tree alike (the file reading of `capture.run.git_sha` is not on this path)."""
    import runpy
    import shutil
    import subprocess

    repo = Path(__file__).resolve().parents[2]
    git = shutil.which("git")
    assert git is not None
    head = subprocess.run(  # noqa: S603 - a fixed git command on this checkout
        [git, "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True, timeout=30
    ).stdout.strip()
    tool = runpy.run_path(str(repo / "tools" / "measure_funnel_power.py"))
    assert tool["code_sha"](repo).removesuffix("+dirty") == head and len(head) == 40


# registered 2026-12-06 (addendum 2). It replaces abb55d3b…0543 of the same day, before any registered v2 run: the
# probe seed 61 -> 64 (3 replications of 61 had been looked at in a trial), and the M4b judgment was added
# (5a44b345…db67). Replaced again the same day after M4-0 on seed 62 failed by chance (ADR-071 addendum): the M4 seed
# 62 -> 65 and the one-re-run rule (6bc34831…f971). Replaced once more after seed 65 failed too (ADR-071 addendum 4,
# harness v2.1, a rule changed after the results): 4,000 draws and the 99 % interval inside +-0.2, the M4 seed 66,
# strengths fitted on 32 markets with a recorded calibration check (e4cade98…0241: M4-0, the M2 re-run of seed 63 and
# the M4b files were measured under it and stay judged under it, `M4B_SETTINGS_DIGEST`). Replaced 2026-12-07 (ADR-076
# addendum 2): the validator applies option B (a lag stress must reject H0, another rule hash), the M2 after that
# change runs on seed 67, the overfit case may be doubled once, and the M2 tolerance is registered (fa42d9e1…f657:
# the M2 re-check of seed 67 ran under it). Replaced 2026-12-07 (ADR-076 addendum 3, a rule chosen after the results):
# the validator applies C4(0.25) (another rule hash), the M2 after that change runs on seed 68, 67 joins the history
M1_SETTINGS_V2_SHA256 = "a1ce2b4858838eb191c152404b34a972341c0890499889d3c193ba68aa4969cb"
VALIDATOR_RULE_SHA256 = "cd87ba40a31843a377ddbf6f5e52a1e9328f82e0b83b42b24b04071bdecfce09"  # ADR-076 addendum 3
B_RULE_SHA256 = "6f442c6dd2a6c0d492b1982527f0f03cc79779f270acd957e456b0e4b0decb8f"  # ADR-076 addendum 2 (replaced)


def test_the_registered_v2_settings_hash_and_hold_the_decided_numbers() -> None:
    """Invariant 5 for harness v2 (ADR-070..077, user decisions of 2026-12-06): the numbers the v2 measurements are
    judged by are fixed with a hash before M4-0; changing one in code fails here, so a change needs an ADR addendum
    and a new hash first. Nothing is left open, and the v1 hash is untouched."""
    import runpy

    tool = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "m1_settings.py"))
    v2 = tool["settings_v2"]()
    assert v2["v1"] == M1_SETTINGS_SHA256 and v2["harness"] == 2
    assert v2["source"]["name"] == "neutral-v1" and v2["source"]["winsor"] == 0.99
    assert v2["source"]["block_days"] == 5 and v2["source"]["nulls"] == ["bootstrap", "neutral-v1"]
    assert v2["source"]["strength_zero"] == {
        "alphas": ["slow_reversion", "cross"],
        # ADR-071 addendum 4 (harness v2.1, a rule changed after two failed M4-0): 4,000 draws, the 99 % interval of
        # the mean inside +-0.2 (the limit is unchanged); one run on the new seed, then the source is fixed
        "draws": 4000,
        "limit": 0.2,
        "interval": 0.99,
        "q": 2.5758293035489004,
        "history": {
            "failed_seeds": [62, 65],
            "rule_changed_after_results": True,
            "runs": 1,
            "then": "fix the v2 source; no further seed or rule",
        },
    }
    assert v2["calibration"] == {"draws": 32, "check_draws": 500, "check": "recorded, not a gate"}
    assert v2["s1_exposure"]["bar"] == 0.05 and v2["closing"]["n_cap"] == 1000
    adoption = v2["s1_exposure"]["adoption"]
    assert adoption["pairs"] == {"reps": 129, "count": 258, "z": 4.0}
    assert adoption["sparse"]["max"] == 3 and adoption["sparse"]["of"] == 43
    assert adoption["sparse"]["counted"] == "cause sparse, or no point finished S2"
    assert adoption["null_max"]["candidates"] == 3 and adoption["null_max"]["final"] == 1
    assert adoption["noninferiority"]["margin"] == 0.05 and adoption["proxy_rank_correlation"]["min"] == 0.5
    assert v2["probe"]["reps"] == 444 and v2["lag_rule"]["tie"] == 0.02
    assert v2["seeds"] == {"m4": 66, "m2": 68, "probe": 64}
    assert v2["cost"] == {"calibration": "cost-cal-v1:ecb38effb8f1", "s1": "calibrated"}
    assert v2["closing"]["max_undetermined_share"] == 0.3 and v2["closing"]["min_power"] == 0.8
    rep = v2["closing"]["repetition"]
    assert (rep["markets"], rep["seeds"], rep["z"], rep["rho_upper_stop"]) == (43, 5, 4.0, 0.15)
    assert rep["cell"] == {"slow_reversion": "mean_reversion", "cross": "low_vol"}
    assert (rep["upper_method"], rep["upper_usable_for_absence"]) == ("icc1-exact-F", False)
    assert v2["probe"]["point"]["family"] == "low_vol@1d/v5"
    assert v2["probe"]["point"]["params"] == {"quantile": 0.75, "window": 48.0}
    assert v2["probe"]["point"]["struct"]["sizing"] == "equal_capped"
    assert v2["probe"]["overlap_priority"] == "above_zero" and v2["probe"]["margin"] == 0.2
    assert v2["lag_rule"]["no_leaked_candidate"] == {"extend_lookahead_reps_once": 2, "then": "B"}
    # ADR-076 addendum 3 (2026-12-07): C4(0.25) applied in place of option B, a choice made after the results
    from quant_research.validator.verdict import DecisionRule

    assert v2["lag_rule"]["applied"] == {
        "option": "C4(0.25)",
        "replaces": "B",
        "lag_stress_alpha": 0.05,
        "lag_retention": 0.25,
        "stress_version": 4,
        "compare": "p < alpha and SR_lag >= r x SR_holdout",
        "rule_changed_after_results": True,
        "rule_hash": VALIDATOR_RULE_SHA256,
    }
    assert DecisionRule().hash() == VALIDATOR_RULE_SHA256  # the validator's registered rule
    assert VALIDATOR_RULE_SHA256 != B_RULE_SHA256
    feedback = v2["m2_feedback"]
    assert feedback["seed_history"] == {"rerun_v21": 63, "recheck_b": 67} and "baseline" in feedback
    assert feedback["tolerance"] == {
        "max_recovery_drop": 0.10,
        "max_false_candidate_rise": 0.05,
        "max_failed_share": 0.10,
        "min_defect_candidate_share": 0.0,
    }
    assert feedback["validity"]["no_overfit_at_validator"] == {"extend_overfit_reps_once": 2, "then": "unconfirmed"}
    assert feedback["validity"]["missed_defect"] == "invalid"
    assert tool["unregistered_v2"]() == []
    assert tool["digest_v2"]() == M1_SETTINGS_V2_SHA256
    assert tool["digest"]() == M1_SETTINGS_SHA256  # registering v2 changed nothing of v1


def test_only_the_registered_v2_runs_go_without_trial() -> None:
    """The registered harness v2 runs: the D4-1 cost table, the registered base span, seed 66 (M4; 62 and 65 failed
    M4-0 under the old rule), 68 (the M2 after the validator change of ADR-076 addendum 3; 63 was the re-run that
    chose option B, 67 the re-check under option B), 64 with 444 replications (the probe)."""
    from quant_research.validator.funnel_power import v2_registered_problem

    def problem(**over: object) -> str | None:
        kw: dict[str, object] = {
            "m2": False,
            "probe": False,
            "source": "neutral",
            "cost": "cost-cal-v1:ecb38effb8f1",
            "seed": 66,
            "reps": None,
            "base_window": False,
        } | over
        return v2_registered_problem(
            m2=bool(kw["m2"]),
            probe=bool(kw["probe"]),
            source=str(kw["source"]),
            cost=str(kw["cost"]),
            seed=int(str(kw["seed"])),
            reps=None if kw["reps"] is None else int(str(kw["reps"])),
            base_window=bool(kw["base_window"]),
        )

    assert problem() is None and problem(source="bootstrap") is None
    assert problem(m2=True, seed=68) is None and problem(probe=True, seed=64) is None
    assert problem(m2=True, seed=63) is not None  # the finished re-run: history, never run again as registered
    assert problem(m2=True, seed=67) is not None  # the finished re-check under option B: history too
    assert problem(probe=True, seed=64, reps=444) is None
    for bad in (
        {"cost": "prior"},
        {"seed": 61},
        {"m2": True},  # the M4 seed on the M2 re-run
        {"probe": True},  # the M4 seed on the probe
        {"probe": True, "seed": 64, "reps": 20},
        {"probe": True, "seed": 61},  # the replaced probe seed is no registered run any more
        {"seed": 62},  # the M4 seeds whose M4-0 failed: kept as records, never run again
        {"seed": 65},
        {"base_window": True},
    ):
        assert problem(**bad) is not None, bad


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


V0P = {"space_version": 5, "n_rule": "raw", "m1": "m1c"}


def _null_row(family: str, sizing: str | None, rep: int, s3: float | None, **raw: object) -> dict[str, object]:
    """A null row as the tool writes it: S3 measured (s3 not None) or not, an R0 candidate when s3 is large."""
    cause = "candidate" if s3 is not None and s3 > 0.3 else ("unstable" if s3 is not None else "no_signal")
    s = _summary(s3_sr=s3, pooled_sr=0.20 if cause == "candidate" else 0.05, **raw)
    return row_of(
        Condition("none", 0.0, family, "null"), rep, cause, s, validated=None, variant=V0P, sizing=sizing
    ) | m1_fields(s, cause, validated_loose=None)


def test_the_null_family_table_states_each_family_and_sizing_on_the_own_confirmation_scale() -> None:
    """ADR-069 decision 1: every M report carries the null's family x sizing table (batches, S3 measured, mean own
    z with its standard error, R0 candidates); own z = S3 SR x sqrt(own confirmation days)."""
    from quant_research.validator.funnel_power import null_family_table

    rows = [
        _null_row("low_vol", "equal_capped", 0, 0.10),
        _null_row("low_vol", "equal_capped", 1, 0.40),  # an R0 candidate
        _null_row("low_vol", "equal_capped", 2, None),  # no S3
        _null_row("low_vol", "portfolio_vol_target", 3, -0.05),
        _null_row("ridge", None, 4, None),  # nothing reached S2: no sizing
    ]
    signal = row_of(Condition("cross", 3.0, "low_vol", "expressible"), 0, "unstable", _summary(), validated=None)
    table = {(t.family, t.sizing): t for t in null_family_table([*rows, signal], own_days=100)}
    assert set(table) == {("low_vol", "equal_capped"), ("low_vol", "portfolio_vol_target"), ("ridge", "None")}
    eq = table[("low_vol", "equal_capped")]
    assert (eq.batches, eq.measured, eq.r0_candidates) == (3, 2, 1)
    assert eq.mean_z == pytest.approx(2.5)  # (0.10 + 0.40) / 2 x 10
    assert eq.se == pytest.approx(1.5)  # sample sd of (1, 4) = 2.1213, / sqrt(2)
    assert eq.mean_z_raw is None  # raw selection: no separate raw scale
    one = table[("low_vol", "portfolio_vol_target")]
    assert one.mean_z == pytest.approx(-0.5) and one.se is None  # one value: no standard error
    assert table[("ridge", "None")].mean_z is None and table[("ridge", "None")].measured == 0


def test_the_null_family_table_adds_the_raw_scale_under_the_residual_selection() -> None:
    from quant_research.validator.funnel_power import null_family_table

    rows = [
        _null_row("low_vol", "equal_capped", 0, 0.10, s3_sr_raw=0.20),
        _null_row("low_vol", "equal_capped", 1, 0.02, s3_sr_raw=0.0),
    ]
    (only,) = null_family_table(rows, own_days=100)
    assert only.mean_z == pytest.approx(0.6) and only.mean_z_raw == pytest.approx(1.0)


def test_the_m1_report_carries_the_null_family_table() -> None:
    from quant_research.validator.funnel_power import render_m1

    rows = [_null_row("low_vol", "equal_capped", 0, 0.40), _null_row("low_vol", "equal_capped", 1, 0.10)]
    text = render_m1(rows, kind="m1c", start_n={"w2": 1}, seconds_per_batch=None, own_days=100)
    assert "귀무: 계열·비중별" in text and "ADR-069" in text
    assert "| low_vol | equal_capped | 2 | 2 | +2.500 | 1.500 | 1 | — |" in text


def test_a_state_file_takes_rows_only_from_the_same_registered_settings() -> None:
    """ADR-067 addendum 2: every row names the settings digest it ran under; a run never appends to rows without
    one (written before the addendum) or with another one."""
    from quant_research.validator.funnel_power import provenance_problem

    assert provenance_problem([], "abc") is None
    same = [{"settings_digest": "abc", "code_sha": "1111111"}, {"settings_digest": "abc", "code_sha": "2222222"}]
    assert provenance_problem(same, "abc") is None  # a later commit (docs) alone changes nothing
    problem = provenance_problem([*same, {"alpha": "none"}], "abc")
    assert problem is not None and "1" in problem
    assert provenance_problem([{"settings_digest": "zzz"}], "abc") is not None


def test_the_tool_wires_the_provenance_and_the_m1_report_only_path() -> None:
    """ADR-067 addendum 2 (review of harness2): the tool has no test of its own main, so its wiring is held here:
    every row written by `replicate` carries the provenance, the provenance enters only a NEW setup, a run checks
    the state file's provenance, and the M1 report path returns before the base panel is loaded."""
    import ast

    tool = Path(__file__).resolve().parents[2] / "tools" / "measure_funnel_power.py"
    source = tool.read_text(encoding="utf-8")
    tree = ast.parse(source)

    def terms(node: ast.expr) -> list[ast.expr]:  # the operands of a | b | c, left to right
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return [*terms(node.left), node.right]
        return [node]

    chains = [terms(node) for node in ast.walk(tree) if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr)]
    rows = [c for c in chains if isinstance(c[0], ast.Call) and ast.unparse(c[0].func) == "row_of" and len(c) > 2]
    rows = [c for c in rows if not any(c != d and d[: len(c)] == c for d in rows)]  # the whole chain only
    assert len(rows) == 1
    # every row: the M1 columns, ADR-076 decision 2's verdict numbers, the v2 funnel fields (ADR-070 decision 2;
    # empty on a v1 run) and the provenance last
    assert [ast.unparse(t) for t in rows[0][1:]] == [
        "loose_columns",
        "verdict_columns(verdict_detail)",
        "funnel_cols",
        "provenance",
    ]
    guards = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If)
        and any(isinstance(t, ast.Assign) and ast.unparse(t.targets[0]) == "setup['provenance']" for t in node.body)
    ]
    assert len(guards) == 1 and ast.unparse(guards[0].test) == "loaded_setup is None and provenance"
    checks = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "provenance_problem"
    ]
    assert len(checks) == 1
    report_branch = source.index("if a.report_only and m1k is not None:")
    assert report_branch < source.index("base = load_panel(")
    assert "return 0" in source[report_branch : source.index("if a.report_only and a.funnel is not None:")]


def test_the_tool_sends_every_loose_candidate_to_the_validator_and_keeps_its_verdict_apart() -> None:
    """Review L9 (T1 design §F.2-1): under M1 a batch the relaxed rule passes is judged by the validator too; its
    verdict goes to the loose columns and the R0 columns are cleared unless the batch is an R0 candidate."""
    import ast

    tool = Path(__file__).resolve().parents[2] / "tools" / "measure_funnel_power.py"
    tree = ast.parse(tool.read_text(encoding="utf-8"))
    judged = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.If) and ast.unparse(node.test) == "cause == 'candidate' or loose"
    ]
    assert len(judged) == 1
    calls = [n for n in ast.walk(judged[0]) if isinstance(n, ast.Call) and ast.unparse(n.func) == "holdout_evaluation"]
    assert len(calls) == 1
    loose = [n for n in ast.walk(tree) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "loose"]
    assert [ast.unparse(n.value) for n in loose] == ["m1k is not None and loose_candidate(summary, cause)"]
    assigned = {ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Assign)}
    assert "loose_verdict = validated if loose else None" in assigned
    cleared = [
        node for node in ast.walk(tree) if isinstance(node, ast.If) and ast.unparse(node.test) == "cause != 'candidate'"
    ]
    assert len(cleared) == 1  # no R0 candidate: the R0 verdict columns are emptied, the loose ones keep the verdict
    assert ast.unparse(cleared[0].body[0]) == "validated, reasons_r0, insufficient_r0 = (None, (), False)"
    keywords = {
        f"{k.arg}={ast.unparse(k.value)}"
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and ast.unparse(n.func) == "m1_fields"
        for k in n.keywords
    }
    assert "validated_loose=loose_verdict" in keywords
