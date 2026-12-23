"""Powerplan P5c step 4: E7 (ADR-085 decision 3, ADR-083 common block), the realistic-size signal harness. The
registered design (spec, keys, settings digest), the row checks and the judgments with their boundaries (pure; the
tool is tested in test_e7_tool.py)."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest

from quant_research.brain.power_statement import null_gate_pass, switch_power
from quant_research.search.precheck import parse_list, plan
from quant_research.search.prefixed import PrefixedBundle
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.space import build_point, signal_grid, space_of
from quant_research.strategy.spec import Combiner, StrategySpec
from quant_research.validator import e7_realistic as e7
from quant_research.validator import null_pipeline as npl
from quant_research.validator.e2_effective_n import m_rho_bar
from quant_research.validator.e7_realistic import ArmPlan, E7Spec, PlantTarget
from quant_research.validator.funnel_power import E7_ARM_SEEDS, E7_COMBINED_SEEDS, REGISTERED_SEEDS, mcnemar_p
from quant_research.validator.paired_harness import OWN_WINDOW, ArmSpec

RIDGE_TERMS = ("xs_reversal", "momentum", "low_vol")
BASE_FAMILIES = ("mean_reversion", "low_vol")
BASE = ArmSpec("baseline", "funnel", "residual", "calibrated")
C1 = ArmSpec("c1", "funnel", "residual", "calibrated", cross_span="evaluation")
DEFECT = ArmSpec("c1_defect", "funnel", "residual", "calibrated", cross_span="evaluation", cross_defect="own_span")
A3 = ArmSpec("a3", "funnel", "residual", "calibrated", model_terms=RIDGE_TERMS)
A2 = ArmSpec("a2", "funnel", "residual", "calibrated", prefixed=("pz",))
F1B = ArmSpec("f1b", "f1b", "raw", "calibrated")
# the arms of a spec whose gain baseline is F1b (E1 adopted): the methods on top of F1b's selection and SR
C1_F = ArmSpec("c1", "f1b", "raw", "calibrated", cross_span="evaluation")
DEFECT_F = ArmSpec("c1_defect", "f1b", "raw", "calibrated", cross_span="evaluation", cross_defect="own_span")
A3_F = ArmSpec("a3", "funnel", "raw", "calibrated", model_terms=RIDGE_TERMS)
A2_F = ArmSpec("a2", "funnel", "raw", "calibrated", prefixed=("pz",))
SEEDS = {"weak-c0": 81, "weak-c0.5": 82, "z4": 83, "neutral": 84, "bootstrap": 85}
PROV: dict[str, object] = {"code_sha": "c" * 40, "registration_sha256": "r" * 64, "trial": False}


def _point(space: str) -> StrategySpec:
    s = space_of(space)
    return build_point(s, signal_grid(s)[0])


def _bundle(weights: tuple[float, float] = (0.8, 0.2), window: str = OWN_WINDOW) -> PrefixedBundle:
    return PrefixedBundle(
        id="pz",
        components=(_point("low_vol@1d/v5"), _point("premium_basis@1d/v5")),
        sources=("price", "derivatives"),
        combiner=Combiner(kind="fixed", weights=weights),
        timeframe="1d",
        top_m=100,
        window=window,
        source_doc="docs/plans/2026-12-18-powerplan-p5c.md:1 (a test's stand-in line)",
    )


def _plans(*names: str, f1b: bool = False) -> tuple[ArmPlan, ...]:
    """The arms named; `f1b`: the arms of an F1b gain baseline."""
    table = {
        "baseline": ArmPlan(BASE, BASE_FAMILIES),
        "f1b": ArmPlan(F1B, BASE_FAMILIES),
        "a2": ArmPlan(A2_F if f1b else A2, ("a2.pz",)),
        "a3": ArmPlan(A3_F if f1b else A3, ("ridge",)),
        "c1": ArmPlan(C1_F if f1b else C1, BASE_FAMILIES),
        "c1_defect": ArmPlan(DEFECT_F if f1b else DEFECT, BASE_FAMILIES),
    }
    return tuple(table[n] for n in names)


def example(*names: str, **kw: Any) -> E7Spec:
    """The fixed example of the tests: three plants, every arm but f1b (unless named); with `gain_baseline` "f1b"
    the candidate arms are those of an F1b baseline."""
    arms = _plans(*(names or ("baseline", "a2", "a3", "c1", "c1_defect")), f1b=kw.get("gain_baseline") == "f1b")
    fields: dict[str, Any] = {
        "plants": (PlantTarget("xs_momentum", 0.5), PlantTarget("cross", 0.75), PlantTarget("slow_reversion", 1.0)),
        "arms": arms,
        "seeds": SEEDS,
        "bundles": (_bundle(),) if any(p.arm.name == "a2" for p in arms) else (),
    }
    return E7Spec(**(fields | kw))


# ---- seeds and the empty registration


def test_the_e7_seeds_are_the_reserved_ranges_of_adr_085() -> None:
    assert E7_ARM_SEEDS == (81, 82, 83, 84, 85)
    assert E7_COMBINED_SEEDS == (86, 87, 88, 89, 90)
    assert set(E7_ARM_SEEDS) | set(E7_COMBINED_SEEDS) <= REGISTERED_SEEDS
    assert not set(E7_ARM_SEEDS) & set(E7_COMBINED_SEEDS)


def test_a_missing_spec_is_a_registration_problem_and_the_example_spec_is_whole() -> None:
    assert any("SPEC" in p for p in e7.registration_problems(None))
    assert e7.registration_problems(example()) == []


# ---- the fixed spec (task e7spec, 2026-12-22: fixed before the timing trial, not yet registered)

T5_R1 = Path(__file__).resolve().parents[2] / "docs" / "precheck-lists" / "2026-12-08-t5-r1.json"
SPEC_DIGEST = "baea3c8f06ea8a8892edbab7f8a3dd200908f9f9050a0edfbd522f91d659314a"


def _fixed() -> E7Spec:
    assert e7.SPEC is not None
    return e7.SPEC


def test_the_fixed_spec_is_whole_and_its_digest_is_pinned() -> None:
    spec = _fixed()
    assert e7.registration_problems(spec) == []
    assert e7.digest(spec) == SPEC_DIGEST


def test_the_fixed_spec_plants_three_signals_of_one_size() -> None:
    """Task e7k2: the mix K2. No slow_reversion (with it the four did not fit at correlation 0.5, and without
    xs_momentum the unplanted momentum oracle sat at -2 x the target)."""
    spec = _fixed()
    assert [(p.shape, p.annual_sr) for p in spec.plants] == [
        ("cross", 0.75),
        ("xs_momentum", 0.75),
        ("funding_tilt", 0.75),
    ]
    assert spec.corr_levels == (0.0, 0.5) and spec.pooled is True
    assert spec.signal_pairs == 258 and spec.z4_pairs == 258


def test_the_fixed_spec_has_the_five_arms_on_the_rule_in_force() -> None:
    spec = _fixed()
    assert [(p.arm.name, p.families) for p in spec.arms] == [
        ("baseline", BASE_FAMILIES),
        ("c1", BASE_FAMILIES),
        ("c1_defect", BASE_FAMILIES),
        ("a2", ("a2.mf",)),
        ("a3", ("ridge",)),
    ]
    assert spec.gain_baseline == "baseline" and spec.stage1 == "r0" and spec.rho_bar is None
    assert e7.candidate_arms(spec) == ("c1", "a2", "a3")
    by_name = {p.arm.name: p.arm for p in spec.arms}
    # A3: one ridge alpha fixed before any result, every registered feature: nothing is chosen, nothing joins N
    assert by_name["a3"].ridge_alphas == (10.0,) and by_name["a3"].model_terms is None
    assert by_name["a3"].model_choice_n == "s3"
    assert by_name["c1_defect"].cross_defect == "own_span" and by_name["c1"].cross_span == "evaluation"


def test_the_fixed_spec_uses_one_seed_per_market_group() -> None:
    spec = _fixed()
    assert dict(spec.seeds) == {"weak-c0": 81, "weak-c0.5": 82, "z4": 83, "neutral": 84, "bootstrap": 85}
    assert len(e7.registered_keys(spec)) == 5 * (3 * 258 + 2 * 888) == 12_750


def test_the_fixed_spec_has_one_harness_bundle_from_a_document_older_than_c3() -> None:
    spec = _fixed()
    (bundle,) = spec.bundles
    assert bundle.id == "mf" and bundle.sources == ("price", "derivatives")
    assert [c.family for c in bundle.components] == ["momentum", "funding_carry"]
    # the ingredients are the list's own points (parameters and structure), not points picked for E7
    listed = {p.entry.id: p.spec for p in plan(parse_list(T5_R1.read_bytes()))}
    assert [spec_hash(c) for c in bundle.components] == [
        spec_hash(listed["px-momentum"]),
        spec_hash(listed["dv-funding-carry"]),
    ]
    assert "px-momentum" in bundle.source_doc and "dv-funding-carry" in bundle.source_doc
    assert bundle.combiner.kind == "equal"  # no weight is chosen
    assert (bundle.timeframe, bundle.top_m) == ("1d", 100)
    assert bundle.source_doc.startswith("docs/precheck-lists/2026-12-08-t5-r1.json")


# ---- the spec


def _bad_specs() -> list[tuple[Callable[[], object], str]]:
    base = example()
    arms = base.arms  # baseline, a2, a3, c1, c1_defect

    def swap(i: int, plan: ArmPlan) -> E7Spec:
        return replace(base, arms=(*arms[:i], plan, *arms[i + 1 :]))

    f1b_ridge = replace(A3, selection_rule="f1b", selection_sr="raw")
    f1b_funnel_c1 = (*_plans("baseline", "f1b"), *_plans("c1", "c1_defect"))  # funnel C1 on an F1b baseline
    return [
        (lambda: example("a3", "c1"), "baseline"),
        (lambda: swap(0, ArmPlan(replace(BASE, selection_sr="raw"), BASE_FAMILIES)), "rule in force"),
        (lambda: swap(0, ArmPlan(BASE, ("low_vol",))), "baseline"),
        (lambda: replace(base, arms=(*arms, ArmPlan(replace(BASE, name="other"), BASE_FAMILIES))), "arm name"),
        (lambda: replace(base, arms=(*arms, ArmPlan(C1, BASE_FAMILIES))), "once"),
        (lambda: example("baseline", "a3", "c1_defect"), "c1_defect needs the c1 arm"),
        (lambda: swap(4, ArmPlan(replace(C1, name="c1_defect"), BASE_FAMILIES)), "own_span"),
        (lambda: swap(3, ArmPlan(replace(BASE, name="c1"), BASE_FAMILIES)), "evaluation"),
        (lambda: swap(2, ArmPlan(A3, ("low_vol",))), "ridge"),
        (lambda: swap(2, ArmPlan(f1b_ridge, ("ridge",))), "a3"),
        (lambda: replace(base, bundles=()), "bundle"),
        (lambda: replace(base, bundles=(_bundle(window="w1"),)), "window"),
        (lambda: example("baseline", "c1", "c1_defect", bundles=(_bundle(),)), "no a2 arm"),
        (lambda: replace(base, seeds={**SEEDS, "z4": 86}), "81"),
        (lambda: replace(base, seeds={**SEEDS, "z4": 9}), "81"),
        (lambda: replace(base, seeds={k: v for k, v in SEEDS.items() if k != "bootstrap"}), "seeds"),
        (lambda: replace(base, corr_levels=(0.0, 1.0)), "corr"),
        (lambda: replace(base, corr_levels=(0.5, 0.5)), "corr"),
        (lambda: replace(base, corr_levels=()), "corr"),
        (lambda: replace(base, plants=()), "plant"),
        (lambda: replace(base, plants=(PlantTarget("cross", 0.5), PlantTarget("cross", 1.0))), "plant"),
        (lambda: PlantTarget("cross", 0.0), "annual_sr"),
        (lambda: PlantTarget("cross", math.nan), "annual_sr"),
        (lambda: PlantTarget(cast(Any, "sideways"), 0.5), "shape"),
        (lambda: replace(base, gain_baseline="f1b"), "f1b arm"),
        (lambda: example("baseline"), "candidate"),
        (lambda: replace(base, signal_pairs=1), "pairs"),
        (lambda: replace(base, z4_pairs=0), "pairs"),
        (lambda: swap(1, ArmPlan(A2, ("a2.pz", "a2.pz"))), "families"),
        # review fix 3: an f1b arm is the gain baseline (E1 adopted) or absent (ADR-085 ~2545-2546)
        (lambda: example("baseline", "f1b", "c1", "c1_defect"), "gain baseline"),
        # review fix 4: the methods sit on the gain baseline's selection, SR and cost
        (lambda: E7Spec(**_fields(f1b_funnel_c1, gain_baseline="f1b")), "c1 arm"),
        (lambda: swap(2, ArmPlan(replace(A3, selection_sr="raw"), ("ridge",))), "a3"),
        (lambda: swap(2, ArmPlan(replace(A3, cost="prior"), ("ridge",))), "a3"),
        (lambda: swap(1, ArmPlan(replace(A2, selection_sr="raw"), ("a2.pz",))), "a2"),
        # review fix 1: the adopted stage-1 rule of E2
        (lambda: replace(base, stage1="m_rho"), "rho_bar"),
        (lambda: replace(base, rho_bar=0.5), "rho_bar"),
        (lambda: replace(base, stage1="m_rho", rho_bar=0.96), "rho"),
        (lambda: replace(base, stage1=cast(Any, "r1")), "stage1"),
    ]


def _fields(arms: tuple[ArmPlan, ...], **extra: Any) -> dict[str, Any]:
    return {"plants": (PlantTarget("cross", 0.75),), "arms": arms, "seeds": SEEDS, **extra}


def test_invalid_specs_are_refused() -> None:
    for make, match in _bad_specs():
        with pytest.raises(ValueError, match=match):
            make()


def test_an_f1b_baseline_spec_judges_gains_against_f1b() -> None:
    spec = example("baseline", "f1b", "c1", "c1_defect", gain_baseline="f1b")
    assert e7.baselines(spec) == ("baseline", "f1b")
    assert e7.candidate_arms(spec) == ("c1",)
    assert spec.plan("c1").arm.settings() == F1B.settings() | {"cross_span": "evaluation"}
    # E1 not adopted (failed or "판정 보류"): A1 leaves E7, an f1b arm is never one more candidate
    with pytest.raises(ValueError, match="gain baseline"):
        example("baseline", "f1b", "c1", "c1_defect")


def test_an_f1b_combined_configuration_selects_by_f1b_in_every_rule_cell() -> None:
    spec = example("baseline", "f1b", "a2", "a3", "c1", "c1_defect", gain_baseline="f1b")
    arms = ("a2", "a3", "c1")
    assert e7.combined_families(spec, arms) == ("mean_reversion", "low_vol", "a2.pz", "ridge")
    for family in BASE_FAMILIES:
        assert e7.combined_arm(spec, arms, family).settings() == F1B.settings() | {"cross_span": "evaluation"}
    assert e7.combined_arm(spec, arms, "ridge").settings() == A3_F.settings() | {"cross_span": "evaluation"}
    assert e7.combined_arm(spec, ("a3",), "low_vol").settings() == F1B.settings()


# ---- keys


def test_the_registered_keys_name_every_arm_on_every_market() -> None:
    spec = example()
    keys = e7.registered_keys(spec)
    assert e7.conditions(spec) == ("weak-c0", "weak-c0.5", "z4")
    assert len(keys) == 3 * 258 * 5 + 2 * 888 * 5
    assert e7.signal_key("weak-c0.5", "a3", 257) in keys and e7.signal_key("z4", "baseline", 258) not in keys
    assert e7.null_key("neutral", "baseline", "mean_reversion", 0) in keys
    assert e7.null_key("neutral", "baseline", "low_vol", 1) in keys
    assert e7.null_key("neutral", "baseline", "low_vol", 0) not in keys  # batch k runs families[k % F]
    assert e7.null_key("bootstrap", "a2", "a2.pz", 887) in keys
    assert e7.null_key("bootstrap", "a2", "a2.pz", 888) not in keys
    base, a2 = _plans("baseline", "a2")
    assert (e7.family_of_batch(base, 887), e7.null_market(base, 887)) == ("low_vol", 443)  # 444 markets x 2
    assert (e7.family_of_batch(a2, 887), e7.null_market(a2, 887)) == ("a2.pz", 887)  # 888 markets x 1
    assert e7.z4_alpha(0) == "slow_reversion" and e7.z4_alpha(1) == "cross"  # aligned with the baseline's families


def test_the_combined_configuration_turns_every_adopted_arm_on() -> None:
    spec = example()
    assert e7.combined_families(spec, ("a2", "c1")) == ("mean_reversion", "low_vol", "a2.pz")
    assert e7.combined_families(spec, ("a2", "a3", "c1")) == ("mean_reversion", "low_vol", "a2.pz", "ridge")
    bundle_arm = e7.combined_arm(spec, ("a2", "c1"), "a2.pz")
    assert bundle_arm.prefixed == ("pz",) and bundle_arm.cross_span == "evaluation"
    rule = e7.combined_arm(spec, ("a2", "c1"), "low_vol")
    assert rule.settings() == BASE.settings() | {"cross_span": "evaluation"}
    ridge = e7.combined_arm(spec, ("a3",), "ridge")
    assert ridge.model_terms == RIDGE_TERMS and ridge.cross_span == "confirmation"
    assert e7.combined_arm(spec, ("a3",), "low_vol").settings() == BASE.settings()
    keys = e7.combined_keys(spec, ("a2", "c1"), 2)
    assert len(keys) == 2 * 888 + 258
    assert e7.combined_key(2, "neutral", "a2.pz", 2) in keys and e7.combined_key(2, "z4", "mean_reversion", 0) in keys
    # a z4 batch runs the cell of its alpha, whatever the configuration's families are
    assert e7.combined_key(2, "z4", "low_vol", 3) in keys and e7.combined_key(2, "z4", "mean_reversion", 2) in keys
    with pytest.raises(ValueError, match="c1_defect"):
        e7.combined_families(spec, ("c1_defect",))


# ---- settings and digest

# moved from 7361c0a6... by powerplan P4b-2: the stable_beta plant shape joined TILT_SHAPES / INPUT_SHAPES /
# PLANT_WARMUP / PLANT_ORDER, which `plant_constants` hashes (this is the example spec of the tests, not `e7.SPEC`);
# moved from 7295d92c... by e7fit (2026-12-23): the settings carry the fit method and the setup tolerances
PINNED = "e61e3e837290fd50d6ab5fed1eaf8e0d8b62361fd96a5626737879a4b3910aa9"


def test_the_settings_digest_of_the_example_is_pinned() -> None:
    assert e7.digest(example()) == PINNED


def test_every_registered_choice_moves_the_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = example()
    d = e7.digest(spec)
    assert e7.digest(replace(spec, plants=tuple(reversed(spec.plants)))) == d  # the listing order is no choice
    without_05 = {k: v for k, v in SEEDS.items() if k != "weak-c0.5"}
    for other in (
        replace(spec, corr_levels=(0.0, 0.4), seeds={**without_05, "weak-c0.4": 82}),
        replace(spec, pooled=False),
        replace(spec, bundles=(_bundle((0.7, 0.3)),)),
        replace(spec, seeds={**SEEDS, "z4": 84}),
        replace(spec, signal_pairs=260),
        replace(spec, plants=(*spec.plants[:2], PlantTarget("slow_reversion", 0.9))),
        example("baseline", "a2", "a3", "c1"),
        replace(spec, stage1="m_rho", rho_bar=0.3),
        replace(spec, stage1="m_rho", rho_bar=0.4),
    ):
        assert e7.digest(other) != d
    assert e7.digest(replace(spec, stage1="m_rho", rho_bar=0.3)) != e7.digest(
        replace(spec, stage1="m_rho", rho_bar=0.4)
    )
    # review fix 8: the free-memory stop does not change what is measured
    assert "min_free_mb" not in e7.settings(spec)
    with monkeypatch.context() as mp:
        mp.setattr(e7, "MIN_FREE_MB", 1)
        assert e7.digest(spec) == d
    for name, value in (
        ("XS_MOMENTUM_BARS", 21),
        ("PLANT_STRENGTH_LIMIT", 2.0),
        ("PLANT_SCALE_LIMIT", 32.0),
        ("PREMIUM_TILT_BARS", 2),
    ):
        with monkeypatch.context() as mp:
            mp.setattr(npl, name, value)
            assert e7.digest(spec) != d, name
    assert e7.digest(spec) == d


# ---- rows


def _rec(r0: bool = False, passed: bool | None = None) -> dict[str, object]:
    arm: dict[str, object] = {"cause": "candidate" if r0 else "sparse", "r0": r0, "r1": r0, "r2": r0}
    if passed is not None:
        arm["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return arm


def _row(key: str, arm: Mapping[str, object], digest: str, **extra: object) -> dict[str, object]:
    return {"key": key, e7.ARM_KEY: dict(arm), "settings_digest": digest, **PROV, **extra}


def whole(spec: E7Spec, hits: Mapping[str, Mapping[str, object]] | None = None) -> list[dict[str, object]]:
    """Every registered key once; `hits` replaces the arm record of the named keys."""
    d = e7.digest(spec)
    hits = hits or {}
    return [_row(k, hits.get(k, _rec()), d) for k in sorted(e7.registered_keys(spec))]


def test_report_problems_accepts_the_whole_design_only() -> None:
    spec = example("baseline", "c1", "c1_defect")
    d = e7.digest(spec)
    rows = whole(spec)
    assert e7.report_problems(rows, spec, d) == []
    assert any("trial" in p for p in e7.report_problems([{**rows[0], "trial": True}, *rows[1:]], spec, d))
    assert any("more than once" in p for p in e7.report_problems([*rows, rows[5]], spec, d))
    assert any("no row yet" in p for p in e7.report_problems(rows[1:], spec, d))
    extra = _row(e7.signal_key("z4", "a3", 0), _rec(), d)
    assert any("outside the registered design" in p for p in e7.report_problems([*rows, extra], spec, d))
    assert any("code_sha" in p for p in e7.report_problems([{**rows[0], "code_sha": "x"}, *rows[1:]], spec, d))
    assert any("settings digest" in p for p in e7.report_problems(rows, spec, "0" * 64))
    unjudged = _row(str(rows[3]["key"]), _rec(r0=True), d)
    assert any("no verdict" in p for p in e7.report_problems([*rows[:3], unjudged, *rows[4:]], spec, d))
    armless = {k: v for k, v in rows[2].items() if k != e7.ARM_KEY}
    assert any("arm is missing" in p for p in e7.report_problems([*rows[:2], armless, *rows[3:]], spec, d))
    assert e7.report_problems(rows, None, d) and "SPEC" in e7.report_problems(rows, None, d)[0]


# ---- (a) the null gate


def _null_hits(spec: E7Spec, arm: str, kind: str, candidates: int, passes: int) -> dict[str, dict[str, object]]:
    plan = next(p for p in spec.arms if p.arm.name == arm)
    out: dict[str, dict[str, object]] = {}
    for k in range(candidates):
        out[e7.null_key(kind, arm, e7.family_of_batch(plan, k), k)] = _rec(True, k < passes)
    return out


def _merge(*parts: Mapping[str, Mapping[str, object]]) -> dict[str, Mapping[str, object]]:
    out: dict[str, Mapping[str, object]] = {}
    for p in parts:
        out |= p
    return out


def test_the_arm_null_gate_allows_3_of_888_and_one_final_pass() -> None:
    spec = example()
    m = len(e7.candidate_arms(spec))
    assert m == 3
    three = _merge(_null_hits(spec, "a3", "neutral", 3, 1), _null_hits(spec, "a3", "bootstrap", 3, 0))
    ok = e7.null_gate(whole(spec, three), spec)
    assert ok.arms["a3"].passed and ok.arms["a3"].counts["neutral"].candidates == 3
    assert ok.arms["a3"].counts["neutral"].batches == 888
    four = e7.null_gate(whole(spec, _null_hits(spec, "a3", "bootstrap", 4, 0)), spec)
    assert not four.arms["a3"].passed and four.arms["c1"].passed  # 4 / 888 fails that arm alone (sum 4 <= 5)
    two = e7.null_gate(whole(spec, _null_hits(spec, "a2", "neutral", 2, 2)), spec)
    assert not two.arms["a2"].passed and two.arms["a3"].passed  # two final passes fail
    one = e7.null_gate(whole(spec, _null_hits(spec, "a2", "neutral", 2, 1)), spec)
    assert one.arms["a2"].passed


def test_the_summed_gate_allows_3_plus_m_minus_1_over_the_candidate_arms() -> None:
    spec = example()
    at = _merge(*(_null_hits(spec, a, "neutral", n, 0) for a, n in (("a2", 2), ("a3", 2), ("c1", 1))))
    gate = e7.null_gate(whole(spec, at), spec)
    assert gate.sums["neutral"] == 5 and gate.limit == 5 and gate.sum_ok["neutral"]
    assert all(gate.arms[a].passed for a in ("a2", "a3", "c1"))
    over = _merge(*(_null_hits(spec, a, "neutral", 2, 0) for a in ("a2", "a3", "c1")))
    gate = e7.null_gate(whole(spec, over), spec)
    assert gate.sums["neutral"] == 6 and not gate.sum_ok["neutral"] and gate.sum_ok["bootstrap"]
    assert not any(gate.arms[a].passed for a in ("a2", "a3", "c1"))  # each arm alone is inside 3 / 888
    assert all(gate.arms[a].counts["neutral"].candidates <= 3 for a in ("a2", "a3", "c1"))
    # the baselines and the defect arm are outside the sum (and their own counts are reported, not judged)
    outside = _merge(_null_hits(spec, "baseline", "neutral", 3, 0), _null_hits(spec, "c1_defect", "neutral", 3, 3))
    gate = e7.null_gate(whole(spec, _merge(at, outside)), spec)
    assert gate.sums["neutral"] == 5 and gate.sum_ok["neutral"]
    assert gate.arms["c1_defect"].counts["neutral"].passes == 3 and not gate.arms["c1_defect"].judged


# ---- (b) the gain


def test_gain_ok_boundaries_are_exact() -> None:
    m = 3
    limit = Fraction(1, 20 * m)
    assert e7.gain_ok(arm_passes=36, base_passes=10, pairs=520, p=limit, m=m)  # gain exactly 0.05, p exactly 0.05 / m
    assert not e7.gain_ok(arm_passes=35, base_passes=10, pairs=520, p=limit, m=m)  # 25 / 520 < 0.05
    assert not e7.gain_ok(arm_passes=36, base_passes=10, pairs=520, p=limit + Fraction(1, 10**12), m=m)
    assert e7.mcnemar_exact(26, 3) == Fraction(sum(math.comb(29, k) for k in range(26, 30)), 2**29)
    assert float(e7.mcnemar_exact(26, 3)) == mcnemar_p(26, 3)


def _signal_hits(
    spec: E7Spec, arm: str, conds: Iterable[str], ks: Iterable[int], passed: bool = True
) -> dict[str, dict[str, object]]:
    return {e7.signal_key(c, arm, k): _rec(True, passed) for c in conds for k in ks}


def test_the_gain_is_read_on_the_pooled_weak_pairs() -> None:
    spec = example(signal_pairs=260)  # 520 pooled pairs: 26 more passes = a gain of exactly 0.05
    weak = e7.weak_conditions(spec)
    base = _signal_hits(spec, "baseline", weak, range(5))  # 10 baseline passes, kept by the arm
    exact = _merge(base, _signal_hits(spec, "c1", weak, range(5)), _signal_hits(spec, "c1", weak, range(5, 18)))
    g = e7.gain(whole(spec, exact), spec, "c1")
    assert (g.readings[0].pairs, g.readings[0].arm_passes, g.readings[0].base_passes) == (520, 36, 10)
    assert (g.readings[0].gained, g.readings[0].lost) == (26, 0) and g.passed
    assert g.readings[0].p_limit == pytest.approx(0.05 / 3, rel=1e-12)
    below = _merge(base, _signal_hits(spec, "c1", weak, range(5)), _signal_hits(spec, "c1", weak, range(5, 17)))
    below[e7.signal_key("weak-c0", "c1", 17)] = _rec(True, True)  # 25 more passes
    assert not e7.gain(whole(spec, below), spec, "c1").passed
    # the z4 control is never part of the gain
    z4 = _merge(exact, _signal_hits(spec, "c1", ["z4"], range(40)))
    assert e7.gain(whole(spec, z4), spec, "c1").readings[0].arm_passes == 36


def test_the_gain_at_the_mcnemar_bound() -> None:
    """A gain of 26 / 520 with discordant pairs 26 + x: p rises with x; the first x with p > 0.05 / 3 fails."""
    spec = example(signal_pairs=260)
    weak = e7.weak_conditions(spec)
    x = next(x for x in range(1, 100) if mcnemar_p(26 + x, x) > 0.05 / 3)
    for lost, ok in ((x - 1, True), (x, False)):
        hits = _merge(
            _signal_hits(spec, "c1", [weak[0]], range(26 + lost)),  # the arm only
            _signal_hits(spec, "baseline", [weak[1]], range(lost)),  # the baseline only
        )
        g = e7.gain(whole(spec, hits), spec, "c1")
        r = g.readings[0]
        assert (r.gained, r.lost, r.arm_passes - r.base_passes) == (26 + lost, lost, 26)
        assert g.passed is ok


def test_separately_judged_levels_split_alpha_and_must_all_pass() -> None:
    spec = example(signal_pairs=260, pooled=False)
    one_level = _signal_hits(spec, "c1", ["weak-c0"], range(26))
    g = e7.gain(whole(spec, one_level), spec, "c1")
    assert [r.conditions for r in g.readings] == [("weak-c0",), ("weak-c0.5",)]
    assert g.readings[0].p_limit == pytest.approx(0.05 / 6, rel=1e-12)
    assert g.readings[0].passed and not g.readings[1].passed and not g.passed
    both = _signal_hits(spec, "c1", e7.weak_conditions(spec), range(26))
    assert e7.gain(whole(spec, both), spec, "c1").passed


def test_separate_levels_with_gain_families_split_alpha_by_levels_only() -> None:
    """Review of task e7reg: four readings (two levels x two filters); the second reading is a conjunction, so it
    does not divide the p limit again."""
    spec = example(signal_pairs=260, pooled=False, gain_families=("low_vol",))
    g = e7.gain(whole(spec), spec, "c1")
    assert [(r.conditions, r.families, r.pairs) for r in g.readings] == [
        (("weak-c0",), (), 260),
        (("weak-c0",), ("low_vol",), 130),
        (("weak-c0.5",), (), 260),
        (("weak-c0.5",), ("low_vol",), 130),
    ]
    assert all(r.p_limit == pytest.approx(0.05 / 6, rel=1e-12) for r in g.readings) and not g.passed


def test_without_gain_families_the_gain_has_the_one_reading_it_always_had() -> None:
    spec = example(signal_pairs=260)
    assert spec.gain_families == () and "gain_families" not in e7.settings(spec)
    g = e7.gain(whole(spec, _signal_hits(spec, "c1", e7.weak_conditions(spec), range(13))), spec, "c1")
    assert [(r.families, r.pairs) for r in g.readings] == [((), 520)] and g.passed


def test_gain_families_add_a_reading_on_the_pairs_whose_baseline_batch_runs_them() -> None:
    """Task e7reg: the baseline's batch k runs families[k % 2], so "low_vol" keeps the odd pairs. BOTH readings must
    pass, each by the unchanged rule (gain >= 0.05, p <= 0.05 / m: a conjunction, so the limit is not split)."""
    spec = example(signal_pairs=260, gain_families=("low_vol",))
    weak = e7.weak_conditions(spec)
    odd, even = range(1, 27, 2), range(0, 26, 2)  # 13 pairs each per condition
    g = e7.gain(whole(spec, _signal_hits(spec, "c1", weak, [*odd, *even])), spec, "c1")
    all_pairs, low_vol = g.readings
    assert (all_pairs.families, all_pairs.pairs, all_pairs.arm_passes) == ((), 520, 52)
    assert (low_vol.families, low_vol.pairs, low_vol.arm_passes) == (("low_vol",), 260, 26)
    assert low_vol.conditions == all_pairs.conditions and low_vol.p_limit == all_pairs.p_limit
    assert all_pairs.passed and low_vol.passed and g.passed
    # every pass on the pairs whose baseline batch reads no plant: the pooled reading passes, the second does not
    inflated = e7.gain(whole(spec, _signal_hits(spec, "a2", weak, range(0, 60, 2))), spec, "a2")
    assert [r.passed for r in inflated.readings] == [True, False] and not inflated.passed
    assert inflated.readings[1].arm_passes == 0
    # the second reading alone is not enough either: 13 of 260 low_vol pairs, but 13 of 520 pooled
    half = _signal_hits(spec, "c1", [weak[0]], range(1, 27, 2))
    only_second = e7.gain(whole(spec, half), spec, "c1")
    assert [r.passed for r in only_second.readings] == [False, True] and not only_second.passed


def test_the_second_reading_s_gain_boundary_is_exact() -> None:
    spec = example(gain_families=("low_vol",))  # 258 pairs a condition: 258 low_vol pairs pooled
    weak = e7.weak_conditions(spec)
    for odd_passes, ok in ((13, True), (12, False)):  # 13 / 258 >= 0.05 > 12 / 258
        hits = _merge(
            _signal_hits(spec, "c1", [weak[0]], range(1, 2 * odd_passes, 2)),
            _signal_hits(spec, "c1", weak, range(0, 60, 2)),  # the pooled reading passes either way
        )
        g = e7.gain(whole(spec, hits), spec, "c1")
        assert (g.readings[1].pairs, g.readings[1].arm_passes) == (258, odd_passes)
        assert g.readings[0].passed and g.readings[1].passed is ok and g.passed is ok


def test_gain_families_enter_the_digest_and_must_be_the_gain_baseline_s() -> None:
    spec = example()
    with_families = replace(spec, gain_families=("low_vol",))
    assert e7.settings(with_families)["gain_families"] == ["low_vol"]
    assert e7.digest(with_families) != e7.digest(spec)
    assert e7.digest(replace(spec, gain_families=("mean_reversion",))) != e7.digest(with_families)
    for bad in (("ridge",), ("low_vol", "low_vol"), ("low_vol", "mean_reversion")):
        with pytest.raises(ValueError, match="gain_families"):
            replace(spec, gain_families=bad)


def test_the_fixed_spec_reads_the_gain_twice() -> None:
    """Task e7reg (the user's decision of 2026-12-24, after E7's oracle records and before any arm result): under
    the mix K2 a mean_reversion batch of the baseline reads no plant, so the pooled reading alone would count that
    as an arm's gain."""
    assert _fixed().gain_families == ("low_vol",)


