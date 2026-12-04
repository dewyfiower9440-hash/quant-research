"""ADR-057 (T1-3): the residual SR of a backtest against the equal-weight market of its universe. Pure functions.

b_t is the equal-weight return of the universe members from one UTC day's last decision to the next day's last
decision (the days of `backtest.run.daily_returns`); beta = cov(r, b) / var(b) over the whole span (one number per
backtest), e_t = r_t - beta b_t, and the residual SR = mean(e) / std(e). A flat benchmark (var(b) = 0) leaves the
raw series. The validator keeps judging the raw SR (ADR-057 decision 5)."""

from __future__ import annotations

import math

import numpy as np
import polars as pl
from numpy.typing import NDArray

F64 = NDArray[np.float64]
DAY_NS = 86_400 * 10**9


def benchmark_daily(frame: pl.DataFrame, decisions: NDArray[np.int64], eligible: str) -> F64:
    """Equal-weight daily return of the symbols flagged `eligible` at each day's last decision, one value per UTC
    day of `decisions` (in order); a day without any member return is 0. Rows after the last decision are not
    read; earlier rows (warm-up) give the first day's starting close."""
    if len(decisions) == 0:
        return np.zeros(0)
    days = np.unique(np.asarray(decisions) // DAY_NS)
    last = int(decisions[-1])
    per_day = (
        frame.select("symbol", "decision_ns", "close", eligible)
        .filter(pl.col("decision_ns") <= last)
        .with_columns((pl.col("decision_ns") // DAY_NS).alias("day"))
        .sort("symbol", "decision_ns")
        .group_by("symbol", "day", maintain_order=True)
        .last()
        .sort("symbol", "day")
        .with_columns((pl.col("close") / pl.col("close").shift(1).over("symbol") - 1.0).alias("ret"))
        .filter(pl.col(eligible).cast(pl.Boolean) & pl.col("ret").is_not_null() & pl.col("ret").is_finite())
        .group_by("day")
        .agg(pl.col("ret").mean())
    )
    table = {int(d): float(r) for d, r in zip(per_day["day"].to_list(), per_day["ret"].to_list(), strict=True)}
    return np.array([table.get(int(d), 0.0) for d in days], dtype=np.float64)


def residual_series(r: F64, b: F64) -> tuple[F64, float]:
    """(e = r - beta b, beta) with beta = cov(r, b) / var(b) over the whole span; beta 0 when var(b) is 0."""
    if len(r) != len(b):
        raise ValueError(f"residual: {len(r)} strategy days but {len(b)} benchmark days")
    if len(r) < 2:
        return np.asarray(r, dtype=np.float64), 0.0
    var_b = float(np.var(b, ddof=1))
    if var_b <= 0.0:
        return np.asarray(r, dtype=np.float64), 0.0
    beta = float(np.cov(r, b, ddof=1)[0, 1]) / var_b
    return np.asarray(r - beta * b, dtype=np.float64), beta


def sr_of(x: F64) -> float | None:
    """Daily SR (mean / sample sd); None when it is undefined (fewer than two values or no variance)."""
    if len(x) < 2:
        return None
    sd = float(np.std(x, ddof=1))
    if not sd > 1e-15 or not math.isfinite(sd):
        return None
    return float(np.mean(x)) / sd
