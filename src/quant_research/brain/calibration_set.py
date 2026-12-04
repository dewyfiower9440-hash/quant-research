"""Calibration set: the funnel's standing self-measurement (metacognition, design v3.1 section 7 and principle 7).

A small bundle of harness conditions (planted alphas by type, strength z and role; null markets; deliberately
planted defects with the detection each must trigger) that is run whenever code, the search space, a rule or the
data changes. Its result is compared with the last accepted run: a drop in recovery, a rise in null false
candidates or a missed planted defect is a REGRESSION and stops autonomous registration (`decisions.may_register`
via `registration_flags`).

This module defines and judges; it does not run anything. The caller passes a `Runner` callback that executes one
batch of a case and returns a row shaped like the funnel power harness's state-file row
(`validator/funnel_power.row_of`: `cause`, `stages.candidate`, `validated`, `insufficient`, `lag_stress_failed`).
No measurement code is imported. Running the set is heavy work and waits for the V0'/V1 verdict.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

from quant_research.brain.power_statement import wilson_interval

ChangeKind = Literal["code", "space", "rule", "data"]
Expected = Literal["lag_stress_failed", "not_validated", "insufficient"]
CaseKind = Literal["planted", "null", "defect"]
# Same set as validator/funnel_power.FAILED_CAUSES (copied, not imported: that module pulls polars and optuna):
# the batch measured nothing. tests/brain/test_repo_alignment.py holds the copies to their originals.
FAILED_CAUSES: frozenset[str] = frozenset({"error", "data_missing", "infeasible"})
ALL_CHANGES: frozenset[ChangeKind] = frozenset({"code", "space", "rule", "data"})
# Copied (not imported) from strategy/templates.ALL_FAMILIES plus the harness's model cells
# (validator/funnel_power.MODEL_CELLS). A renamed family fails tests/brain/test_repo_alignment.py.
KNOWN_FAMILIES: frozenset[str] = frozenset(
    {
        "trend", "mean_reversion", "momentum", "funding_basis", "volatility",
        "xs_reversal", "funding_carry", "premium_basis", "low_vol", "liquidity", "breakout", "oi_positioning",
        "taker_flow", "spot_basis",
        "combo", "ridge",
    }
)  # fmt: skip


class CalibrationError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PlantedDefect:
    """A deliberately broken input the funnel must catch. The runner plants it; `expected` is the row field that
    shows the catch."""

    id: str
    description: str
    expected: Expected


@dataclass(frozen=True, slots=True)
class CalibrationCase:
    id: str
    alpha: str  # funnel_power alpha name: none / random / slow_reversion / cross
    z: float  # oracle z of the planted alpha (0 for the null)
    family: str
    role: str  # expressible / not_expressible / combo / ridge / null
    reps: int
    on: frozenset[ChangeKind]  # changes that require this case
    defect: PlantedDefect | None = None

    @property
    def kind(self) -> CaseKind:
        if self.defect is not None:
            return "defect"
        return "null" if self.alpha == "none" else "planted"


@dataclass(frozen=True, slots=True)
class CalibrationSet:
    version: str
    cases: tuple[CalibrationCase, ...]

    def __post_init__(self) -> None:
        ids = [c.id for c in self.cases]
        if len(set(ids)) != len(ids):
            raise CalibrationError(f"duplicate case ids in {self.version}")
        for c in self.cases:
            if c.reps < 1:
                raise CalibrationError(f"{c.id}: reps must be >= 1")
            if not c.on:
                raise CalibrationError(f"{c.id}: no change kind requires it")
            if c.kind == "planted" and c.z <= 0:
                raise CalibrationError(f"{c.id}: a planted alpha needs z > 0")


def unknown_families(cs: CalibrationSet, known: frozenset[str]) -> list[str]:
    """Case families the funnel does not know (a calibration case on a misspelled family would measure nothing)."""
    return sorted({c.family for c in cs.cases} - known)


def minimal_set(cs: CalibrationSet, change: ChangeKind) -> list[CalibrationCase]:
    """Cases to run for a change of this kind (the minimum set; a full run takes every case)."""
    return [c for c in cs.cases if change in c.on]


def budget(cases: Sequence[CalibrationCase], *, seconds_per_batch: float) -> tuple[int, float]:
    """(batches, hours) of one run of `cases` at a measured seconds-per-batch."""
    if seconds_per_batch <= 0:
        raise ValueError("seconds_per_batch must be positive")
    n = sum(c.reps for c in cases)
    return n, n * seconds_per_batch / 3600.0


@dataclass(frozen=True, slots=True)
class BatchOutcome:
    case_id: str
    rep: int
    failed: bool  # the batch measured nothing (FAILED_CAUSES)
    candidate: bool  # cause == "candidate": the batch reached the validator (see outcome_of)
    stage_candidate: bool  # stages.candidate of the row (cumulative; record only, not used to judge)
    validated: bool
    insufficient: bool
    lag_stress_failed: bool


def outcome_of(case_id: str, rep: int, row: Mapping[str, object]) -> BatchOutcome:
    """Parse one harness row at the boundary (a wrong shape raises, it is never read as a pass or a fail)."""
    cause = row.get("cause")
    stages = row.get("stages")
    validated = row.get("validated")
    if not isinstance(cause, str):
        raise CalibrationError(f"{case_id}#{rep}: row has no cause")
    if not isinstance(stages, dict):
        raise CalibrationError(f"{case_id}#{rep}: row has no stages")
    cand = cast(dict[str, object], stages).get("candidate")
    if not isinstance(cand, bool):
        raise CalibrationError(f"{case_id}#{rep}: stages.candidate is not a bool")
    if validated is not None and not isinstance(validated, bool):
        raise CalibrationError(f"{case_id}#{rep}: validated is neither bool nor None")
    flags: dict[str, bool] = {}
    for key in ("insufficient", "lag_stress_failed"):
        v = row.get(key, False)
        if not isinstance(v, bool):
            raise CalibrationError(f"{case_id}#{rep}: {key} is not a bool")
        flags[key] = v
    # Reached the validator = cause == "candidate": the harness runs the holdout verdict and fills `validated`,
    # `insufficient` and the lag-stress reasons only then (tools/measure_funnel_power.py:473-492, passed to
    # row_of at 503-515). `stages.candidate` is cumulative over earlier stages (validator/funnel_power.py:87-107)
    # and could in principle be False for such a batch; it is kept as `stage_candidate` for the record only.
    # Measured on the completed run funnel-power-2.jsonl (1,809 rows): 0 rows where the two disagree.
    return BatchOutcome(
        case_id=case_id,
        rep=rep,
        failed=cause in FAILED_CAUSES,
        candidate=cause == "candidate",
        stage_candidate=cand,
        validated=validated is True,
        insufficient=flags["insufficient"],
        lag_stress_failed=flags["lag_stress_failed"],
    )


Runner = Callable[[CalibrationCase, int], Mapping[str, object]]  # (case, rep) -> harness row


def run_set(cases: Sequence[CalibrationCase], runner: Runner) -> list[BatchOutcome]:
    return [outcome_of(c.id, rep, runner(c, rep)) for c in cases for rep in range(c.reps)]


def _detected(defect: PlantedDefect, o: BatchOutcome) -> bool:
    if defect.expected == "lag_stress_failed":
        return o.lag_stress_failed
    if defect.expected == "insufficient":
        return o.insufficient
    return not o.validated


@dataclass(frozen=True, slots=True)
class CaseSummary:
    case_id: str
    kind: CaseKind
    measured: int  # batches that measured something (defect cases: batches that became candidates)
    failed: int
    hits: int  # planted: validated; null: candidates (false); defect: detected
    # defect cases only: batches the funnel dropped before the validator. The harness fills `insufficient`,
    # `lag_stress_failed` and `validated` only for candidates (tools/measure_funnel_power.py:476-492), so these
    # batches say nothing about the defect: neither caught nor missed.
    not_reached: int = 0

    @property
    def rate(self) -> float | None:
        return self.hits / self.measured if self.measured else None


def summarize(cases: Sequence[CalibrationCase], outcomes: Sequence[BatchOutcome]) -> dict[str, CaseSummary]:
    by_case = {c.id: c for c in cases}
    unknown = {o.case_id for o in outcomes} - set(by_case)
    if unknown:
        raise CalibrationError(f"outcomes of unknown cases: {sorted(unknown)}")
    out: dict[str, CaseSummary] = {}
    for c in cases:
        os_ = [o for o in outcomes if o.case_id == c.id]
        ok = [o for o in os_ if not o.failed]
        if c.defect is not None:
            reached = [o for o in ok if o.candidate]
            hits = sum(1 for o in reached if _detected(c.defect, o))
            out[c.id] = CaseSummary(c.id, c.kind, len(reached), len(os_) - len(ok), hits, len(ok) - len(reached))
            continue
        is_null = c.kind == "null"  # null: false candidates; planted: validated
        hits = sum(1 for o in ok if (o.candidate if is_null else o.validated))
        out[c.id] = CaseSummary(c.id, c.kind, len(ok), len(os_) - len(ok), hits)
    return out


@dataclass(frozen=True, slots=True)
class Tolerance:
    """Pre-registered later (ADR after V1). No defaults."""

    max_recovery_drop: float  # planted: baseline rate - current rate above this is a regression...
    max_false_candidate_rise: float  # null: current rate - baseline rate above this is a regression...
    max_failed_share: float  # a case with more failed batches than this cannot be judged
    # defect: a case where fewer of the non-failed batches than this reached the validator tests nothing
    min_defect_candidate_share: float

    def __post_init__(self) -> None:
        # every field is a share in [0, 1]; e.g. a reach share above 1 would leave every defect case undetermined
        values = {
            "max_recovery_drop": self.max_recovery_drop,
            "max_false_candidate_rise": self.max_false_candidate_rise,
            "max_failed_share": self.max_failed_share,
            "min_defect_candidate_share": self.min_defect_candidate_share,
        }
        for name, v in values.items():
            if not 0.0 <= v <= 1.0:
                raise CalibrationError(f"Tolerance.{name} must be in [0, 1], got {v}")


Verdict = Literal["pass", "regression", "undetermined"]


@dataclass(frozen=True, slots=True)
class Finding:
    case_id: str
    verdict: Verdict
    detail: str


@dataclass(frozen=True, slots=True)
class RegressionReport:
    verdict: Verdict
    findings: tuple[Finding, ...]
    false_candidates_rising: bool
    defect_detection: float | None  # detected / measured over all defect cases (section 18: 100 %)
    undetermined_share: float  # cases that could not be judged / cases judged
    notes: tuple[str, ...] = field(default=())


def detect_regression(
    baseline: Mapping[str, CaseSummary], current: Mapping[str, CaseSummary], tol: Tolerance
) -> RegressionReport:
    """Compare a run with the last accepted run, case by case.

    - failed share above `max_failed_share`, or the case missing from either run: undetermined (never a pass);
    - planted: regression when the rate drops by more than `max_recovery_drop` AND the drop is outside noise
      (the current Wilson upper bound is below the baseline rate);
    - null: regression when the false-candidate rate rises by more than `max_false_candidate_rise` AND the
      current Wilson lower bound is above the baseline rate (this also raises `false_candidates_rising`);
    - defect: only batches that became candidates are judged, and every one of them must detect its defect
      (one miss is a regression); when fewer than `min_defect_candidate_share` of the non-failed batches became
      candidates the case is undetermined (the defect never reached the validator, so it tested nothing).
    The run's verdict is `regression` if any case regressed, else `undetermined` if any case was, else `pass`."""
    findings: list[Finding] = []
    rising = False
    det_hits = det_n = 0
    for cid in sorted(set(baseline) | set(current)):
        b, c = baseline.get(cid), current.get(cid)
        if b is None or c is None:
            findings.append(Finding(cid, "undetermined", "case missing from the baseline or the current run"))
            continue
        total = c.measured + c.failed + c.not_reached
        if total and c.failed / total > tol.max_failed_share:
            findings.append(Finding(cid, "undetermined", f"{c.failed}/{total} batches failed"))
            continue
        ran = c.measured + c.not_reached
        if c.kind == "defect" and (ran == 0 or c.measured / ran < tol.min_defect_candidate_share):
            findings.append(Finding(cid, "undetermined", f"only {c.measured}/{ran} batches reached the validator"))
            continue
        if c.measured == 0:
            findings.append(Finding(cid, "undetermined", "no measured batch"))
            continue
        iv = wilson_interval(c.hits, c.measured)
        cur, base = c.rate, b.rate
        if iv is None or cur is None:
            findings.append(Finding(cid, "undetermined", "no measured batch"))
            continue
        if c.kind == "defect":
            det_hits += c.hits
            det_n += c.measured
            if c.hits < c.measured:
                findings.append(Finding(cid, "regression", f"planted defect caught {c.hits}/{c.measured}"))
            else:
                findings.append(Finding(cid, "pass", f"planted defect caught {c.hits}/{c.measured}"))
            continue
        if base is None:
            findings.append(Finding(cid, "undetermined", "baseline measured nothing"))
            continue
        if c.kind == "planted" and base - cur > tol.max_recovery_drop and iv[1] < base:
            findings.append(Finding(cid, "regression", f"recovery {base:.2f} -> {cur:.2f} (upper {iv[1]:.2f})"))
        elif c.kind == "null" and cur - base > tol.max_false_candidate_rise and iv[0] > base:
            rising = True
            findings.append(Finding(cid, "regression", f"false candidates {base:.2f} -> {cur:.2f} (lower {iv[0]:.2f})"))
        else:
            findings.append(Finding(cid, "pass", f"{base:.2f} -> {cur:.2f}"))
    verdicts = {f.verdict for f in findings}
    verdict: Verdict = "regression" if "regression" in verdicts else ("undetermined" if verdicts - {"pass"} else "pass")
    if not findings:
        verdict = "undetermined"
    und = sum(1 for f in findings if f.verdict == "undetermined")
    return RegressionReport(
        verdict=verdict,
        findings=tuple(findings),
        false_candidates_rising=rising,
        defect_detection=det_hits / det_n if det_n else None,
        undetermined_share=und / len(findings) if findings else 1.0,
    )


