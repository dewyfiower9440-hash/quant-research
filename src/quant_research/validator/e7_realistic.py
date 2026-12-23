"""E7 (ADR-085 decision 3, seeds decision 4; run rules of the ADR-083 common block): the realistic-size signal
harness. The registered design and its judgments (pure, no I/O); `tools/measure_e7.py` runs it.

Markets. Weak-signal conditions: several weak signals planted together (`null_pipeline.SyntheticSpec.plants`, the
shapes and annual SRs of `E7Spec.plants`, strengths from E7's own setup file), one condition per correlation level
of `E7Spec.corr_levels` (`plant_corr`); a z4 control condition = today's single-alpha markets (slow_reversion and
cross at z 4, the strengths of the harness setup `<alpha>:4`), market k planting `z4_alpha(k)`. Nulls: `neutral`
and `bootstrap`, NULL_BATCHES (888, as F1b / E1 / E2: 444 markets x 2 rule families) batches per arm and null.

Arms (`E7Spec.arms`, names ARM_NAMES): "baseline" = the rule in force (the funnel under the residual selection at
the calibrated costs); "f1b" only as the gain baseline when E1 adopted it (`gain_baseline` "f1b"; ADR-085
docs/decisions.md ~2545-2546 and ADR-083 addendum ~2681: A1 is not a candidate of E7, so an f1b arm without
`gain_baseline` "f1b" is refused); candidates "a2" (pre-fixed bundles, harness-only bundles in `E7Spec.bundles`, never
added to `search.prefixed.REGISTERED_BUNDLES`), "a3" (ridge settings), "c1" (the cross S3 on the other window's
evaluation span); and "c1_defect" = c1 with the leakage defect `cross_defect` "own_span" (a test device, never a
candidate). Every candidate sits on the gain baseline's campaign-wide settings (`gain_settings`): c1 / c1_defect are
the gain baseline's selection rule, selection SR and cost plus the evaluation span (and the defect); a2 / a3 keep the
funnel (an f1b selection runs neither a bundle nor the ridge cell, `paired_harness.arm_family_problem`) under the
gain baseline's selection SR and cost.
Every arm runs on the SAME markets: batch k of an arm with families F runs `F[k % len(F)]`, a signal batch on market
k of its condition, a null batch on market `k // len(F)` of its null (a two-family arm: 444 markets x 2, the F1b
design; a one-family arm: 888 markets). A batch is judged by the validator (C4) when it is an R0 candidate.

Judgments:
  (a) `null_gate`: per arm and null, R0 false candidates <= 3 of 888 and final (C4) passes <= 1; and per null the
      SUM of the false candidates of the m candidate arms <= 3 + (m - 1) (a failed sum fails every candidate arm).
  (b) `gain`: on the weak conditions' signal pairs, the C4 pass-rate gain over the gain baseline >= 0.05 (exact
      fractions) and the exact one-sided McNemar p <= 0.05 / m. The levels are pooled into one test (default) or
      judged separately (`pooled` False: each level at 0.05 / (m x levels), all must pass). With `gain_families`
      each of those tests is read a second time on the pairs whose gain-baseline batch runs one of the families
      named, by the same two numbers, and both readings must pass (the fixed spec: "low_vol", the batches of the
      baseline that read a plant under the mix K2).
  C1 survives only when the defect arm has no final pass in either null (its candidates are reported); without a
  defect arm C1 cannot be judged (not a pass). The z4 control lists the candidate arms with fewer C4 passes than
  the baseline there (recorded, never judged).
  (c) `combined_gate`: the arms adopted by (a), (b) and the defect rule, all on together (`combined_arm`: the arm
      that owns a family, C1's evaluation span on every family), re-measured on the two nulls (888 each, the
      configuration's families in turn) and the z4 condition (each pair on the cell of its alpha, `z4_family`),
      round n on seed E7_COMBINED_SEEDS[n - 1]; only the null gate decides a round; a failed round drops the next
      of DROP_ORDER (C1 -> A3 -> A2) that is in the configuration; no arm or seed left = none adopted.
  (d) `finding_floor`: in the combined run's z4 condition, C4 recovery / the same-bar oracle's recovery >= 0.12.
      "Same bar" = the bar the configuration's arm is judged at on that market: the oracle's pnl on the own
      confirmation split joined with the other window's confirmation split, or (C1 on) the other window's whole
      evaluation span, as the C1 arm's cross S3 (`campaign_runner.with_cross`: `stage1_bars(..., x.days)`); the
      bar of the days the arm pools there (`pooled_days`) and the harness's pooled N, at rho 0 (R0) or E2's
      rho_bar (M-rho), `oracle_rho`.
  (e) `pass_probability_table` (exact binomial at the true false-candidate rates 0.002 / 0.0045 / 0.0099) and
      `power_table` (ADR-075 decision 1, `brain.power_statement.switch_power`) for the registration document.

The adopted stage-1 rule (`E7Spec.stage1`; ADR-085 decision 3 (c) ~2555 measures the v6 configuration with the E1 /
E2 adoptions on, ADR-084 decision 1 ~2248 the finding floor on the adopted funnel): "r0" (default) or "m_rho" with
E2's registered rho_bar when E2 adopted M-rho. E2 applies M-rho from the recorded rows, after the runner's batch
(`e2_effective_n.m_rho_candidate`: reached, and the pooled SR over `m_rho_bar(pooled N, pooled days, rho)`;
`tools/measure_e2.py` records cross_sr / not_cell_best / pooled_n and checks the runner's R0 bar), so E7 does the
same and no runner change is needed: under "m_rho" a combined batch is a stage-1 candidate, judged by the validator
and counted in the round's null gate and in (d)'s recovery, by `stage1_candidate`; the z4 oracle's bar shrinks with
the same rho. The arm stage (a), (b) stays at R0 (the per-arm gates of ADR-085 compare the methods under the rule in
force); only the combined gate and (d) read the adopted rule. An F1b gain baseline (E1 adopted) gives every rule cell
of the combined configuration the F1b selection (`combined_arm`: the gain baseline owns the rule cells).

When the arm stage adopts nothing there is no combined run, and (d) is not measured in E7: the ability-floor path of
ADR-084 (~2419) applies instead. The a2 / a3 gains compare a bundle / ridge batch INSTEAD of a rule-cell batch on the
same markets (a substitution, not the v6 effect of adding cells to a campaign); the registration document names
what such a gain cannot separate (its section 0).

REGISTERED (task e7reg, 2026-12-24; the spec was fixed by tasks e7spec / e7fit / e7k2 / e7reg): `SPEC` holds the
signal spec, the arms, the seeds and the harness bundle; the tool pins the registration document `REGISTRATION_DOC`
and E7's own setup file, and registered calls run only in the fixed work tree at the registration commit."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Literal, cast, get_args

from quant_research.brain.power_statement import NULL_RATES, SwitchPowerTable, null_gate_pass, switch_power
from quant_research.search.campaign_runner import RIDGE_SPACE_FAMILY
from quant_research.search.prefixed import PrefixedBundle, bundle_spec, check_registry, family_of
from quant_research.strategy.canonical import canonical_spec, spec_hash
from quant_research.strategy.space import Choice, Point, build_point, space_of
from quant_research.strategy.spec import Combiner, StrategySpec
from quant_research.validator import null_pipeline as npl
from quant_research.validator import paired_harness as ph
from quant_research.validator.e2_effective_n import (
    ALPHAS,
    CELL_FAMILY,
    NULL_MARKETS,
    PAIRS_PER_ALPHA,
    VALIDATOR_RULE,
    m_rho_candidate,
    rho_problem,
)
from quant_research.validator.funnel_power import E7_ARM_SEEDS, E7_COMBINED_SEEDS, TRIAL_SEED, oracle_rates
from quant_research.validator.null_pipeline import PlantShape
from quant_research.validator.paired_harness import ArmSpec, arm_family_problem

NullName = Literal["neutral", "bootstrap"]
ArmName = Literal["baseline", "f1b", "a2", "a3", "c1", "c1_defect"]
GainBaseline = Literal["baseline", "f1b"]
Stage1 = Literal["r0", "m_rho"]  # the adopted stage-1 rule: R0, or E2's M-rho when E2 adopted it
CombinedStatus = Literal["adopted", "none", "pending"]
PlantFit = Literal["each", "scale"]  # `null_pipeline.calibrate_plants_each` / `calibrate_plants_scale`
ZERO_QUANTILE = 2.576  # the two-sided 99 % normal quantile of the strength-0 check (as harness v2.1)

ADR = "ADR-085 decision 3 (seeds: decision 4; run rules: ADR-083 common block)"
REGISTRATION_DOC = "docs/measurements/2026-12-24-e7-registration.md"  # outside the digest (`settings`)
STATE_DIR = "e7-realistic"  # the arm measurements; the combined rounds: `combined_dir(n)`
SETUP_NAME = "e7-realistic.setup.json"  # E7's own setup (fitted plant strengths); the harness setup is read only
ARM_KEY = "arm"
NULLS: tuple[NullName, ...] = ("neutral", "bootstrap")
ARM_NAMES: tuple[ArmName, ...] = ("baseline", "f1b", "a2", "a3", "c1", "c1_defect")
BASELINE: ArmName = "baseline"
DEFECT: ArmName = "c1_defect"
BASE_FAMILIES: tuple[str, ...] = tuple(CELL_FAMILY.values())  # (mean_reversion, low_vol), the order of ALPHAS
Z4 = "z4"
Z4_ALPHAS: tuple[str, ...] = ALPHAS  # (slow_reversion, cross): z4 market k plants ALPHAS[k % 2]
Z = 4
# the rule in force (E2's arm): the baseline arm must be exactly this
BASELINE_SETTINGS: dict[str, object] = {"selection_rule": "funnel", "selection_sr": "residual", "cost": "calibrated"}
# the F1b arm (ADR-079: F1b runs under the raw selection SR), the gain baseline when E1 adopted it
F1B_SETTINGS: dict[str, object] = {"selection_rule": "f1b", "selection_sr": "raw", "cost": "calibrated"}
JUDGED_ON: tuple[str, ...] = ("r0",)  # an arm-stage batch is judged by the validator when it is an R0 candidate
M_RHO_FLAG = "m_rho"  # a combined batch's flag under stage1 "m_rho": a stage-1 candidate at E2's rho_bar
# ADR-085 decision 3 (a), docs/decisions.md ~2553, and ADR-083 common block ~2152: per null <= 3 of 888 false
# candidates and <= 1 final pass; the sum over the m candidate arms <= 3 + (m - 1)
NULL_BATCHES = NULL_MARKETS * len(CELL_FAMILY)  # 888
NULL_MAX_CANDIDATES = 3
NULL_MAX_PASS = 1
# ADR-085 decision 3 (b), ~2554: gain >= 0.05 and the exact one-sided McNemar p <= 0.05 / m (Bonferroni)
MIN_GAIN = Fraction(5, 100)
MCNEMAR_ALPHA = Fraction(5, 100)
# ADR-085 decision 3 (d), ~2558, with ADR-084 decision 1: recovery >= 0.12 of the same-bar oracle's
FINDING_FLOOR = Fraction(12, 100)
# ADR-085 decision 3 (c), ~2556: the fixed order in which a failed combined gate drops a method
DROP_ORDER: tuple[ArmName, ...] = ("c1", "a3", "a2")
GATE_RATES: tuple[float, ...] = NULL_RATES  # (e), ~2559: 0.002 / 0.0045 / 0.0099
MIN_FREE_MB = ph.MIN_FREE_MB
SIGNAL_PAIRS = 2 * PAIRS_PER_ALPHA  # 258, as E2's signal batches
FAMILY_RULE = "batch k runs families[k % F]; signal: market k of its condition; null: market k // F of its null"


def combined_dir(round_n: int) -> str:
    return f"e7-combined-{round_n}"


# ---- the spec


@dataclass(frozen=True, slots=True)
class PlantTarget:
    """One planted weak signal: its shape and the annual SR its oracle is fitted to (before costs)."""

    shape: PlantShape
    annual_sr: float

    def __post_init__(self) -> None:
        if self.shape not in get_args(PlantShape):
            raise ValueError(f"unknown plant shape {self.shape!r}; one of {get_args(PlantShape)}")
        if not (math.isfinite(self.annual_sr) and self.annual_sr > 0):
            raise ValueError(f"annual_sr of {self.shape} must be finite and > 0, got {self.annual_sr}")


@dataclass(frozen=True, slots=True)
class ArmPlan:
    """One arm of E7 and the cell families its batches run (in turn, `family_of_batch`)."""

    arm: ArmSpec
    families: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.families or len(set(self.families)) != len(self.families):
            raise ValueError(f"arm {self.arm.name}: one or more different families, got {list(self.families)}")
        for family in self.families:
            if (problem := arm_family_problem(self.arm, family)) is not None:
                raise ValueError(problem)

    @property
    def name(self) -> str:
        return self.arm.name


def _weak_name(level: float) -> str:
    return f"weak-c{level:g}"


@dataclass(frozen=True)
class E7Spec:
    """The registered design of E7 (see the module text). `seeds` assigns one seed of E7_ARM_SEEDS to every market
    group (each condition and each null); all arms run on those markets."""

    plants: tuple[PlantTarget, ...]
    arms: tuple[ArmPlan, ...]
    seeds: Mapping[str, int]
    corr_levels: tuple[float, ...] = (0.0, 0.5)
    pooled: bool = True
    bundles: tuple[PrefixedBundle, ...] = ()
    gain_baseline: GainBaseline = "baseline"
    # (b)'s second reading: the pairs whose gain-baseline batch runs one of these families (`gain`); empty = none
    gain_families: tuple[str, ...] = ()
    signal_pairs: int = SIGNAL_PAIRS  # batches per weak condition and arm
    z4_pairs: int = SIGNAL_PAIRS  # batches of the z4 condition per arm
    stage1: Stage1 = "r0"  # the adopted stage-1 rule of the combined configuration (see the module text)
    rho_bar: float | None = None  # E2's registered rho_bar; set exactly when stage1 is "m_rho"
    # how the setup fits the plants planted together, and what a setup must hold (`setup_fit_problems`):
    fit: PlantFit = "each"  # "each": every plant to its own target; "scale": one common multiplier (mean ratio 1)
    fit_tolerance: float = 0.05  # "each": how near its target every plant is brought on the fit's own markets
    fit_steps: int = 80  # "each": the most damped steps one condition's fit may take (not the setup's --iters)
    ratio_tolerance: float = 0.25  # the check sample: |mean z / target z - 1| of every plant and condition
    zero_tolerance: float = 0.15  # strength 0: |mean| + ZERO_QUANTILE se of every plant, as a fraction of target z
    _by_name: dict[str, ArmPlan] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._check_stage1()
        self._check_fit()
        if not self.plants:
            raise ValueError("a spec plants one or more signals")
        shapes = [p.shape for p in self.plants]
        if len(set(shapes)) != len(shapes):
            raise ValueError(f"a plant shape is listed more than once: {sorted(shapes)}")
        levels = list(self.corr_levels)
        if not levels or len(set(levels)) != len(levels):
            raise ValueError(f"corr_levels: one or more different levels, got {levels}")
        if any(not (math.isfinite(c) and 0.0 <= c < 1.0) for c in levels):
            raise ValueError(f"corr_levels: each in [0, 1), got {levels}")
        if len({_weak_name(c) for c in levels}) != len(levels):
            raise ValueError(f"corr_levels: the levels must print differently under ':g', got {levels}")
        for name, n in (("signal_pairs", self.signal_pairs), ("z4_pairs", self.z4_pairs)):
            given = cast(object, n)  # boundary: a caller's literal
            if isinstance(given, bool) or not isinstance(given, int) or given < 2:
                raise ValueError(f"{name}: at least 2 pairs, got {n!r}")
        if self.gain_baseline not in get_args(GainBaseline):
            raise ValueError(f"gain_baseline must be 'baseline' or 'f1b', got {self.gain_baseline!r}")
        by_name: dict[str, ArmPlan] = {}
        for plan in self.arms:
            if plan.name not in ARM_NAMES:
                raise ValueError(f"unknown arm name {plan.name!r}; one of {ARM_NAMES}")
            if plan.name in by_name:
                raise ValueError(f"arm {plan.name} is listed more than once")
            by_name[plan.name] = plan
        object.__setattr__(self, "_by_name", by_name)
        self._check_arms(by_name)
        self._check_bundles(by_name)
        self._check_gain_families(by_name)
        groups = {*self.conditions(), *NULLS}
        if set(self.seeds) != groups:
            raise ValueError(f"seeds: one per market group {sorted(groups)}, got {sorted(self.seeds)}")
        if bad := {k: v for k, v in self.seeds.items() if v not in E7_ARM_SEEDS}:
            raise ValueError(f"seeds: the arm measurements use {E7_ARM_SEEDS[0]}..{E7_ARM_SEEDS[-1]}, got {bad}")

    def _check_gain_families(self, by_name: Mapping[str, ArmPlan]) -> None:
        if not self.gain_families:
            return
        of_baseline = by_name[self.gain_baseline].families if self.gain_baseline in by_name else ()
        given = list(self.gain_families)
        if len(set(given)) != len(given) or not set(given) < set(of_baseline):
            raise ValueError(
                f"gain_families: some, not all, of the gain baseline's families {list(of_baseline)}, each once"
                f" (all of them is the pooled reading again), got {given}"
            )

    def _check_fit(self) -> None:
        if self.fit not in get_args(PlantFit):
            raise ValueError(f"fit must be one of {get_args(PlantFit)}, got {self.fit!r}")
        for name in ("ratio_tolerance", "zero_tolerance", "fit_tolerance"):
            value = cast(object, getattr(self, name))  # boundary: a caller's literal
            if (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or not (math.isfinite(value) and value > 0)
            ):
                raise ValueError(f"{name} must be a finite number > 0, got {value!r}")
        steps = cast(object, self.fit_steps)
        if isinstance(steps, bool) or not isinstance(steps, int) or steps < 1:
            raise ValueError(f"fit_steps must be an integer >= 1, got {steps!r}")
        if not self.fit_tolerance < 1:
            raise ValueError(f"fit_tolerance must be below 1, got {self.fit_tolerance!r}")
        if self.fit_tolerance > self.ratio_tolerance:
            raise ValueError(
                f"fit_tolerance {self.fit_tolerance!r} may not be looser than ratio_tolerance {self.ratio_tolerance!r}"
            )

    def _check_stage1(self) -> None:
        if self.stage1 not in get_args(Stage1):
            raise ValueError(f"stage1 must be 'r0' or 'm_rho' (E2 adopted), got {self.stage1!r}")
        if self.stage1 == "r0":
            if self.rho_bar is not None:
                raise ValueError(f"rho_bar belongs to stage1 'm_rho' (E2 adopted); R0 has none, got {self.rho_bar!r}")
            return
        if self.rho_bar is None:
            raise ValueError("stage1 'm_rho' needs E2's registered rho_bar")
        given = cast(object, self.rho_bar)  # boundary: a caller's literal
        if isinstance(given, bool) or not isinstance(given, int | float):
            raise ValueError(f"rho_bar must be a number, got {self.rho_bar!r}")
        if (problem := rho_problem(float(given))) is not None:
            raise ValueError(problem)

    def gain_settings(self) -> dict[str, object]:
        """The campaign-wide settings of the gain baseline, which every candidate arm sits on."""
        return F1B_SETTINGS if self.gain_baseline == "f1b" else BASELINE_SETTINGS

    def _check_arms(self, by_name: Mapping[str, ArmPlan]) -> None:
        if BASELINE not in by_name:
            raise ValueError("a spec has the baseline arm (the rule in force)")
        base = by_name[BASELINE]
        if base.arm.settings() != BASELINE_SETTINGS or base.families != BASE_FAMILIES:
            raise ValueError(
                f"the baseline arm is the rule in force {BASELINE_SETTINGS} on {list(BASE_FAMILIES)}, got"
                f" {base.arm.settings()} on {list(base.families)}"
            )
        for name, plan in by_name.items():
            arm = plan.arm
            if name in ("c1", DEFECT):
                continue
            if arm.cross_span != "confirmation" or arm.cross_defect is not None:
                raise ValueError(f"arm {name}: only c1 / c1_defect change the cross span")
        if self.gain_baseline == "f1b" and "f1b" not in by_name:
            raise ValueError("gain_baseline 'f1b' needs the f1b arm")
        if "f1b" in by_name:
            if self.gain_baseline != "f1b":
                raise ValueError(
                    "an f1b arm is the gain baseline (E1 adopted: gain_baseline 'f1b') or absent; A1 is never a"
                    " candidate of E7 (ADR-085 ~2545-2546, ADR-083 addendum ~2681)"
                )
            f1b = by_name["f1b"]
            if f1b.arm.settings() != F1B_SETTINGS or f1b.families != BASE_FAMILIES:
                raise ValueError(f"the f1b arm is {F1B_SETTINGS} on {list(BASE_FAMILIES)}, got {f1b.arm.settings()}")
        gain = self.gain_settings()
        # a2 / a3 keep the funnel (an f1b selection runs no bundle and no ridge cell) on the gain baseline's SR / cost
        funnel_on_gain = {**gain, "selection_rule": "funnel"}
        if "a3" in by_name:
            a3 = by_name["a3"]
            base3 = {k: a3.arm.settings()[k] for k in funnel_on_gain}
            if a3.families != (RIDGE_SPACE_FAMILY,) or base3 != funnel_on_gain or a3.arm.prefixed:
                raise ValueError(
                    f"the a3 arm is a funnel arm of the ridge cell ({RIDGE_SPACE_FAMILY!r}) only, on the gain"
                    f" baseline's selection SR and cost {funnel_on_gain}, got {a3.arm.settings()}"
                )
        if "a2" in by_name:
            a2 = by_name["a2"]
            if not a2.arm.prefixed or a2.families != tuple(family_of(i) for i in a2.arm.prefixed):
                raise ValueError("the a2 arm runs exactly the cells a2.<id> of its prefixed bundles, in their order")
            base2 = {k: a2.arm.settings()[k] for k in funnel_on_gain}
            if base2 != funnel_on_gain:
                raise ValueError(
                    f"the a2 arm is a funnel arm on the gain baseline's selection SR and cost {funnel_on_gain},"
                    f" got {a2.arm.settings()}"
                )
        if "c1" in by_name:
            c1 = by_name["c1"]
            want_c1 = {**gain, "cross_span": "evaluation"}
            if c1.arm.settings() != want_c1 or c1.families != BASE_FAMILIES:
                raise ValueError(
                    f"the c1 arm is the gain baseline with the evaluation span {want_c1}, got {c1.arm.settings()}"
                )
        if DEFECT in by_name:
            if "c1" not in by_name:
                raise ValueError("c1_defect needs the c1 arm (it is C1's leakage defect)")
            defect = by_name[DEFECT]
            want_d = {**by_name["c1"].arm.settings(), "cross_defect": "own_span"}
            if defect.arm.settings() != want_d or defect.families != by_name["c1"].families:
                raise ValueError(
                    f"the c1_defect arm is the c1 arm with cross_defect own_span, got {defect.arm.settings()}"
                )
        if not [n for n in by_name if n not in self.baselines() and n != DEFECT]:
            raise ValueError("a spec has one or more candidate arms")

    def _check_bundles(self, by_name: Mapping[str, ArmPlan]) -> None:
        if not self.bundles:
            if "a2" in by_name:
                raise ValueError("the a2 arm needs its harness bundles (E7Spec.bundles)")
            return
        if "a2" not in by_name:
            raise ValueError("bundles are given but there is no a2 arm")
        check_registry(self.bundles)
        for b in self.bundles:
            if (b.timeframe, b.top_m, b.window) != ("1d", 100, ph.OWN_WINDOW):
                raise ValueError(
                    f"bundle {b.id}: the harness cell is 1d / top 100 / window {ph.OWN_WINDOW}, got"
                    f" {b.timeframe} / {b.top_m} / {b.window}"
                )
        ids = {b.id for b in self.bundles}
        if set(by_name["a2"].arm.prefixed) != ids:
            given = list(by_name["a2"].arm.prefixed)
            raise ValueError(f"the a2 arm's bundles {given} are not the spec's {sorted(ids)}")

    # ---- derived names

    def baselines(self) -> tuple[str, ...]:
        return (BASELINE, "f1b") if self.gain_baseline == "f1b" else (BASELINE,)

    def weak_conditions(self) -> tuple[str, ...]:
        return tuple(_weak_name(c) for c in self.corr_levels)

    def conditions(self) -> tuple[str, ...]:
        return (*self.weak_conditions(), Z4)

    def plan(self, name: str) -> ArmPlan:
        if name not in self._by_name:
            raise ValueError(f"the spec has no arm {name!r}")
        return self._by_name[name]

    def has(self, name: str) -> bool:
        return name in self._by_name

    def corr_of(self, condition: str) -> float:
        return dict(zip(self.weak_conditions(), self.corr_levels, strict=True))[condition]

    def pairs(self, condition: str) -> int:
        return self.z4_pairs if condition == Z4 else self.signal_pairs


# the structural choices the t5-r1 list gives every ingredient
_T5_R1_STRUCT: dict[str, Choice] = {
    "side": "long_short",
    "smooth": 0,
    "universe_n": 20,
    "sizing": "portfolio_vol_target:40",
    "time_stop": 0,
    "rebalance": 7,
    "band": 200,
}


def _t5_r1_point(space: str, params: dict[str, float]) -> StrategySpec:
    """An ingredient exactly as the t5-r1 list writes it: its space, its parameters, the list's structure."""
    return build_point(space_of(space), Point.of(space, params, _T5_R1_STRUCT))


