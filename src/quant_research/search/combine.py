"""ADR-073 (T5): the three pre-registered combiners of ingredient returns, the residual-correlation matrix and the
composition rule. Pure functions (numpy only): the backtest of a composite spec and the pre-check both use them.

A combiner is a causal RULE, not a set of fitted numbers: the weights of day d read the ingredients' daily returns
of the `lookback_days` days before d inside the same run, and are equal until that many days exist. Nothing is
fitted on one window and carried to another, so the validator's holdout run uses holdout days only.

- equal: 1 / k.
- inv_vol: the inverse of the sample standard deviation over the lookback, normalised to sum 1.
- ridge: with Z = R / s (s = the root mean square of the lookback's returns over all ingredients), the weights
  solve (Z'Z / L + alpha I) w = mean(Z) + alpha e, e = 1 / k: the mean-variance weights in volatility units with
  a ridge penalty alpha / 2 * |w - e|^2 that pulls them to equal weights. Negative weights become 0, the rest is
  normalised to sum 1. alpha -> infinity gives equal weights.
A lookback in which the rule is undefined (a flat ingredient, a singular system, no positive weight) keeps equal
weights for that day.

ADR-085 A2 (powerplan P4a) adds a fourth kind outside the pre-check: fixed = weights registered before any result,
one per ingredient, the same on every day. The T5 pre-check never passes weights to `check_combiner`, so it refuses
a fixed combiner as before it existed; `choose_combiner` is the pre-check's and is not used for a fixed one."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]
CombinerKind = Literal["equal", "inv_vol", "ridge", "fixed"]
MIN_LOOKBACK_DAYS = 2
# ADR-085 A2: how far the registered weights of a fixed combiner may be from summing to 1 (decimal fractions such
# as 0.1 + 0.2 + 0.7 do not sum to exactly 1 in floating point)
FIXED_WEIGHT_TOLERANCE = 1e-9


def _check_fixed(
    lookback_days: int | None, alpha: float | None, weights: Sequence[float] | None, components: int | None
) -> list[str]:
    out: list[str] = []
    if lookback_days is not None or alpha is not None:
        out.append("combiner: fixed takes no lookback_days and no alpha")
    if weights is None:
        return [*out, "combiner: fixed needs weights (one per ingredient, each > 0, summing to 1)"]
    if len(weights) < 2 or (components is not None and len(weights) != components):
        wanted = "two or more" if components is None else str(components)
        out.append(f"combiner: fixed needs one weight per ingredient ({wanted}), got {len(weights)}")
    if not all(math.isfinite(w) and w > 0.0 for w in weights):
        out.append("combiner: every fixed weight must be finite and > 0")
    elif abs(math.fsum(weights) - 1.0) > FIXED_WEIGHT_TOLERANCE:
        out.append(f"combiner: the fixed weights must sum to 1, got {math.fsum(weights)!r}")
    return out


def check_combiner(
    kind: CombinerKind,
    lookback_days: int | None,
    alpha: float | None,
    *,
    weights: Sequence[float] | None = None,
    components: int | None = None,
) -> list[str]:
    """Violations of a combiner's registered numbers (none: usable). Each kind takes exactly its own numbers.
    `weights` belong to the kind "fixed" only (ADR-085 A2): one per ingredient (`components`, where the caller knows
    the count), each finite and > 0, summing to 1 within FIXED_WEIGHT_TOLERANCE. A caller that passes no weights
    refuses every fixed combiner."""
    if kind == "fixed":
        return _check_fixed(lookback_days, alpha, weights, components)
    out: list[str] = []
    if weights is not None:
        out.append(f"combiner: {kind} takes no weights (only fixed does)")
    if kind == "equal":
        if lookback_days is not None or alpha is not None:
            out.append("combiner: equal takes no lookback_days and no alpha")
        return out
    if lookback_days is None or lookback_days < MIN_LOOKBACK_DAYS:
        out.append(f"combiner: {kind} needs lookback_days >= {MIN_LOOKBACK_DAYS}")
    if kind == "inv_vol" and alpha is not None:
        out.append("combiner: inv_vol takes no alpha")
    if kind == "ridge" and (alpha is None or not math.isfinite(alpha) or alpha <= 0.0):
        out.append("combiner: ridge needs a finite alpha > 0")
    return out


def _inv_vol(past: F64) -> F64 | None:
    sd = np.asarray(np.std(past, axis=0, ddof=1), dtype=np.float64)
    if not bool(np.all(np.isfinite(sd))) or not bool(np.all(sd > 1e-15)):
        return None
    inv = 1.0 / sd
    return np.asarray(inv / float(np.dot(inv, np.ones_like(inv))), dtype=np.float64)


def _ridge(past: F64, alpha: float) -> F64 | None:
    days, k = past.shape
    scale = math.sqrt(float(np.mean(past * past)))
    if not math.isfinite(scale) or scale <= 1e-15:
        return None
    z: F64 = np.asarray(past / scale, dtype=np.float64)
    gram: F64 = np.asarray(z.T @ z / days + alpha * np.eye(k), dtype=np.float64)
    target: F64 = np.asarray(np.mean(z, axis=0) + alpha / k, dtype=np.float64)
    try:
        raw: F64 = np.asarray(np.linalg.solve(gram, target), dtype=np.float64)
    except np.linalg.LinAlgError:
        return None
    w: F64 = np.asarray(np.maximum(raw, 0.0), dtype=np.float64)
    total = float(np.dot(w, np.ones(k)))
    if not math.isfinite(total) or total <= 1e-15:
        return None
    return np.asarray(w / total, dtype=np.float64)


def causal_weights(
    returns: F64,
    kind: CombinerKind,
    *,
    lookback_days: int | None = None,
    alpha: float | None = None,
    weights: Sequence[float] | None = None,
) -> F64:
    """Weights (days x k) of the k ingredients for every day of `returns` (days x k, one run's daily returns in
    order). Row d is computed from rows d - lookback_days .. d - 1 only; earlier rows are equal weights. The kind
    "fixed" (ADR-085 A2) reads nothing: every row, the first included, is the registered `weights` in the
    ingredients' column order."""
    problems = check_combiner(kind, lookback_days, alpha, weights=weights)
    if problems:
        raise ValueError("; ".join(problems))
    r = np.asarray(returns, dtype=np.float64)
    if r.ndim != 2 or r.shape[1] < 2:
        raise ValueError(f"a combination needs two or more ingredients, got returns of shape {r.shape}")
    days, k = r.shape
    if kind == "fixed" and weights is not None:
        if problems := check_combiner(kind, lookback_days, alpha, weights=weights, components=k):
            raise ValueError("; ".join(problems))
        return np.asarray(np.tile(np.asarray(weights, dtype=np.float64), (days, 1)), dtype=np.float64)
    out = np.full((days, k), 1.0 / k, dtype=np.float64)
    if kind == "equal" or lookback_days is None:
        return out
    for d in range(lookback_days, days):
        past = r[d - lookback_days : d]
        w = _inv_vol(past) if kind == "inv_vol" else _ridge(past, float(alpha or 0.0))
        if w is not None:
            out[d] = w
    return out


