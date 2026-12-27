"""dataval (2026-12-27): value counts of the research-window data audit. Pure: frames in, counts out.

Every number here is a COUNT fixed before any value was read (plan `dataval`), never a pass / fail threshold and
never a statistic about what returns or funding predict. The tool (`tools/audit_values.py`) decides which files are
read; nothing in this module touches a file."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import polars as pl

from quant_research.backtest.panel import PanelConfig

MINUTE_NS = 60 * 1_000_000_000
DAY_NS = 1440 * MINUTE_NS
RETURN_LIMIT = 0.5  # a 1m close-to-close move past it is counted
COVERAGE_MIN = 0.99  # a member day with fewer of its grid points is counted
DIVERGENCE = 0.05  # two series' closes of one minute further apart are counted
RATE_LIMIT = 0.03  # a settlement rate past it is counted
GAP_FACTOR = 1.5  # a settlement step wider than this many previous steps is counted
DAILY_RETURN_LIMIT = 1.0  # a panel close-to-close move past it is counted
MIN_MEMBERS = 20  # a panel day with fewer members is counted

Span = tuple[int, int | None]  # [from_ns, to_ns), None = still a member
PRICES = ("open", "high", "low", "close")


@dataclass(frozen=True, slots=True)
class KlineCounts:
    rows: int
    duplicates: int  # rows beyond the first of one event_ns
    reversed: int  # rows earlier than the row before them, in file order
    off_grid: int  # event_ns not a multiple of the step
    outside: int  # event_ns outside [first_ns, end_ns)
    bad_price: int  # rows with a null price (and, for a price series, a price <= 0)
    ohlc: int  # rows breaking low <= open, close <= high
    negative_volume: int
    jumps: int  # consecutive distinct rows whose close moves by more than RETURN_LIMIT (price series only)
    member_days: int
    low_coverage_days: int
    days: tuple[tuple[int, int, float | None], ...]  # (UTC day start, distinct grid points, last close) per day


@dataclass(frozen=True, slots=True)
class FundingCounts:
    rows: int
    duplicates: int  # rows beyond the first of one settlement minute
    null_rates: int
    big_rates: int
    wide_gaps: tuple[tuple[int, int], ...]  # (a, b): the step a -> b is wider than GAP_FACTOR x the step before it
    exempt_steps: int = 0  # wide steps left out because they equal the row's own funding_interval_hours


def _member(day_ns: int, spans: Sequence[Span]) -> bool:
    return any(lo <= day_ns and (hi is None or day_ns < hi) for lo, hi in spans)


def kline_counts(
    frame: pl.DataFrame,
    *,
    first_ns: int,
    end_ns: int,
    step_ns: int = MINUTE_NS,
    positive: bool = True,
    spans: Sequence[Span] = (),
) -> KlineCounts:
    """The counts of one (dataset, symbol, month) frame of bars. `positive=False` is a ratio series (the premium
    index): its values may be zero or negative, so only nulls count as bad prices and no jump or OHLC order is
    counted. Coverage is counted on the UTC days of [first_ns, end_ns) that start inside a membership span."""
    rows = frame.height
    times = frame["event_ns"].cast(pl.Int64)
    duplicates = rows - times.n_unique() if rows else 0
    reversed_rows = int((times.diff().drop_nulls() < 0).sum()) if rows > 1 else 0
    off_grid = int((times % step_ns != 0).sum())
    outside = int(((times < first_ns) | (times >= end_ns)).sum())
    have = [c for c in PRICES if c in frame.columns]
    bad_price = 0
    if have and rows:  # a frame without price columns (the 5m metrics) has no price to be bad
        flags = [pl.col(c).is_null() | ((pl.col(c) <= 0) if positive else pl.lit(False)) for c in have]
        bad_price = int(frame.select(pl.any_horizontal(flags).sum()).item())
    ohlc = 0
    jumps = 0
    if positive and rows and set(PRICES) <= set(frame.columns):
        low_ok = pl.col("low") <= pl.min_horizontal("open", "close")
        high_ok = pl.col("high") >= pl.max_horizontal("open", "close")
        ohlc = int(frame.select((~(low_ok & high_ok)).fill_null(False).sum()).item())
        distinct = frame.select("event_ns", "close").unique(subset="event_ns", keep="first").sort("event_ns")
        move = (pl.col("close") / pl.col("close").shift(1) - 1.0).abs()
        valid = (pl.col("close") > 0) & (pl.col("close").shift(1) > 0)
        jumps = int(distinct.select(((move > RETURN_LIMIT) & valid).fill_null(False).sum()).item())
    negative_volume = int((frame["volume"] < 0).sum()) if "volume" in frame.columns and rows else 0
    per_day: dict[int, tuple[int, float | None]] = {}
    if rows:
        day = (pl.col("event_ns") // DAY_NS * DAY_NS).alias("day")
        on_grid = frame.filter(pl.col("event_ns") % step_ns == 0).with_columns(day).sort("event_ns")
        last = pl.col("close").last() if "close" in frame.columns else pl.lit(None, dtype=pl.Float64)
        agg = on_grid.group_by("day", maintain_order=True).agg(
            pl.col("event_ns").n_unique().alias("n"), last.alias("c")
        )
        for d, n, c in agg.iter_rows():
            per_day[int(d)] = (int(n), None if c is None else float(c))
    expected = DAY_NS // step_ns
    member_days = 0
    low = 0
    start = -(-first_ns // DAY_NS) * DAY_NS
    for d in range(start, end_ns, DAY_NS):
        if not _member(d, spans):
            continue
        member_days += 1
        if per_day.get(d, (0, None))[0] < COVERAGE_MIN * expected:
            low += 1
    days = tuple((d, n, c) for d, (n, c) in sorted(per_day.items()))
    return KlineCounts(
        rows,
        duplicates,
        reversed_rows,
        off_grid,
        outside,
        bad_price,
        ohlc,
        negative_volume,
        jumps,
        member_days,
        low,
        days,
    )


def value_counts(frame: pl.DataFrame, column: str) -> tuple[int, int]:
    """(null rows, negative rows) of one column."""
    values = frame[column]
    return values.null_count(), int((values < 0).sum())


def divergence(a: pl.DataFrame, b: pl.DataFrame, limit: float = DIVERGENCE) -> tuple[int, int]:
    """(minutes both series have, minutes whose closes differ by more than `limit` relative to b's)."""
    left = a.select("event_ns", pl.col("close").alias("a")).unique(subset="event_ns", keep="first")
    right = b.select("event_ns", pl.col("close").alias("b")).unique(subset="event_ns", keep="first")
    joined = left.join(right, on="event_ns", how="inner").filter(pl.col("b") > 0)
    over = joined.select(((pl.col("a") / pl.col("b") - 1.0).abs() > limit).fill_null(False).sum()).item()
    return joined.height, int(over)


def funding_counts(frame: pl.DataFrame, spans: Sequence[Span]) -> FundingCounts:
    """The counts of ONE symbol's settlements in one research window (event_ns, last_funding_rate). A wide gap is a
    step a -> b wider than GAP_FACTOR x the step before it, with a and b inside one membership span; a change to a
    shorter interval is never one, and neither is a step of b's own `funding_interval_hours` (a longer interval)."""
    rows = frame.height
    if rows == 0:
        return FundingCounts(0, 0, 0, 0, ())
    ordered = frame.sort("event_ns")
    minutes = (ordered["event_ns"].cast(pl.Int64) // MINUTE_NS).to_list()
    rates = ordered["last_funding_rate"]
    duplicates = rows - len(set(minutes))
    big = int((rates.abs() > RATE_LIMIT).sum())
    distinct = sorted(set(minutes))
    first_of = {m: int(t) for m, t in reversed(list(zip(minutes, ordered["event_ns"].to_list(), strict=True)))}
    # the row's own interval, when the file carries it: a step of exactly that length is a change to a longer
    # interval (4h -> 8h), not a hole
    own: dict[int, int] = {}
    if "funding_interval_hours" in ordered.columns:
        hours = ordered["funding_interval_hours"].to_list()
        own = {m: int(h) * 60 for m, h in zip(minutes, hours, strict=True) if h is not None}
    gaps: list[tuple[int, int]] = []
    exempt = 0
    for k in range(2, len(distinct)):
        a, b = distinct[k - 1], distinct[k]
        if b - a <= GAP_FACTOR * (a - distinct[k - 2]):
            continue
        ta, tb = first_of[a], first_of[b]
        if not any(lo <= ta and (hi is None or tb < hi) for lo, hi in spans):
            continue
        if b - a <= own.get(b, 0) + 1:
            exempt += 1
            continue
        gaps.append((ta, tb))
    return FundingCounts(rows, duplicates, rates.null_count(), big, tuple(gaps), exempt)


def close_mismatches(
    frame: pl.DataFrame, days: Mapping[str, Mapping[int, tuple[int, float | None]]], config: PanelConfig
) -> tuple[int, int, int]:
    """A 1d panel against the 1m files: (member rows with a close, rows whose close is not the day's last 1m close,
    rows whose minute count is not the day's). The bar a decision reads starts at decision - delay - timeframe."""
    if config.timeframe_ns != DAY_NS:
        raise ValueError(f"the close check is defined for 1d panels, got a timeframe of {config.timeframe_ns} ns")
    compared = wrong_close = wrong_minutes = 0
    has_minutes = "minutes" in frame.columns
    columns = ["decision_ns", "symbol", "close", *(["minutes"] if has_minutes else [])]
    rows = frame.filter(pl.col("member")) if "member" in frame.columns else frame  # only member months are read
    for row in rows.select(columns).filter(pl.col("close").is_not_null()).iter_rows():
        day = int(row[0]) - config.decision_delay_ns - config.timeframe_ns
        n, c = days.get(str(row[1]), {}).get(day, (0, None))
        compared += 1
        # the panel store keeps float32 (`backtest/panel_store.py`): both sides are compared at that precision
        wrong_close += c is None or float(np.float32(row[2])) != float(np.float32(c))
        wrong_minutes += not has_minutes or row[3] is None or int(row[3]) != n
    return compared, wrong_close, wrong_minutes


def panel_counts(frame: pl.DataFrame) -> dict[str, object]:
    """Counts on a panel as research receives it: nulls per column on member rows, close-to-close moves past
    DAILY_RETURN_LIMIT between a symbol's consecutive decisions, days with fewer than MIN_MEMBERS members."""
    for column in ("decision_ns", "symbol", "close", "member"):
        if column not in frame.columns:
            raise ValueError(f"the panel frame has no column {column!r}")
    members = frame.filter(pl.col("member"))
    nulls = {c: n for c in members.columns if (n := members[c].null_count()) > 0}
    ordered = frame.sort(["symbol", "decision_ns"])
    move = (pl.col("close") / pl.col("close").shift(1).over("symbol") - 1.0).abs()
    big = int(ordered.select((move > DAILY_RETURN_LIMIT).fill_null(False).sum()).item())
    per_day = frame.group_by("decision_ns").agg(pl.col("member").sum().alias("n"))
    return {
        "rows": frame.height,
        "member_rows": members.height,
        "days": per_day.height,
        "nulls": nulls,
        "big_returns": big,
        "thin_days": int((per_day["n"] < MIN_MEMBERS).sum()),
    }


@dataclass(frozen=True, slots=True)
class DeadBars:
    """datafill: the bars of one (symbol, month) frame of 1m rows at one timeframe."""

    member_bars: int  # bars that start inside a membership span and have at least one 1m row
    dead_starts: tuple[int, ...]  # of those, the bars whose quote volume sums to zero (their start times)
    unknown_bars: int  # of those, the bars with no quote volume value at all (null, never counted as dead)
    last_live_ns: int | None  # start of the last bar with quote volume > 0, member or not


def dead_bar_counts(frame: pl.DataFrame, spans: Sequence[Span], tf_ns: int) -> DeadBars:
    """Bars built from 1m rows as the panel builds them (a bar exists with one row, its quote volume is the sum of
    its rows), without the panel's decision delay or as-of edges: a bar is dead when it has rows and no traded
    value. A bar with no row at all is not a bar here (the panel carries the last one and marks it stale)."""
    if not frame.height:
        return DeadBars(0, (), 0, None)
    bars = (
        frame.select(
            (pl.col("event_ns").cast(pl.Int64) // tf_ns * tf_ns).alias("bar"),
            pl.col("quote_volume").cast(pl.Float64).alias("qv"),
        )
        .group_by("bar")
        .agg(pl.col("qv").sum().alias("qv"), pl.col("qv").count().alias("known"))
        .sort("bar")
    )
    live = bars.filter((pl.col("known") > 0) & (pl.col("qv") > 0))
    last_live = int(live["bar"][-1]) if live.height else None
    member = bars.filter(pl.col("bar").map_elements(lambda b: _member(int(b), spans), return_dtype=pl.Boolean))
    dead = member.filter((pl.col("known") > 0) & (pl.col("qv") <= 0))
    unknown = member.filter(pl.col("known") == 0)
    return DeadBars(member.height, tuple(int(b) for b in dead["bar"]), unknown.height, last_live)
