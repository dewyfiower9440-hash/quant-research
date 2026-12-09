"""Fine-grained failure types of a search batch (self-review, design v3.1 section 8; v2.6 draft section 5.10). Pure.

The campaign gives every batch exactly one coarse cause (`search.campaign.CauseCode`) and the Director memory has
eight cause codes of its own (`research.memory.CauseCode`). Diagnoses A/B (2026-11-27) showed that one coarse cause
can hide different failures, e.g. `below_bar` holds both "the pool had a spec above the bar but a weaker one was
chosen" (selection loss) and "nothing in the pool reached the bar" (weak signal). This module splits a batch into
fine types, each with its evidence, from the numbers a batch already leaves plus optional extra evidence
(pool re-evaluation, residual SR, validator reasons, capacity). It never changes the coarse cause or any rule.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

FineType = Literal[
    "error",
    "infeasible",
    "data_missing",
    "no_signal",
    "low_exposure",
    "cost_dominated",
    "unstable",
    "window_dependent",
    "no_cross_run",
    "selection_loss",
    "weak_signal",
    "cell_duplicate",
    "direction_dependent",
    "capacity",
    "validator_significance",
    "validator_tail",
    "validator_shrinkage",
    "validator_cost_stress",
    "validator_lag_stress",
    "validator_low_exposure",
    "validator_too_few_entries",
    "validated",
    "weak_ingredient",
    "ingredient_no_data",
    "combo_weak_ingredient",
    "combo_correlated",
    "combo_diluted",
]

FINE_TYPES: tuple[FineType, ...] = (
    "error",
    "infeasible",
    "data_missing",
    "no_signal",
    "low_exposure",
    "cost_dominated",
    "unstable",
    "window_dependent",
    "no_cross_run",
    "selection_loss",
    "weak_signal",
    "cell_duplicate",
    "direction_dependent",
    "capacity",
    "validator_significance",
    "validator_tail",
    "validator_shrinkage",
    "validator_cost_stress",
    "validator_lag_stress",
    "validator_low_exposure",
    "validator_too_few_entries",
    "validated",
    "weak_ingredient",
    "ingredient_no_data",
    "combo_weak_ingredient",
    "combo_correlated",
    "combo_diluted",
)

# fine type -> (campaign cause it refines, Director memory cause code it corresponds to)
MAPPING: dict[FineType, tuple[str, str]] = {
    "error": ("error", "-"),
    "infeasible": ("infeasible", "infeasible"),
    "data_missing": ("data_missing", "missing_data"),
    "no_signal": ("no_signal", "weak_signal"),
    "low_exposure": ("sparse", "weak_signal"),
    "cost_dominated": ("cost_dominated", "cost_erosion"),
    "unstable": ("unstable", "overfit"),
    "window_dependent": ("below_bar", "regime_dependent"),
    "no_cross_run": ("below_bar", "-"),
    "selection_loss": ("below_bar", "-"),
    "weak_signal": ("below_bar", "weak_signal"),
    "cell_duplicate": ("below_bar", "-"),
    "direction_dependent": ("any", "regime_dependent"),
    "capacity": ("any", "capacity"),
    "validator_significance": ("candidate", "weak_signal"),
    "validator_tail": ("candidate", "regime_dependent"),
    "validator_shrinkage": ("candidate", "overfit"),
    "validator_cost_stress": ("candidate", "cost_erosion"),
    "validator_lag_stress": ("candidate", "weak_signal"),
    "validator_low_exposure": ("candidate", "weak_signal"),
    "validator_too_few_entries": ("candidate", "weak_signal"),
    "validated": ("candidate", "-"),
    # ADR-073 decision 6 (T5 pre-check): not refinements of a campaign batch cause, so "any"
    "weak_ingredient": ("any", "weak_signal"),
    # t5fix1: an ingredient (or a neighbour) whose panel misses an input under the campaigns' input rule
    "ingredient_no_data": ("data_missing", "missing_data"),
    "combo_weak_ingredient": ("any", "weak_signal"),
    "combo_correlated": ("any", "-"),
    "combo_diluted": ("any", "-"),
}

# validator reason prefixes (validator/verdict.py wording) -> fine type
_VALIDATOR_REASONS: tuple[tuple[str, FineType], ...] = (
    ("H0 SR<=0", "validator_significance"),
    ("PSR", "validator_tail"),
    ("point estimate", "validator_shrinkage"),
    ("stress cost", "validator_cost_stress"),
    ("stress lag", "validator_lag_stress"),
    ("mean gross exposure", "validator_low_exposure"),
    ("entries", "validator_too_few_entries"),
)


@dataclass(frozen=True, slots=True)
class PoolEvidence:
    """Optional re-evaluation of the batch's S1 pool on the confirmation splits (replay tool)."""

    pool_best_pooled_sr: float | None  # best pooled confirmation SR among S3-eligible pool points
    chosen_pooled_sr: float | None  # pooled confirmation SR of the spec the funnel chose
    points: int  # how many pool points were re-evaluated


