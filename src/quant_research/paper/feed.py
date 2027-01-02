"""Paper market feed from the collected 1 s top-of-book samples (Phase 6 step 16; v2.2 A1 memory bound).

The T0 collector stores `binance.um.book_ticker_1s` (ADR-003); the paper engine builds 1-minute mid-price
bars from it (open/high/low/close of the mid, volume = sample count, quote_volume = displayed notional) for
the daily health check; no panel is assembled from them any more (tradepath2c).
Fills are simulated against the raw quotes that arrived after the order (`quotes_after`).
Only compacted lake files are read: raw segments are hourly and become compactable one minute after their
hour ends (compaction runs every 10 min), so the lake lags real time by roughly 61-71 minutes.
The paper tick therefore waits for `coverage_ns()` instead of the wall clock.

Since tradepath2b (ADR-090) the tick DECIDES on D0's traded 1m klines instead (`klines`, `panel_from_klines`,
`members`): the quote bars above serve the fills and the daily health check only. The quote-bar panels and the
monthly bulk liquidity the tick used before that were removed by tradepath2c.

Memory (analysis A-1): a 45-day window of 1 s samples is tens of millions of rows. `LakeFeed` never
concatenates raw quotes over the decision window: it reduces each immutable lake file to partial minute bars
on its own (one file in memory at a time), caches the result per (file, size, symbols) for the life of the
process, and merges the partial bars. Raw quotes are read only for the short fill window of open orders."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, cast

import polars as pl

from quant_research.backtest.panel import MINUTE_NS, Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.capture.compress import hour_end_ns
from quant_research.catalog.store import Catalog
from quant_research.catalog.universe_load import PIT_RULE_V3, read_small_json, v3_load_problem
from quant_research.catalog.universe_v3 import LOADED_FILE
from quant_research.data.lake import read_lake_file, read_lake_rows, segment_stem
from quant_research.paper.engine import Quote
from quant_research.paper.klines import KlineReport, KlineStore, MinuteStore

BOOK_TICKER = "binance.um.book_ticker_1s"
HOUR_NS = 3_600 * 10**9
QUOTE_COLUMNS = ("symbol", "event_ns", "received_ns", "bid_price", "bid_qty", "ask_price", "ask_qty")
_QUOTE_SCHEMA = {
    "symbol": pl.String,
    "event_ns": pl.Int64,
    "received_ns": pl.Int64,
    "bid_price": pl.Float64,
    "bid_qty": pl.Float64,
    "ask_price": pl.Float64,
    "ask_qty": pl.Float64,
}
_BAR_SCHEMA = {
    "symbol": pl.String,
    "event_ns": pl.Int64,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "quote_volume": pl.Float64,
    "available_ns": pl.Int64,
}


@dataclass(frozen=True, slots=True)
class FeedWindow:
    first_ns: int
    last_ns: int


def _day(ns: int) -> str:
    return datetime.fromtimestamp(ns / 1e9, UTC).strftime("%Y-%m-%d")


def lake_files(data_root: Path, dataset_id: str, window: FeedWindow) -> list[Path]:
    """Lake files whose day folder may overlap the window (the folder name is the UTC day)."""
    lo, hi = _day(window.first_ns), _day(window.last_ns)
    out: list[Path] = []
    for day_dir in sorted((data_root / "lake" / dataset_id).glob("*")):
        if lo <= day_dir.name <= hi:
            out.extend(sorted(day_dir.glob("*.parquet")))
    return out


def load_quotes(data_root: Path, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
    """Raw quotes of a (short) window, e.g. the fill window of one open order. Not for the decision window: the
    window filter is pushed down to each file's scan, so only the matching rows are materialised."""
    predicate = pl.col("symbol").is_in(symbols) & pl.col("received_ns").is_between(window.first_ns, window.last_ns)
    parts = [read_lake_rows(f, QUOTE_COLUMNS, predicate) for f in lake_files(data_root, BOOK_TICKER, window)]
    parts = [p for p in parts if p.height]
    if not parts:
        return pl.DataFrame(schema=_QUOTE_SCHEMA)
    return pl.concat(parts, how="diagonal_relaxed").sort(["symbol", "received_ns"])