# The harness-only bundle of the a2 arm (ADR-085 A2): two ingredients of different sources under equal weights, so
# no weight is chosen. The ingredients are the entries `px-momentum` and `dv-funding-carry` of the t5-r1 list,
# parameters and structure copied as written (a test holds them to the file), a document committed on 2026-12-08,
# before the c3 results. It runs on synthetic markets only: it is NOT a bundle of v6
# (`search.prefixed.REGISTERED_BUNDLES` stays empty).
HARNESS_BUNDLE = PrefixedBundle(
    id="mf",
    components=(
        _t5_r1_point("momentum@1d/v5", {"lookback": 48, "quantile": 0.8}),
        _t5_r1_point("funding_carry@1d/v5", {"window": 16, "quantile": 0.8}),
    ),
    sources=("price", "derivatives"),
    combiner=Combiner(kind="equal"),
    timeframe="1d",
    top_m=100,
    window=ph.OWN_WINDOW,
    source_doc="docs/precheck-lists/2026-12-08-t5-r1.json (ingredients px-momentum, dv-funding-carry; commit d17802f)",
)
_FUNNEL = ("funnel", "residual", "calibrated")  # the rule in force: E1 = no (no f1b arm), E2 undetermined (R0)

# The spec fixed by task e7spec (2026-12-22, "ADR-085 보강: E7 사양 고정"), chosen after the c3, E1, E3 and E2
# results and before any E7 run. REGISTERED 2026-12-24 (task e7reg, `REGISTRATION_DOC`): nothing here changes any
# more. Changing anything would change the digest, and the pinned setup file and every row would be refused.
#   plants  three shapes of ONE size (annual SR 0.75), the mix K2 of task e7k2 (2026-12-23, "ADR-085 보강: E7 신호
#           구성 K2"; chosen AFTER E7's oracle fit records, no arm result seen): cross is what the baseline's low_vol
#           family reads, xs_momentum and funding_tilt what the bundle reads; one size leaves no allocation to pick.
#           The first mix also planted slow_reversion: the four could not be fitted at correlation 0.5, and the slow
#           reversion pushes the momentum oracle far below zero. Per batch the arms do NOT read the same number of
#           plants: a low_vol batch of the baseline reads one, a mean_reversion batch NONE in the weak conditions
#           (the z 4 control still plants slow_reversion and cross), the bundle two, the ridge cell (every feature)
#           can read all three, so a gain includes that difference (the second reading, `gain_families` below,
#           removes the empty half only)
#   arms    baseline, C1 with its leakage-defect arm, A2 (the bundle above), A3 (one ridge alpha, every feature:
#           nothing is chosen in selection, nothing joins N)
#   seeds   one per market group, 81..85 (ADR-085 decision 4)
SPEC: E7Spec | None = E7Spec(
    plants=(
        PlantTarget("cross", 0.75),
        PlantTarget("xs_momentum", 0.75),
        PlantTarget("funding_tilt", 0.75),
    ),
    arms=(
        ArmPlan(ArmSpec("baseline", *_FUNNEL), BASE_FAMILIES),
        ArmPlan(ArmSpec("c1", *_FUNNEL, cross_span="evaluation"), BASE_FAMILIES),
        ArmPlan(ArmSpec("c1_defect", *_FUNNEL, cross_span="evaluation", cross_defect="own_span"), BASE_FAMILIES),
        ArmPlan(ArmSpec("a2", *_FUNNEL, prefixed=(HARNESS_BUNDLE.id,)), (family_of(HARNESS_BUNDLE.id),)),
        ArmPlan(ArmSpec("a3", *_FUNNEL, ridge_alphas=(10.0,)), (RIDGE_SPACE_FAMILY,)),
    ),
    seeds={"weak-c0": 81, "weak-c0.5": 82, "z4": 83, "neutral": 84, "bootstrap": 85},
    bundles=(HARNESS_BUNDLE,),
    # task e7reg (2026-12-24, the user's decision; after E7's oracle fit records, no arm result seen): the gain is
    # read twice and both readings must pass. Under the mix K2 a mean_reversion batch of the baseline reads no
    # plant, so on the pooled pairs alone that half would count as a gain of a2 / a3
    gain_families=("low_vol",),
    # task e7fit (2026-12-23), fixed before the second trial setup and not to be widened after it: every plant is
    # fitted to its OWN target and a setup outside these tolerances is refused
    fit="each",
    fit_tolerance=0.05,
    ratio_tolerance=0.25,
    zero_tolerance=0.15,
)


