"""Calibration curve of the funnel (metacognition, design v3.1 section 7). Pure.

The funnel (or the submission policy, `decisions.SubmitInput.p_pass`) states a probability that a candidate passes
the next stage; the calibration curve compares those stated probabilities with what actually happened. Predictions
are grouped into equal-width bins on [0, 1]; each bin reports the mean prediction, the realised pass rate with its
Wilson 95 % interval, and whether it holds fewer than `min_count` predictions (sparse: shown, never trusted alone).

The calibration error is the expected calibration error (ECE) in percentage points: the count-weighted mean of
|mean prediction - realised rate| over bins. It is reported twice, over all bins and over dense bins only, so a
sparse bin cannot hide or create a miscalibration. Proposed bar (section 18, 9 points): ECE <= 10 %p.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from quant_research.brain.power_statement import wilson_interval

# Proposal only (section 18): never used as a default; the verdict takes the bar as an argument.
PROPOSED_MAX_ECE_PP = 10.0


@dataclass(frozen=True, slots=True)
class Prediction:
    p_pass: float  # probability the funnel stated before the outcome
    passed: bool

    def __post_init__(self) -> None:
        if not 0.0 <= self.p_pass <= 1.0:
            raise ValueError(f"p_pass must be in [0, 1], got {self.p_pass}")


@dataclass(frozen=True, slots=True)
class Bin:
    lo: float
    hi: float
    n: int
    mean_pred: float | None
    realised: float | None
    realised_lo: float | None  # Wilson 95 %
    realised_hi: float | None
    sparse: bool  # fewer than min_count predictions


def bins(predictions: Sequence[Prediction], *, n_bins: int, min_count: int) -> list[Bin]:
    if n_bins < 1:
        raise ValueError("n_bins must be >= 1")
    if min_count < 1:
        raise ValueError("min_count must be >= 1")
    groups: list[list[Prediction]] = [[] for _ in range(n_bins)]
    for p in predictions:
        groups[min(int(p.p_pass * n_bins), n_bins - 1)].append(p)  # p = 1.0 goes into the last bin
    out: list[Bin] = []
    for i, g in enumerate(groups):
        n = len(g)
        k = sum(1 for p in g if p.passed)
        iv = wilson_interval(k, n)
        out.append(
            Bin(
                lo=i / n_bins,
                hi=(i + 1) / n_bins,
                n=n,
                mean_pred=sum(p.p_pass for p in g) / n if n else None,
                realised=k / n if n else None,
                realised_lo=None if iv is None else iv[0],
                realised_hi=None if iv is None else iv[1],
                sparse=n < min_count,
            )
        )
    return out


def ece_pp(bs: Sequence[Bin], *, dense_only: bool) -> float | None:
    """Expected calibration error in percentage points; None when no (dense) bin has predictions."""
    use = [b for b in bs if b.n > 0 and not (dense_only and b.sparse)]
    total = sum(b.n for b in use)
    if total == 0:
        return None
    err = sum(b.n * abs(b.mean_pred - b.realised) for b in use if b.mean_pred is not None and b.realised is not None)
    return 100.0 * err / total


CalibrationVerdict = Literal["calibrated", "miscalibrated", "undetermined"]


@dataclass(frozen=True, slots=True)
class Calibration:
    n: int
    bins: tuple[Bin, ...]
    ece_pp: float | None
    ece_dense_pp: float | None
    sparse_share: float | None  # predictions in sparse bins / all predictions
    verdict: CalibrationVerdict
    reason: str


def calibrate(
    predictions: Sequence[Prediction], *, n_bins: int, min_count: int, max_ece_pp: float, min_dense_share: float
) -> Calibration:
    """Verdict: `undetermined` when fewer than `min_dense_share` of the predictions sit in dense bins (the curve
    is mostly sparse bins, metacognition's "do not know" state); otherwise compares the dense-bin ECE with
    `max_ece_pp`."""
    bs = bins(predictions, n_bins=n_bins, min_count=min_count)
    n = len(predictions)
    all_err = ece_pp(bs, dense_only=False)
    dense_err = ece_pp(bs, dense_only=True)
    sparse_n = sum(b.n for b in bs if b.sparse)
    sparse_share = sparse_n / n if n else None
    if n == 0 or dense_err is None or (1.0 - (sparse_share or 0.0)) < min_dense_share:
        dense = n - sparse_n
        return Calibration(
            n, tuple(bs), all_err, dense_err, sparse_share, "undetermined",
            f"dense-bin predictions {dense}/{n} below the share {min_dense_share:.0%}: not enough to judge",
        )  # fmt: skip
    if dense_err <= max_ece_pp:
        return Calibration(
            n, tuple(bs), all_err, dense_err, sparse_share, "calibrated",
            f"ECE {dense_err:.1f}%p <= {max_ece_pp:.1f}%p",
        )  # fmt: skip
    return Calibration(
        n, tuple(bs), all_err, dense_err, sparse_share, "miscalibrated",
        f"ECE {dense_err:.1f}%p > {max_ece_pp:.1f}%p",
    )  # fmt: skip


PointKind = Literal["eligible", "r0"]


@dataclass(frozen=True, slots=True)
class CalibrationPoint:
    """One registered prediction with its outcome and where it came from (a pre-check record). The kinds are kept
    apart: an ingredient's eligibility (~0.1) and a combination's R0 pass (~0.005) live on different scales."""

    precheck_id: str
    kind: PointKind
    subject: str  # the ingredient id, or the pre-check id for the R0 point
    list_sha256: str
    prediction: Prediction


def points_of_precheck(record: Mapping[str, object]) -> list[CalibrationPoint]:
    """The calibration points of a registered T5 pre-check record (`run/precheck-<id>.json`; ADR-073 :1117, ADR-075,
    audit §2d-6): each ingredient with a prediction against whether it was eligible, and the R0 prediction against
    whether the judged combination passed. No combination (no eligible ingredients) is a failed R0: the registered
    R0 prediction is unconditional (decisions.md, t5-r1 addendum). A trial record or a record without predictions is
    refused (ValueError)."""
    pid = str(record.get("precheck_id", ""))
    if record.get("trial") is not False:
        raise ValueError(f"pre-check {pid!r}: a trial record (or one without its trial flag) has no registered points")
    raw = record.get("predictions")
    if not isinstance(raw, Mapping):
        raise ValueError(f"pre-check {pid!r}: no predictions in the record")
    predictions = cast(Mapping[str, object], raw)
    eligible = predictions.get("eligible", {})
    if not isinstance(eligible, Mapping):
        raise ValueError(f"pre-check {pid!r}: predictions.eligible is not a mapping")
    stated = cast(Mapping[str, object], eligible)
    sha = str(record.get("list_sha256", ""))
    out: list[CalibrationPoint] = []
    for raw_ing in cast(Sequence[object], record.get("ingredients", [])):
        if not isinstance(raw_ing, Mapping):
            raise ValueError(f"pre-check {pid!r}: an ingredient entry is not a mapping")
        ing = cast(Mapping[str, object], raw_ing)
        p = stated.get(str(ing.get("id")))
        if isinstance(p, int | float):
            out.append(
                CalibrationPoint(
                    pid, "eligible", str(ing["id"]), sha, Prediction(float(p), ing.get("eligible") is True)
                )
            )
    r0 = predictions.get("r0")
    if isinstance(r0, int | float):
        judgement = record.get("judgement")
        passed = isinstance(judgement, Mapping) and cast(Mapping[str, object], judgement).get("passed") is True
        out.append(CalibrationPoint(pid, "r0", pid, sha, Prediction(float(r0), passed)))
    return out


def superseded_by(records: Sequence[Mapping[str, object]]) -> dict[str, str]:
    """original pre-check id -> the registered re-run that replaces it (c3fix2, ADR-080 addendum 2): the original
    was judged with the code before funding_rule 2, so only the re-run's outcome counts. The same rule as
    `search.precheck.superseded_by` (this module stays pure; a test holds the two equal). A trial record
    supersedes nothing; two re-runs of one id are refused."""
    out: dict[str, str] = {}
    for r in records:
        original = r.get("rerun_of")
        if r.get("trial") is True or not isinstance(original, str):
            continue
        if original in out:
            raise ValueError(
                f"two re-runs supersede pre-check {original!r}: {out[original]!r}, {r.get('precheck_id')!r}"
            )
        out[original] = str(r.get("precheck_id"))
    return out


def points_of_prechecks(records: Sequence[Mapping[str, object]]) -> tuple[list[CalibrationPoint], dict[str, str]]:
    """The calibration points of several registered pre-check records, a superseded record left out (its re-run's
    points stand for the same registered predictions), and the table of what was superseded (for the report)."""
    gone = superseded_by(records)
    points: list[CalibrationPoint] = []
    for r in records:
        if str(r.get("precheck_id", "")) not in gone:
            points += points_of_precheck(r)
    return points, gone


def to_markdown(c: Calibration) -> str:
    def f(x: float | None, pct: bool = True) -> str:
        if x is None:
            return "-"
        return f"{100 * x:.0f}%" if pct else f"{x:.1f}"

    out = [
        "| 예측 구간 | 표본 | 평균 예측 | 실제 통과율 | 95% 구간 | 표본 부족 |",
        "|---|---|---|---|---|---|",
    ]
    for b in c.bins:
        iv = "-" if b.realised_lo is None else f"{f(b.realised_lo)}~{f(b.realised_hi)}"
        out.append(
            f"| {b.lo:.1f}~{b.hi:.1f} | {b.n} | {f(b.mean_pred)} | {f(b.realised)} | {iv} | "
            f"{'예' if b.sparse else '-'} |"
        )
    out.append(f"\nECE(조밀 구간) {f(c.ece_dense_pp, False)}%p, ECE(전체) {f(c.ece_pp, False)}%p")
    out.append(f"판정: {c.verdict} ({c.reason})")
    return "\n".join(out)