def registration_flags(report: RegressionReport) -> tuple[bool, bool]:
    """(calibration_ok, false_candidates_rising) for `decisions.RegistrationState`: only a clean pass counts."""
    return report.verdict == "pass", report.false_candidates_rising


def _case(
    cid: str, alpha: str, z: float, family: str, role: str, reps: int, on: frozenset[ChangeKind],
    defect: PlantedDefect | None = None,
) -> CalibrationCase:  # fmt: skip
    return CalibrationCase(cid, alpha, z, family, role, reps, on, defect)


_CODE_RULE: frozenset[ChangeKind] = frozenset({"code", "rule"})
# Proposal (B1, 2026-12-01), not registered. Families are the real registry names: funnel_power.PAIRS maps
# slow_reversion -> (mean_reversion, momentum) and cross -> (low_vol, momentum), and conditions()
# (funnel_power.py:66-74) runs the FIRST one as the expressible cell; both are in templates.ALL_FAMILIES and
# space.SPACES (space.py:175, 191).
# 8 reps keeps one run at 52 batches. The defect cases need runner support (planting).
PROPOSED_SET = CalibrationSet(
    version="cs-0-proposal",
    cases=(
        _case("slow_rev-z6", "slow_reversion", 6.0, "mean_reversion", "expressible", 8, ALL_CHANGES),
        _case("cross-z6", "cross", 6.0, "low_vol", "expressible", 8, ALL_CHANGES),
        _case("slow_rev-z4", "slow_reversion", 4.0, "mean_reversion", "expressible", 8, ALL_CHANGES),
        _case("null-mean_reversion", "none", 0.0, "mean_reversion", "null", 8, ALL_CHANGES),
        _case("null-low_vol", "none", 0.0, "low_vol", "null", 8, ALL_CHANGES),
        _case(
            "defect-lookahead", "none", 0.0, "momentum", "null", 4, _CODE_RULE,  # T1 review: reads WITH the leak
            PlantedDefect("lookahead", "signal reads the next bar's return (one-bar leak)", "lag_stress_failed"),
        ),
        _case(
            "defect-overfit", "none", 0.0, "mean_reversion", "null", 4, _CODE_RULE,
            PlantedDefect("overfit", "null market with an in-sample-only spike the holdout lacks", "not_validated"),
        ),
        _case(
            "defect-short-holdout", "cross", 6.0, "low_vol", "expressible", 4, frozenset({"code", "rule", "data"}),
            PlantedDefect("short_holdout", "holdout cut below the ADR-042 minimum length", "insufficient"),
        ),
    ),
)  # fmt: skip

