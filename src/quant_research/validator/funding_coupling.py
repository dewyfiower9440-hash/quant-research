"""fcal (ADR-084 addendum, 2026-12-27): how strongly do REAL settled funding rates follow a cross-sectional price
tilt? The size `c` of the synthetic funding coupling (`SyntheticSpec.funding_coupling`: the settled rate gets
`c x 2 x tilt`) must not be larger than what the research windows show, and its rule is fixed before the numbers.

Pure: matrices in, numbers out. Per holding interval k (decision k to decision k + 1) and shape:

- `tilt[k]` as the synthetic market computes it (`null_pipeline._raw_tilt`): from the LOG returns of the intervals
  BEFORE k only, ranked among the symbols valid on that day (members with a full window of returns and a settled
  rate);
- `F[k]` the sum of the rates settled inside the interval (`backtest/market.py`'s assignment at latency 0);
- the day's slope `b[k]` = sum(x (F - mean F)) / sum(x^2) with x = 2 tilt: under the synthetic coupling it is `c`.

A window's value is the mean of the monthly means of `b` (months are the blocks: daily slopes are autocorrelated),
and `fixed_c` is the rule: a shape has evidence only when every window's value is positive with t >= 2, and its `c`
is the smallest window value, rounded DOWN to two significant figures. Nothing here is a trial."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

import numpy as np
import numpy.typing as npt
import polars as pl

from quant_research.backtest.panel import Panel
from quant_research.validator.null_pipeline import PLANT_WARMUP, PlantShape

F64 = npt.NDArray[np.float64]

SHAPES: tuple[PlantShape, ...] = ("cross", "xs_momentum", "xs_short_reversal")  # the return-reading tilts
MIN_NAMES = 20  # a day with fewer valid symbols has no slope
MIN_T = 2.0  # the monthly-block t a window's value needs
SIGNIFICANT = 2  # `c` is rounded down to this many significant figures


@dataclass(frozen=True, slots=True)
class Matrices:
    """A panel as (intervals x symbols) matrices; interval k runs from decision k to decision k + 1."""

    starts: npt.NDArray[np.int64]  # the decision that opens each interval
    symbols: tuple[str, ...]
    rets: F64  # simple return of the fill price over the interval, NaN without both prices
    funding: F64  # sum of the rates settled inside the interval, NaN without a settlement or with an unknown rate
    member: npt.NDArray[np.bool_]  # universe member at the opening decision


@dataclass(frozen=True, slots=True)
class Estimate:
    """One shape in one window."""

    mean: float  # the mean of the monthly means of the daily slope (NaN without a month)
    se: float  # its standard error from the monthly means (NaN with fewer than two months)
    t: float
    months: int
    days: int  # days with a slope


def matrices(panel: Panel) -> Matrices:
    """The panel's fill prices, settlements and membership as `Matrices` (real and synthetic panels alike)."""
    frame = panel.frame.sort(["decision_ns", "symbol"])
    decisions = np.asarray(frame["decision_ns"].unique().sort().to_numpy(), dtype=np.int64)
    symbols = tuple(sorted(frame["symbol"].unique().to_list()))
    if decisions.shape[0] < 2 or not symbols:
        raise ValueError(f"a panel of {decisions.shape[0]} decisions and {len(symbols)} symbols has no interval")
    row = {int(d): k for k, d in enumerate(decisions.tolist())}
    col = {s: i for i, s in enumerate(symbols)}
    price = np.full((decisions.shape[0], len(symbols)), np.nan)
    member = np.zeros((decisions.shape[0], len(symbols)), dtype=np.bool_)
    for d, s, p, m in frame.select("decision_ns", "symbol", "exec_open", "member").iter_rows():
        if p is not None:
            price[row[int(d)], col[s]] = float(p)
        member[row[int(d)], col[s]] = bool(m)
    with np.errstate(invalid="ignore", divide="ignore"):
        rets = np.asarray(price[1:] / price[:-1] - 1.0, dtype=np.float64)
    rets[~np.isfinite(rets)] = np.nan
    intervals = decisions.shape[0] - 1
    total = np.zeros((intervals, len(symbols)))
    count = np.zeros((intervals, len(symbols)), dtype=np.int64)
    unknown = np.zeros((intervals, len(symbols)), dtype=np.bool_)
    events = panel.funding.select("symbol", "event_ns", "rate").filter(pl.col("symbol").is_in(list(symbols)))
    if events["event_ns"].null_count() > 0:
        raise ValueError(f"funding: {events['event_ns'].null_count()} settlement without a time")
    where = np.searchsorted(decisions, events["event_ns"].cast(pl.Int64).to_numpy(), side="right") - 1
    for (s, _, rate), k in zip(events.iter_rows(), where.tolist(), strict=True):
        if not 0 <= k < intervals:
            continue  # before the first or after the last interval
        if rate is None or not math.isfinite(float(rate)):
            unknown[k, col[s]] = True
            continue
        total[k, col[s]] += float(rate)
        count[k, col[s]] += 1
    funding = np.asarray(total, dtype=np.float64)
    funding[(count == 0) | unknown] = np.nan
    return Matrices(decisions[:-1], symbols, rets, funding, member[:-1])


