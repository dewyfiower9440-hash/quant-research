"""powerplan P4b-2 step 5 (ADR-084 decision 3): the design and the judgments of the source-5 recovery measurement
(`validator/source5_recovery.py`). Every threshold is tested on both sides of its boundary."""

from __future__ import annotations

import math
from dataclasses import replace
from fractions import Fraction

import numpy as np
import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator import source5_recovery as s5
from quant_research.validator.null_pipeline import (
    Plant,
    SyntheticSpec,
    hourly_closes,
    null_plant_inputs,
    null_stable_supply,
    plant_oracle_pnl,
    synthetic_panel,
    synthetic_returns,
)
from quant_research.validator.paired_harness import ArmSpec
from quant_research.validator.source5_recovery import Source5Spec

ARM = ArmSpec("rule", "funnel", "residual", "calibrated")
SPEC = Source5Spec(ARM)
DIGEST = "d" * 64
SPEC_DIGEST = (
    "be83734c420d69449a6fa543a7bfaf0df226f15f6ea9e3e3217d1ed0d4820f62"  # the fixed spec's settings digest (task s5spec)
)


def test_the_design_is_adr_084_decision_3() -> None:
    # the spec (task s5spec, 2026-12-25): the rule in force, since E1 / E2 / E7 adopted nothing
    assert s5.SPEC is not None
    assert Source5Spec(ArmSpec("current", "funnel", "residual", "calibrated")) == s5.SPEC
    assert s5.SPEC.stage1 == "r0" and s5.SPEC.rho_bar is None
    assert s5.SPEC.arm.settings() == ARM.settings()  # the name is not what the arm runs by
    assert s5.registration_problems(s5.SPEC) == []
    assert s5.digest(s5.SPEC) == SPEC_DIGEST
    assert s5.SIGNAL_BATCHES == {"z4": 129, "z6": 64} and s5.Z_OF == {"z4": 4.0, "z6": 6.0}
    assert s5.NULL_BATCHES == 888 and s5.NULLS == ("neutral", "bootstrap")
    assert s5.SEEDS == {"signal": 79, "neutral": 79, "bootstrap": 80}
    floors = (s5.FINDING_FLOOR, s5.ORACLE_FLOOR)
    assert [(f.numerator, f.denominator) for f in floors] == [(3, 25), (3, 10)]  # 0.12 and 0.30 exactly
    assert s5.WILSON_FLOOR == 0.01
    assert (s5.NULL_MAX_CANDIDATES, s5.NULL_MAX_PASS) == (3, 1)
    assert len(s5.registered_keys()) == 129 + 64 + 2 * 888
    assert s5.signal_key("z4", 128) in s5.registered_keys() and s5.signal_key("z4", 129) not in s5.registered_keys()
    assert s5.null_key("bootstrap", 887) in s5.registered_keys()


def test_a_spec_is_an_arm_that_may_run_the_stable_beta_cell() -> None:
    assert Source5Spec(ArmSpec("c1", "funnel", "residual", "calibrated", cross_span="evaluation")).stage1 == "r0"
    assert Source5Spec(ARM, stage1="m_rho", rho_bar=0.3).rho_bar == 0.3
    with pytest.raises(ValueError, match="ridge"):
        Source5Spec(ArmSpec("r", "funnel", "raw", "calibrated", ridge_alphas=(1.0, 10.0)))
    with pytest.raises(ValueError, match="a2"):
        Source5Spec(ArmSpec("b", "funnel", "raw", "calibrated", prefixed=("pz",)))
    with pytest.raises(ValueError, match="defect"):
        Source5Spec(ArmSpec("d", "funnel", "raw", "calibrated", cross_span="evaluation", cross_defect="own_span"))
    with pytest.raises(ValueError, match="rho_bar"):
        Source5Spec(ARM, rho_bar=0.3)
    with pytest.raises(ValueError, match="rho_bar"):
        Source5Spec(ARM, stage1="m_rho")
    with pytest.raises(ValueError, match="rho"):
        Source5Spec(ARM, stage1="m_rho", rho_bar=1.5)


