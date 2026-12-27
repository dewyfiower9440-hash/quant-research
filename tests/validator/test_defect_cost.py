"""powerplan P4b-3 step 3: the cost-underestimate defect measurement's design and judgment
(`validator/defect_cost.py`, ADR-084 decision 1 "의심 ≥ 8"). Reached = a stage-1 candidate of the spec's rule (the
batch the validator judges); caught = its verdict did not pass; "잡음" only when every reached batch is caught;
no reached batch = "미판정". NOT REGISTERED: `SPEC` is None."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, cast

import numpy as np
import pytest

from quant_research.validator import defect_cost as dc
from quant_research.validator.defect_cost import DefectSpec
from quant_research.validator.funnel_power import DEFECT_COST_SEED, REGISTERED_SEEDS
from quant_research.validator.paired_harness import ArmSpec
from quant_research.validator.verdict import DecisionRule, decide

UNDER = ArmSpec("u", "funnel", "residual", "calibrated", cost_defect="under")
SPEC = DefectSpec(UNDER, family="low_vol", shape="cross", strength=0.02, batches=4)
DIGEST = dc.digest(SPEC)
H0 = "H0 SR<=0 not rejected at alpha/k=0.00250 (p=0.2000)"
FLOOR = "point estimate 0.0100 < c*SR_in = 0.0500"
COST = "stress cost x2: SR not maintained (-0.01)"
LAG = "stress lag+1: SR not significant at alpha=0.05 (p=0.3000)"


def _arm(r0: bool, verdict: Mapping[str, object] | None = None) -> dict[str, object]:
    out: dict[str, object] = {"cause": "candidate" if r0 else "below_bar", "r0": r0, "pooled_sr": 0.1}
    if verdict is not None:
        out["verdict"] = dict(verdict)
    return out


def _caught(*reasons: str, insufficient: bool = False) -> dict[str, object]:
    return {"passed": False, "reasons": list(reasons), "insufficient": insufficient}


PASSED: dict[str, object] = {"passed": True, "reasons": [], "insufficient": False}


def _row(k: int, arm: Mapping[str, object], **over: object) -> dict[str, object]:
    row: dict[str, object] = {
        "key": dc.defect_key(k),
        dc.ARM_KEY: dict(arm),
        "code_sha": "abc",
        "settings_digest": DIGEST,
        "registration_sha256": "doc",
        "trial": False,
    }
    return row | over


def _rows(*arms: Mapping[str, object]) -> list[dict[str, object]]:
    return [_row(k, a) for k, a in enumerate(arms)]


# ---- the spec


def test_the_measurement_is_not_registered_and_its_seed_is_91() -> None:
    assert dc.SPEC is None
    assert dc.registration_problems(None) and "SPEC" in dc.registration_problems(None)[0]
    assert dc.registration_problems(SPEC) == []
    assert dc.SEED == DEFECT_COST_SEED == 91 and dc.SEED in REGISTERED_SEEDS
    assert dc.STATE_DIR == "cost-defect"
    with pytest.raises(ValueError, match="SPEC"):
        dc.defect_judgment([], None, DIGEST)


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"arm": ArmSpec("c", "funnel", "residual", "calibrated")}, "cost_defect"),
        (
            {"arm": ArmSpec("w", "funnel", "raw", "calibrated", cross_span="evaluation", cross_defect="own_span")},
            "cost_defect",
        ),
        ({"shape": "sentiment"}, "shape"),
        ({"strength": 0.0}, "strength"),
        ({"strength": float("nan")}, "strength"),
        ({"batches": 0}, "batches"),
        ({"stage1": "r1"}, "stage1"),
        ({"stage1": "m_rho"}, "rho_bar"),
        ({"rho_bar": 0.3}, "rho_bar"),
        ({"stage1": "m_rho", "rho_bar": 2.0}, "rho"),
        ({"family": "a2.pa"}, "a2"),
    ],
)
def test_an_invalid_spec_is_refused(kw: dict[str, Any], match: str) -> None:
    fields: dict[str, Any] = {"arm": UNDER, "family": "low_vol", "shape": "cross", "strength": 0.02, "batches": 4}
    with pytest.raises(ValueError, match=match):
        DefectSpec(**(fields | kw))


def test_the_spec_s_scale_is_its_arm_s_and_is_in_the_digest() -> None:
    assert SPEC.cost_scale == 0.25
    half = DefectSpec(
        ArmSpec("u", "funnel", "residual", "calibrated", cost_defect="under", cost_scale=0.5),
        "low_vol",
        "cross",
        0.02,
        4,
    )
    assert half.cost_scale == 0.5 and dc.digest(half) != DIGEST
    assert dc.digest(SPEC) == DIGEST  # deterministic
    s = dc.settings(SPEC)
    assert s["arm"] == UNDER.settings() and s["seed"] == 91 and s["batches"] == 4
    assert s["plant"] == {"shape": "cross", "strength": 0.02}


def test_the_registered_keys_are_one_per_batch() -> None:
    assert dc.registered_keys(SPEC) == frozenset({"defect|0", "defect|1", "defect|2", "defect|3"})
    assert dc.defect_key(7) == "defect|7"


# ---- the judgment


def test_no_reached_batch_is_undetermined_never_caught() -> None:
    v = dc.defect_judgment(_rows(_arm(False), _arm(False), _arm(False), _arm(False)), SPEC, DIGEST)
    assert (v.batches, v.reached, v.caught, v.missed) == (4, 0, 0, 0)
    assert v.verdict == "미판정"


def test_every_reached_batch_caught_is_caught() -> None:
    rows = _rows(_arm(True, _caught(H0, FLOOR)), _arm(False), _arm(True, _caught(COST)), _arm(False))
    v = dc.defect_judgment(rows, SPEC, DIGEST)
    assert (v.batches, v.reached, v.caught, v.missed) == (4, 2, 2, 0)
    assert v.verdict == "잡음"


def test_one_reached_batch_passing_is_missed() -> None:
    rows = _rows(_arm(True, _caught(H0)), _arm(True, PASSED), _arm(True, _caught(COST)), _arm(False))
    v = dc.defect_judgment(rows, SPEC, DIGEST)
    assert (v.reached, v.caught, v.missed) == (3, 2, 1)
    assert v.verdict == "놓침"


def test_the_reasons_are_counted_per_bucket_over_the_caught_batches() -> None:
    rows = _rows(
        _arm(True, _caught(H0, FLOOR, COST)),
        _arm(True, _caught(COST)),
        _arm(True, _caught("holdout days 10 < 600", insufficient=True)),
        _arm(True, _caught(LAG, "something new")),
    )
    v = dc.defect_judgment(rows, SPEC, DIGEST)
    assert v.reasons == {
        "base": 1,
        "shrink_floor": 1,
        "cost_stress": 2,
        "lag_stress": 1,
        "precondition": 1,
        "other": 1,
    }
    # caught by that bucket alone (every reason of the batch in it)
    assert v.sole == {"base": 0, "shrink_floor": 0, "cost_stress": 1, "lag_stress": 0, "precondition": 1, "other": 0}


def test_the_buckets_read_the_validator_s_own_reason_words() -> None:
    """The reasons `verdict.decide` writes (the words `paired_harness.judge` keeps on the row) fall in the named
    buckets, none in "other"."""
    rule = DecisionRule()
    pnl = np.random.default_rng(3).normal(0.0, 0.01, 700)
    v = decide(
        pnl,
        10.0,
        rule,
        stressed_sr={"cost x2": -0.1, "cost x3": None, "lag+1": 0.1, "lagx2": 0.1},
        stressed_p={"lag+1": 0.5, "lagx2": None},
        entries=100.0,
        mean_exposure=0.5,
    )
    buckets = {dc.reason_bucket(r, insufficient=False) for r in v.reasons}
    assert buckets == {"base", "shrink_floor", "cost_stress", "lag_stress"}
    short = decide(pnl[:10], 0.0, rule, entries=1.0, mean_exposure=0.0)
    assert short.insufficient and {dc.reason_bucket(r, insufficient=True) for r in short.reasons} == {"precondition"}


# ---- completeness by the registered key set


def test_the_report_needs_exactly_the_registered_keys() -> None:
    whole = _rows(_arm(False), _arm(False), _arm(False), _arm(False))
    assert dc.report_problems(whole, SPEC, DIGEST) == []
    assert any("no row yet" in p for p in dc.report_problems(whole[:3], SPEC, DIGEST))
    assert any("more than once" in p for p in dc.report_problems([*whole, whole[0]], SPEC, DIGEST))
    extra = [*whole, _row(4, _arm(False))]
    assert any("outside the registered design" in p for p in dc.report_problems(extra, SPEC, DIGEST))
    trial = [*whole[:3], _row(3, _arm(False), trial=True)]
    assert any("trial" in p for p in dc.report_problems(trial, SPEC, DIGEST))
    other = [*whole[:3], _row(3, _arm(False), settings_digest="x")]
    assert any("settings_digest" in p for p in dc.report_problems(other, SPEC, DIGEST))
    assert any("registered settings digest" in p for p in dc.report_problems(whole, SPEC, "x"))
    unjudged = [*whole[:3], _row(3, _arm(True))]
    assert any("no verdict" in p for p in dc.report_problems(unjudged, SPEC, DIGEST))
    armless = [*whole[:3], {k: v for k, v in _row(3, _arm(False)).items() if k != dc.ARM_KEY}]
    assert any("arm is missing" in p for p in dc.report_problems(armless, SPEC, DIGEST))
    assert dc.report_problems(whole, None, DIGEST) == dc.registration_problems(None)
    with pytest.raises(ValueError, match="cannot be judged"):
        dc.defect_judgment(whole[:3], SPEC, DIGEST)
    assert dc.defect_judgment(whole[:3], SPEC, DIGEST, check=False).batches == 3


def test_m_rho_reads_the_batch_s_flag() -> None:
    spec = DefectSpec(UNDER, "low_vol", "cross", 0.02, 1, stage1="m_rho", rho_bar=0.3)
    arm = _arm(False, _caught(H0)) | {dc.M_RHO_FLAG: True}
    v = dc.defect_judgment([_row(0, arm, settings_digest=dc.digest(spec))], spec, dc.digest(spec))
    assert (v.reached, v.caught, v.verdict) == (1, 1, "잡음")


# ---- fimpl (ADR-084 addendum 2026-12-27): the funding-omission defect in the same design

OMIT = ArmSpec("o", "funnel", "residual", "calibrated", funding_defect="omit")
FUNDING = DefectSpec(OMIT, family="low_vol", shape="cross", strength=0.004, batches=20, coupling=0.0005)
# the digest of this cost-defect spec on main `2796229`, BEFORE the funding defect existed (scratch script)
COST_SAMPLE = DefectSpec(UNDER, "low_vol", "cross", 0.004, 20)
COST_SAMPLE_DIGEST = "bb5c39156a8dac5d744df20dbfe58eea2deecda6e17bd81c7a7dae22ee2ed21a"


def test_a_cost_defect_spec_keeps_the_settings_and_digest_it_had() -> None:
    assert dc.digest(COST_SAMPLE) == COST_SAMPLE_DIGEST
    s = dc.settings(COST_SAMPLE)
    assert s["adr"] == dc.ADR and s["seed"] == 91
    assert s["plant"] == {"shape": "cross", "strength": 0.004}
    assert "settle_funding" not in cast(dict[str, object], s["harness"])
    assert COST_SAMPLE.kind == "cost" and COST_SAMPLE.coupling is None and COST_SAMPLE.funding_coupling is None
    assert dc.seed_of_spec(COST_SAMPLE) == 91 and dc.state_dir_of(COST_SAMPLE) == "cost-defect"


def test_a_funding_defect_spec_names_its_seed_its_coupling_and_the_settled_harness() -> None:
    assert FUNDING.kind == "funding" and FUNDING.funding_coupling == ("cross", 0.0005)
    assert dc.seed_of_spec(FUNDING) == dc.SEED_FUNDING == 92 and 92 in REGISTERED_SEEDS
    assert dc.state_dir_of(FUNDING) == "funding-defect"
    s, cost = dc.settings(FUNDING), dc.settings(COST_SAMPLE)
    assert s["adr"] == dc.ADR_FUNDING and "funding cash flow omitted" in dc.ADR_FUNDING
    assert s["seed"] == 92
    assert s["plant"] == {"shape": "cross", "strength": 0.004, "funding_coupling": 0.0005}
    assert s["arm"] == OMIT.settings() and cast(dict[str, object], s["arm"])["funding_defect"] == "omit"
    assert s["harness"] == cast(dict[str, object], cost["harness"]) | {"settle_funding": True}
    same = set(s) - {"adr", "seed", "plant", "arm", "harness"}
    assert {k: s[k] for k in same} == {k: cost[k] for k in same}  # the judgment and the stage-1 rule are the same
    assert dc.digest(FUNDING) != COST_SAMPLE_DIGEST
    assert dc.digest(replace(FUNDING, coupling=0.001)) != dc.digest(FUNDING)
    assert dc.registered_keys(FUNDING) == frozenset(dc.defect_key(k) for k in range(20))
    assert dc.SPEC is None  # nothing is registered by this


@pytest.mark.parametrize(
    ("arm", "kw", "match"),
    [
        (ArmSpec("c", "funnel", "residual", "calibrated"), {}, "cost_defect 'under' arm or a funding_defect"),
        (UNDER, {"coupling": 0.0005}, "belongs to a funding_defect arm"),
        (OMIT, {}, "needs the coupling size"),
        (OMIT, {"coupling": True}, "needs the coupling size"),
        (OMIT, {"coupling": 0.0}, "finite positive"),
        (OMIT, {"coupling": -0.0005}, "finite positive"),
        (OMIT, {"coupling": math.nan}, "finite positive"),
        (OMIT, {"coupling": 0.0005, "shape": "funding_tilt"}, "reads returns only"),
        (OMIT, {"coupling": 0.0005, "shape": "slow_reversion"}, "reads returns only"),
    ],
)
def test_a_spec_carries_exactly_one_defect_and_a_coupling_only_with_the_funding_one(
    arm: ArmSpec, kw: dict[str, Any], match: str
) -> None:
    fields: dict[str, Any] = {"family": "low_vol", "shape": "cross", "strength": 0.004, "batches": 2}
    with pytest.raises(ValueError, match=match):
        DefectSpec(arm, **(fields | kw))


def test_the_judgment_of_a_funding_defect_reads_the_rows_as_the_cost_defects() -> None:
    spec = replace(FUNDING, batches=2)
    d = dc.digest(spec)
    rows = [
        _row(0, _arm(True, _caught(FLOOR)), settings_digest=d),
        _row(1, _arm(False), settings_digest=d),
    ]
    v = dc.defect_judgment(rows, spec, d)
    assert (v.batches, v.reached, v.caught, v.missed, v.verdict) == (2, 1, 1, 0, "잡음")
    missed = [_row(0, _arm(True, PASSED), settings_digest=d), rows[1]]
    assert dc.defect_judgment(missed, spec, d).verdict == "놓침"
