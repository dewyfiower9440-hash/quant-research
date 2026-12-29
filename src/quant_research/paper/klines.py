"""D0's traded 1m klines as hourly bars for the paper process (tradepath2b, ADR-090).

D0 stores the closed 1m bars of the universe members in two sources (ADR-089, paper only, not registered: research
and the validator never read them): `binance.klines_1m` (hourly, forward) and `binance.klines_1m_backfill` (150
days before a symbol's first bar). A source is `<d0 root>/<source>/<UTC day>.jsonl.gz` (finished days, several
gzip members, so several header lines) plus `<source>/_parts/<UTC day>/*.jsonl.gz` (one part per run); the day is
the day of WRITING, so a backfill part written today holds bars of months ago (never bars of a later day: a bar is
stored after it closed). A cursor is saved after its part, so a killed run stores the same bars twice, and the
daily compaction removes parts while a reader lists them.

The reader gives HOURLY bars (open / high / low / close, volume, quote_volume, taker_buy_quote_volume, `minutes`,
`available_ns`): 150 days of 1m rows for a hundred symbols are 20 million rows, the hours are 360 thousand, and
1h / 4h / 1d bars built from whole hours equal the ones built from the minutes (sums of volumes can differ in the
last digits by the order of adding). `available_ns` is modelled as the bar's last minute + 2 minutes, the rule of
the bulk klines the backtest reads (`data.access`: interval start, one interval of lag); the time of receipt is
not used for it (a backfilled bar was received months after it closed) but nothing received after `now_ns` is
shown.

A file is never held whole: it is read in chunks of `CHUNK_ROWS` bars, each reduced to its hours at once (a
backfill day file holds over ten million bars; a million parsed bars took about half a GB). The hours of a file
are cached by (path, size). An hour two pieces (files, or chunks of one file) both hold minutes of is fine when
their spans follow each other and is read again minute by minute, each minute once, when they overlap; that second
reading keeps only the minutes of those hours and is cached too."""

from __future__ import annotations

import gzip
import json
import math
import zlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import polars as pl
import structlog

from quant_research.d0.store import utc_day

log = structlog.get_logger(__name__)
FORWARD_SOURCE = "binance.klines_1m"
BACKFILL_SOURCE = "binance.klines_1m_backfill"
# quant_research.d0.jobs.KLINE_COLUMNS (a test holds the two together; importing the jobs module would load httpx)
KLINE_COLUMNS: tuple[str, ...] = (
    "open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume", "count",
    "taker_buy_volume", "taker_buy_quote_volume", "ignore",
)  # fmt: skip
MINUTE_NS = 60 * 10**9
HOUR_NS = 60 * MINUTE_NS
MINUTE_MS = 60_000
AVAILABLE_LAG_NS = 2 * MINUTE_NS  # a 1m bar is visible at its open + 1 min + one interval of lag
LIST_ATTEMPTS = 3
CHUNK_ROWS = 100_000  # bars held as Python values at a time
MAX_LINE_CHARS = 8 * 2**20  # a D0 record is one response of at most 1,500 bars, well under a MiB
MAX_OPEN_MS = 4 * 10**12  # the year 2096: beyond it a time is no time (and its nanoseconds leave 64 bits)
MAX_NS = 2**63 - 1
_VALUE_AT = {"open": 1, "high": 2, "low": 3, "close": 4, "volume": 5, "quote_volume": 7, "taker_buy_quote_volume": 10}
_VALUES = tuple(_VALUE_AT)
_MINUTE_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "symbol": pl.String,
    "event_ns": pl.Int64,
    **dict.fromkeys(_VALUES, pl.Float64),
    "recv_ns": pl.Int64,
}
_PARTIAL_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "symbol": pl.String,
    "hour_ns": pl.Int64,
    **dict.fromkeys(_VALUES, pl.Float64),
    "minutes": pl.Int64,
    "first_ns": pl.Int64,
    "last_ns": pl.Int64,
    "recv_ns": pl.Int64,
    "file": pl.String,
    "piece": pl.Int64,
}
HOUR_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "symbol": pl.String,
    "event_ns": pl.Int64,
    **dict.fromkeys(_VALUES, pl.Float64),
    "minutes": pl.Int64,
    "available_ns": pl.Int64,
}
# what a damaged or foreign file raises while it is read: such a file is skipped and named, never the tick's end
_UNREADABLE = (OSError, EOFError, zlib.error, ValueError, RecursionError)