def _tilt(shape: PlantShape, past: F64) -> F64:
    """One row of `null_pipeline._raw_tilt` over the symbols in `past` (bars x names of log returns, the rows before
    the day)."""
    n = past.shape[1]
    score = past.std(axis=0) if shape == "cross" else past.sum(axis=0)
    if n < 2 or float(score.max()) == float(score.min()):
        return np.zeros(n)
    order = np.argsort(np.argsort(score, kind="stable"), kind="stable")
    tilt = np.asarray(0.5 - order / (n - 1), dtype=np.float64)  # the lowest score gets +0.5
    return np.asarray(0.0 - tilt, dtype=np.float64) if shape == "xs_momentum" else tilt


def daily_tilts(m: Matrices, shape: PlantShape, *, need_funding: bool = True) -> F64:
    """The shape's tilt per interval and symbol, NaN for a symbol that is not valid on the day (not a member, a
    return missing in its window, or, with `need_funding`, no settled rate) and for the days before the window."""
    if shape not in SHAPES:
        raise ValueError(f"{shape!r} is not a return-reading tilt; one of {SHAPES}")
    bars = PLANT_WARMUP[shape]
    out = np.full(m.rets.shape, np.nan)
    for k in range(bars, m.rets.shape[0]):
        with np.errstate(invalid="ignore", divide="ignore"):
            past = np.asarray(np.log1p(m.rets[k - bars : k]), dtype=np.float64)  # the synthetic tilt reads log returns
        valid = m.member[k] & np.isfinite(past).all(axis=0)
        if need_funding:
            valid &= np.isfinite(m.funding[k])
        if np.count_nonzero(valid) >= 2:
            out[k, valid] = _tilt(shape, past[:, valid])
    return out


def daily_slopes(m: Matrices, shape: PlantShape, *, min_names: int = MIN_NAMES) -> F64:
    """Per interval, the cross-sectional slope of the settled funding on twice the tilt; NaN for a day with fewer
    than `min_names` valid symbols or without any tilt."""
    tilts = daily_tilts(m, shape)
    out = np.full(m.rets.shape[0], np.nan)
    for k in range(m.rets.shape[0]):
        valid = np.isfinite(tilts[k])
        if np.count_nonzero(valid) < max(min_names, 2):
            continue
        x = 2.0 * tilts[k, valid]
        f = m.funding[k, valid]
        denominator = float(np.dot(x, x))
        if denominator > 0.0:
            out[k] = float(np.dot(x, f - f.mean())) / denominator
    return out


def window_estimate(slopes: F64, months: Sequence[str]) -> Estimate:
    """The window's value from daily slopes and each day's month (`YYYY-MM`): the mean of the monthly means."""
    if slopes.shape[0] != len(months):
        raise ValueError(f"{slopes.shape[0]} slopes for {len(months)} days")
    by_month: dict[str, list[float]] = {}
    for b, month in zip(slopes.tolist(), months, strict=True):
        if math.isfinite(b):
            by_month.setdefault(month, []).append(b)
    means = np.asarray([float(np.mean(v)) for v in by_month.values()], dtype=np.float64)
    days = sum(len(v) for v in by_month.values())
    if means.shape[0] == 0:
        return Estimate(float("nan"), float("nan"), float("nan"), 0, 0)
    mean = float(means.mean())
    if means.shape[0] < 2:
        return Estimate(mean, float("nan"), float("nan"), 1, days)
    se = float(means.std(ddof=1)) / math.sqrt(means.shape[0])
    return Estimate(mean, se, mean / se if se > 0.0 else float("nan"), int(means.shape[0]), days)


def round_down(value: float, figures: int = SIGNIFICANT) -> float:
    """A positive `value` cut (never rounded up) to `figures` significant figures."""
    if not (math.isfinite(value) and value > 0.0):
        raise ValueError(f"only a finite positive value is rounded down, got {value!r}")
    d = Decimal(repr(value))
    return float(d.quantize(Decimal(1).scaleb(d.adjusted() - figures + 1), rounding=ROUND_DOWN))


def grounded(by_window: Mapping[str, Estimate]) -> bool:
    """The rule's first half: every window's value is positive with a monthly-block t of at least `MIN_T`."""
    return bool(by_window) and all(
        math.isfinite(e.mean) and e.mean > 0.0 and math.isfinite(e.t) and e.t >= MIN_T for e in by_window.values()
    )


def fixed_c(estimates: Mapping[PlantShape, Mapping[str, Estimate]]) -> dict[PlantShape, float]:
    """The rule: `c` of every shape with evidence = its smallest window value, rounded down. A shape without
    evidence has no entry; an empty result means the coupling has no real-data ground at all."""
    return {
        shape: round_down(min(e.mean for e in by_window.values()))
        for shape, by_window in estimates.items()
        if grounded(by_window)
    }