def test_an_f1b_baseline_is_what_the_gain_is_against() -> None:
    spec = example("baseline", "f1b", "c1", "c1_defect", gain_baseline="f1b", signal_pairs=260)
    weak = e7.weak_conditions(spec)
    hits = _merge(_signal_hits(spec, "baseline", weak, range(26)), _signal_hits(spec, "c1", weak, range(13)))
    g = e7.gain(whole(spec, hits), spec, "c1")
    assert g.baseline == "f1b" and g.readings[0].base_passes == 0 and g.passed  # vs f1b: +26
    assert g.readings[0].p_limit == pytest.approx(0.05, rel=1e-12)  # m = 1


# ---- the defect arm, the z4 control and the arm stage


def _all_pass(spec: E7Spec, arm: str) -> dict[str, dict[str, object]]:
    return _signal_hits(spec, arm, e7.weak_conditions(spec), range(30))


def test_c1_survives_only_when_the_defect_arm_never_passes_the_validator() -> None:
    spec = example()
    good = _merge(_all_pass(spec, "c1"), _null_hits(spec, "c1_defect", "neutral", 3, 0))
    stage = e7.arm_stage(whole(spec, good), spec)
    assert stage.arms["c1"].gate_a and stage.arms["c1"].gate_b and stage.defect is not None
    assert stage.defect.candidates == {"neutral": 3, "bootstrap": 0} and stage.defect.passed
    assert stage.arms["c1"].adopted and stage.adopted == ("c1",)
    leaked = _merge(good, _null_hits(spec, "c1_defect", "bootstrap", 1, 1))
    stage = e7.arm_stage(whole(spec, leaked), spec)
    assert stage.defect is not None and not stage.defect.passed
    assert stage.defect.passes == {"neutral": 0, "bootstrap": 1}
    assert not stage.arms["c1"].adopted and stage.adopted == ()
    assert "c1_defect" in stage.arms["c1"].rule
    lone = example("baseline", "c1")  # no defect arm: C1 cannot be judged, which is not a pass
    stage = e7.arm_stage(whole(lone, _all_pass(lone, "c1")), lone)
    assert stage.defect is None and not stage.arms["c1"].adopted and "cannot be judged" in stage.arms["c1"].rule


