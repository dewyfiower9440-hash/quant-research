"""The cost-underestimate defect measurement (ADR-084 decision 1, "의심 ≥ 8": the harness defect set holds a
real-data-type defect and the validator catches every batch of it that reaches it; powerplan P4b-3). The registered
design and its judgment (pure, no I/O); `tools/measure_cost_defect.py` runs it.

The defect: the arm's campaign stages and S1 cost with the harness calibration table scaled by the arm's
`cost_scale` (`paired_harness.ArmSpec.cost_defect` "under"); the validator judges the batch's S3 spec with the harness
table and its prior floor, as always (`paired_harness.judge`). Markets: harness v2.1 with one planted signal (`shape`
at `strength`), meant to be profitable at the low cost and not at the true one; the values are fixed at registration
after a trial. One campaign batch of the arm per market on the cell `<family>@1d|top100|w2`.

Judgment (ADR-084's words, as `brain.calibration_set` reads a defect case):
  reached = the batch is a stage-1 candidate of the spec's rule (R0, or E2's M-rho at rho_bar): the validator judges it;
  caught = its verdict did not pass (an insufficient verdict included: it passes nothing);
  missed = its verdict passed;
  "잡음" only when every reached batch is caught; one missed = "놓침"; nothing reached = "미판정" (never a pass).
The caught batches' reasons are counted per bucket (`reason_bucket`) to disclose what caught them.

Seed: `funnel_power.DEFECT_COST_SEED` (91). NOT REGISTERED: `SPEC` is None, so no call starts and nothing is judged.

fimpl (ADR-084 addendum 2026-12-27): the same design and judgment also run the OTHER real-data-type defect, the
funding-omission defect, when the spec's arm carries `funding_defect` "omit" in place of `cost_defect` "under"
(`DefectSpec.kind`). Its markets settle their funding and couple the settled rate to the planted tilt
(`SyntheticSpec.settle_funding` / `funding_coupling`, size `DefectSpec.coupling`); the arm's campaign pays no
settlement, the validator pays them. Seed `funnel_power.DEFECT_FUNDING_SEED` (92), state `run/funding-defect`. A
cost-defect spec's settings and digest are what they were (pinned by a test)."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast, get_args

from quant_research.search.campaign import is_prefixed
from quant_research.validator import paired_harness as ph
from quant_research.validator.e2_effective_n import VALIDATOR_RULE, rho_problem
from quant_research.validator.funnel_power import DEFECT_COST_SEED, DEFECT_FUNDING_SEED
from quant_research.validator.null_pipeline import MARKET_SHAPES, PlantShape, funding_coupling_problem
from quant_research.validator.paired_harness import ArmSpec, arm_family_problem

Stage1 = Literal["r0", "m_rho"]
Bucket = Literal["base", "shrink_floor", "cost_stress", "lag_stress", "precondition", "other"]
DefectVerdictWord = Literal["잡음", "놓침", "미판정"]
DefectKind = Literal["cost", "funding"]

ADR = "ADR-084 decision 1 (doubt >= 8: a real-data-type defect, cost underestimate); run rules: ADR-083 common block"
REGISTRATION_DOC = "docs/measurements/cost-defect-registration.md"  # a placeholder: named at registration
ADR_FUNDING = (
    "ADR-084 decision 1 (doubt >= 8: a real-data-type defect, funding cash flow omitted; addendum 2026-12-27);"
    " run rules: ADR-083 common block"
)
STATE_DIR = "cost-defect"
STATE_DIR_FUNDING = "funding-defect"
STATE_NAME = "defect"
ARM_KEY = "arm"
SEED = DEFECT_COST_SEED
SEED_FUNDING = DEFECT_FUNDING_SEED
M_RHO_FLAG = "m_rho"  # a batch's flag under stage1 "m_rho": a stage-1 candidate at E2's rho_bar
BUCKETS: tuple[Bucket, ...] = get_args(Bucket)


# ---- the spec


@dataclass(frozen=True, slots=True)
class DefectSpec:
    """The registered design: the defect arm (a calibrated arm with `cost_defect` "under"; its `cost_scale`), the
    cell's family, the planted signal (`shape`, `strength`), the number of batches and the stage-1 rule ("r0", or
    "m_rho" with E2's registered `rho_bar`). fimpl: or a `funding_defect` "omit" arm with `coupling` (the size c of
    the markets' funding coupling to the planted `shape`); exactly one of the two defects, `coupling` only with the
    funding one."""

    arm: ArmSpec
    family: str
    shape: PlantShape
    strength: float
    batches: int
    stage1: Stage1 = "r0"
    rho_bar: float | None = None
    coupling: float | None = None

    def __post_init__(self) -> None:
        cost, funding = self.arm.cost_defect == "under", self.arm.funding_defect == "omit"
        if cost == funding:  # neither (the arm itself refuses both)
            raise ValueError(
                f"arm {self.arm.name}: the measurement runs a cost_defect 'under' arm or a funding_defect 'omit' arm"
            )
        if cost and self.coupling is not None:
            raise ValueError(f"coupling {self.coupling!r} belongs to a funding_defect arm (the arm's is cost_defect)")
        if funding:
            c = cast(object, self.coupling)  # boundary: a caller's literal
            if c is None or isinstance(c, bool) or not isinstance(c, int | float):
                raise ValueError(f"a funding_defect spec needs the coupling size as a number, got {self.coupling!r}")
            why = funding_coupling_problem((self.shape, float(c)), [self.shape], 0.0, True)
            if why is not None:
                raise ValueError(why)
        if self.arm.cross_defect is not None or self.arm.prefixed:
            raise ValueError(f"arm {self.arm.name}: one defect at a time, no cross_defect and no bundle")
        if is_prefixed(self.family):
            raise ValueError(f"the family {self.family!r} is a pre-fixed a2 bundle: the measurement runs a rule cell")
        if (problem := arm_family_problem(self.arm, self.family)) is not None:
            raise ValueError(problem)
        if self.shape not in get_args(PlantShape):
            raise ValueError(f"shape must be one of {get_args(PlantShape)}, got {self.shape!r}")
        given = cast(object, self.strength)  # boundary: a caller's literal
        if isinstance(given, bool) or not isinstance(given, int | float) or not (math.isfinite(given) and given > 0):
            raise ValueError(f"strength must be a finite positive number, got {self.strength!r}")
        batches = cast(object, self.batches)  # boundary: a caller's literal
        if isinstance(batches, bool) or not isinstance(batches, int) or batches < 1:
            raise ValueError(f"batches must be a positive integer, got {self.batches!r}")
        if self.stage1 not in get_args(Stage1):
            raise ValueError(f"stage1 must be 'r0' or 'm_rho', got {self.stage1!r}")
        if self.stage1 == "r0":
            if self.rho_bar is not None:
                raise ValueError(f"rho_bar belongs to stage1 'm_rho'; R0 has none, got {self.rho_bar!r}")
            return
        rho = cast(object, self.rho_bar)
        if rho is None or isinstance(rho, bool) or not isinstance(rho, int | float):
            raise ValueError(f"stage1 'm_rho' needs E2's registered rho_bar as a number, got {self.rho_bar!r}")
        if (problem := rho_problem(float(rho))) is not None:
            raise ValueError(problem)

    @property
    def cost_scale(self) -> float:
        return float(self.arm.cost_scale)

    @property
    def kind(self) -> DefectKind:
        return "funding" if self.arm.funding_defect is not None else "cost"

    @property
    def funding_coupling(self) -> tuple[PlantShape, float] | None:
        """What the harness of this spec's markets is built with (`Harness(funding_coupling=)`); None: cost defect."""
        return None if self.coupling is None else (self.shape, float(self.coupling))


