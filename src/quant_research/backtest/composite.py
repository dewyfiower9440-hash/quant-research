"""ADR-073 (T5): the result of a combination spec from the results of its ingredients. Pure.

Each ingredient is simulated on its own (its own universe, sizing, exits and costs, at the full capital) by
`backtest.run`; this module weighs their daily returns with the combination's rule (`search.combine`) and builds
the one set of metrics the trial stores.

Two cost statements, both in the trial's flags: ingredient costs are NOT netted (two ingredients trading against
each other both pay: an overstatement), and moving capital between ingredients when a rule changes the weights
is NOT charged (an understatement, for inv_vol and ridge only; equal weights and the fixed weights of ADR-085 A2
never move). The net sign is not known for a rule combiner.

`entries` is the SMALLEST ingredient's count, not the sum: the validator's minimum-entries rule must hold for
every ingredient, or a rule that puts most of the weight on a rarely trading ingredient would pass it on the
entries of the others."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

import numpy as np

from quant_research.search.combine import F64, causal_weights, combine_returns
from quant_research.strategy.spec import Combiner

NOT_NETTED = "combination: ingredient costs are not netted (each ingredient trades the full capital on its own)"
NOT_CHARGED = "combination: moving capital between ingredients as the weights change is not charged"
SUMMED = ("trades", "liquidations", "stops")  # counts: every ingredient's events happen
WEIGHTED = ("costs", "funding", "turnover", "net_exposure", "gross_exposure")  # per capital: by the mean weight


@dataclass(frozen=True, slots=True)
class Part:
    """One ingredient's run over the evaluated days: daily return, worst-case daily return, the UTC days they
    belong to, and its metrics (`backtest.run.summary` plus the exposure metrics and the probe)."""

    daily: F64
    worst: F64
    days: np.ndarray
    metrics: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Combined:
    daily: F64
    worst: F64
    weights: F64  # (days, k): the weight of every ingredient on every day
    metrics: dict[str, object]


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else math.nan


def _sr(daily: F64) -> float:
    sd = float(np.std(daily, ddof=1)) if len(daily) > 1 else math.nan
    return float(np.mean(daily)) / sd if sd > 0 else math.nan


def same_days(parts: Sequence[Part]) -> bool:
    """Every ingredient covers the same UTC days in the same order (they ran on one panel)."""
    first = parts[0].days
    return all(len(p.days) == len(first) and bool(np.array_equal(p.days, first)) for p in parts)


def combine_parts(parts: Sequence[Part], combiner: Combiner, capital: float) -> Combined:
    """The combination's daily series and metrics. The weights of a day come from the ingredients' returns of the
    days before it inside this run (`causal_weights`)."""
    if len(parts) < 2:
        raise ValueError(f"a combination needs two or more ingredients, got {len(parts)}")
    if not same_days(parts):
        raise ValueError("the ingredients cover different days")
    returns: F64 = np.column_stack([p.daily for p in parts]).astype(np.float64)
    weights = causal_weights(
        returns,
        combiner.kind,
        lookback_days=combiner.lookback_days,
        alpha=combiner.alpha,
        weights=combiner.weights,  # ADR-085 A2: a fixed combiner's registered weights, in the ingredients' order
    )
    daily = combine_returns(returns, weights)
    worst = combine_returns(np.column_stack([p.worst for p in parts]).astype(np.float64), weights)
    mean_w: F64 = (
        np.asarray(np.mean(weights, axis=0), dtype=np.float64) if len(daily) else np.full(len(parts), 1.0 / len(parts))
    )
    equity: F64 = np.asarray(capital * np.cumprod(1.0 + daily), dtype=np.float64)
    worst_equity: F64 = np.asarray(capital * np.cumprod(1.0 + worst), dtype=np.float64)
    sr_day = _sr(daily)
    final = float(equity[-1]) if len(equity) else capital
    peak = np.maximum.accumulate(equity) if len(equity) else equity
    metrics: dict[str, object] = {
        "final_equity": final,
        "total_return": final / capital - 1.0,
        "days": len(daily),
        "sr_daily": sr_day,
        "sr_annualised": sr_day * math.sqrt(365) if not math.isnan(sr_day) else math.nan,
        "max_drawdown": float(np.max(1.0 - equity / peak)) if len(equity) else 0.0,
        "worst_case_total_return": (float(worst_equity[-1]) if len(worst_equity) else capital) / capital - 1.0,
    }
    for name in SUMMED:
        metrics[name] = int(sum(_number(p.metrics.get(name)) for p in parts))
    for name in WEIGHTED:
        metrics[name] = float(sum(w * _number(p.metrics.get(name)) for w, p in zip(mean_w, parts, strict=True)))
    entries = [_number(p.metrics.get("entries")) for p in parts]
    metrics["entries"] = int(min(entries)) if all(math.isfinite(e) for e in entries) else 0
    held = [_number(p.metrics.get("avg_holding_hours")) for p in parts]
    pairs = [(e, h) for e, h in zip(entries, held, strict=True) if e > 0 and math.isfinite(h)]
    total_entries = sum(e for e, _ in pairs)
    metrics["avg_holding_hours"] = sum(e * h for e, h in pairs) / total_entries if total_entries else math.nan
    probes = [p.metrics.get("probe") for p in parts]
    if all(isinstance(v, list) for v in probes):
        rows = [[_number(x) for x in cast(list[object], v)] for v in probes]
        if len({len(r) for r in rows}) == 1:
            metrics["probe"] = [
                float(sum(w * r[j] for w, r in zip(mean_w, rows, strict=True))) for j in range(len(rows[0]))
            ]
    # no per-ingredient performance here: the validator stores these metrics for holdout runs, and one query
    # must not leave eight ingredients' holdout SRs behind
    metrics["component_mean_weight"] = [float(w) for w in mean_w]
    return Combined(daily, worst, weights, metrics)