def baselines(spec: E7Spec) -> tuple[str, ...]:
    return spec.baselines()


def candidate_arms(spec: E7Spec) -> tuple[str, ...]:
    """The arms judged as methods (m of the Bonferroni and of the summed gate), in the spec's order."""
    return tuple(p.name for p in spec.arms if p.name not in spec.baselines() and p.name != DEFECT)


def weak_conditions(spec: E7Spec) -> tuple[str, ...]:
    return spec.weak_conditions()


def conditions(spec: E7Spec) -> tuple[str, ...]:
    return spec.conditions()


def registration_problems(spec: E7Spec | None) -> list[str]:
    """What of the design is still open (beside the tool's sha256 constants): no spec, nothing registered."""
    if spec is None:
        return ["SPEC is not set: the signal spec, the arms, the seeds and the bundles are fixed at registration"]
    return []


# ---- keys


def signal_key(condition: str, arm: str, k: int) -> str:
    return f"signal|{condition}|{arm}|{k}"


def null_key(kind: str, arm: str, family: str, k: int) -> str:
    return f"null|{kind}|{arm}|{family}|{k}"


def combined_key(round_n: int, group: str, family: str, k: int) -> str:
    return f"combined|{round_n}|{group}|{family}|{k}"


def family_of_batch(plan: ArmPlan, k: int) -> str:
    return plan.families[k % len(plan.families)]


