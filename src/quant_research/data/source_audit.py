"""srcaudit (2027-01-02): value counts of the source columns the panels attach. Pure: frames in, counts out.

Every number here is a COUNT (or a ratio of two medians of daily activity) whose definition and limit were fixed
and committed before any value was read (plan `srcaudit`, `docs/measurements/2027-01-02-source-audit.md`): never a
pass / fail threshold and never a statistic about what a column says of returns. The tool
(`tools/audit_sources.py`) decides which files are read; nothing in this module touches a file."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from statistics import median

import polars as pl

MINUTE_NS = 60 * 10**9
HOUR_NS = 60 * MINUTE_NS
DAY_NS = 24 * HOUR_NS
STALE_CLOSE_NS = HOUR_NS  # a day's last stored minute further from the day's end is a stale close
DAILY_RUN = 7  # equal values of a daily series over this many points are counted
HOURLY_RUN = 48
AGE_LABELS = ("0", "1", "2", "3-7", "8-30", "31+")
AGE_ENDS = (0, 1, 2, 7, 30)  # the last day of every bucket but the open one
SIZE_LABELS = ("<=1e-6", "<=1e-3", "<=1e-2", ">1e-2")
SIZE_ENDS = (1e-6, 1e-3, 1e-2)
SETTLED_SHARE = 0.99
SETTLE_DAYS = 7  # `bulk.external.SETTLED_AFTER_NS` as it stands
NEVER = -1  # revisions go on past 30 days


@dataclass(frozen=True, slots=True)
class Column:
    """One audited lake column. `symbol` "" = a per-symbol dataset (every lake symbol of it). `jump`: a relative
    step past it is counted (levels only); `run`: equal values over that many grid points are counted."""

    dataset: str
    symbol: str
    column: str
    step_ns: int
    nonneg: bool = False
    low: float | None = None
    high: float | None = None
    jump: float | None = None
    run: int | None = None


def _pair(
    dataset: str,
    column: str,
    step_ns: int,
    suffix: str = "",
    *,
    nonneg: bool = False,
    jump: float | None = None,
    run: int | None = None,
) -> tuple[Column, Column]:
    """The BTC and the ETH series of one dataset column."""
    btc, eth = (
        Column(dataset, f"{asset}{suffix}", column, step_ns, nonneg=nonneg, jump=jump, run=run)
        for asset in ("BTC", "ETH")
    )
    return btc, eth


_CM = "coinmetrics.asset_1d"
_TRADES = "deribit.trades_flow_1h"
# supply, address and transaction counts and prices: a step over 0.5; a volatility index: over 1.0
MARKET_COLUMNS: tuple[Column, ...] = (
    Column("defillama.stablecoins_1d", "ALL", "pegged_usd", DAY_NS, nonneg=True, jump=0.5, run=DAILY_RUN),
    Column("alternative.fng_1d", "MARKET", "value", DAY_NS, nonneg=True, low=0.0, high=100.0, run=DAILY_RUN),
    *_pair(_CM, "CapMVRVCur", DAY_NS, nonneg=True, jump=0.5, run=DAILY_RUN),
    *_pair(_CM, "AdrActCnt", DAY_NS, nonneg=True, jump=0.5, run=DAILY_RUN),
    *_pair(_CM, "TxCnt", DAY_NS, nonneg=True, jump=0.5, run=DAILY_RUN),
    *_pair("deribit.dvol_1h", "close", HOUR_NS, nonneg=True, jump=1.0, run=HOURLY_RUN),
    *_pair("deribit.funding_1h", "interest_8h", HOUR_NS, run=HOURLY_RUN),
    *_pair(_TRADES, "call_notional_usd", HOUR_NS, "-OPTION", nonneg=True),
    *_pair(_TRADES, "put_notional_usd", HOUR_NS, "-OPTION", nonneg=True),
)
_FLOW = "binance.um.bulk.agg_flow_1m"
_BYBIT = "bybit.trading_flow_1m"
SYMBOL_COLUMNS: tuple[Column, ...] = (
    Column("binance.cm.bulk.klines", "", "close", MINUTE_NS, nonneg=True, jump=0.5),
    *(
        Column(_FLOW, "", name, MINUTE_NS, nonneg=True)
        for name in ("buy_quote", "sell_quote", "large_buy_quote", "large_sell_quote")
    ),
    Column("coinbase.candles_1m", "", "close", MINUTE_NS, nonneg=True, jump=0.5),
    Column(_BYBIT, "", "buy_quote", MINUTE_NS, nonneg=True),
    Column(_BYBIT, "", "sell_quote", MINUTE_NS, nonneg=True),
)
CLOSE_DATASETS = ("binance.cm.bulk.klines", "coinbase.candles_1m")  # gathered as a bar's close: stale closes count


@dataclass(frozen=True, slots=True)
class SeriesCounts:
    rows: int
    duplicates: int  # rows whose time an earlier row already has
    reversed: int  # rows earlier than the row before them
    off_grid: int
    outside: int  # rows outside the month
    nulls: int
    non_finite: int
    negative: int  # only for a column that cannot be negative
    out_of_range: int
    missing_points: int  # daily / hourly: the month's grid points without a row
    days_without_rows: int  # minute data: the month's days without a single row
    longest_run: int  # the longest stretch of equal values, in rows
    long_runs: int  # stretches at or over the column's limit
    run_points: int  # the rows inside those stretches (a stretch is cut at the month's end)
    jumps: int

    def problems(self) -> dict[str, int]:
        """The counts that are not zero, without the two that describe and do not count a defect."""
        return {k: v for k, v in asdict(self).items() if v and k not in ("rows", "longest_run")}


def _runs(values: pl.Series) -> list[int]:
    """Lengths of the stretches of equal neighbouring values (a null, a NaN and an infinity end a stretch and form
    none: they are counted as missing or non-finite already)."""
    if values.len() == 0:
        return []
    lengths = (
        values.to_frame("v")
        .select(pl.when(pl.col("v").is_finite()).then(pl.col("v")))
        .to_series()
        .rle()
        .struct.unnest()
        .filter(pl.col("value").is_not_null())["len"]
    )
    return [int(n) for n in lengths]


def series_counts(frame: pl.DataFrame, column: Column, lo_ns: int, hi_ns: int) -> SeriesCounts:
    """The counts of one series in one month [lo, hi). Rows are taken in the stored order for `reversed`, in time
    order for runs and jumps."""
    times = frame["event_ns"]
    values = frame[column.column].cast(pl.Float64)
    inside = frame.filter((pl.col("event_ns") >= lo_ns) & (pl.col("event_ns") < hi_ns))
    finite = values.is_finite().fill_null(False)
    ordered = (
        frame.select("event_ns", pl.col(column.column).cast(pl.Float64).alias("v"))
        .unique(subset="event_ns", keep="first", maintain_order=True)
        .sort("event_ns")
    )
    runs = _runs(ordered["v"])
    long = [n for n in runs if column.run is not None and n >= column.run]
    steps = ordered.filter(pl.col("v").is_finite()).select(
        ((pl.col("v") / pl.col("v").shift(1) - 1.0).abs().alias("step")), pl.col("v").shift(1).alias("before")
    )
    jumps = 0
    if column.jump is not None:
        jumps = steps.filter((pl.col("before") > 0) & (pl.col("step") > column.jump)).height
    on_grid = inside.filter(pl.col("event_ns") % column.step_ns == 0)["event_ns"].n_unique()
    minute = column.step_ns == MINUTE_NS
    days = (hi_ns - lo_ns) // DAY_NS
    with_rows = inside.select(((pl.col("event_ns") - lo_ns) // DAY_NS).n_unique()).item() if inside.height else 0
    out_of_range = 0
    if column.low is not None and column.high is not None:
        out_of_range = int((finite & ((values < column.low) | (values > column.high))).sum())
    return SeriesCounts(
        rows=frame.height,
        duplicates=frame.height - times.n_unique(),
        reversed=int((times.diff() < 0).fill_null(False).sum()),
        off_grid=int((times % column.step_ns != 0).sum()),
        outside=frame.height - inside.height,
        nulls=values.null_count(),
        non_finite=int((~finite & values.is_not_null()).sum()),
        negative=int((finite & (values < 0)).sum()) if column.nonneg else 0,
        out_of_range=out_of_range,
        missing_points=0 if minute else (hi_ns - lo_ns) // column.step_ns - on_grid,
        days_without_rows=days - int(with_rows) if minute else 0,
        longest_run=max(runs, default=0),
        long_runs=len(long),
        run_points=sum(long),
        jumps=jumps,
    )


def stale_close_days(frame: pl.DataFrame) -> tuple[int, int]:
    """(UTC days with rows, days whose last stored minute starts over an hour before the day's end): the close a
    1d bar gathers from such a day is older than that."""
    if frame.height == 0:
        return 0, 0
    last = frame.group_by((pl.col("event_ns") // DAY_NS).alias("day")).agg(pl.col("event_ns").max().alias("last"))
    stale = last.filter((pl.col("day") + 1) * DAY_NS - pl.col("last") > STALE_CLOSE_NS).height
    return last.height, stale


@dataclass(frozen=True, slots=True)
class RevisionCounts:
    compared: int  # rows both versions have
    changed: int
    added: int  # rows only the newer version has
    removed: int
    ages: dict[str, int] = field(default_factory=dict[str, int])  # changed rows by days from the row to the fetch
    sizes: dict[str, int] = field(
        default_factory=dict[str, int]
    )  # changed rows by relative size ("null": to / from null)


def _label(value: float, ends: Sequence[float], labels: Sequence[str]) -> str:
    for end, label in zip(ends, labels, strict=False):
        if value <= end:
            return label
    return labels[-1]


def revision_counts(old: pl.DataFrame, new: pl.DataFrame, column: str, fetched_ns: int) -> RevisionCounts:
    """What the newer version of one (series, month) changed against the older one. A changed row's age is the
    whole days from the row's time to the fetch that first held the new value."""
    left = old.select("event_ns", pl.col(column).cast(pl.Float64).alias("a")).unique(subset="event_ns", keep="last")
    right = new.select("event_ns", pl.col(column).cast(pl.Float64).alias("b")).unique(subset="event_ns", keep="last")
    both = left.join(right, on="event_ns", how="inner")
    changed = both.filter(~pl.col("a").eq_missing(pl.col("b")))
    ages: dict[str, int] = {}
    sizes: dict[str, int] = {}
    for event_ns, a, b in changed.iter_rows():
        age = _label(max(0, (fetched_ns - event_ns) // DAY_NS), AGE_ENDS, AGE_LABELS)
        ages[age] = ages.get(age, 0) + 1
        relative = None if a is None or b is None else abs(b - a) / max(abs(a), 1e-300)
        size = "null" if relative is None else _label(relative, SIZE_ENDS, SIZE_LABELS)
        sizes[size] = sizes.get(size, 0) + 1
    return RevisionCounts(
        both.height, changed.height, right.height - both.height, left.height - both.height, ages, sizes
    )


def settled_within(ages: Mapping[str, int]) -> int | None:
    """The smallest bucket end (days) by which `SETTLED_SHARE` of the changed rows had their value; None without a
    changed row, `NEVER` when that share is only reached past 30 days."""
    total = sum(ages.values())
    if total == 0:
        return None
    seen = 0
    for end, label in zip(AGE_ENDS, AGE_LABELS, strict=False):
        seen += ages.get(label, 0)
        if seen >= SETTLED_SHARE * total:
            return end
    return NEVER


def settle_days(by_source: Mapping[str, Mapping[str, int]]) -> int:
    """The rule fixed before the run: the largest `settled_within` over the whole-history sources; up to 7 days the
    value stays 7, up to 30 it becomes 30, past that `NEVER` (the pin design is looked at again). A source without a
    changed row is no evidence."""
    needs = [n for n in (settled_within(ages) for ages in by_source.values()) if n is not None]
    if NEVER in needs:
        return NEVER
    return SETTLE_DAYS if max(needs, default=0) <= SETTLE_DAYS else 30


def daily_activity(
    frame: pl.DataFrame, columns: Sequence[str], lo_ns: int, hi_ns: int
) -> tuple[list[float], list[float]]:
    """Per UTC day of [lo, hi) that has rows, in time order: (minutes with a row, the sum of `columns`)."""
    inside = frame.filter((pl.col("event_ns") >= lo_ns) & (pl.col("event_ns") < hi_ns))
    total = pl.sum_horizontal([pl.col(c).fill_null(0.0) for c in columns])
    per_day = (
        inside.group_by((pl.col("event_ns") // DAY_NS).alias("day"))
        .agg(pl.col("event_ns").n_unique().alias("minutes"), total.sum().alias("total"))
        .sort("day")
    )
    return [float(n) for n in per_day["minutes"]], [float(x) for x in per_day["total"]]


def level_shift(before: Sequence[float], after: Sequence[float]) -> float | None:
    """median(after) / median(before); None without days on a side or with a zero median before."""
    if not before or not after or median(before) == 0:
        return None
    return median(after) / median(before)