def test_every_registered_choice_moves_the_digest() -> None:
    d = s5.digest(SPEC)
    assert d == s5.digest(Source5Spec(ARM))
    others = (
        Source5Spec(replace(ARM, selection_sr="raw")),
        Source5Spec(replace(ARM, cost="prior")),
        Source5Spec(ARM, stage1="m_rho", rho_bar=0.3),
        Source5Spec(ARM, stage1="m_rho", rho_bar=0.4),
    )
    digests = {s5.digest(o) for o in others}
    assert d not in digests and len(digests) == len(others)
    assert s5.settings(SPEC)["planting"] == s5.plant_constants()
    assert s5.plant_constants()["warmup"] == 62


# ---- the thresholds, both sides


def test_a_the_finding_floor_is_012_of_the_oracle_rate() -> None:
    assert s5.finding_ok(6, 100, 50, 100)  # (6 / 100) / (50 / 100) = 0.12 exactly
    assert not s5.finding_ok(5, 100, 50, 100)  # 0.10
    assert s5.finding_ok(12, 100, 100, 100) and not s5.finding_ok(11, 100, 100, 100)
    assert not s5.finding_ok(5, 100, 0, 100)  # no oracle pass: no ratio
    assert not s5.finding_ok(0, 0, 1, 1)


def test_b_the_wilson_lower_bound_must_be_above_001() -> None:
    assert not s5.wilson_ok(0.01) and s5.wilson_ok(math.nextafter(0.01, 1.0))
    assert not s5.wilson_ok(math.nan)
    # on the registered 129 z4 batches: 3 recoveries give a lower bound under 0.01, 4 above it
    assert s5.wilson_lower(3, 129) < 0.01 < s5.wilson_lower(4, 129)
    assert not s5.wilson_ok(s5.wilson_lower(3, 129)) and s5.wilson_ok(s5.wilson_lower(4, 129))
    assert math.isnan(s5.wilson_lower(0, 0))


def test_c_the_oracle_passes_on_at_least_030_of_the_markets() -> None:
    assert s5.oracle_ok(30, 100) and not s5.oracle_ok(29, 100)
    assert s5.oracle_ok(39, 129) and not s5.oracle_ok(38, 129)  # 39 / 129 = 0.3023, 38 / 129 = 0.2946
    assert not s5.oracle_ok(0, 0)


def test_the_null_gate_is_three_candidates_and_one_final_pass() -> None:
    assert s5.null_ok(3, 1) and not s5.null_ok(4, 0) and not s5.null_ok(3, 2) and s5.null_ok(0, 0)


# ---- rows and the whole judgment


