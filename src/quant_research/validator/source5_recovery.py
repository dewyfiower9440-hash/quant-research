"""Source 5 (the stablecoin supply, ADR-084 decision 3; powerplan P4b-2): the harness recovery floor a new source must
clear before it counts as "testable" (ADR-084 decision 1, ability floor "finding"). The registered design and its
judgments (pure, no I/O); `tools/measure_source5.py` runs it.

Markets (harness v2.1 with the market-level supply, `paired_harness.Harness(market_inputs=True)`): signal markets
plant the `stable_beta` shape (`null_pipeline`: sign of the supply's z-scored change x rank of the beta to the
equal-weight market) at the strengths the measurement's own setup fits to an oracle z of 4 and 6 over the holdout days
(`null_pipeline.calibrate_plant`); null markets plant nothing (neutral and bootstrap). Every batch is ONE campaign
batch of the spec's arm on the cell `stable_beta@1d|top100|w2` (`paired_harness.run_arm`), one market a batch.

Counts and seeds (ADR-084 decision 3): z4 129 batches and z6 64 batches on seed 79; null neutral 888 on seed 79 and
null bootstrap 888 on seed 80 (sub-seeds `paired_harness.seed_of`; the two groups on 79 draw different sub-seeds).

Judgments (only z4 decides; z6 is reported):
  (a) z4 recovery / the same-bar oracle's pass rate >= 0.12 (point estimate, exact fractions). A recovery is a final
      pass: a stage-1 candidate of the spec's rule whose C4 verdict passed. The oracle of a market is the planted
      shape's oracle (`stable_oracle_tail`) on the days the arm pools, over that arm's stage-1 bar, then the
      validator's significance part on the synthetic holdout (`funnel_power.oracle_stage`).
  (b) the Wilson 95 % lower bound of the z4 absolute recovery (recovered / batches) > 0.01.
  (c) the z4 oracle pass rate >= 0.30.
  null gate: per null, stage-1 false candidates <= 3 of 888 and final passes <= 1.
  "testable source" only when (a), (b), (c) and both nulls' gates hold.

The arm (the adopted funnel rule) is fixed after E1 / E2 (ADR-083): `Source5Spec`, stage-1 rule "r0" or E2's
"m_rho" with its rho_bar. `SPEC` is fixed (task s5spec: the rule in force, R0). REGISTERED (task s5reg, 2026-12-25):
the tool pins the registration document `REGISTRATION_DOC` and the measurement's own setup file, and registered calls
run only in the fixed work tree at the registration commit. Nothing here changes any more."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal, cast, get_args

import numpy as np

from quant_research.validator import null_pipeline as npl
from quant_research.validator import paired_harness as ph
from quant_research.validator.e2_effective_n import VALIDATOR_RULE, m_rho_candidate, rho_problem
from quant_research.validator.funnel_power import STRENGTH_ZERO_DRAWS
from quant_research.validator.null_pipeline import F64, PlantInputs, plant_oracle_pnl
from quant_research.validator.paired_harness import ArmSpec, arm_family_problem

NullName = Literal["neutral", "bootstrap"]
Condition = Literal["z4", "z6"]
Stage1 = Literal["r0", "m_rho"]

ADR = "ADR-084 decision 3 (source 5) with decision 1 (the finding floor); run rules: ADR-083 common block"
REGISTRATION_DOC = "docs/measurements/2026-12-25-source5-registration.md"  # outside the digest (`settings`)
STATE_DIR = "source5-recovery"
SETUP_NAME = "source5-recovery.setup.json"  # the fitted plant strengths; the harness setup is read only
ARM_KEY = "arm"
FAMILY = "stable_beta"
SHAPE: npl.PlantShape = "stable_beta"
CONDITIONS: tuple[Condition, ...] = ("z4", "z6")
NULLS: tuple[NullName, ...] = ("neutral", "bootstrap")
SIGNAL_BATCHES: dict[str, int] = {"z4": 129, "z6": 64}
Z_OF: dict[str, float] = {"z4": 4.0, "z6": 6.0}
NULL_BATCHES = 888
# ADR-084 decision 3: the signal markets and the neutral null on 79, the bootstrap null on 80
SEEDS: dict[str, int] = {"signal": 79, "neutral": 79, "bootstrap": 80}
JUDGED: Condition = "z4"
FINDING_FLOOR = Fraction(12, 100)  # (a)
WILSON_FLOOR = 0.01  # (b): the lower bound must be ABOVE it
ORACLE_FLOOR = Fraction(30, 100)  # (c)
NULL_MAX_CANDIDATES = 3
NULL_MAX_PASS = 1
M_RHO_FLAG = "m_rho"  # a batch's flag under stage1 "m_rho": a stage-1 candidate at E2's rho_bar


# ---- the spec


@dataclass(frozen=True, slots=True)
class Source5Spec:
    """The registered arm of the measurement: the funnel rule adopted after E1 / E2 (`arm`) and the stage-1 rule
    ("r0", or "m_rho" with E2's registered `rho_bar`)."""

    arm: ArmSpec
    stage1: Stage1 = "r0"
    rho_bar: float | None = None

    def __post_init__(self) -> None:
        if (problem := arm_family_problem(self.arm, FAMILY)) is not None:
            raise ValueError(problem)
        if self.arm.prefixed or self.arm.cross_defect is not None:
            raise ValueError(f"arm {self.arm.name}: source 5 runs its own cell, no bundle and no defect")
        if self.stage1 not in get_args(Stage1):
            raise ValueError(f"stage1 must be 'r0' or 'm_rho', got {self.stage1!r}")
        if self.stage1 == "r0":
            if self.rho_bar is not None:
                raise ValueError(f"rho_bar belongs to stage1 'm_rho'; R0 has none, got {self.rho_bar!r}")
            return
        given = cast(object, self.rho_bar)  # boundary: a caller's literal
        if given is None or isinstance(given, bool) or not isinstance(given, int | float):
            raise ValueError(f"stage1 'm_rho' needs E2's registered rho_bar as a number, got {self.rho_bar!r}")
        if (problem := rho_problem(float(given))) is not None:
            raise ValueError(problem)


# the spec (task s5spec, 2026-12-25; "ADR-084 보강: ⑤ 사양 고정"): the rule in force. E1 (no), E2 (undetermined) and
# E7 (no arm adopted) left nothing else to choose: funnel + residual selection + calibrated cost, stage 1 R0, raw N.
# The arm's name is NOT in the digest (`ArmSpec.settings()` leaves it out; it is a row label): the digest follows the
# arm's values, the stage-1 rule and the design constants. None would mean "no spec": no call starts
SPEC: Source5Spec | None = Source5Spec(ArmSpec("current", "funnel", "residual", "calibrated"))


def registration_problems(spec: Source5Spec | None) -> list[str]:
    if spec is None:
        return ["SPEC is not set: the arm (the funnel rule adopted after E1 / E2) is fixed at registration"]
    return []


def oracle_rho(spec: Source5Spec) -> float:
    return 0.0 if spec.stage1 == "r0" else float(cast(float, spec.rho_bar))


def stage1_candidate(arm: Mapping[str, object], spec: Source5Spec) -> bool:
    """A stage-1 candidate of the spec's rule: the R0 flag, or E2's M-rho rule read from the row."""
    if spec.stage1 == "r0":
        return arm.get("r0") is True
    return m_rho_candidate(arm, oracle_rho(spec))


def final_pass(arm: Mapping[str, object], spec: Source5Spec) -> bool:
    verdict = arm.get("verdict")
    passed = isinstance(verdict, Mapping) and cast(Mapping[str, object], verdict).get("passed") is True
    return stage1_candidate(arm, spec) and passed


# ---- keys


def signal_key(condition: str, k: int) -> str:
    return f"signal|{condition}|{k}"


def null_key(kind: str, k: int) -> str:
    return f"null|{kind}|{k}"


def registered_keys() -> frozenset[str]:
    keys = {signal_key(c, k) for c in CONDITIONS for k in range(SIGNAL_BATCHES[c])}
    keys |= {null_key(kind, k) for kind in NULLS for k in range(NULL_BATCHES)}
    return frozenset(keys)


# ---- settings and digest


def plant_constants() -> dict[str, object]:
    return {
        "shape": SHAPE,
        "delta_bars": npl.STABLE_DELTA_BARS,
        "z_bars": npl.STABLE_Z_BARS,
        "beta_bars": npl.STABLE_BETA_BARS,
        "warmup": npl.PLANT_WARMUP[SHAPE],
        "regime_days": list(npl.STABLE_REGIME_DAYS),
        "drift": npl.STABLE_DRIFT,
        "noise": npl.STABLE_NOISE,
        "start": npl.STABLE_START,
        "strength_fit": [npl.PLANT_STRENGTH_START, npl.PLANT_STRENGTH_LIMIT],
        "winsor": npl.WINSOR,
    }


def settings(spec: Source5Spec) -> dict[str, object]:
    """What the measurement is run and judged by, hashed by `digest` (changing one needs a new registration)."""
    return {
        "adr": ADR,
        "family": FAMILY,
        "cell": f"{FAMILY}@1d|top100|{ph.OWN_WINDOW}",
        "arm": spec.arm.settings(),
        "stage1": {"rule": spec.stage1, "rho_bar": spec.rho_bar},
        "conditions": {c: {"z": Z_OF[c], "batches": SIGNAL_BATCHES[c]} for c in CONDITIONS},
        "nulls": {k: NULL_BATCHES for k in NULLS},
        "seeds": dict(sorted(SEEDS.items())),
        "judged": JUDGED,
        "judgment": {
            "finding_floor": f"{FINDING_FLOOR.numerator}/{FINDING_FLOOR.denominator}",
            "wilson_floor": f"> {WILSON_FLOOR}",
            "oracle_floor": f"{ORACLE_FLOOR.numerator}/{ORACLE_FLOOR.denominator}",
            "null_max_candidates": NULL_MAX_CANDIDATES,
            "null_max_pass": NULL_MAX_PASS,
        },
        "planting": plant_constants(),
        "harness": {
            "version": "v2.1",
            "market_inputs": True,
            "shapes": {w: list(s) for w, s in ph.REGISTERED_SHAPES.items()},
            "warmup_days": ph.WARMUP_DAYS,
            "holdout_days": ph.HOLDOUT_DAYS,
            "block_days": ph.BLOCK_DAYS,
            "budget": [ph.S1_COUNT, ph.TOP_K, ph.PROMOTE_RATE],
            "precheck_units": ph.PRECHECK_UNITS,
            "cost": ph.COST_ID,
            "harness_setup": ph.SETUP_NAME,
            "setup": SETUP_NAME,
        },
        "validator_rule": VALIDATOR_RULE,
        "oracle": (
            "the stable_beta oracle on the confirmation days the arm pools (own, then the other window's; C1: its"
            " evaluation span) over the arm's stage-1 bar, then the validator's significance part on the holdout"
        ),
    }


def digest(spec: Source5Spec) -> str:
    body = json.dumps(settings(spec), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ---- the setup's fit check


def _mapping(raw: object) -> Mapping[str, object]:
    empty: dict[str, object] = {}
    return cast(Mapping[str, object], raw) if isinstance(raw, Mapping) else empty


def setup_fit_problems(setup: Mapping[str, object]) -> list[str]:
    """Why the measurement's setup file may not be used, or [] (task s5reg; the criteria task s5spec fixed before
    its trial, no new number): every condition's strength a finite positive float and z6's above z4's, and the
    strength-0 check that of the harness v2.1 (ADR-071 addendum 4: `STRENGTH_ZERO_DRAWS` draws, the 99 % interval
    of the oracle's mean z inside +-0.2). A missing or unreadable value is a problem, never a pass. Not a setting:
    it is a start check on existing harness constants, so `digest` does not move.
    Why: the tool only recorded these values, and a registered fit that went wrong would still have been measured
    (E7's first trial setup was noticed late)."""
    problems: list[str] = []
    found = _mapping(setup.get("strengths"))
    strengths: dict[str, float] = {}
    for c in CONDITIONS:
        v = found.get(c)
        if isinstance(v, float) and math.isfinite(v) and v > 0:
            strengths[c] = v
        else:
            problems.append(f"the strength of {c} is missing or not a finite positive number")
    if len(strengths) == len(CONDITIONS) and not strengths["z6"] > strengths["z4"]:
        problems.append(f"the strength of z6 ({strengths['z6']:g}) is not above that of z4 ({strengths['z4']:g})")
    zero = _mapping(setup.get("zero"))
    draws, mean, se = zero.get("draws"), zero.get("mean"), zero.get("se")
    if type(draws) is not int or draws != STRENGTH_ZERO_DRAWS:
        problems.append(f"the strength-0 check is not of {STRENGTH_ZERO_DRAWS} draws (ADR-071 addendum 4)")
    elif not (isinstance(mean, float) and isinstance(se, float) and npl.strength_zero_valid(mean, se)):
        problems.append("the strength-0 check failed (ADR-071 addendum 4: the 99 % interval inside +-0.2)")
    return problems


# ---- the oracle


def stable_oracle_tail(closes: F64, stable: F64, days: int) -> F64:
    """The stable_beta oracle's daily pnl on the live bars of the last `days` decisions of a synthetic panel's close
    matrix (as `funnel_power.oracle_tail`). `stable` is the market's supply per grid point (`null_stable_supply`,
    as many rows as `closes`). The panel's close-to-close row r is the generator's bar r + 2 (measured: the close at
    decision j has gen bar j + 1 in it), whose tilt reads the supply rows <= r + 1: the oracle reads `stable[2:]`.
    That is also what the panel shows: decision j sees supply row j + 1 and trades the generator's bar j + 2."""
    if stable.shape != (closes.shape[0],):
        raise ValueError(f"the supply has shape {stable.shape}, the closes {closes.shape[0]} rows")
    rets = np.nan_to_num(np.diff(np.log(closes), axis=0), nan=0.0)
    live = np.flatnonzero(np.any(rets != 0.0, axis=1))
    if live.shape[0] == 0:
        return np.zeros(0, dtype=np.float64)
    last = int(live[-1]) + 1
    dead = rets.shape[0] - last
    # padded at the end: the padded rows are never read (a tilt reads rows < last only)
    seen = np.concatenate([stable[2:], np.full(2, stable[-1])])[: last + 1]
    empty = np.zeros((0, 0))
    pnl = plant_oracle_pnl(SHAPE, rets[:last], inputs=PlantInputs(empty, empty, seen))
    keep = days - dead
    return np.asarray(pnl[-keep:] if keep > 0 else pnl[:0], dtype=np.float64)


# ---- rows


def _arm_of(row: Mapping[str, object]) -> Mapping[str, object]:
    value = row.get(ARM_KEY)
    if not isinstance(value, Mapping):
        raise ValueError(f"{row.get('key')}: the arm is missing")
    return cast(Mapping[str, object], value)


def report_problems(rows: Sequence[Mapping[str, object]], spec: Source5Spec | None, settings_digest: str) -> list[str]:
    """Why these rows cannot be judged: no spec, trial rows, duplicated / missing / unexpected keys (decided from
    the registered key set, never from a row count), mixed provenance, another settings digest, a missing arm, a
    stage-1 candidate without a verdict, a signal row without its oracle."""
    if problems := registration_problems(spec):
        return problems
    s = cast(Source5Spec, spec)
    out: list[str] = []
    keys = [str(r.get("key")) for r in rows]
    want = registered_keys()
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
    armless = [str(r.get("key")) for r in rows if not isinstance(r.get(ARM_KEY), Mapping)]
    if armless:
        out.append(f"{len(armless)} rows: the arm is missing, e.g. {armless[0]}")
    unjudged = [
        str(r.get("key"))
        for r in rows
        if isinstance(r.get(ARM_KEY), Mapping)
        and stage1_candidate(_arm_of(r), s)
        and not isinstance(_arm_of(r).get("verdict"), Mapping)
    ]
    if unjudged:
        out.append(f"{len(unjudged)} candidates have no verdict, e.g. {unjudged[0]}")
    signal = [r for r in rows if str(r.get("key", "")).startswith("signal|")]
    if no_oracle := [str(r.get("key")) for r in signal if not isinstance(r.get("oracle_pass"), bool)]:
        out.append(f"{len(no_oracle)} signal rows have no oracle result, e.g. {no_oracle[0]}")
    return out


def _rows_with(rows: Sequence[Mapping[str, object]], prefix: str) -> list[Mapping[str, object]]:
    return [r for r in rows if str(r.get("key", "")).startswith(prefix)]


# ---- the judgments (exact on the counts)


def finding_ok(recovered: int, batches: int, oracle_hits: int, oracle_markets: int) -> bool:
    """(a): (recovered / batches) / (oracle hits / markets) >= 0.12; no oracle pass = not met."""
    if batches < 1 or oracle_markets < 1 or oracle_hits < 1:
        return False
    return Fraction(recovered, batches) / Fraction(oracle_hits, oracle_markets) >= FINDING_FLOOR


def wilson_lower(recovered: int, batches: int) -> float:
    if batches < 1:
        return math.nan
    return npl.wilson(recovered / batches, batches)[0]


def wilson_ok(lower: float) -> bool:
    """(b): the lower bound is above 0.01 (equal is not enough; NaN is not met)."""
    return math.isfinite(lower) and lower > WILSON_FLOOR


def oracle_ok(oracle_hits: int, oracle_markets: int) -> bool:
    """(c): the oracle passes on >= 30 % of the z4 markets."""
    return oracle_markets >= 1 and Fraction(oracle_hits, oracle_markets) >= ORACLE_FLOOR


def null_ok(candidates: int, passes: int) -> bool:
    return candidates <= NULL_MAX_CANDIDATES and passes <= NULL_MAX_PASS


@dataclass(frozen=True, slots=True)
class Recovery:
    condition: str
    batches: int
    recovered: int  # final passes
    oracle_markets: int
    oracle_hits: int
    ratio: Fraction | None  # recovery / oracle pass rate; None without an oracle pass
    lower: float  # Wilson 95 % lower bound of recovered / batches
    oracle_rate: Fraction | None


@dataclass(frozen=True, slots=True)
class NullCount:
    batches: int
    candidates: int
    passes: int
    passed: bool


@dataclass(frozen=True, slots=True)
class Source5Verdict:
    z4: Recovery
    z6: Recovery  # reported, never judged
    gate_a: bool
    gate_b: bool
    gate_c: bool
    nulls: dict[str, NullCount]
    testable: bool


def recovery(rows: Sequence[Mapping[str, object]], spec: Source5Spec, condition: str) -> Recovery:
    part = _rows_with(rows, f"signal|{condition}|")
    recovered = sum(final_pass(_arm_of(r), spec) for r in part)
    oracle = [r.get("oracle_pass") for r in part if isinstance(r.get("oracle_pass"), bool)]
    hits = sum(v is True for v in oracle)
    rate = Fraction(hits, len(oracle)) if oracle else None
    ratio = Fraction(recovered, len(part)) / rate if part and rate else None
    return Recovery(condition, len(part), recovered, len(oracle), hits, ratio, wilson_lower(recovered, len(part)), rate)


def null_count(rows: Sequence[Mapping[str, object]], spec: Source5Spec, kind: str) -> NullCount:
    part = [_arm_of(r) for r in _rows_with(rows, f"null|{kind}|")]
    cands = sum(stage1_candidate(a, spec) for a in part)
    passes = sum(final_pass(a, spec) for a in part)
    return NullCount(len(part), cands, passes, null_ok(cands, passes))


def judgment(
    rows: Sequence[Mapping[str, object]], spec: Source5Spec | None, settings_digest: str, *, check: bool = True
) -> Source5Verdict:
    """(a), (b), (c) on z4 and the null gate of both nulls. `check` refuses rows that are not the whole registered
    design (False: tests only)."""
    if problems := registration_problems(spec):
        raise ValueError("no judgment: " + "; ".join(problems))
    s = cast(Source5Spec, spec)
    if check and (problems := report_problems(rows, s, settings_digest)):
        raise ValueError("the rows cannot be judged: " + "; ".join(problems))
    z4, z6 = recovery(rows, s, "z4"), recovery(rows, s, "z6")
    a = finding_ok(z4.recovered, z4.batches, z4.oracle_hits, z4.oracle_markets)
    b = wilson_ok(z4.lower)
    c = oracle_ok(z4.oracle_hits, z4.oracle_markets)
    nulls = {k: null_count(rows, s, k) for k in NULLS}
    return Source5Verdict(z4, z6, a, b, c, nulls, a and b and c and all(n.passed for n in nulls.values()))