@dataclass(frozen=True, slots=True)
class ExtraEvidence:
    pool: PoolEvidence | None = None
    residual_sr: float | None = None  # ADR-057 market-neutral SR of the chosen spec (daily)
    raw_sr: float | None = None  # its ordinary SR on the same returns (daily)
    capacity_ok: bool | None = None  # False: the spec's size exceeds the registered participation limit
    validator_reasons: Sequence[str] = ()
    validated: bool | None = None


@dataclass(frozen=True, slots=True)
class Finding:
    fine: FineType
    detail: str
    evidence: Mapping[str, object] = field(default_factory=lambda: dict[str, object]())


def _num(summary: Mapping[str, object], key: str) -> float | None:
    v = summary.get(key)
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def classify_batch(
    cause: str,
    summary: Mapping[str, object],
    extra: ExtraEvidence | None = None,
    *,
    direction_share_min: float,
) -> list[Finding]:
    """Fine types of one batch, primary first. `cause` is the campaign's coarse cause, `summary` the batch summary
    JSON (`search.campaign._summary_json`). `direction_share_min`: when raw SR > 0 and residual / raw is below this,
    the batch is also typed `direction_dependent` (the share is a pre-registered argument, no default)."""
    ex = extra or ExtraEvidence()
    out: list[Finding] = []
    best = _num(summary, "best_sr_net")
    s3 = _num(summary, "s3_sr")
    cross = _num(summary, "cross_sr")
    pooled = _num(summary, "pooled_sr")
    bar = _num(summary, "pooled_threshold") or 0.0
    match cause:
        case "error":
            out.append(Finding("error", str(summary.get("error", ""))[:200]))
        case "infeasible":
            out.append(Finding("infeasible", "the cell's space has no executable point"))
        case "data_missing":
            out.append(Finding("data_missing", "needed datasets had no rows", {"missing": summary.get("data_missing")}))
        case "no_signal":
            out.append(Finding("no_signal", "no finite S1 score or no S2 run / negative before costs"))
        case "sparse" if summary.get("diluted") is True:  # ADR-079 decision 2 (an F1b combination)
            out.append(
                Finding(
                    "combo_diluted",
                    "the F1b combination was out of the market on most confirmation days",
                    {"off_share": _num(summary, "combo_off_share"), "members": summary.get("f1b_members")},
                )
            )
        case "sparse":
            out.append(
                Finding(
                    "low_exposure", "no S2 run reached the exposure floor", {"s2_exposed": summary.get("s2_exposed")}
                )
            )
        case "cost_dominated":
            gross = (_num(summary, "best_total_return") or 0.0) + (_num(summary, "best_cost_fraction") or 0.0)
            out.append(Finding("cost_dominated", "positive before costs, not after", {"gross": gross, "net_sr": best}))
        case "unstable":
            out.append(
                Finding("unstable", "positive on selection, not on its own confirmation", {"s2": best, "s3": s3})
            )
        case "below_bar":
            out.extend(_below_bar(summary, ex, cross=cross, pooled=pooled, bar=bar))
        case "candidate":
            out.extend(_candidate(ex))
        case _:
            out.append(Finding("error", f"unknown cause {cause!r}"))
    if ex.raw_sr is not None and ex.residual_sr is not None and ex.raw_sr > 0:
        share = ex.residual_sr / ex.raw_sr
        if share < direction_share_min:
            out.append(
                Finding(
                    "direction_dependent",
                    "most of the SR is market direction",
                    {"raw_sr": ex.raw_sr, "residual_sr": ex.residual_sr, "share": share},
                )
            )
    if ex.capacity_ok is False:
        out.append(Finding("capacity", "size above the registered participation limit"))
    return out