def _arm(candidate: bool, passed: bool) -> dict[str, object]:
    out: dict[str, object] = {"cause": "candidate" if candidate else "below_bar", "r0": candidate}
    if candidate:
        out["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return out


def _row(key: str, arm: dict[str, object], **extra: object) -> dict[str, object]:
    return {
        "key": key,
        "arm": arm,
        "code_sha": "c" * 40,
        "settings_digest": DIGEST,
        "registration_sha256": "r" * 64,
        "trial": False,
        **extra,
    }


def _rows(
    *, recovered: int = 10, oracle: int = 60, null_cands: int = 3, null_passes: int = 1
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for cond in s5.CONDITIONS:
        for k in range(s5.SIGNAL_BATCHES[cond]):
            hit = k < recovered
            rows.append(_row(s5.signal_key(cond, k), _arm(hit, hit), oracle_pass=k < oracle))
    for kind in s5.NULLS:
        for k in range(s5.NULL_BATCHES):
            rows.append(_row(s5.null_key(kind, k), _arm(k < null_cands, k < null_passes)))
    return rows


def test_a_whole_design_inside_every_limit_is_a_testable_source() -> None:
    v = s5.judgment(_rows(), SPEC, DIGEST)
    assert (v.z4.batches, v.z4.recovered, v.z4.oracle_markets, v.z4.oracle_hits) == (129, 10, 129, 60)
    assert v.z4.ratio == Fraction(10, 129) / Fraction(60, 129) and v.z4.oracle_rate == Fraction(60, 129)
    assert v.gate_a and v.gate_b and v.gate_c and v.testable
    assert {k: (n.candidates, n.passes, n.passed) for k, n in v.nulls.items()} == {
        "neutral": (3, 1, True),
        "bootstrap": (3, 1, True),
    }
    assert v.z6.batches == 64  # reported, not judged


@pytest.mark.parametrize(
    ("changes", "gate"),
    [
        ({"recovered": 7}, "a"),  # 7 / 60 = 0.1167 < 0.12 (and the Wilson bound still above 0.01)
        ({"recovered": 3, "oracle": 39}, "b"),  # 3 / 39 = 0.077 fails (a) too; (b): 3 of 129
        ({"oracle": 38, "recovered": 5}, "c"),  # 38 / 129 < 0.30; 5 / 38 = 0.13 keeps (a)
        ({"null_cands": 4}, "null"),
        ({"null_passes": 2, "null_cands": 2}, "null"),
    ],
)
def test_any_failed_gate_makes_the_source_untestable(changes: dict[str, int], gate: str) -> None:
    v = s5.judgment(_rows(**changes), SPEC, DIGEST)
    assert not v.testable
    failed = {
        "a": not v.gate_a,
        "b": not v.gate_b,
        "c": not v.gate_c,
        "null": not all(n.passed for n in v.nulls.values()),
    }
    assert failed[gate]
    if gate == "a":
        assert v.gate_b and v.gate_c and not v.gate_a
    if gate == "c":
        assert v.gate_a and v.gate_b and not v.gate_c


def test_the_report_needs_the_whole_registered_key_set() -> None:
    rows = _rows()
    assert s5.report_problems(rows, SPEC, DIGEST) == []
    assert s5.report_problems(rows, None, DIGEST) == s5.registration_problems(None)
    assert any("no row yet" in p for p in s5.report_problems(rows[:-1], SPEC, DIGEST))
    assert any("more than once" in p for p in s5.report_problems([*rows, rows[0]], SPEC, DIGEST))
    extra = _row(s5.signal_key("z4", 129), _arm(False, False), oracle_pass=False)
    assert any("outside" in p for p in s5.report_problems([*rows, extra], SPEC, DIGEST))
    assert any("trial" in p for p in s5.report_problems([{**rows[0], "trial": True}, *rows[1:]], SPEC, DIGEST))
    assert any("digest" in p for p in s5.report_problems(rows, SPEC, "e" * 64))
    no_verdict = [{**rows[0], "arm": {"r0": True, "cause": "candidate"}}, *rows[1:]]
    assert any("no verdict" in p for p in s5.report_problems(no_verdict, SPEC, DIGEST))
    no_oracle = [{k: v for k, v in rows[0].items() if k != "oracle_pass"}, *rows[1:]]
    assert any("oracle" in p for p in s5.report_problems(no_oracle, SPEC, DIGEST))
    with pytest.raises(ValueError, match="cannot be judged"):
        s5.judgment(rows[:-1], SPEC, DIGEST)
    with pytest.raises(ValueError, match="SPEC"):
        s5.judgment(rows, None, DIGEST)


def test_an_m_rho_spec_counts_candidates_at_e2_s_bar() -> None:
    m_rho = Source5Spec(ARM, stage1="m_rho", rho_bar=0.3)
    below = {"cause": "below_bar", "r0": False, "pooled_sr": 0.05, "pooled_days": 400, "pooled_n": 700}
    assert s5.stage1_candidate(below, SPEC) is False
    assert s5.stage1_candidate(below, m_rho) is s5.m_rho_candidate(below, 0.3)


# ---- the oracle of a planted market


def _base() -> Panel:
    names = [f"S{k}USDT" for k in range(8)]
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), names, walk_klines(names, days, seed=4), cfg)
    return Panel(frame, settlements(None, None), [("lake/s5.parquet", 1)], cfg)