def test_the_arm_stage_adopts_in_the_registered_order_and_lists_z4_regressions() -> None:
    spec = example()
    hits = _merge(
        _all_pass(spec, "a2"),
        _all_pass(spec, "a3"),
        _all_pass(spec, "c1"),
        _signal_hits(spec, "baseline", ["z4"], range(10)),
        _signal_hits(spec, "a3", ["z4"], range(9)),
        _signal_hits(spec, "c1", ["z4"], range(12)),
    )
    stage = e7.arm_stage(whole(spec, hits), spec)
    assert stage.adopted == ("a2", "a3", "c1") and stage.m == 3
    assert stage.z4.passes == {"baseline": 10, "a2": 0, "a3": 9, "c1": 12, "c1_defect": 0}
    assert stage.z4.worse == ("a2", "a3")  # recorded, never judged
    assert all(stage.arms[a].adopted for a in stage.adopted)


# ---- (c) the combined gate


def test_the_round_drops_c1_then_a3_then_a2() -> None:
    adopted = ("a2", "a3", "c1")
    assert e7.round_arms(adopted, 1) == ("a2", "a3", "c1")
    assert e7.round_arms(adopted, 2) == ("a2", "a3")
    assert e7.round_arms(adopted, 3) == ("a2",)
    assert e7.round_arms(adopted, 4) is None  # nothing left: none adopted
    assert e7.round_arms(("a2", "c1"), 2) == ("a2",)
    assert e7.round_arms(("a3",), 2) is None
    assert e7.round_arms(("a3", "c1"), 2) == ("a3",) and e7.round_arms(("a3", "c1"), 3) is None
    assert e7.round_arms((), 1) is None
    assert e7.round_arms(adopted, len(E7_COMBINED_SEEDS) + 1) is None  # the seeds are spent
    with pytest.raises(ValueError, match="round"):
        e7.round_arms(adopted, 0)