def _below_bar(
    summary: Mapping[str, object], ex: ExtraEvidence, *, cross: float | None, pooled: float | None, bar: float
) -> list[Finding]:
    if cross is None or pooled is None:
        return [Finding("no_cross_run", "the cross confirmation was not measured")]
    if cross <= 0:
        return [Finding("window_dependent", "positive on its own window, not on the other", {"cross_sr": cross})]
    if summary.get("not_cell_best") is True:
        return [Finding("cell_duplicate", "an earlier judgment of the cell group was at least as good")]
    ev: dict[str, object] = {"pooled_sr": pooled, "bar": bar, "gap": pooled - bar}
    pool = ex.pool
    if pool is not None and pool.pool_best_pooled_sr is not None:
        ev.update({"pool_best": pool.pool_best_pooled_sr, "pool_points": pool.points})
        if pool.pool_best_pooled_sr > bar:
            return [Finding("selection_loss", "the pool held a spec above the bar; a weaker one was chosen", ev)]
        return [Finding("weak_signal", "nothing in the re-evaluated pool reached the bar", ev)]
    return [Finding("weak_signal", "below the combined bar (pool not re-evaluated: selection loss not excluded)", ev)]


def _candidate(ex: ExtraEvidence) -> list[Finding]:
    if ex.validated is True:
        return [Finding("validated", "passed the validator rule")]
    found: list[Finding] = []
    seen: set[FineType] = set()
    for reason in ex.validator_reasons:
        for prefix, fine in _VALIDATOR_REASONS:
            if prefix in reason and fine not in seen:
                seen.add(fine)
                found.append(Finding(fine, reason[:200]))
    if not found:
        found.append(Finding("validator_significance", "candidate without a recorded validator reason"))
    return found


def recurrence(findings_by_batch: Sequence[Sequence[Finding]], *, key: str = "primary") -> dict[FineType, int]:
    """How often each fine type occurs (primary type per batch by default, or every type with key='all')."""
    counts: dict[FineType, int] = {}
    for fs in findings_by_batch:
        chosen = fs[:1] if key == "primary" else fs
        for f in chosen:
            counts[f.fine] = counts.get(f.fine, 0) + 1
    return counts


PRECHECK_TYPES: tuple[FineType, ...] = (
    "weak_ingredient",
    "ingredient_no_data",
    "combo_weak_ingredient",
    "combo_correlated",
    "combo_diluted",
)


def precheck_findings(failures: Sequence[Mapping[str, object]]) -> list[Finding]:
    """ADR-073 decision 6: the failures a T5 pre-check recorded (`search.precheck`: type, subject, detail) as
    findings, in their order. A type that is not one of `PRECHECK_TYPES` is an error, not a guess."""
    out: list[Finding] = []
    for failure in failures:
        name = failure.get("type")
        known: list[FineType] = [t for t in PRECHECK_TYPES if t == name]
        if not known:
            raise ValueError(f"not a pre-check failure type: {name!r}")
        out.append(Finding(known[0], str(failure.get("detail", "")), {"subject": failure.get("subject")}))
    return out