_LOOKAHEAD = PlantedDefect("lookahead", "signal reads the next bar's return (one-bar leak)", "lag_stress_failed")
_OVERFIT = PlantedDefect("overfit", "null market with an in-sample-only spike the holdout lacks", "not_validated")
_SHORT = PlantedDefect("short_holdout", "holdout cut below the ADR-042 minimum length", "insufficient")
# T1 design §F.3 (M2, B1's first run): the precise set the ECE verdict reads (v3.1 §7). 344 batches: the two
# planted alphas at z 6 / 4 / 3 / 2 (30 reps each, z 2 and 3 added for the calibration curve), the two null
# families (40 each) and the three defects (8 each). Registered with the M1 ADR before M2 runs.
PRECISE_SET = CalibrationSet(
    version="cs-1-precise",
    cases=(
        *(
            _case(f"{alpha}-z{z:g}", alpha, z, family, "expressible", 30, ALL_CHANGES)
            for alpha, family in (("slow_reversion", "mean_reversion"), ("cross", "low_vol"))
            for z in (6.0, 4.0, 3.0, 2.0)
        ),
        _case("null-mean_reversion", "none", 0.0, "mean_reversion", "null", 40, ALL_CHANGES),
        _case("null-low_vol", "none", 0.0, "low_vol", "null", 40, ALL_CHANGES),
        _case("defect-lookahead", "none", 0.0, "momentum", "null", 8, _CODE_RULE, _LOOKAHEAD),
        _case("defect-overfit", "none", 0.0, "mean_reversion", "null", 8, _CODE_RULE, _OVERFIT),
        _case(
            "defect-short-holdout", "cross", 6.0, "low_vol", "expressible", 8, frozenset({"code", "rule", "data"}),
            _SHORT,
        ),
    ),
)  # fmt: skip