def _combined_rows(
    spec: E7Spec, n: int, arms: tuple[str, ...], hits: Mapping[str, Mapping[str, object]] | None = None
) -> list[dict[str, object]]:
    d = e7.digest(spec)
    hits = hits or {}
    out: list[dict[str, object]] = []
    for k in sorted(e7.combined_keys(spec, arms, n)):
        extra: dict[str, object] = {"round": n, "arms": list(arms)}
        if k.split("|")[2] == "z4":
            idx = int(k.rsplit("|", 1)[1])
            extra |= {"alpha": e7.z4_alpha(idx), "oracle_pass": True}
        out.append(_row(k, hits.get(k, _rec()), d, **extra))
    return out


def _combined_null(spec: E7Spec, n: int, arms: tuple[str, ...], kind: str, cands: int) -> dict[str, dict[str, object]]:
    fams = e7.combined_families(spec, arms)
    return {e7.combined_key(n, kind, fams[k % len(fams)], k): _rec(True, False) for k in range(cands)}


def test_the_combined_gate_measures_round_after_round_until_one_passes() -> None:
    spec = example()
    adopted = ("a2", "a3", "c1")
    r1 = _combined_rows(spec, 1, adopted, _combined_null(spec, 1, adopted, "neutral", 4))
    result = e7.combined_gate(spec, adopted, {1: r1})
    assert result.status == "pending" and result.next_round == 2 and result.next_arms == ("a2", "a3")
    assert not result.rounds[0].passed and result.rounds[0].candidates["neutral"] == 4
    assert result.rounds[0].seed == 86
    r2 = _combined_rows(spec, 2, ("a2", "a3"), _combined_null(spec, 2, ("a2", "a3"), "bootstrap", 3))
    result = e7.combined_gate(spec, adopted, {1: r1, 2: r2})
    assert result.status == "adopted" and result.arms == ("a2", "a3") and result.rounds[1].seed == 87
    assert result.rounds[1].passed and result.next_round is None
    # a round that is not whole is pending, whatever its counts
    assert e7.combined_gate(spec, adopted, {1: r1, 2: r2[:-1]}).status == "pending"