def _partial_bars(quotes: pl.DataFrame) -> pl.DataFrame:
    """Minute bars of the mid plus the first receipt of each bar, so bars of adjacent files can be merged."""
    q = quotes.with_columns(
        ((pl.col("bid_price") + pl.col("ask_price")) / 2).alias("mid"),
        (pl.col("received_ns") // MINUTE_NS * MINUTE_NS).alias("event_ns"),
        ((pl.col("bid_price") * pl.col("bid_qty") + pl.col("ask_price") * pl.col("ask_qty")) / 2).alias("notional"),
    ).sort(["symbol", "received_ns"])
    return q.group_by("symbol", "event_ns", maintain_order=True).agg(
        pl.col("mid").first().alias("open"),
        pl.col("mid").max().alias("high"),
        pl.col("mid").min().alias("low"),
        pl.col("mid").last().alias("close"),
        pl.len().cast(pl.Float64).alias("volume"),
        pl.col("notional").sum().alias("quote_volume"),
        pl.col("received_ns").max().alias("available_ns"),
        pl.col("received_ns").min().alias("first_ns"),
    )


def merge_partial_bars(parts: list[pl.DataFrame]) -> pl.DataFrame:
    """Combine partial bars of the same minute from several files (open = earliest, close = latest)."""
    parts = [p for p in parts if p.height]
    if not parts:
        return pl.DataFrame(schema=_BAR_SCHEMA)
    frame = pl.concat(parts, how="vertical_relaxed").sort(["symbol", "event_ns", "first_ns"])
    return (
        frame.group_by("symbol", "event_ns", maintain_order=True)
        .agg(
            pl.col("open").first(),
            pl.col("high").max(),
            pl.col("low").min(),
            pl.col("close").sort_by("available_ns").last(),
            pl.col("volume").sum(),
            pl.col("quote_volume").sum(),
            pl.col("available_ns").max(),
        )
        .sort(["symbol", "event_ns"])
    )


def mid_minute_bars(quotes: pl.DataFrame) -> pl.DataFrame:
    """1m bars of the mid price per symbol, in the shape `assemble` expects (available_ns = last receipt)."""
    if quotes.height == 0:
        return pl.DataFrame(schema=_BAR_SCHEMA)
    return merge_partial_bars([_partial_bars(quotes)])


def newest_bar(now_ns: int, config: PanelConfig) -> int:
    """Start of the newest bar whose decision (bar end + the decision delay) is not after `now_ns`."""
    tf = config.timeframe_ns
    return (now_ns - config.decision_delay_ns) // tf * tf - tf


def panel_from_klines(
    hours: pl.DataFrame,
    symbols: list[str],
    config: PanelConfig,
    *,
    first_bar_ns: int,
    last_bar_ns: int,
    members: pl.DataFrame | None = None,
) -> Panel:
    """The backtest's panel (`assemble`, stale bars marked, the universe rule's member spans) from D0's traded
    klines (tradepath2b). `hours` are whole-hour bars (`paper.klines`): the 1h / 4h / 1d feature bars built from
    them are the ones built from the minutes. The execution columns (`exec_*`, `complete`) are NOT the backtest's
    here (they need the minutes after the decision, which do not exist yet for the newest one): the paper path
    reads targets only, which do not depend on them."""
    decisions = decision_grid(first_bar_ns, last_bar_ns, config)
    frame = assemble(decisions, symbols, hours, config, members=members, mark_stale=True)
    return Panel(frame, settlements(None, None), [("paper-klines", hours.height)], config, universe=PIT_RULE_V3)


def quotes_after(quotes: pl.DataFrame, symbol: str, since_ns: int, *, until_ns: int | None = None) -> list[Quote]:
    f = quotes.filter((pl.col("symbol") == symbol) & (pl.col("received_ns") >= since_ns))
    if until_ns is not None:
        f = f.filter(pl.col("received_ns") <= until_ns)
    return [
        Quote(symbol, int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        for r in f.select("received_ns", "bid_price", "bid_qty", "ask_price", "ask_qty").sort("received_ns").iter_rows()
    ]


def latest_mid(quotes: pl.DataFrame, symbol: str, at_ns: int) -> float | None:
    f = quotes.filter((pl.col("symbol") == symbol) & (pl.col("received_ns") <= at_ns)).sort("received_ns")
    if f.height == 0:
        return None
    row = f.tail(1).row(0, named=True)
    return (float(row["bid_price"]) + float(row["ask_price"])) / 2


def bar_mid(bars: pl.DataFrame, symbol: str, at_ns: int) -> float | None:
    """The last mid known at `at_ns` from minute bars (close of the latest bar available by then)."""
    f = bars.filter((pl.col("symbol") == symbol) & (pl.col("available_ns") <= at_ns)).sort("available_ns")
    if f.height == 0:
        return None
    return float(f.tail(1).row(0, named=True)["close"])


SYMBOLS_FILE = "run/universe-symbols.json"  # what the collectors read (`tools/export_universe_symbols.py`)
STALE_GRACE_DAY = 10  # ADR-096 decision 6: an initial prior, re-tuned by the unattended-refresh plan


def _month_start(year: int, month: int) -> datetime:
    return datetime(year + (month - 1) // 12, (month - 1) % 12 + 1, 1, tzinfo=UTC)


def universe_stale_problem(as_of: str, now_ns: int) -> str | None:
    """Why a v3 load whose as-of day is `as_of` (YYYY-MM-DD) is too old to decide on at `now_ns`, or None
    (univ3b, ADR-096 decision 6). The load must reach the last day of the month before this one: then this
    month's members are in. Through the 10th (`STALE_GRACE_DAY`) the end of the month before that is enough,
    because the source's universe report of a new month only appears from the 3rd."""
    now = datetime.fromtimestamp(now_ns // 10**9, UTC)
    months = now.year * 12 + now.month - 1  # months since year 0, this month
    need = _month_start(0, months + 1 - (1 if now.day <= STALE_GRACE_DAY else 0)) - timedelta(days=1)
    try:
        have = datetime.strptime(as_of, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        return f"the v3 load's as-of day {as_of!r} is not a day"
    if have < need:
        return f"the v3 members are as of {as_of}, before {need:%Y-%m-%d}: refresh with tools/universe_v3.py"
    return None


def symbols_rule_problem(path: Path) -> str | None:
    """Why the collectors are not known to receive the v3 members, or None: the symbols file they read must say
    it was exported from rule v3 (ADR-096 decision 5). A file of another rule means D0 and T0 collect other
    symbols than the ones the tick would decide on."""
    try:
        doc = read_small_json(path)
    except (OSError, ValueError, RecursionError) as e:
        return f"{SYMBOLS_FILE} cannot be read ({type(e).__name__})"
    rule = cast(dict[str, object], doc).get("rule") if isinstance(doc, dict) else None
    if rule != PIT_RULE_V3:
        named = repr(str(rule)[:64])  # a value from the data root: never echoed at its own length
        return f"{SYMBOLS_FILE} was exported from {named}, not {PIT_RULE_V3}: run tools/export_universe_symbols.py"
    return None


class MarketFeed(Protocol):
    def bars(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        """1m bars of the quote mid (the daily health check's closes; decisions read `klines`)."""
        ...

    def klines(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        """Hourly bars of the TRADED 1m klines D0 collects (`paper.klines.HOUR_SCHEMA`), received by the
        window's end: what the paper decisions read (tradepath2b)."""
        ...

    def kline_report(self) -> KlineReport:
        """What the last `klines` call left out: files it could not read, rows it dropped, minutes held twice."""
        ...

    def members(self) -> pl.DataFrame | None:
        """The member spans of universe v3 (symbol, from_ns, to_ns); None when there is no catalog."""
        ...

    def universe_problems(self, now_ns: int) -> dict[str, str]:
        """Why no strategy may be decided on those members, by summary key; empty = they may (univ3b)."""
        ...

    def mark_minutes(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        """The closed 1m MARK bars D0 collects (`paper.klines.MARK_SCHEMA`) that open inside the window and
        were received by its end: the liquidation check and the price of a settlement (tradepath3a)."""
        ...

    def settlements(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        """The funding settlements D0 collects (`paper.klines.SETTLEMENT_SCHEMA`) inside the window, received
        by its end (tradepath3a)."""
        ...

    def quotes(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame: ...

    def covers(self, window: FeedWindow) -> bool:
        """True when every quote of the window is readable (nothing of it is still waiting for compaction)."""
        ...


@dataclass
class LakeFeed:
    """Bars over a long window with one lake file in memory at a time; cached per file for the process."""

    data_root: Path
    _cache: dict[tuple[str, int, tuple[str, ...]], pl.DataFrame] = field(default_factory=lambda: {})
    files_read: int = 0
    max_file_rows: int = 0
    _coverage: tuple[tuple[str, int], int | None] | None = None
    _klines: KlineStore | None = None
    _minutes: MinuteStore | None = None

    def kline_store(self) -> KlineStore:
        if self._klines is None:
            self._klines = KlineStore(self.data_root / "d0")
        return self._klines

    def klines(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        return self.kline_store().hours(symbols, window.first_ns, window.last_ns, now_ns=window.last_ns)

    def kline_report(self) -> KlineReport:
        return self.kline_store().report()

    def minute_store(self) -> MinuteStore:
        if self._minutes is None:
            self._minutes = MinuteStore(self.data_root / "d0")
        return self._minutes

    def mark_minutes(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        return self.minute_store().mark_minutes(symbols, window.first_ns, window.last_ns, now_ns=window.last_ns)

    def settlements(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        return self.minute_store().settlements(symbols, window.first_ns, window.last_ns, now_ns=window.last_ns)

    def members(self) -> pl.DataFrame | None:
        """Universe v3's member spans from the catalog (read-only), as `backtest.panel.membership_spans` reads
        them. None without a catalog: then the caller's symbols are all members."""
        path = self.data_root / "meta" / "catalog.db"
        if not path.exists():
            return None
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "select i.venue_symbol, m.from_ns, m.to_ns from universe_membership m join instrument i "
                "using (instrument_id) where m.rule_version = ? and i.venue = 'binance'",
                (PIT_RULE_V3,),
            ).fetchall()
        finally:
            conn.close()
        return pl.DataFrame(
            {"symbol": [r[0] for r in rows], "from_ns": [r[1] for r in rows], "to_ns": [r[2] for r in rows]},
            schema={"symbol": pl.String, "from_ns": pl.Int64, "to_ns": pl.Int64},
        )

    def universe_problems(self, now_ns: int) -> dict[str, str]:
        """Why no strategy may be decided on the catalog's v3 members (univ3b, ADR-096 decisions 4 to 6), by
        summary key: `universe_invalid` (the rows are not the rule's: the pinned past, the last load's record),
        `universe_stale` (the load is too old), `universe_symbols_mismatch` (the collectors read another rule's
        symbols). Empty without a catalog: the tick then says `no_universe`."""
        path = self.data_root / "meta" / "catalog.db"
        if not path.exists():
            return {}
        out: dict[str, str] = {}
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            invalid = v3_load_problem(Catalog(conn), self.data_root)
        finally:
            conn.close()
        if invalid is not None:
            out["universe_invalid"] = invalid
        else:  # the record is readable and the rows' own: its as-of day says how old the members are
            try:  # a second read of a file the data root can replace: never a crash out of the tick
                record = read_small_json(self.data_root / LOADED_FILE)
            except (OSError, ValueError, RecursionError) as e:
                record = None
                out["universe_invalid"] = f"the v3 load record cannot be read again ({type(e).__name__})"
            else:
                if not isinstance(record, dict):
                    out["universe_invalid"] = "the v3 load record is no record any more"
                else:
                    as_of = str(cast(dict[str, object], record).get("as_of"))[:20]
                    if (stale := universe_stale_problem(as_of, now_ns)) is not None:
                        out["universe_stale"] = stale
        if (mismatch := symbols_rule_problem(self.data_root / SYMBOLS_FILE)) is not None:
            out["universe_symbols_mismatch"] = mismatch
        return out

    def _file_bars(self, path: Path, symbols: tuple[str, ...]) -> pl.DataFrame:
        key = (str(path), path.stat().st_size, symbols)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        raw = read_lake_file(path, QUOTE_COLUMNS)
        self.files_read += 1
        self.max_file_rows = max(self.max_file_rows, raw.height)
        part = raw.filter(pl.col("symbol").is_in(list(symbols)))
        bars = _partial_bars(part) if part.height else pl.DataFrame(schema={**_BAR_SCHEMA, "first_ns": pl.Int64})
        self._cache[key] = bars
        return bars

    def bars(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        """Minute bars that started in the window and were complete by its end (`available_ns <= last_ns`: no
        bar is visible before its last quote arrived). Partial bars are cut per file and cached, so a window
        that starts mid-minute may drop or shorten that first minute (the paper decision grid starts later)."""
        files = lake_files(self.data_root, BOOK_TICKER, window)
        syms = tuple(sorted(symbols))
        keep = {(str(f), f.stat().st_size, syms) for f in files}
        for key in [k for k in self._cache if k not in keep]:  # files that left the window, other symbol sets
            del self._cache[key]
        parts = [
            b.filter(pl.col("first_ns").is_between(window.first_ns, window.last_ns))
            for b in (self._file_bars(f, syms) for f in files)
        ]
        merged = merge_partial_bars(parts)
        return merged.filter(pl.col("available_ns") <= window.last_ns)

    def quotes(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        return load_quotes(self.data_root, symbols, window)

    def covers(self, window: FeedWindow) -> bool:
        """The lake reaches the window's end AND every raw segment whose hour overlaps the window has its lake
        file (same stem). The newest file alone is not enough: compaction skips a failed segment and goes on,
        so a later hour can be in the lake while an earlier one is not (review 3)."""
        top = self.coverage_ns()
        if top is None or top < window.last_ns:
            return False
        lake = {f.stem for f in lake_files(self.data_root, BOOK_TICKER, window)} | self._compacted_stems()
        lo, hi = _day(window.first_ns - HOUR_NS), _day(window.last_ns)
        for day in sorted((self.data_root / "raw" / BOOK_TICKER).glob("*")):
            if not (lo <= day.name <= hi):
                continue
            for seg in day.glob("*.jsonl*"):
                if seg.name.endswith(".tmp"):
                    continue
                end = hour_end_ns(seg.name.removesuffix(".gz"))
                if end is None or end <= window.first_ns or end - HOUR_NS > window.last_ns:
                    continue
                if segment_stem(seg) not in lake:
                    return False
        return True

    def _compacted_stems(self) -> set[str]:
        """Stems the compactor recorded (read-only catalog). A segment with 0 rows (e.g. the header-only segment
        of a collector restart) is recorded WITHOUT a lake file, so the lake folder alone cannot prove it done."""
        path = self.data_root / "meta" / "catalog.db"
        if not path.exists():
            return set()
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            rows = conn.execute("select stem from compacted_segment where dataset_id = ?", (BOOK_TICKER,)).fetchall()
        finally:
            conn.close()
        return {str(r[0]) for r in rows}

    def coverage_ns(self) -> int | None:
        """The latest `received_ns` in the newest compacted lake file (one small read, cached per file)."""
        days = sorted(d for d in (self.data_root / "lake" / BOOK_TICKER).glob("*") if d.is_dir())
        for day in reversed(days):
            files = sorted(day.glob("*.parquet"))
            if not files:
                continue
            newest = max(files, key=lambda f: f.name)
            key = (str(newest), newest.stat().st_size)
            if self._coverage is None or self._coverage[0] != key:
                top = read_lake_file(newest, ("received_ns",))["received_ns"].max()
                self._coverage = (key, int(top) if isinstance(top, int) else None)
            return self._coverage[1]
        return None
