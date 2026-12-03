"""Counterfactual replay of a search batch (self-review, design v3.1 section 8; diagnosis B 2026-11-27 made permanent).

A batch is deterministic given its seed, so it can be re-run and its whole S1 pool re-evaluated on the confirmation
splits: "what would a different choice have given?". The orchestration takes the I/O as callables, so this module
stays pure and testable; `tools/brain_replay.py` wires it to the real runner on a TEMPORARY research database
(never research.db, never holdout data). Every re-evaluation is a backtest on that temporary ledger.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PoolPoint:
    key: str  # canonical JSON of the point
    s1_score: float | None
    selection_sr: float | None  # SR on the selection split (S2-like)
    selection_exposure: float | None  # mean gross exposure on the selection split
    own_sr: float | None  # SR on the own confirmation split
    cross_sr: float | None  # SR on the other window's confirmation split
    pooled_sr: float | None  # SR of both confirmation splits' daily pnl joined
    chosen: bool  # the funnel's S3 point
    in_s2: bool  # reached S2 through the S1 cut


@dataclass(frozen=True, slots=True)
class ReplayResult:
    points: int
    eligible: int
    above_bar: int
    pool_best: float | None
    chosen: float | None
    chosen_rank: int | None  # 1 = best among eligible by pooled SR
    by_selection: float | None  # pooled SR of the eligible point with the best selection SR (no S1 cut)
    best_in_s2: bool | None
    rho_s1: float | None  # Spearman(S1 score, pooled SR) among eligible
    rho_selection: float | None  # Spearman(selection SR, pooled SR) among eligible
    selection_efficiency: float | None  # chosen / pool_best (both positive)


def _finite(x: float | None) -> bool:
    return x is not None and math.isfinite(x)


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Spearman rank correlation with average ranks for ties; None below 4 pairs or with a constant side."""
    n = len(x)
    if n != len(y) or n < 4:
        return None

    def ranks(v: Sequence[float]) -> list[float]:
        order = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[order[j + 1]] == v[order[i]]:
                j += 1
            avg = (i + j) / 2.0
            for k in range(i, j + 1):
                r[order[k]] = avg
            i = j + 1
        return r

    rx, ry = ranks(x), ranks(y)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den > 0 else None


def summarize_pool(points: Sequence[PoolPoint], *, bar: float, min_exposure: float) -> ReplayResult:
    """Reduce a re-evaluated pool. Eligible = finite pooled and selection SR, selection exposure >= `min_exposure`
    (the S3 eligibility of the pipeline)."""
    eligible = [
        p
        for p in points
        if _finite(p.pooled_sr) and _finite(p.selection_sr) and (p.selection_exposure or 0.0) >= min_exposure
    ]
    pooled = [p.pooled_sr for p in eligible if p.pooled_sr is not None]
    best_p = max(eligible, key=lambda p: p.pooled_sr or -math.inf) if eligible else None
    chosen = next((p for p in points if p.chosen), None)
    rank: int | None = None
    if chosen is not None and chosen in eligible and chosen.pooled_sr is not None:
        rank = 1 + sum(1 for v in pooled if v > chosen.pooled_sr)
    by_sel = max(eligible, key=lambda p: p.selection_sr or -math.inf) if eligible else None
    with_s1 = [p for p in eligible if _finite(p.s1_score)]
    rho_s1 = spearman([p.s1_score or 0.0 for p in with_s1], [p.pooled_sr or 0.0 for p in with_s1])
    rho_sel = spearman([p.selection_sr or 0.0 for p in eligible], pooled)
    eff: float | None = None
    if best_p is not None and chosen is not None and _finite(chosen.pooled_sr) and (best_p.pooled_sr or 0.0) > 0:
        eff = (chosen.pooled_sr or 0.0) / (best_p.pooled_sr or 1.0)
    return ReplayResult(
        points=len(points),
        eligible=len(eligible),
        above_bar=sum(1 for v in pooled if v > bar),
        pool_best=best_p.pooled_sr if best_p else None,
        chosen=chosen.pooled_sr if chosen else None,
        chosen_rank=rank,
        by_selection=by_sel.pooled_sr if by_sel else None,
        best_in_s2=best_p.in_s2 if best_p else None,
        rho_s1=rho_s1,
        rho_selection=rho_sel,
        selection_efficiency=eff,
    )


@dataclass(frozen=True, slots=True)
class PoolCandidate:
    key: str
    s1_score: float | None
    chosen: bool
    in_s2: bool


Evaluate = Callable[[str], Mapping[str, float | None]]  # point key -> {selection_sr, selection_exposure, own_sr, ...}


def replay(
    pool: Sequence[PoolCandidate],
    evaluate: Evaluate,
    *,
    sample: int | None,
    seed: int,
    bar: float,
    min_exposure: float,
) -> ReplayResult:
    """Re-evaluate the pool (all of it, or a seeded sample that always keeps the chosen and the S2 points) and reduce.

    `evaluate(key)` must return selection_sr, selection_exposure, own_sr, cross_sr and pooled_sr for one point;
    the caller decides where it runs (temporary ledger)."""
    keep = [c for c in pool if c.chosen or c.in_s2]
    rest = [c for c in pool if not (c.chosen or c.in_s2)]
    if sample is not None and sample < len(pool):
        rng = random.Random(seed)  # noqa: S311 - a reproducible sample, not security
        extra = max(0, sample - len(keep))
        rest = rng.sample(rest, min(extra, len(rest)))
    out: list[PoolPoint] = []
    for c in [*keep, *rest]:
        m = evaluate(c.key)
        out.append(
            PoolPoint(
                key=c.key,
                s1_score=c.s1_score,
                selection_sr=m.get("selection_sr"),
                selection_exposure=m.get("selection_exposure"),
                own_sr=m.get("own_sr"),
                cross_sr=m.get("cross_sr"),
                pooled_sr=m.get("pooled_sr"),
                chosen=c.chosen,
                in_s2=c.in_s2,
            )
        )
    return summarize_pool(out, bar=bar, min_exposure=min_exposure)