def null_market(plan: ArmPlan, k: int) -> int:
    """The null market batch k of the arm runs on (a two-family arm: two batches a market)."""
    return k // len(plan.families)


def z4_alpha(k: int) -> str:
    return Z4_ALPHAS[k % len(Z4_ALPHAS)]


def registered_keys(spec: E7Spec) -> frozenset[str]:
    """Every key of the arm measurements: each condition's pairs and each null's 888 batches, for every arm."""
    keys: set[str] = set()
    for plan in spec.arms:
        for cond in spec.conditions():
            keys |= {signal_key(cond, plan.name, k) for k in range(spec.pairs(cond))}
        for kind in NULLS:
            keys |= {null_key(kind, plan.name, family_of_batch(plan, k), k) for k in range(NULL_BATCHES)}
    return frozenset(keys)


def combined_families(spec: E7Spec, arms: Sequence[str]) -> tuple[str, ...]:
    """The cell families of the configuration with `arms` on: the gain baseline's, then each adopted arm's own."""
    out = list(spec.plan(spec.gain_baseline).families)
    for name in arms:
        if name in spec.baselines() or name == DEFECT or not spec.has(name):
            raise ValueError(f"{name!r} is not a candidate arm of the spec (a c1_defect is never combined)")
        out += [f for f in spec.plan(name).families if f not in out]
    return tuple(out)


def combined_arm(spec: E7Spec, arms: Sequence[str], family: str) -> ArmSpec:
    """The arm a batch of `family` runs in the configuration with `arms` on: the adopted arm that owns the family
    (a2 / a3; the f1b arm owns the rule cells when it is adopted), else the gain baseline; with C1 on, the evaluation
    span for every family (C1 is a campaign-wide setting, `CampaignConfig.cross_span`)."""
    combined_families(spec, arms)  # the arm names are checked
    owner = spec.plan(spec.gain_baseline).arm
    for name in arms:
        if name != "c1" and family in spec.plan(name).families:
            owner = spec.plan(name).arm
    if family not in combined_families(spec, arms):
        raise ValueError(f"{family!r} is not a family of the configuration {list(arms)}")
    if "c1" in arms:
        owner = replace(owner, cross_span="evaluation")
    return replace(owner, name="combined")