def test_the_combined_gate_ends_with_none_adopted_when_the_arms_run_out() -> None:
    spec = example()
    adopted = ("a3", "c1")
    rows = {
        1: _combined_rows(spec, 1, adopted, _combined_null(spec, 1, adopted, "neutral", 4)),
        2: _combined_rows(spec, 2, ("a3",), _combined_null(spec, 2, ("a3",), "bootstrap", 9)),
    }
    result = e7.combined_gate(spec, adopted, rows)
    assert result.status == "none" and result.arms == () and result.next_round is None
    assert e7.combined_gate(spec, (), {}).status == "none"


def test_the_expected_round_is_the_one_the_rule_gives() -> None:
    spec = example()
    adopted = ("a2", "c1")
    assert e7.expected_round(spec, adopted, {}, 1) == ("a2", "c1")
    assert isinstance(e7.expected_round(spec, adopted, {}, 2), str)  # round 1 is not measured yet
    r1 = _combined_rows(spec, 1, adopted, _combined_null(spec, 1, adopted, "neutral", 4))
    assert e7.expected_round(spec, adopted, {1: r1}, 2) == ("a2",)
    passed = _combined_rows(spec, 1, adopted)
    assert isinstance(e7.expected_round(spec, adopted, {1: passed}, 2), str)  # round 1 passed: no round 2
    assert isinstance(e7.expected_round(spec, (), {}, 1), str)  # nothing adopted: nothing to combine