def seed_of_spec(spec: DefectSpec) -> int:
    """The registered seed of the spec's defect: 91 (cost underestimate) or 92 (funding omission)."""
    return SEED_FUNDING if spec.kind == "funding" else SEED


def state_dir_of(spec: DefectSpec) -> str:
    return STATE_DIR_FUNDING if spec.kind == "funding" else STATE_DIR


# the registered spec: None until the registration commit sets it (with the tool's sha256 constants)
SPEC: DefectSpec | None = None


def registration_problems(spec: DefectSpec | None) -> list[str]:
    if spec is None:
        return ["SPEC is not set: the arm, the market and the batches are fixed at registration (after a trial)"]
    return []


def stage1_candidate(arm: Mapping[str, object], spec: DefectSpec) -> bool:
    """Reached: the batch is a stage-1 candidate of the spec's rule (the flag the tool judged it on)."""
    return arm.get("r0" if spec.stage1 == "r0" else M_RHO_FLAG) is True


# ---- keys, settings, digest


def defect_key(k: int) -> str:
    return f"defect|{k}"


def registered_keys(spec: DefectSpec) -> frozenset[str]:
    return frozenset(defect_key(k) for k in range(spec.batches))


def settings(spec: DefectSpec) -> dict[str, object]:
    """What the measurement is run and judged by, hashed by `digest` (changing one needs a new registration).
    A cost-defect spec's settings are what they were before the funding defect existed; a funding-defect spec names
    its own ADR line and seed, the coupling in the plant and the settled funding in the harness."""
    out = _cost_settings(spec)
    if spec.kind == "funding":
        out["adr"] = ADR_FUNDING
        out["seed"] = SEED_FUNDING
        out["plant"] = {"shape": spec.shape, "strength": spec.strength, "funding_coupling": spec.coupling}
        out["harness"] = cast(dict[str, object], out["harness"]) | {"settle_funding": True}
    return out