def combine_returns(returns: F64, weights: F64) -> F64:
    """The combination's daily return: the day's weights times the day's ingredient returns."""
    r = np.asarray(returns, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    if r.shape != w.shape:
        raise ValueError(f"returns {r.shape} and weights {w.shape} differ")
    return np.asarray(np.einsum("ij,ij->i", r, w), dtype=np.float64)


def pairwise_correlation(series: Sequence[F64]) -> F64:
    """Correlation matrix of the ingredients' (residual) daily series over the same days. A pair with a flat
    series has no correlation: NaN (the composition rule treats it as above any limit)."""
    lengths = {len(s) for s in series}
    if len(lengths) > 1:
        raise ValueError(f"the series cover different numbers of days: {sorted(lengths)}")
    k = len(series)
    out = np.full((k, k), math.nan, dtype=np.float64)
    data = [np.asarray(s, dtype=np.float64) for s in series]
    sds = [float(np.std(s, ddof=1)) if len(s) > 1 else 0.0 for s in data]
    for i in range(k):
        out[i, i] = 1.0
        for j in range(i + 1, k):
            if sds[i] > 1e-15 and sds[j] > 1e-15:
                a, b = data[i] - np.mean(data[i]), data[j] - np.mean(data[j])
                out[i, j] = out[j, i] = float(np.dot(a, b)) / ((len(a) - 1) * sds[i] * sds[j])
    return out


@dataclass(frozen=True, slots=True)
class Candidate:
    """One listed ingredient for the composition rule: its id, its information source and whether it qualified."""

    id: str
    source: str
    eligible: bool


@dataclass(frozen=True, slots=True)
class Selection:
    chosen: tuple[str, ...]
    ineligible: tuple[str, ...]
    same_source: tuple[str, ...]  # eligible, but its source already has an ingredient
    correlated: tuple[str, ...]  # eligible, new source, but above the limit against a chosen ingredient


def select_ingredients(candidates: Sequence[Candidate], correlation: F64, *, limit: float) -> Selection:
    """ADR-073 decision 4 as a rule fixed before any result: walk the list in its registered order and take an
    ingredient when it qualified, its source has none yet, and its residual correlation with every ingredient
    taken so far is <= `limit` (an undefined correlation counts as above). `correlation` is indexed like the list;
    only pairs of eligible ingredients are read."""
    ids = [c.id for c in candidates]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate ingredient ids: {sorted(i for i in set(ids) if ids.count(i) > 1)}")
    corr = np.asarray(correlation, dtype=np.float64)
    if corr.shape != (len(ids), len(ids)):
        raise ValueError(f"correlation matrix {corr.shape} does not match {len(ids)} ingredients")
    chosen: list[int] = []
    ineligible: list[str] = []
    same_source: list[str] = []
    correlated: list[str] = []
    for i, cand in enumerate(candidates):
        if not cand.eligible:
            ineligible.append(cand.id)
        elif any(candidates[j].source == cand.source for j in chosen):
            same_source.append(cand.id)
        elif any(not float(corr[i, j]) <= limit for j in chosen):  # NaN is not <= limit
            correlated.append(cand.id)
        else:
            chosen.append(i)
    return Selection(tuple(ids[i] for i in chosen), tuple(ineligible), tuple(same_source), tuple(correlated))


def choose_combiner(pooled_sr: Mapping[CombinerKind, float | None]) -> CombinerKind:
    """The combiner that is judged: equal weights unless another registered combiner's pooled confirmation SR is
    strictly higher (the highest of those). `pooled_sr` holds every evaluated combiner; equal is always one."""
    if "equal" not in pooled_sr:
        raise ValueError("the equal-weight combination must be evaluated: it is the default the others must beat")
    base = pooled_sr["equal"]
    best: CombinerKind = "equal"
    if base is None or not math.isfinite(base):
        return best
    top = base
    for kind, sr in pooled_sr.items():
        if kind != "equal" and sr is not None and math.isfinite(sr) and sr > top:
            best, top = kind, sr
    return best