# ---- (d) the finding floor


def _z4_rows(passes: int, oracle: int, n: int) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for k in range(n):
        out.append(
            {
                "key": e7.combined_key(1, "z4", "low_vol", k),
                "alpha": e7.z4_alpha(k),
                "oracle_pass": k < oracle,
                e7.ARM_KEY: _rec(k < passes, k < passes),
            }
        )
    return out


def test_the_finding_floor_is_0_12_of_the_same_bar_oracle() -> None:
    exact = e7.finding_floor(_z4_rows(3, 25, 100))
    assert (exact.recovered, exact.oracle, exact.batches) == (3, 25, 100)
    assert exact.ratio == Fraction(3, 25) and exact.passed
    below = e7.finding_floor(_z4_rows(11, 92, 100))  # 11 / 92 = 0.1196 < 0.12
    assert not below.passed and below.ratio == Fraction(11, 92)
    none = e7.finding_floor(_z4_rows(0, 0, 10))
    assert none.ratio is None and not none.passed


# ---- (e) the tables


def test_the_pass_probability_table_is_the_exact_binomial() -> None:
    table = e7.pass_probability_table(m=3)
    assert tuple(r.rate for r in table.rows) == (0.002, 0.0045, 0.0099)
    for r in table.rows:
        assert r.arm == null_gate_pass(r.rate, allowed=3, batches=888)
        assert r.both_nulls == pytest.approx(r.arm**2, rel=1e-12)
        assert r.summed == null_gate_pass(r.rate, allowed=5, batches=3 * 888)
    assert table.rows[1].arm == pytest.approx(0.43, abs=0.01)  # ADR-083: 0.43 at the true rate 0.0045
    assert table.notes
    with pytest.raises(ValueError, match="m"):
        e7.pass_probability_table(m=0)