def z4_family(k: int) -> str:
    """The rule cell a combined z4 batch runs: the one that expresses its market's alpha (ADR-083 common block:
    slow_reversion -> mean_reversion, cross -> low_vol), under the configuration's arm for that cell."""
    return CELL_FAMILY[z4_alpha(k)]


def combined_keys(spec: E7Spec, arms: Sequence[str], round_n: int) -> frozenset[str]:
    """Every key of combined round `round_n`: each null's 888 batches over the configuration's families in turn,
    and the z4 condition's pairs on the cell of their alpha (`z4_family`)."""
    fams = combined_families(spec, arms)
    keys = {combined_key(round_n, kind, fams[k % len(fams)], k) for kind in NULLS for k in range(NULL_BATCHES)}
    keys |= {combined_key(round_n, Z4, z4_family(k), k) for k in range(spec.z4_pairs)}
    return frozenset(keys)


# ---- settings and digest


def _bundle_settings(b: PrefixedBundle) -> dict[str, object]:
    spec = bundle_spec(b)
    return {
        "id": b.id,
        "spec_hash": spec_hash(spec),
        "spec": canonical_spec(spec),
        "sources": list(b.sources),
        "timeframe": b.timeframe,
        "top_m": b.top_m,
        "window": b.window,
        "source_doc": b.source_doc,
    }


def plant_constants() -> dict[str, object]:
    """The planting and fitting constants of `null_pipeline`, read when called (a changed constant moves the
    digest)."""
    return {
        "slow_bars": npl.SLOW_BARS,
        "cross_vol_bars": npl.CROSS_VOL_BARS,
        "xs_momentum_bars": npl.XS_MOMENTUM_BARS,
        "xs_reversal_bars": npl.XS_REVERSAL_BARS,
        "funding_tilt_bars": npl.FUNDING_TILT_BARS,
        "premium_tilt_bars": npl.PREMIUM_TILT_BARS,
        "plant_warmup": dict(sorted(npl.PLANT_WARMUP.items())),
        "tilt_shapes": list(npl.TILT_SHAPES),
        "input_shapes": sorted(npl.INPUT_SHAPES),
        "plant_order": list(npl.PLANT_ORDER),
        "strength_fit": [npl.PLANT_STRENGTH_START, npl.PLANT_STRENGTH_LIMIT],
        "scale_fit": [npl.PLANT_SCALE_START, npl.PLANT_SCALE_LIMIT],
        "winsor": npl.WINSOR,
    }


def harness_constants() -> dict[str, object]:
    return {
        "version": "v2.1",
        "source": "neutral",
        "shapes": {w: list(s) for w, s in ph.REGISTERED_SHAPES.items()},
        "own_window": ph.OWN_WINDOW,
        "warmup_days": ph.WARMUP_DAYS,
        "holdout_days": ph.HOLDOUT_DAYS,
        "block_days": ph.BLOCK_DAYS,
        "budget": [ph.S1_COUNT, ph.TOP_K, ph.PROMOTE_RATE],
        "precheck_units": ph.PRECHECK_UNITS,
        "cost": ph.COST_ID,
        "harness_setup": ph.SETUP_NAME,
        "e7_setup": SETUP_NAME,
    }


def _number(body: object, *path: str) -> float | None:
    """The finite number at `path` of a parsed setup file, or None (missing, another type, not finite)."""
    for key in path:
        if not isinstance(body, Mapping):
            return None
        body = cast(Mapping[str, object], body).get(key)
    if isinstance(body, bool) or not isinstance(body, int | float) or not math.isfinite(body):
        return None
    return float(body)


def setup_fit_problems(spec: E7Spec, setup: Mapping[str, object]) -> list[str]:
    """Why E7's setup file may not be used, or []: every plant's mean oracle z on the CHECK sample (markets of
    other seeds than the fit's) within `ratio_tolerance` of its target in every weak condition, and every plant's
    strength-0 check within `zero_tolerance` of its target z. A missing or unreadable number is a problem, never a
    pass. Why: the first trial setup (2026-12-22) brought only the mean of the ratios to 1, with three plants far
    above their target and one losing, and nothing stopped it."""
    problems: list[str] = []
    shapes = sorted(p.shape for p in spec.plants)
    targets: dict[str, float] = {}
    for cond in spec.weak_conditions():
        for shape in shapes:
            z = _number(setup, "conditions", cond, "check", "mean_z", shape)
            target = _number(setup, "conditions", cond, "target_z", shape)
            if z is None or target is None or target <= 0:
                problems.append(f"{cond}: {shape}: the check sample's mean z or the target z is missing")
                continue
            targets.setdefault(shape, target)
            ratio = z / target
            if abs(ratio - 1.0) > spec.ratio_tolerance:
                problems.append(
                    f"{cond}: {shape}: mean z / target z = {ratio:.2f} on the check sample "
                    f"(mean z {z:.2f}, target {target:.2f}); the tolerance is 1 -+ {spec.ratio_tolerance:g}"
                )
    for shape in shapes:
        mean, se = _number(setup, "zero", shape, "mean"), _number(setup, "zero", shape, "se")
        target = targets.get(shape)
        if mean is None or se is None or se < 0 or target is None:
            problems.append(f"strength 0: {shape}: the check's mean, its se or the target z is missing")
            continue
        reach, limit = abs(mean) + ZERO_QUANTILE * se, spec.zero_tolerance * target
        if reach > limit:
            problems.append(
                f"strength 0: {shape}: |mean| + {ZERO_QUANTILE:g} se = {reach:.3f} is above "
                f"{spec.zero_tolerance:g} x target z = {limit:.3f}"
            )
    return problems


def settings(spec: E7Spec) -> dict[str, object]:
    """What E7 is run and judged by, hashed by `digest` (changing one needs a new registration). `gain_families`
    is left out while empty (the specs before task e7reg keep their digests)."""
    second: dict[str, object] = {"gain_families": sorted(spec.gain_families)} if spec.gain_families else {}
    return second | {
        "adr": ADR,
        "plants": [{"shape": p.shape, "annual_sr": p.annual_sr} for p in sorted(spec.plants, key=lambda p: p.shape)],
        "corr_levels": list(spec.corr_levels),
        "conditions": list(spec.conditions()),
        "pooled": spec.pooled,
        "z4": {"alphas": list(Z4_ALPHAS), "z": Z},
        "arms": [{"name": p.name, "settings": p.arm.settings(), "families": list(p.families)} for p in spec.arms],
        "gain_baseline": spec.gain_baseline,
        "bundles": [_bundle_settings(b) for b in sorted(spec.bundles, key=lambda b: b.id)],
        "seeds": dict(sorted(spec.seeds.items())),
        "combined_seeds": list(E7_COMBINED_SEEDS),
        "trial_seed": TRIAL_SEED,
        "counts": {"signal_pairs": spec.signal_pairs, "z4_pairs": spec.z4_pairs, "null_batches": NULL_BATCHES},
        "family_rule": FAMILY_RULE,
        "judged_on": list(JUDGED_ON),
        "judgment": {
            "null_max_candidates": NULL_MAX_CANDIDATES,
            "null_max_pass": NULL_MAX_PASS,
            "sum": "candidates of the m candidate arms <= 3 + (m - 1) per null; a failed sum fails every candidate",
            "min_gain": f"{MIN_GAIN.numerator}/{MIN_GAIN.denominator}",
            "mcnemar_alpha": f"{MCNEMAR_ALPHA.numerator}/{MCNEMAR_ALPHA.denominator} / m",
            "levels": "pooled: one test; separate: each level at alpha / (m x levels), all must pass",
            "defect": "c1 survives only with 0 final passes of c1_defect in both nulls; no defect arm = not judged",
            "z4_control": "candidate arms with fewer C4 passes than the baseline: recorded, not judged",
            "drop_order": list(DROP_ORDER),
            "finding_floor": f"{FINDING_FLOOR.numerator}/{FINDING_FLOOR.denominator}",
            "gate_rates": list(GATE_RATES),
        },
        "fit": {
            "method": spec.fit,
            "fit_tolerance": spec.fit_tolerance,
            "ratio_tolerance": spec.ratio_tolerance,
            "zero_tolerance": spec.zero_tolerance,
            "zero_quantile": ZERO_QUANTILE,
            "fit_steps": spec.fit_steps,
            "each_step": npl.PLANT_EACH_STEP,
            "each_damp": npl.PLANT_EACH_DAMP,
            "rule": "check sample: |mean z / target z - 1| <= ratio_tolerance for every plant and weak condition; "
            "strength 0: |mean| + zero_quantile x se <= zero_tolerance x target z; a setup outside is refused",
        },
        "planting": plant_constants(),
        "harness": harness_constants(),
        "validator_rule": VALIDATOR_RULE,
        "stage1": {
            "rule": spec.stage1,
            "rho_bar": spec.rho_bar,
            "reads": "the combined rounds' candidates and final passes and (d)'s recovery; the arm stage is R0",
        },
        "oracle": (
            "the z4 oracle's pnl on the own confirmation split joined with the other window's confirmation split"
            " (C1 on: its whole evaluation span); bar = expected_max_sr(harness pooled N, 1 / the days the arm's"
            " pooled S3 covers on the harness shapes, rho)"
        ),
    }