@dataclass(frozen=True, slots=True)
class KlineReport:
    """What the last reading left out (`KlineStore.report`); the tick puts it in its summary."""

    unreadable: tuple[str, ...] = ()  # files that could not be read whole
    dropped: int = 0  # rows and records that are no stored bar
    duplicates: int = 0  # minutes held more than once


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        out = float(value)
    except (ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def _bar(row: object, recv_ns: int) -> tuple[int, list[float]] | None:
    """(open time in ns, the values) of one stored bar, None for anything else: a row that is not a whole bar on a
    minute of this century, a value that is no finite number, a bar that had not closed when it was received."""
    if not isinstance(row, list):
        return None
    cells = cast(list[object], row)
    if len(cells) < len(KLINE_COLUMNS) - 1:
        return None
    opened = cells[0]
    if isinstance(opened, bool) or not isinstance(opened, int) or not 0 <= opened < MAX_OPEN_MS or opened % MINUTE_MS:
        return None
    event_ns = opened * 10**6
    if event_ns + MINUTE_NS > recv_ns:
        return None
    values = [_number(cells[at]) for at in _VALUE_AT.values()]
    if any(v is None for v in values):
        return None
    return event_ns, cast(list[float], values)


def _lines(path: Path) -> Iterator[str]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        while line := fh.readline(MAX_LINE_CHARS + 1):
            if len(line) > MAX_LINE_CHARS:
                raise ValueError(f"{path.name}: a line of over {MAX_LINE_CHARS} characters")
            yield line


def read_chunks(path: Path, *, only: frozenset[tuple[str, int]] | None = None) -> Iterator[tuple[pl.DataFrame, int]]:
    """(minute bars, rows and records dropped) of one part or daily file, at most about `CHUNK_ROWS` bars at a
    time (a chunk ends with a record). `only` keeps the bars of those (symbol, hour start) alone. A minute can be
    in a chunk more than once. Raises what `_UNREADABLE` lists on a file that cannot be read whole."""
    columns: dict[str, list[object]] = {name: [] for name in _MINUTE_SCHEMA}
    dropped = 0
    for line in _lines(path):
        obj = json.loads(line)
        if not isinstance(obj, dict):
            dropped += 1
            continue
        record = cast(dict[str, object], obj)
        if "header" in record:
            continue
        recv, payload = record.get("recv_ns"), record.get("payload")
        if isinstance(recv, bool) or not isinstance(recv, int) or not 0 <= recv <= MAX_NS:
            dropped += 1
            continue
        if not isinstance(payload, dict):
            dropped += 1
            continue
        body = cast(dict[str, object], payload)
        symbol, rows = body.get("symbol"), body.get("rows")
        if not isinstance(symbol, str) or not isinstance(rows, list):
            dropped += 1
            continue
        if body.get("columns") != list(KLINE_COLUMNS):
            dropped += 1
            continue
        for row in cast(list[object], rows):
            bar = _bar(row, recv)
            if bar is None:
                dropped += 1
                continue
            if only is not None and (symbol, bar[0] // HOUR_NS * HOUR_NS) not in only:
                continue
            columns["symbol"].append(symbol)
            columns["event_ns"].append(bar[0])
            for name, value in zip(_VALUES, bar[1], strict=True):
                columns[name].append(value)
            columns["recv_ns"].append(recv)
        if len(columns["symbol"]) >= CHUNK_ROWS:
            yield pl.DataFrame(columns, schema=_MINUTE_SCHEMA), dropped
            columns = {name: [] for name in _MINUTE_SCHEMA}
            dropped = 0
    yield pl.DataFrame(columns, schema=_MINUTE_SCHEMA), dropped


def _once(minutes: pl.DataFrame) -> pl.DataFrame:
    """Each (symbol, minute) once: the first receipt."""
    return minutes.sort(["symbol", "event_ns", "recv_ns"]).unique(
        subset=["symbol", "event_ns"], keep="first", maintain_order=True
    )


def _hour_aggs() -> list[pl.Expr]:
    return [
        pl.col("open").first(),
        pl.col("high").max(),
        pl.col("low").min(),
        pl.col("close").last(),
        pl.col("volume").sum(),
        pl.col("quote_volume").sum(),
        pl.col("taker_buy_quote_volume").sum(),
    ]


def _partials(minutes: pl.DataFrame, name: str, piece: int) -> pl.DataFrame:
    """One row per (symbol, hour) of a chunk's minutes (each once, sorted), with the span of minutes it holds."""
    if minutes.height == 0:
        return pl.DataFrame(schema=_PARTIAL_SCHEMA)
    hour = (pl.col("event_ns") // HOUR_NS * HOUR_NS).alias("hour_ns")
    return (
        minutes.group_by("symbol", hour, maintain_order=True)
        .agg(
            *_hour_aggs(),
            pl.len().cast(pl.Int64).alias("minutes"),
            pl.col("event_ns").min().alias("first_ns"),
            pl.col("event_ns").max().alias("last_ns"),
            pl.col("recv_ns").max().alias("recv_ns"),
        )
        .with_columns(pl.lit(name).alias("file"), pl.lit(piece, dtype=pl.Int64).alias("piece"))
        .select(list(_PARTIAL_SCHEMA))
    )


@dataclass
class KlineStore:
    """Hourly bars of D0's klines; one per process (the per-file cache lives across ticks)."""

    d0_root: Path
    _cache: dict[tuple[str, int], tuple[pl.DataFrame, int, int]] = field(default_factory=lambda: {})
    _again: dict[tuple[str, int], tuple[frozenset[tuple[str, int]], pl.DataFrame]] = field(default_factory=lambda: {})
    files_parsed: int = 0
    chunks_read: int = 0
    dropped: int = 0  # rows and records the files of the last call held that are no stored bar
    duplicates: int = 0  # minutes the files of the last call held more than once
    unreadable: list[str] = field(default_factory=list[str])  # files of the last call that could not be read

    def report(self) -> KlineReport:
        return KlineReport(tuple(self.unreadable), self.dropped, self.duplicates)

    def list_files(self, first_ns: int) -> list[Path]:
        """Every file that can hold a bar from `first_ns` on: the files written that day or later, in both sources
        (a file holds only bars that had closed when it was written). Parts before daily files: the compaction
        writes the daily file and then removes the parts, so a part that went meanwhile is missed when it is read
        (and everything is listed again) and never left out without a word."""
        return source_files(self.d0_root, (BACKFILL_SOURCE, FORWARD_SOURCE), first_ns)

    def _file(self, path: Path) -> tuple[pl.DataFrame, int, int]:
        key = (str(path), path.stat().st_size)
        hit = self._cache.get(key)
        if hit is None:
            pieces: list[pl.DataFrame] = []
            dropped = duplicates = 0
            for piece, (minutes, bad) in enumerate(read_chunks(path)):
                self.chunks_read += 1
                once = _once(minutes)
                pieces.append(_partials(once, str(path), piece))
                dropped += bad
                duplicates += minutes.height - once.height
            self.files_parsed += 1
            hit = (pl.concat(pieces), dropped, duplicates)
            self._cache[key] = hit
        return hit

    def _read(self, first_ns: int) -> list[pl.DataFrame]:
        """The partial hours of every file. FileNotFoundError when a listed file was gone (compaction)."""
        parts: list[pl.DataFrame] = []
        dropped = duplicates = 0
        unreadable: list[str] = []
        keep: set[tuple[str, int]] = set()
        for path in self.list_files(first_ns):
            try:
                partial, bad, twice = self._file(path)
                keep.add((str(path), path.stat().st_size))
            except FileNotFoundError:
                raise
            except _UNREADABLE as e:  # a truncated or foreign file: skipped and named
                log.warning("paper.klines_file_unreadable", file=str(path), error=type(e).__name__)
                unreadable.append(path.name)
                continue
            parts.append(partial)
            dropped += bad
            duplicates += twice
        for key in [k for k in self._cache if k not in keep]:  # compacted parts, files that left the window
            del self._cache[key]
        self.dropped, self.duplicates, self.unreadable = dropped, duplicates, unreadable
        return parts

    def hours(self, symbols: Sequence[str], first_ns: int, last_ns: int, *, now_ns: int) -> pl.DataFrame:
        """Hourly bars of `symbols` whose hour starts in [first_ns's hour, last_ns], built from the minutes
        received by `now_ns`, sorted by (symbol, event_ns). An hour that is not whole yet is a bar of the minutes
        it has (`minutes` < 60), visible from its last minute + 2 min like any other. `now_ns` is the present in
        the process; with a PAST `now_ns` (a replay) the cut is per piece of an hour, not per minute: a piece that
        also holds a minute received after `now_ns` is left out whole, so such an hour can be short or missing
        where a live tick at that time had the earlier minutes (never a minute from the future)."""
        for _ in range(LIST_ATTEMPTS):
            try:
                return self._hours(self._read(first_ns), symbols, first_ns, last_ns, now_ns=now_ns)
            except FileNotFoundError:  # the daily compaction took a part: list again
                continue
        raise OSError(f"D0 kline files under {self.d0_root} kept changing during {LIST_ATTEMPTS} listings")

    def _hours(
        self, parts: list[pl.DataFrame], symbols: Sequence[str], first_ns: int, last_ns: int, *, now_ns: int
    ) -> pl.DataFrame:
        wanted = (
            pl.col("symbol").is_in(list(symbols))
            & pl.col("hour_ns").is_between(first_ns // HOUR_NS * HOUR_NS, last_ns)
            & (pl.col("recv_ns") <= now_ns)
        )
        held = [p.filter(wanted) for p in parts]
        held = [p for p in held if p.height]
        if not held:
            self._again.clear()
            return pl.DataFrame(schema=HOUR_SCHEMA)
        frame = pl.concat(held).sort(["symbol", "hour_ns", "first_ns", "file", "piece"])
        key = ["symbol", "hour_ns"]
        # two pieces hold minutes of the same hour: fine when their spans follow each other (the backfill ends
        # where the forward job began, a chunk ends inside an hour), minute by minute when they overlap (a bar
        # stored twice)
        frame = frame.with_columns(
            (pl.col("first_ns") <= pl.col("last_ns").shift(1).over(key)).fill_null(False).any().over(key).alias("_x")
        )
        clean = frame.filter(~pl.col("_x"))
        merged = clean.group_by(key, maintain_order=True).agg(
            *_hour_aggs(), pl.col("minutes").sum(), pl.col("last_ns").max()
        )
        crossed = frame.filter(pl.col("_x"))
        if crossed.height:
            again = self._minute_by_minute(crossed, now_ns=now_ns)
            self.duplicates += int(crossed["minutes"].cast(pl.Int64).sum()) - int(again["minutes"].cast(pl.Int64).sum())
            merged = pl.concat([merged, again]).sort(key)
        else:
            self._again.clear()
        return merged.select(
            "symbol",
            pl.col("hour_ns").alias("event_ns"),
            *_VALUES,
            "minutes",
            (pl.col("last_ns") + AVAILABLE_LAG_NS).alias("available_ns"),
        )

    def _minute_by_minute(self, crossed: pl.DataFrame, *, now_ns: int) -> pl.DataFrame:
        """The hours of `crossed` from the minutes of the files that hold them, each minute once. A file is read
        again only when it or the hours asked of it changed. FileNotFoundError when a file was gone."""
        rows: list[pl.DataFrame] = []
        keep: set[tuple[str, int]] = set()
        for name in sorted(set(crossed["file"].to_list())):
            mine = crossed.filter(pl.col("file") == name).select("symbol", "hour_ns").unique()
            only = frozenset((str(s), int(h)) for s, h in mine.iter_rows())
            path = Path(name)
            key = (name, path.stat().st_size)
            hit = self._again.get(key)
            if hit is None or hit[0] != only:
                hit = (only, pl.concat([minutes for minutes, _bad in read_chunks(path, only=only)]))
                self._again[key] = hit
            keep.add(key)
            rows.append(hit[1].filter(pl.col("recv_ns") <= now_ns))
        for key in [k for k in self._again if k not in keep]:
            del self._again[key]
        once = _once(pl.concat(rows)).with_columns((pl.col("event_ns") // HOUR_NS * HOUR_NS).alias("hour_ns"))
        return once.group_by("symbol", "hour_ns", maintain_order=True).agg(
            *_hour_aggs(), pl.len().cast(pl.Int64).alias("minutes"), pl.col("event_ns").max().alias("last_ns")
        )


# --- tradepath3a (ADR-093): D0's mark 1m klines and funding settlements, minute by minute ---------------
MARK_SOURCE = "binance.mark_klines_1m"
FUNDING_SOURCE = "binance.funding_settled"
MARK_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "symbol": pl.String,
    "event_ns": pl.Int64,  # the minute's open
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "recv_ns": pl.Int64,
}
SETTLEMENT_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "symbol": pl.String,
    "event_ns": pl.Int64,  # the exchange's funding time, as given (it can lie past the hour)
    "rate": pl.Float64,
    "mark_price": pl.Float64,  # the record's own mark price; null when it holds no positive number
    "recv_ns": pl.Int64,
}


def source_files(d0_root: Path, sources: Sequence[str], first_ns: int) -> list[Path]:
    """Every file of `sources` that can hold a record from `first_ns` on: the files written that day or later.
    Parts before daily files: the compaction writes the daily file and then removes the parts, so a part that
    went meanwhile is missed when it is read (and everything is listed again) and never left out without a
    word."""
    since = utc_day(first_ns)
    parts: list[Path] = []
    daily: list[Path] = []
    for source in sources:
        for day in sorted((d0_root / source).glob("_parts/*")):
            if day.name >= since:
                parts.extend(sorted(day.glob("*.jsonl.gz")))
    for source in sources:
        base = d0_root / source
        daily.extend(sorted(p for p in base.glob("*.jsonl.gz") if p.name.removesuffix(".jsonl.gz") >= since))
    return parts + daily


def read_settlements(path: Path) -> tuple[pl.DataFrame, int]:
    """(settlements, rows and records dropped) of one file of `binance.funding_settled`. A row is kept when it
    is its record's symbol's, its funding time is a time and its rate a finite number."""
    columns: dict[str, list[object]] = {name: [] for name in SETTLEMENT_SCHEMA}
    dropped = 0
    for line in _lines(path):
        obj = json.loads(line)
        if not isinstance(obj, dict):
            dropped += 1
            continue
        record = cast(dict[str, object], obj)
        if "header" in record:
            continue
        recv, payload = record.get("recv_ns"), record.get("payload")
        if (
            isinstance(recv, bool)
            or not isinstance(recv, int)
            or not 0 <= recv <= MAX_NS
            or not isinstance(payload, dict)
        ):
            dropped += 1
            continue
        body = cast(dict[str, object], payload)
        symbol, rows = body.get("symbol"), body.get("rows")
        if not isinstance(symbol, str) or not isinstance(rows, list):
            dropped += 1
            continue
        for raw in cast(list[object], rows):
            row = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
            at_ms, rate = row.get("fundingTime"), _number(row.get("fundingRate"))
            if row.get("symbol") != symbol or rate is None:
                dropped += 1
                continue
            if isinstance(at_ms, bool) or not isinstance(at_ms, int) or not 0 <= at_ms < MAX_OPEN_MS:
                dropped += 1
                continue
            mark = _number(row.get("markPrice"))
            columns["symbol"].append(symbol)
            columns["event_ns"].append(at_ms * 10**6)
            columns["rate"].append(rate)
            columns["mark_price"].append(mark if mark is not None and mark > 0 else None)
            columns["recv_ns"].append(recv)
    return pl.DataFrame(columns, schema=SETTLEMENT_SCHEMA), dropped


def _read_marks(path: Path) -> tuple[pl.DataFrame, int]:
    pieces: list[pl.DataFrame] = []
    dropped = 0
    for minutes, bad in read_chunks(path):
        pieces.append(minutes.select(list(MARK_SCHEMA)))
        dropped += bad
    return pl.concat(pieces), dropped


@dataclass(slots=True)
class MinuteStore:
    """D0's mark 1m bars and funding settlements for the paper process's liquidation check and funding cash
    flow; one per process (a file is parsed once and kept while it is listed)."""

    d0_root: Path
    _cache: dict[tuple[str, int], tuple[pl.DataFrame, int]] = field(default_factory=lambda: {})
    files_parsed: int = 0
    _last: KlineReport = field(default_factory=KlineReport)

    def report(self) -> KlineReport:
        """What the last call left out: files it could not read, rows it dropped, records held more than once."""
        return self._last

    def _frames(
        self, source: str, first_ns: int, parse: Callable[[Path], tuple[pl.DataFrame, int]]
    ) -> tuple[list[pl.DataFrame], int, list[str]]:
        frames: list[pl.DataFrame] = []
        dropped = 0
        unreadable: list[str] = []
        keep: set[tuple[str, int]] = set()
        for path in source_files(self.d0_root, (source,), first_ns):
            key = (str(path), path.stat().st_size)
            hit = self._cache.get(key)
            if hit is None:
                try:
                    hit = parse(path)
                except FileNotFoundError:
                    raise
                except _UNREADABLE as e:  # a truncated or foreign file: skipped and named
                    log.warning("paper.minutes_file_unreadable", file=str(path), error=type(e).__name__)
                    unreadable.append(path.name)
                    continue
                self.files_parsed += 1
                self._cache[key] = hit
            keep.add(key)
            frames.append(hit[0])
            dropped += hit[1]
        prefix = str(self.d0_root / source)
        for key in [k for k in self._cache if k[0].startswith(prefix) and k not in keep]:
            del self._cache[key]  # compacted parts, files that left the window
        return frames, dropped, unreadable

    def _read(
        self,
        source: str,
        schema: dict[str, pl.DataType | type[pl.DataType]],
        parse: Callable[[Path], tuple[pl.DataFrame, int]],
        symbols: Sequence[str],
        first_ns: int,
        last_ns: int,
        now_ns: int,
    ) -> pl.DataFrame:
        for _ in range(LIST_ATTEMPTS):
            try:
                frames, dropped, unreadable = self._frames(source, first_ns, parse)
            except FileNotFoundError:  # the daily compaction took a part: list again
                continue
            every = pl.concat(frames) if frames else pl.DataFrame(schema=schema)
            once = _once(every)
            self._last = KlineReport(tuple(unreadable), dropped, every.height - once.height)
            return once.filter(
                pl.col("symbol").is_in(list(symbols))
                & pl.col("event_ns").is_between(first_ns, last_ns)
                & (pl.col("recv_ns") <= now_ns)
            )
        raise OSError(f"D0 files of {source} under {self.d0_root} kept changing during {LIST_ATTEMPTS} listings")

    def mark_minutes(self, symbols: Sequence[str], first_ns: int, last_ns: int, *, now_ns: int) -> pl.DataFrame:
        """The closed 1m MARK bars of `symbols` that open in [first_ns, last_ns] and were received by `now_ns`
        (`MARK_SCHEMA`, sorted by symbol and minute; each minute once, the first receipt)."""
        return self._read(MARK_SOURCE, MARK_SCHEMA, _read_marks, symbols, first_ns, last_ns, now_ns)

    def settlements(self, symbols: Sequence[str], first_ns: int, last_ns: int, *, now_ns: int) -> pl.DataFrame:
        """The funding settlements of `symbols` in [first_ns, last_ns] received by `now_ns` (`SETTLEMENT_SCHEMA`,
        sorted by symbol and time; each settlement once, the first receipt)."""
        return self._read(FUNDING_SOURCE, SETTLEMENT_SCHEMA, read_settlements, symbols, first_ns, last_ns, now_ns)