def test_the_oracle_on_the_panel_closes_is_the_generator_s_oracle() -> None:
    """The panel's close-to-close rows are the generator's bars two later; read with `stable[2:]` the oracle is the
    generator's own oracle bar for bar."""
    base = _base()
    hours = 200
    spec = SyntheticSpec(
        block_len=5,
        null="neutral",
        hours=hours,
        prefix_stable=True,
        plants=(Plant("stable_beta", 0.004),),
        market_inputs=True,
    )
    panel = synthetic_panel(base, spec, seed=12)
    closes = hourly_closes(panel)[2]
    stable = null_stable_supply(closes.shape[0], seed=12, timeframe_ns=D)
    tail = s5.stable_oracle_tail(closes, stable, 60)
    inputs = null_plant_inputs(closes.shape[1], hours, seed=12, timeframe_ns=D, prefix_stable=True)
    rets = synthetic_returns(hourly_closes(base)[2], spec, np.random.default_rng(12), inputs=inputs)
    own = plant_oracle_pnl("stable_beta", rets, inputs=inputs)
    # 60 days less the panel's two dead last rows (the repeated last closes, as `funnel_power.oracle_tail` drops)
    assert tail.shape[0] == 58
    assert np.allclose(tail, own[-58:], rtol=0.0, atol=1e-12)
    with pytest.raises(ValueError, match="supply"):
        s5.stable_oracle_tail(closes, stable[:-1], 60)


# ---- the setup's fit check (task s5reg): the criteria task s5spec fixed before its trial, no new number

GOOD_SETUP: dict[str, object] = {
    "strengths": {"z4": 0.0051, "z6": 0.0078},
    "zero": {"mean": 0.0133, "se": 0.0157, "draws": 4000},
}


def _setup(**changes: object) -> dict[str, object]:
    return {**GOOD_SETUP, **changes}


def test_a_setup_like_the_trial_record_has_no_fit_problem() -> None:
    assert s5.setup_fit_problems(GOOD_SETUP) == []
    assert s5.digest(SPEC) == SPEC_DIGEST  # the check is a start check, not a setting: the digest stays


@pytest.mark.parametrize(
    "strengths",
    [
        {"z4": 0.0, "z6": 0.0078},
        {"z4": -0.001, "z6": 0.0078},
        {"z4": 0.0051, "z6": 0.0051},
        {"z4": 0.0078, "z6": 0.0051},
        {"z4": math.nan, "z6": 0.0078},
        {"z4": 0.0051, "z6": math.inf},
        {"z4": 0.0051},
        {"z4": "0.0051", "z6": 0.0078},
        {"z4": True, "z6": 0.0078},
    ],
)
def test_a_strength_that_is_not_positive_ordered_and_finite_is_a_fit_problem(strengths: dict[str, object]) -> None:
    problems = s5.setup_fit_problems(_setup(strengths=strengths))
    assert problems and all("strength" in p for p in problems)


def test_the_strength_0_check_is_the_harness_rule_on_both_sides_of_its_limit() -> None:
    assert s5.setup_fit_problems(_setup(zero={"mean": 0.2, "se": 0.0, "draws": 4000})) == []
    assert s5.setup_fit_problems(_setup(zero={"mean": -0.2, "se": 0.0, "draws": 4000})) == []
    for zero in (
        {"mean": 0.2000001, "se": 0.0, "draws": 4000},
        {"mean": -0.2000001, "se": 0.0, "draws": 4000},
        {"mean": 0.19, "se": 0.01, "draws": 4000},  # 0.19 + 2.576 x 0.01 is outside
        {"mean": 0.0, "se": -0.01, "draws": 4000},
        {"mean": math.nan, "se": 0.01, "draws": 4000},
    ):
        problems = s5.setup_fit_problems(_setup(zero=zero))
        assert len(problems) == 1 and "strength-0" in problems[0], zero


@pytest.mark.parametrize("draws", [3999, 4001, 200, 4000.0, "4000", None, True])
def test_a_strength_0_check_of_other_than_4000_draws_is_a_fit_problem(draws: object) -> None:
    problems = s5.setup_fit_problems(_setup(zero={"mean": 0.0133, "se": 0.0157, "draws": draws}))
    assert len(problems) == 1 and "4000 draws" in problems[0]


@pytest.mark.parametrize("setup", [{}, {"strengths": GOOD_SETUP["strengths"]}, {"zero": GOOD_SETUP["zero"]}])
def test_a_missing_part_of_the_setup_is_a_fit_problem_never_a_pass(setup: dict[str, object]) -> None:
    assert s5.setup_fit_problems(setup)
    assert s5.setup_fit_problems({**GOOD_SETUP, "zero": {"mean": 0.0133, "draws": 4000}})
    assert s5.setup_fit_problems({**GOOD_SETUP, "zero": "none", "strengths": []})