def digest(spec: E7Spec) -> str:
    body = json.dumps(settings(spec), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ---- rows


def _arm_of(row: Mapping[str, object]) -> Mapping[str, object]:
    value = row.get(ARM_KEY)
    if not isinstance(value, Mapping):
        raise ValueError(f"{row.get('key')}: the arm is missing")
    return cast(Mapping[str, object], value)


Candidate = Callable[[Mapping[str, object]], bool]


def r0_candidate(arm: Mapping[str, object]) -> bool:
    return arm.get("r0") is True


def _verdict_passed(arm: Mapping[str, object]) -> bool:
    verdict = arm.get("verdict")
    return isinstance(verdict, Mapping) and cast(Mapping[str, object], verdict).get("passed") is True


def final_pass(arm: Mapping[str, object], candidate: Candidate = r0_candidate) -> bool:
    """A final pass: a stage-1 candidate (R0 unless named) whose C4 verdict passed."""
    return candidate(arm) and _verdict_passed(arm)


def oracle_rho(spec: E7Spec) -> float:
    """The rho of the configuration's stage-1 bar: 0 under R0 (the runner's bar), E2's rho_bar under M-rho."""
    return 0.0 if spec.stage1 == "r0" else float(cast(float, spec.rho_bar))


def stage1_candidate(arm: Mapping[str, object], spec: E7Spec) -> bool:
    """A stage-1 candidate of the combined configuration: the R0 flag, or under "m_rho" E2's rule read from the
    row (`e2_effective_n.m_rho_candidate`: reached, pooled SR over the M-rho bar of the row's pooled N and days)."""
    if spec.stage1 == "r0":
        return r0_candidate(arm)
    return m_rho_candidate(arm, oracle_rho(spec))


def _stage1_of(spec: E7Spec) -> Candidate:
    return lambda arm: stage1_candidate(arm, spec)


def _key_problems(
    rows: Sequence[Mapping[str, object]],
    want: frozenset[str],
    settings_digest: str,
    candidate: Candidate = r0_candidate,
) -> list[str]:
    out: list[str] = []
    keys = [str(r.get("key")) for r in rows]
    if any(r.get("trial") is True for r in rows):
        out.append("trial rows are never judged")
    counts = Counter(keys)
    if dupes := sorted(k for k, n in counts.items() if n > 1):
        out.append(f"{len(dupes)} keys appear more than once, e.g. {dupes[0]}")
    if missing := sorted(want - set(keys)):
        out.append(f"{len(missing)} registered keys have no row yet, e.g. {missing[0]}")
    if extra := sorted(set(keys) - want):
        out.append(f"{len(extra)} keys are outside the registered design, e.g. {extra[0]}")
    for name in ("code_sha", "settings_digest", "registration_sha256"):
        seen = {str(r.get(name)) for r in rows}
        if len(seen) > 1:
            out.append(f"rows carry {len(seen)} different {name} values")
    if rows and {str(r.get("settings_digest")) for r in rows} != {settings_digest}:
        out.append("rows were not written under the registered settings digest")
    armless: list[str] = []
    unjudged: list[str] = []
    for r in rows:
        arm = r.get(ARM_KEY)
        if not isinstance(arm, Mapping):
            armless.append(str(r.get("key")))
            continue
        side = cast(Mapping[str, object], arm)
        if candidate(side) and not isinstance(side.get("verdict"), Mapping):
            unjudged.append(str(r.get("key")))
    if armless:
        out.append(f"{len(armless)} rows: the arm is missing, e.g. {armless[0]}")
    if unjudged:
        out.append(f"{len(unjudged)} candidates have no verdict, e.g. {unjudged[0]}")
    return out


def report_problems(rows: Sequence[Mapping[str, object]], spec: E7Spec | None, settings_digest: str) -> list[str]:
    """Why these rows cannot be judged as E7's arm measurements: no spec, trial rows, duplicated / missing /
    unexpected keys, mixed provenance, another settings digest, a missing arm record, an R0 candidate without a
    verdict. Empty = the registered design is whole (decided from the key set, never from a row count)."""
    if problems := registration_problems(spec):
        return problems
    return _key_problems(rows, registered_keys(cast(E7Spec, spec)), settings_digest)


def combined_report_problems(
    rows: Sequence[Mapping[str, object]], spec: E7Spec, arms: Sequence[str], round_n: int, settings_digest: str
) -> list[str]:
    """`report_problems` for combined round `round_n` of the configuration `arms` (a stage-1 candidate of the
    configuration's rule without a verdict is refused), and the z4 rows' oracle."""
    out = _key_problems(rows, combined_keys(spec, arms, round_n), settings_digest, _stage1_of(spec))
    if bad := [str(r.get("key")) for r in rows if r.get("round") != round_n or r.get("arms") != list(arms)]:
        out.append(f"{len(bad)} rows name another round or configuration, e.g. {bad[0]}")
    z4 = [r for r in rows if str(r.get("key", "")).split("|")[2:3] == [Z4]]
    if no_oracle := [str(r.get("key")) for r in z4 if not isinstance(r.get("oracle_pass"), bool)]:
        out.append(f"{len(no_oracle)} z4 rows have no oracle result, e.g. {no_oracle[0]}")
    # the oracle's bar must be that of the days the batch pooled (both span modes), when it reached the comparison
    drift: list[str] = []
    for r in z4:
        arm = r.get(ARM_KEY)
        days = cast(Mapping[str, object], arm).get("pooled_days") if isinstance(arm, Mapping) else None
        if isinstance(days, int) and not isinstance(days, bool) and r.get("bar_days") != days:
            drift.append(str(r.get("key")))
    if drift:
        out.append(f"{len(drift)} z4 rows have bar_days other than the arm's pooled_days, e.g. {drift[0]}")
    return out


def _rows_with(rows: Sequence[Mapping[str, object]], prefix: str) -> list[Mapping[str, object]]:
    return [r for r in rows if str(r.get("key", "")).startswith(prefix)]


# ---- (a) the null gate


@dataclass(frozen=True, slots=True)
class NullCount:
    batches: int
    candidates: int  # R0 false candidates
    passes: int  # final (C4) passes
    wilson_upper: float  # of candidates / batches
    passed: bool  # candidates <= 3 and passes <= 1


@dataclass(frozen=True, slots=True)
class ArmNull:
    counts: dict[str, NullCount]
    judged: bool  # a candidate arm (the baselines and the defect arm are reported only)
    passed: bool  # judged, every null inside its own limits and every null's sum inside its limit


@dataclass(frozen=True, slots=True)
class NullGate:
    arms: dict[str, ArmNull]
    m: int
    sums: dict[str, int]  # per null: the candidates of the m candidate arms together
    limit: int  # 3 + (m - 1)
    sum_ok: dict[str, bool]


def _null_count(arms: Sequence[Mapping[str, object]], candidate: Candidate = r0_candidate) -> NullCount:
    cands = sum(candidate(a) for a in arms)
    passes = sum(final_pass(a, candidate) for a in arms)
    upper = npl.wilson(cands / len(arms), len(arms))[1] if arms else math.nan
    return NullCount(len(arms), cands, passes, upper, cands <= NULL_MAX_CANDIDATES and passes <= NULL_MAX_PASS)


def null_gate(rows: Sequence[Mapping[str, object]], spec: E7Spec) -> NullGate:
    """(a): every arm's counts per null; a candidate arm passes when both nulls are inside 3 / 888 and 1 final pass
    and both nulls' sums over the m candidate arms are inside 3 + (m - 1)."""
    candidates = candidate_arms(spec)
    m = len(candidates)
    counts = {
        p.name: {k: _null_count([_arm_of(r) for r in _rows_with(rows, f"null|{k}|{p.name}|")]) for k in NULLS}
        for p in spec.arms
    }
    limit = NULL_MAX_CANDIDATES + (m - 1)
    sums = {k: sum(counts[a][k].candidates for a in candidates) for k in NULLS}
    sum_ok = {k: sums[k] <= limit for k in NULLS}
    arms = {
        name: ArmNull(
            c,
            name in candidates,
            name in candidates and all(n.passed for n in c.values()) and all(sum_ok.values()),
        )
        for name, c in counts.items()
    }
    return NullGate(arms, m, sums, limit, sum_ok)


# ---- (b) the gain


def mcnemar_exact(gained: int, lost: int) -> Fraction:
    """The exact one-sided McNemar p as a fraction (`funnel_power.mcnemar_p` is its float)."""
    if gained < 0 or lost < 0:
        raise ValueError(f"counts must not be negative, got {gained}, {lost}")
    n = gained + lost
    return Fraction(sum(math.comb(n, k) for k in range(gained, n + 1)), 2**n)


def gain_ok(*, arm_passes: int, base_passes: int, pairs: int, p: Fraction, m: int, tests: int = 1) -> bool:
    """(b) on exact numbers: (arm - base) / pairs >= 0.05 and p <= 0.05 / (m x tests)."""
    if pairs < 1 or m < 1 or tests < 1:
        raise ValueError(f"pairs, m and tests must be >= 1, got {pairs}, {m}, {tests}")
    return Fraction(arm_passes - base_passes, pairs) >= MIN_GAIN and p <= MCNEMAR_ALPHA / (m * tests)


@dataclass(frozen=True, slots=True)
class GainReading:
    conditions: tuple[str, ...]
    pairs: int
    arm_passes: int
    base_passes: int
    gained: int  # pairs the arm passes and the baseline does not
    lost: int
    gain: float
    p: float
    p_limit: float
    passed: bool
    families: tuple[str, ...] = ()  # the second reading's `gain_families`; empty = every pair of the conditions


@dataclass(frozen=True, slots=True)
class Gain:
    arm: str
    baseline: str
    readings: tuple[GainReading, ...]
    passed: bool


def _passes_by_pair(
    rows: Sequence[Mapping[str, object]], arm: str, conds: Sequence[str]
) -> dict[tuple[str, int], bool]:
    out: dict[tuple[str, int], bool] = {}
    for cond in conds:
        for r in _rows_with(rows, f"signal|{cond}|{arm}|"):
            out[(cond, int(str(r["key"]).rsplit("|", 1)[1]))] = final_pass(_arm_of(r))
    return out


def gain(rows: Sequence[Mapping[str, object]], spec: E7Spec, arm: str) -> Gain:
    """(b) for one candidate arm against the gain baseline, on the pairs both have rows for. With the spec's
    `gain_families` every group of conditions is read twice, on all its pairs and on the pairs whose gain-baseline
    batch runs one of those families, and BOTH must pass by the same rule: a conjunction, so the p limit is not
    split between them (it is never looser than either reading alone)."""
    if arm not in candidate_arms(spec):
        raise ValueError(f"{arm!r} is not a candidate arm of the spec")
    m = len(candidate_arms(spec))
    groups = [spec.weak_conditions()] if spec.pooled else [(c,) for c in spec.weak_conditions()]
    tests = len(groups)
    base_plan = spec.plan(spec.gain_baseline)
    filters: list[tuple[str, ...]] = [(), spec.gain_families] if spec.gain_families else [()]
    readings: list[GainReading] = []
    for conds, families in ((c, f) for c in groups for f in filters):
        mine = _passes_by_pair(rows, arm, conds)
        base = _passes_by_pair(rows, spec.gain_baseline, conds)
        both = sorted(
            key for key in set(mine) & set(base) if not families or family_of_batch(base_plan, key[1]) in families
        )
        a = sum(mine[k] for k in both)
        b = sum(base[k] for k in both)
        gained = sum(mine[k] and not base[k] for k in both)
        lost = sum(base[k] and not mine[k] for k in both)
        p = mcnemar_exact(gained, lost)
        ok = bool(both) and gain_ok(arm_passes=a, base_passes=b, pairs=len(both), p=p, m=m, tests=tests)
        readings.append(
            GainReading(
                conditions=tuple(conds),
                pairs=len(both),
                arm_passes=a,
                base_passes=b,
                gained=gained,
                lost=lost,
                gain=(a - b) / len(both) if both else math.nan,
                p=float(p),
                p_limit=float(MCNEMAR_ALPHA / (m * tests)),
                passed=ok,
                families=tuple(families),
            )
        )
    return Gain(arm, spec.gain_baseline, tuple(readings), all(r.passed for r in readings))


# ---- the defect arm, the z4 control, the arm stage


@dataclass(frozen=True, slots=True)
class Defect:
    candidates: dict[str, int]  # reported, not judged
    passes: dict[str, int]
    passed: bool  # no final pass in either null: C1's checks caught the leak


def defect_rule(rows: Sequence[Mapping[str, object]], spec: E7Spec) -> Defect | None:
    """The C1 leakage-defect rule; None when the spec has no defect arm (C1 cannot be judged then)."""
    if not spec.has(DEFECT):
        return None
    counts = {k: _null_count([_arm_of(r) for r in _rows_with(rows, f"null|{k}|{DEFECT}|")]) for k in NULLS}
    passes = {k: c.passes for k, c in counts.items()}
    return Defect({k: c.candidates for k, c in counts.items()}, passes, all(v == 0 for v in passes.values()))


@dataclass(frozen=True, slots=True)
class Z4Control:
    passes: dict[str, int]  # every arm's C4 passes on the z4 condition
    worse: tuple[str, ...]  # candidate arms with fewer passes than the baseline (recorded, never judged)


def z4_control(rows: Sequence[Mapping[str, object]], spec: E7Spec) -> Z4Control:
    passes = {
        p.name: sum(final_pass(_arm_of(r)) for r in _rows_with(rows, f"signal|{Z4}|{p.name}|")) for p in spec.arms
    }
    worse = tuple(a for a in candidate_arms(spec) if passes[a] < passes[BASELINE])
    return Z4Control(passes, worse)


@dataclass(frozen=True, slots=True)
class ArmResult:
    gate_a: bool
    gate_b: bool
    gain: Gain
    adopted: bool
    rule: str  # the rule that decided


@dataclass(frozen=True, slots=True)
class ArmStage:
    m: int
    null: NullGate
    arms: dict[str, ArmResult]  # the candidate arms
    defect: Defect | None
    z4: Z4Control
    adopted: tuple[str, ...]  # in ARM_NAMES order


def arm_stage(rows: Sequence[Mapping[str, object]], spec: E7Spec) -> ArmStage:
    """(a), (b) and the defect rule for every candidate arm; the arms adopted for the combined gate."""
    gate = null_gate(rows, spec)
    defect = defect_rule(rows, spec)
    results: dict[str, ArmResult] = {}
    for name in candidate_arms(spec):
        g = gain(rows, spec, name)
        a = gate.arms[name].passed
        adopted = a and g.passed
        rule = f"(a) {'pass' if a else 'fail'}, (b) {'pass' if g.passed else 'fail'}"
        if name == "c1":
            if defect is None:
                adopted, rule = False, rule + "; C1 cannot be judged without the c1_defect arm"
            elif not defect.passed:
                adopted, rule = False, rule + f"; c1_defect reached final passes {defect.passes}: C1 fails"
            else:
                rule += "; c1_defect: no final pass"
        results[name] = ArmResult(a, g.passed, g, adopted, rule)
    adopted_names = tuple(n for n in ARM_NAMES if n in results and results[n].adopted)
    return ArmStage(gate.m, gate, results, defect, z4_control(rows, spec), adopted_names)


# ---- (c) the combined gate


def round_arms(adopted: Sequence[str], round_n: int) -> tuple[str, ...] | None:
    """The configuration of combined round `round_n`: the adopted arms without the first n - 1 of DROP_ORDER that
    are among them. None: no such round (nothing left to drop, nothing left at all, or the seeds are spent)."""
    if round_n < 1:
        raise ValueError(f"a round is numbered from 1, got {round_n}")
    if round_n > len(E7_COMBINED_SEEDS):
        return None
    droppable = [d for d in DROP_ORDER if d in adopted]
    if round_n - 1 > len(droppable):
        return None
    gone = set(droppable[: round_n - 1])
    arms = tuple(a for a in adopted if a not in gone)
    return arms or None


@dataclass(frozen=True, slots=True)
class FindingFloor:
    batches: int
    recovered: int  # final passes
    oracle_markets: int
    oracle: int  # markets whose same-bar oracle passed
    ratio: Fraction | None  # recovery / oracle recovery; None without an oracle pass
    passed: bool


def finding_floor(rows: Sequence[Mapping[str, object]], spec: E7Spec | None = None) -> FindingFloor:
    """(d) on z4 rows (each with `alpha`, `oracle_pass` and the arm's record): recovery / the same-bar oracle's
    recovery >= 0.12. The oracle is counted per market (`funnel_power.oracle_rates`); a recovery is a final pass
    of the configuration's stage-1 rule (`spec`; None: R0)."""
    candidate = r0_candidate if spec is None else _stage1_of(spec)
    as_reps = [
        {
            "alpha": r.get("alpha"),
            "z": float(Z),
            "rep": int(str(r.get("key")).rsplit("|", 1)[1]),
            "oracle_pass": r.get("oracle_pass"),
        }
        for r in rows
    ]
    rates = oracle_rates(as_reps)
    markets = sum(n for n, _hit in rates.values())
    oracle = sum(hit for _n, hit in rates.values())
    recovered = sum(final_pass(_arm_of(r), candidate) for r in rows)
    if not rows or not oracle:
        return FindingFloor(len(rows), recovered, markets, oracle, None, False)
    ratio = Fraction(recovered, len(rows)) / Fraction(oracle, markets)
    return FindingFloor(len(rows), recovered, markets, oracle, ratio, ratio >= FINDING_FLOOR)


@dataclass(frozen=True, slots=True)
class RoundResult:
    round_n: int
    seed: int
    arms: tuple[str, ...]
    candidates: dict[str, int]  # stage-1 candidates of the configuration's rule (`E7Spec.stage1`)
    passes: dict[str, int]
    passed: bool  # both nulls: candidates <= 3 and final passes <= 1
    floor: FindingFloor


@dataclass(frozen=True, slots=True)
class Combined:
    status: CombinedStatus
    arms: tuple[str, ...]  # the adopted configuration ("adopted"), else ()
    rounds: tuple[RoundResult, ...]
    next_round: int | None  # "pending": the round to measure next
    next_arms: tuple[str, ...] | None


def _round_result(spec: E7Spec, n: int, arms: tuple[str, ...], rows: Sequence[Mapping[str, object]]) -> RoundResult:
    candidate = _stage1_of(spec)  # the configuration's stage-1 rule (R0, or E2's M-rho when adopted)
    counts = {k: _null_count([_arm_of(r) for r in _rows_with(rows, f"combined|{n}|{k}|")], candidate) for k in NULLS}
    return RoundResult(
        n,
        E7_COMBINED_SEEDS[n - 1],
        arms,
        {k: c.candidates for k, c in counts.items()},
        {k: c.passes for k, c in counts.items()},
        all(c.passed for c in counts.values()),
        finding_floor(_rows_with(rows, f"combined|{n}|{Z4}|"), spec),
    )


def _whole_round(spec: E7Spec, n: int, arms: tuple[str, ...], rows: Sequence[Mapping[str, object]]) -> bool:
    keys = [str(r.get("key")) for r in rows]
    return len(keys) == len(set(keys)) and frozenset(keys) == combined_keys(spec, arms, n)


def combined_gate(
    spec: E7Spec, adopted: Sequence[str], rounds: Mapping[int, Sequence[Mapping[str, object]]]
) -> Combined:
    """(c): rounds in order; a round that is not whole (its key set) leaves the gate pending at that round."""
    done: list[RoundResult] = []
    n = 1
    while (arms := round_arms(adopted, n)) is not None:
        rows = rounds.get(n, ())
        if not _whole_round(spec, n, arms, rows):
            return Combined("pending", (), tuple(done), n, arms)
        result = _round_result(spec, n, arms, rows)
        done.append(result)
        if result.passed:
            return Combined("adopted", arms, tuple(done), None, None)
        n += 1
    return Combined("none", (), tuple(done), None, None)


def expected_round(
    spec: E7Spec, adopted: Sequence[str], rounds: Mapping[int, Sequence[Mapping[str, object]]], round_n: int
) -> tuple[str, ...] | str:
    """The configuration the rule gives for round `round_n` (the tool refuses any other), or why that round may not
    run: an earlier round not measured whole, an earlier round passed, nothing left to combine."""
    state = combined_gate(spec, adopted, {n: r for n, r in rounds.items() if n < round_n})
    if state.status == "adopted":
        return f"round {state.rounds[-1].round_n} passed: the configuration {list(state.arms)} is adopted"
    if state.status == "none":
        return "no configuration is left for this round: none adopted"
    if state.next_round != round_n or state.next_arms is None:
        return f"round {state.next_round} comes first (it is not measured whole yet)"
    return state.next_arms


# ---- (e) the tables


@dataclass(frozen=True, slots=True)
class GateRow:
    rate: float
    arm: float  # P(<= 3 false candidates of 888) for one arm and one null
    both_nulls: float  # the same in both nulls (independent markets)
    summed: float  # P(the sum of m arms' candidates <= 3 + (m - 1)), m x 888 batches as independent


@dataclass(frozen=True, slots=True)
class GateTable:
    m: int
    rows: tuple[GateRow, ...]
    notes: tuple[str, ...]


def pass_probability_table(*, m: int) -> GateTable:
    """(e): the probability that the null gates pass at the true false-candidate rates 0.002 / 0.0045 / 0.0099
    (exact binomial, `power_statement.null_gate_pass`)."""
    if m < 1:
        raise ValueError(f"m (the candidate arms) must be >= 1, got {m}")
    rows = tuple(
        GateRow(
            rate,
            (one := null_gate_pass(rate, allowed=NULL_MAX_CANDIDATES, batches=NULL_BATCHES)),
            one * one,
            null_gate_pass(rate, allowed=NULL_MAX_CANDIDATES + m - 1, batches=m * NULL_BATCHES),
        )
        for rate in GATE_RATES
    )
    notes = (
        "the final-pass part (<= 1) is not in the table: it depends on the validator's pass rate of false candidates",
        "the summed gate treats the m arms' batches as independent; they share markets, so it is an approximation",
        "both nulls: the two nulls' markets are independent draws",
    )
    return GateTable(m, rows, notes)


def power_table(spec: E7Spec, *, base: float, keep: float, sims: int, seed: int) -> SwitchPowerTable:
    """(e): ADR-075 decision 1's table for one candidate arm of `spec` at E7's numbers, as `gain` judges it: gain
    0.05 and the null gate 3 of 888; pooled levels = one test on signal_pairs x levels pairs at McNemar alpha
    0.05 / m, separate levels = each level's signal_pairs pairs at 0.05 / (m x levels). `base` (the gain baseline's
    pass rate) and `keep` are the registration's inputs. The FIRST reading only: with `gain_families` an arm must
    also pass the second reading, which this table does not hold, so the rule's power is at most what it gives."""
    m = len(candidate_arms(spec))
    levels = len(spec.weak_conditions())
    pairs, tests = (spec.signal_pairs * levels, 1) if spec.pooled else (spec.signal_pairs, levels)
    return switch_power(
        n=pairs,
        base=base,
        keep=keep,
        min_gain=float(MIN_GAIN),
        alpha=float(MCNEMAR_ALPHA) / (m * tests),
        null_allowed=NULL_MAX_CANDIDATES,
        null_batches=NULL_BATCHES,
        sims=sims,
        seed=seed,
    )


# ---- the verdict


@dataclass(frozen=True, slots=True)
class E7Verdict:
    stage: ArmStage
    combined: Combined
    gate_table: GateTable


def judgment(
    rows: Sequence[Mapping[str, object]],
    spec: E7Spec | None,
    settings_digest: str,
    combined_rows: Mapping[int, Sequence[Mapping[str, object]]],
    *,
    check: bool = True,
) -> E7Verdict:
    """The arm stage and the combined gate as far as it is measured. `check` refuses arm rows that are not the
    whole registered design (False: tests only) and combined rounds that are whole but not clean."""
    if problems := registration_problems(spec):
        raise ValueError("no judgment: " + "; ".join(problems))
    s = cast(E7Spec, spec)
    if check and (problems := report_problems(rows, s, settings_digest)):
        raise ValueError("the rows cannot be judged: " + "; ".join(problems))
    stage = arm_stage(rows, s)
    if check:
        for n, part in combined_rows.items():
            arms = round_arms(stage.adopted, n)
            if arms is None or not _whole_round(s, n, arms, part):
                continue  # not a round of the rule, or not measured whole: the gate reads it as pending
            if problems := combined_report_problems(part, s, arms, n, settings_digest):
                raise ValueError(f"combined round {n} cannot be judged: " + "; ".join(problems))
    return E7Verdict(stage, combined_gate(s, stage.adopted, combined_rows), pass_probability_table(m=max(stage.m, 1)))