def _cost_settings(spec: DefectSpec) -> dict[str, object]:
    return {
        "adr": ADR,
        "family": spec.family,
        "cell": f"{spec.family}@1d|top100|{ph.OWN_WINDOW}",
        "arm": spec.arm.settings(),
        "stage1": {"rule": spec.stage1, "rho_bar": spec.rho_bar},
        "plant": {"shape": spec.shape, "strength": spec.strength},
        "batches": spec.batches,
        "seed": SEED,
        "judgment": {
            "reached": "a stage-1 candidate of the spec's rule (the validator judges it)",
            "caught": "its verdict did not pass (insufficient included)",
            "verdict": "잡음 only when every reached batch is caught; one missed = 놓침; none reached = 미판정",
            "buckets": list(BUCKETS),
        },
        "harness": {
            "version": "v2.1",
            "market_inputs": spec.shape in MARKET_SHAPES,
            "shapes": {w: list(s) for w, s in ph.REGISTERED_SHAPES.items()},
            "warmup_days": ph.WARMUP_DAYS,
            "holdout_days": ph.HOLDOUT_DAYS,
            "block_days": ph.BLOCK_DAYS,
            "budget": [ph.S1_COUNT, ph.TOP_K, ph.PROMOTE_RATE],
            "precheck_units": ph.PRECHECK_UNITS,
            "cost": ph.COST_ID,
            "harness_setup": ph.SETUP_NAME,
        },
        "validator_rule": VALIDATOR_RULE,
    }