def test_the_power_table_is_adr_075_s_with_the_e7_numbers() -> None:
    """Pooled levels: one test over 2 x 258 pairs at 0.05 / m; separate levels (review fix 7): each level's 258
    pairs at 0.05 / (m x levels), as `gain` judges them."""
    got = e7.power_table(example(), base=0.1, keep=0.9, sims=200, seed=5)
    want = switch_power(
        n=516, base=0.1, keep=0.9, min_gain=0.05, alpha=0.05 / 3, null_allowed=3, null_batches=888, sims=200, seed=5
    )
    assert got == want
    split = e7.power_table(example(pooled=False), base=0.1, keep=0.9, sims=200, seed=5)
    want_split = switch_power(
        n=258, base=0.1, keep=0.9, min_gain=0.05, alpha=0.05 / 6, null_allowed=3, null_batches=888, sims=200, seed=5
    )
    assert split == want_split and split != got


# ---- review fix 1: E2's M-rho stage-1 bar in the combined configuration

N_POOL, DAYS = 481, 454


def _m_rho_rec(passed: bool | None = None) -> dict[str, object]:
    """A batch over the M-rho bar of rho 0.5 and under R0's: no R0 candidate."""
    between = (m_rho_bar(N_POOL, DAYS, 0.5) + m_rho_bar(N_POOL, DAYS, 0.0)) / 2
    arm: dict[str, object] = {
        "cause": "below_bar",
        "r0": False,
        "pooled_sr": between,
        "pooled_days": DAYS,
        "pooled_n": N_POOL,
        "cross_sr": 0.01,
        "not_cell_best": False,
    }
    if passed is not None:
        arm["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return arm


def test_a_z4_row_whose_bar_days_are_not_the_arm_s_pooled_days_is_reported() -> None:
    """A z4 batch that reached the pooled comparison must carry the oracle bar of its own pooled days."""
    spec = example()
    adopted = ("a2", "c1")
    z4 = e7.combined_key(1, "z4", e7.z4_family(0), 0)
    reached = _rec() | {"pooled_days": 270}
    d = e7.digest(spec)

    def with_days(days: object) -> list[dict[str, object]]:
        rows = _combined_rows(spec, 1, adopted, {z4: reached})
        for r in rows:
            if r["key"] == z4 and days is not None:
                r["bar_days"] = days
        return rows

    assert not e7.combined_report_problems(with_days(270), spec, adopted, 1, d)
    for bad in (266, None):
        problems = e7.combined_report_problems(with_days(bad), spec, adopted, 1, d)
        assert any("bar_days" in p for p in problems), bad
    # a batch that did not reach the pooled comparison has no pooled days to match
    assert not e7.combined_report_problems(_combined_rows(spec, 1, adopted), spec, adopted, 1, d)


def test_an_m_rho_configuration_counts_its_own_candidates_in_the_combined_gate() -> None:
    plain = example()
    m_rho = replace(plain, stage1="m_rho", rho_bar=0.5)
    adopted = ("a2", "c1")
    fams = e7.combined_families(plain, adopted)
    hits = {e7.combined_key(1, "neutral", fams[k % 3], k): _m_rho_rec(False) for k in range(4)}
    assert e7.combined_gate(plain, adopted, {1: _combined_rows(plain, 1, adopted, hits)}).rounds[0].passed
    result = e7.combined_gate(m_rho, adopted, {1: _combined_rows(m_rho, 1, adopted, hits)})
    assert not result.rounds[0].passed and result.rounds[0].candidates["neutral"] == 4
    assert e7.stage1_candidate(_m_rho_rec(), m_rho) and not e7.stage1_candidate(_m_rho_rec(), plain)
    unjudged = {e7.combined_key(1, "neutral", fams[0], 0): _m_rho_rec()}
    rows = _combined_rows(m_rho, 1, adopted, unjudged)
    assert any("no verdict" in p for p in e7.combined_report_problems(rows, m_rho, adopted, 1, e7.digest(m_rho)))
    assert not e7.combined_report_problems(
        _combined_rows(plain, 1, adopted, unjudged), plain, adopted, 1, e7.digest(plain)
    )


def test_the_finding_floor_counts_the_configuration_s_stage_1_candidates() -> None:
    m_rho = replace(example(), stage1="m_rho", rho_bar=0.5)
    rows = _z4_rows(0, 25, 100)
    for k in range(3):
        rows[k][e7.ARM_KEY] = _m_rho_rec(True)
    assert e7.finding_floor(rows).recovered == 0  # under R0 they are no candidates
    assert e7.finding_floor(rows, m_rho).recovered == 3 and e7.finding_floor(rows, m_rho).passed


# ---- the fit of the plants and what a setup has to hold (task e7fit, 2026-12-23)

TARGET_Z = 1.0386371470767215  # annual SR 0.75 over 700 days


def _setup(check: dict[str, dict[str, float]], zero: dict[str, tuple[float, float]]) -> dict[str, object]:
    """A setup file's judged parts: the check sample's mean z per condition and shape, the strength-0 check."""
    return {
        "conditions": {
            cond: {"target_z": dict.fromkeys(zs, TARGET_Z), "check": {"mean_z": zs}} for cond, zs in check.items()
        },
        "zero": {shape: {"mean": mean, "se": se} for shape, (mean, se) in zero.items()},
    }


# the first trial setup (2026-12-22, common multiplier): docs/measurements/2026-12-22-e7-timing-trial.md
FIRST_CHECK = {
    "weak-c0": {"cross": 1.84, "funding_tilt": 4.05, "slow_reversion": 5.02, "xs_momentum": -6.40},
    "weak-c0.5": {"cross": 1.31, "funding_tilt": 2.40, "slow_reversion": 2.15, "xs_momentum": -1.48},
}
FIRST_PLANTS = ("slow_reversion", "cross", "xs_momentum", "funding_tilt")


def _first_spec() -> E7Spec:
    """The fixed spec with the four plants it had at the first trial setup (the mix before task e7k2)."""
    return replace(_fixed(), plants=tuple(PlantTarget(s, 0.75) for s in FIRST_PLANTS))


FIRST_ZERO = {
    "cross": (-0.0028, 0.0158),
    "funding_tilt": (-0.0059, 0.0156),
    "slow_reversion": (0.0154, 0.0160),
    "xs_momentum": (0.0029, 0.0157),
}


def test_the_fixed_spec_fits_each_plant_and_names_its_tolerances() -> None:
    spec = _fixed()
    assert (spec.fit, spec.fit_tolerance, spec.ratio_tolerance, spec.zero_tolerance) == ("each", 0.05, 0.25, 0.15)
    fit = cast(dict[str, object], e7.settings(spec)["fit"])
    assert fit["method"] == "each" and fit["ratio_tolerance"] == 0.25 and fit["zero_tolerance"] == 0.15
    assert fit["fit_tolerance"] == 0.05 and fit["zero_quantile"] == e7.ZERO_QUANTILE == 2.576
    for change in (
        {"fit": "scale"},
        {"ratio_tolerance": 0.3},
        {"zero_tolerance": 0.2},
        {"fit_tolerance": 0.1},
        {"fit_steps": 40},
    ):
        assert e7.digest(replace(spec, **cast(dict[str, Any], change))) != e7.digest(spec), change


@pytest.mark.parametrize(
    "bad",
    [
        {"fit": "mean"},
        {"ratio_tolerance": 0.0},
        {"ratio_tolerance": math.nan},
        {"zero_tolerance": -0.1},
        {"zero_tolerance": math.inf},
        {"fit_tolerance": 0.0},
        {"fit_tolerance": 1.0},
        {"fit_tolerance": 0.3, "ratio_tolerance": 0.25},  # the fit may not be looser than the check
        {"fit_steps": 0},
        {"fit_steps": 2.5},
        {"fit_steps": True},
    ],
)
def test_a_spec_refuses_a_fit_it_cannot_hold_a_setup_to(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"fit|tolerance"):
        example(**bad)


def test_the_first_trial_setup_is_outside_the_tolerance_for_every_plant() -> None:
    """The setup of 2026-12-22 would have been refused: every plant, in both conditions, is further than 0.25 from
    its target (the momentum oracle loses), while the strength-0 check holds."""
    problems = e7.setup_fit_problems(_first_spec(), _setup(FIRST_CHECK, FIRST_ZERO))
    assert len(problems) == 8
    for cond in ("weak-c0", "weak-c0.5"):
        for shape in ("cross", "funding_tilt", "slow_reversion", "xs_momentum"):
            assert sum(cond + ":" in p and shape in p for p in problems) == 1, (cond, shape)
    assert any("xs_momentum" in p and "-6.16" in p for p in problems)  # -6.40 / 1.0386: the ratio is printed
    assert not any("strength 0" in p for p in problems)


def test_a_setup_inside_the_tolerances_has_no_problem_and_the_edges_are_inside() -> None:
    spec = _first_spec()
    good = {c: dict.fromkeys(FIRST_CHECK[c], TARGET_Z) for c in FIRST_CHECK}
    assert e7.setup_fit_problems(spec, _setup(good, FIRST_ZERO)) == []
    edge = {c: dict(good[c]) for c in good}
    edge["weak-c0"]["cross"] = TARGET_Z * 1.25
    edge["weak-c0.5"]["xs_momentum"] = TARGET_Z * 0.75
    assert e7.setup_fit_problems(spec, _setup(edge, FIRST_ZERO)) == []
    edge["weak-c0"]["cross"] = TARGET_Z * 1.2501
    assert len(e7.setup_fit_problems(spec, _setup(edge, FIRST_ZERO))) == 1


def test_a_setup_is_held_to_the_strength_zero_check_and_to_being_whole() -> None:
    spec = _first_spec()
    good = {c: dict.fromkeys(FIRST_CHECK[c], TARGET_Z) for c in FIRST_CHECK}
    limit = 0.15 * TARGET_Z
    inside = FIRST_ZERO | {"cross": (limit - 2.576 * 0.016, 0.016)}
    assert e7.setup_fit_problems(spec, _setup(good, inside)) == []
    for mean in (limit - 2.576 * 0.016 + 0.001, -(limit - 2.576 * 0.016 + 0.001)):  # either side
        outside = FIRST_ZERO | {"cross": (mean, 0.016)}
        (problem,) = e7.setup_fit_problems(spec, _setup(good, outside))
        assert "strength 0" in problem and "cross" in problem
    # a missing condition, plant or zero entry is a problem, never a pass
    assert any("weak-c0.5" in p for p in e7.setup_fit_problems(spec, _setup({"weak-c0": good["weak-c0"]}, FIRST_ZERO)))
    # a missing plant: both conditions and the zero check (it has no target)
    short = {c: {s: z for s, z in good[c].items() if s != "cross"} for c in good}
    assert sum("cross" in p for p in e7.setup_fit_problems(spec, _setup(short, FIRST_ZERO))) == 3
    no_zero = {s: v for s, v in FIRST_ZERO.items() if s != "funding_tilt"}
    assert any("funding_tilt" in p for p in e7.setup_fit_problems(spec, _setup(good, no_zero)))
    assert e7.setup_fit_problems(spec, {}) != []
    bad = _setup(good, FIRST_ZERO | {"cross": (math.nan, 0.016)})
    assert any("cross" in p for p in e7.setup_fit_problems(spec, bad))