def digest(spec: DefectSpec) -> str:
    body = json.dumps(settings(spec), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ---- reasons


def reason_bucket(reason: str, *, insufficient: bool) -> Bucket:
    """The bucket of one verdict reason, by the words `verdict.preconditions` / `verdict.decide` write
    (validator/verdict.py:186-198 and :235-264; `paired_harness.judge` keeps them as the row's `verdict.reasons`):
    every reason of an insufficient verdict is a precondition; "H0 SR<=0 ..." and "PSR ..." are the base test,
    "point estimate ... < c*SR_in" the shrink floor, "stress cost x..." a cost stress, "stress lag..." a lag stress."""
    if insufficient:
        return "precondition"
    if reason.startswith(("H0 SR<=0", "PSR ")):
        return "base"
    if reason.startswith("point estimate"):
        return "shrink_floor"
    if reason.startswith("stress cost"):
        return "cost_stress"
    if reason.startswith("stress lag"):
        return "lag_stress"
    return "other"


# ---- rows


def _arm_of(row: Mapping[str, object]) -> Mapping[str, object]:
    value = row.get(ARM_KEY)
    if not isinstance(value, Mapping):
        raise ValueError(f"{row.get('key')}: the arm is missing")
    return cast(Mapping[str, object], value)


def _verdict_of(arm: Mapping[str, object], key: object) -> Mapping[str, object]:
    value = arm.get("verdict")
    if not isinstance(value, Mapping):
        raise ValueError(f"{key}: a reached batch without a verdict")
    verdict = cast(Mapping[str, object], value)
    if not isinstance(verdict.get("passed"), bool) or not isinstance(verdict.get("reasons"), list):
        raise ValueError(f"{key}: the verdict has no passed / reasons")
    return verdict


def report_problems(rows: Sequence[Mapping[str, object]], spec: DefectSpec | None, settings_digest: str) -> list[str]:
    """Why these rows cannot be judged: no spec, trial rows, duplicated / missing / unexpected keys (decided from
    the registered key set, never from a row count), mixed provenance, another settings digest, a missing arm, a
    reached batch without a verdict."""
    if problems := registration_problems(spec):
        return problems
    s = cast(DefectSpec, spec)
    out: list[str] = []
    keys = [str(r.get("key")) for r in rows]
    want = registered_keys(s)
    if any(r.get("trial") is True for r in rows):
        out.append("trial rows are never judged")
    if dupes := sorted(k for k, n in Counter(keys).items() if n > 1):
        out.append(f"{len(dupes)} keys appear more than once, e.g. {dupes[0]}")
    if missing := sorted(want - set(keys)):
        out.append(f"{len(missing)} registered keys have no row yet, e.g. {missing[0]}")
    if extra := sorted(set(keys) - want):
        out.append(f"{len(extra)} keys are outside the registered design, e.g. {extra[0]}")
    for name in ("code_sha", "settings_digest", "registration_sha256"):
        if len({str(r.get(name)) for r in rows}) > 1:
            out.append(f"rows carry {len({str(r.get(name)) for r in rows})} different {name} values")
    if rows and {str(r.get("settings_digest")) for r in rows} != {settings_digest}:
        out.append("rows were not written under the registered settings digest")
    if armless := [str(r.get("key")) for r in rows if not isinstance(r.get(ARM_KEY), Mapping)]:
        out.append(f"{len(armless)} rows: the arm is missing, e.g. {armless[0]}")
    unjudged = [
        str(r.get("key"))
        for r in rows
        if isinstance(r.get(ARM_KEY), Mapping)
        and stage1_candidate(_arm_of(r), s)
        and not isinstance(_arm_of(r).get("verdict"), Mapping)
    ]
    if unjudged:
        out.append(f"{len(unjudged)} reached batches have no verdict, e.g. {unjudged[0]}")
    return out


# ---- the judgment


@dataclass(frozen=True, slots=True)
class DefectVerdict:
    batches: int
    reached: int  # stage-1 candidates of the spec's rule
    caught: int  # reached, verdict not passed
    missed: int  # reached, verdict passed
    reasons: dict[str, int]  # per bucket: caught batches with at least one reason in it
    sole: dict[str, int]  # per bucket: caught batches whose every reason is in it
    verdict: DefectVerdictWord


def defect_judgment(
    rows: Sequence[Mapping[str, object]], spec: DefectSpec | None, settings_digest: str, *, check: bool = True
) -> DefectVerdict:
    """The judgment of the rows. `check` refuses rows that are not the whole registered design (False: tests only)."""
    if problems := registration_problems(spec):
        raise ValueError("no judgment: " + "; ".join(problems))
    s = cast(DefectSpec, spec)
    if check and (problems := report_problems(rows, s, settings_digest)):
        raise ValueError("the rows cannot be judged: " + "; ".join(problems))
    reached = caught = missed = 0
    any_of: Counter[str] = Counter()
    sole: Counter[str] = Counter()
    for r in rows:
        arm = _arm_of(r)
        if not stage1_candidate(arm, s):
            continue
        reached += 1
        verdict = _verdict_of(arm, r.get("key"))
        if verdict.get("passed") is True:
            missed += 1
            continue
        caught += 1
        insufficient = verdict.get("insufficient") is True
        reasons = [str(x) for x in cast(list[object], verdict.get("reasons"))]
        buckets = {reason_bucket(x, insufficient=insufficient) for x in reasons} or {"other"}
        any_of.update(buckets)
        if len(buckets) == 1:
            sole.update(buckets)
    word: DefectVerdictWord = "미판정" if reached == 0 else "놓침" if missed else "잡음"
    return DefectVerdict(
        batches=len(rows),
        reached=reached,
        caught=caught,
        missed=missed,
        reasons={b: any_of[b] for b in BUCKETS},
        sole={b: sole[b] for b in BUCKETS},
        verdict=word,
    )
