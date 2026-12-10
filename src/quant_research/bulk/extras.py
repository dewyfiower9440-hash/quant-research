"""T1 extra bulk data from data.binance.vision (design v2.1 §5.5 T1; phase-1 completion step 4).

- fundingRate (monthly): calc_time ms, interval hours, rate -> event data
- metrics (daily, 5m rows: OI, top-trader / global / taker ratios; history the 30-day REST API lacks).
  `create_time` is UTC text; whether it is the interval start or end is unknown (Phase 0), so the dataset
  is `unknown_interval` (read as start + 5 min + lag). Exact duplicate rows inside a file are dropped.
- bookDepth (daily, ±1..5 % depth and notional per ~30 s snapshot)
- spot klines (monthly, same format as futures klines; µs timestamps since 2025)

Data expansion 1 (plan docs/plans/2026-12-03-data-expansion-1.md,
endpoints docs/measurements/2026-12-03-data-x1-endpoints.md):
- bookTicker (UM daily, ~7 million rows a day for BTCUSDT): aggregated to one row per minute while parsing
- `MARKET_KINDS`: kinds whose symbols are the folders the source lists (not the UM universe): COIN-M liquidation
  snapshots (published 2023-06-25 .. 2024-10-14 only), COIN-M 1m klines and funding, UM / COIN-M delivery
  (quarterly) 1h klines of BTC and ETH, option BVOLIndex (1 s rows, aggregated per minute) and EOHSummary.
  There are no UM liquidation snapshot files at all (checked 2026-12-03), so there is no such kind.

Daily files of one symbol-month are combined into ONE immutable lake file (hundreds of thousands of tiny
Parquet files would be unusable). Every source file is checksum-verified and recorded in `bulk_file`;
when a month gains or regenerates a file, the whole month is written again as a newer version
(`<symbol>-<month>-<newest LastModified>.parquet`) and the previous file stays as history.
"""

from __future__ import annotations

import hashlib
import io
import itertools
import re
import time
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx
import polars as pl

from quant_research.bulk.download import BulkTarget, DownloadResult, always_allowed, month_bounds_ns
from quant_research.bulk.klines import MINUTE_NS, missing_minutes, parse_kline_csv
from quant_research.catalog.store import Catalog
from quant_research.data.lake import write_frame

FIVE_MIN_NS = 300 * 10**9
MINUTE_MS = 60_000
Parser = Callable[[str], pl.DataFrame]


def _body(text: str) -> str:
    return text.split("\n", 1)[1] if text[:1].isalpha() else text


def parse_funding_csv(text: str) -> pl.DataFrame:
    raw = pl.read_csv(
        io.StringIO(_body(text)),
        has_header=False,
        schema=pl.Schema({"calc_time": pl.Int64, "funding_interval_hours": pl.Int64, "last_funding_rate": pl.Float64}),
    )
    return raw.select(
        (pl.col("calc_time") * 1_000_000).alias("event_ns"), "funding_interval_hours", "last_funding_rate"
    )


_HOUR_NS = 3_600 * 10**9


def _checked(event_ns: Sequence[int], interval_h: Sequence[int]) -> None:
    if len(event_ns) != len(interval_h) or any(h < 1 for h in interval_h):
        raise ValueError("every funding row needs its interval (>= 1 hour)")
    if any(b < a for a, b in itertools.pairwise(event_ns)):
        raise ValueError("funding rows must be sorted by event_ns")


def missing_settlements(event_ns: Sequence[int], interval_h: Sequence[int]) -> list[tuple[int, int, int]]:
    """Missing funding settlements of ONE symbol (c3prep H3-a; the bulk funding has no QA grid): for each pair of
    consecutive rows (a, b) further apart than both intervals (plus a minute), the settlement times of b's interval
    on the 00:00 UTC grid strictly between them. Returns (a's event_ns, b's event_ns, missing count). The series
    runs from its first to its last row (listing and delisting are not gaps); a pair closer than b's interval is
    an interval-change boundary (`interval_boundaries`), never a gap. calc_time carries milliseconds past the
    settlement, so times are compared to the minute."""
    _checked(event_ns, interval_h)
    out: list[tuple[int, int, int]] = []
    for (a, h_a), (b, h_b) in itertools.pairwise(zip(event_ns, interval_h, strict=True)):
        if b - a <= max(h_a, h_b) * _HOUR_NS + MINUTE_NS:
            continue
        step = h_b * _HOUR_NS
        a_min, b_min = a // MINUTE_NS * MINUTE_NS, b // MINUTE_NS * MINUTE_NS
        count = (b_min - 1) // step - a_min // step
        if count > 0:
            out.append((a, b, count))
    return out


def interval_boundaries(event_ns: Sequence[int], interval_h: Sequence[int]) -> list[int]:
    """Rows that come sooner after the previous one than their own interval says (more than a minute sooner): the
    first row after an interval change (1h -> 4h, 4h -> 8h; audit §5a-3). Their rate covers the shorter span, and
    the 8h conversion of `backtest/panel.py` divides by the row's own interval (the rule is the user's decision)."""
    _checked(event_ns, interval_h)
    return [
        b
        for (a, _h_a), (b, h_b) in itertools.pairwise(zip(event_ns, interval_h, strict=True))
        if b - a < h_b * _HOUR_NS - MINUTE_NS
    ]


_METRIC_VALUES = (
    "sum_open_interest",
    "sum_open_interest_value",
    "count_toptrader_long_short_ratio",
    "sum_toptrader_long_short_ratio",
    "count_long_short_ratio",
    "sum_taker_long_short_vol_ratio",
)


def _utc_text_ns(column: str) -> pl.Expr:
    return pl.col(column).str.strptime(pl.Datetime("ns", "UTC"), "%Y-%m-%d %H:%M:%S").dt.epoch("ns").alias("event_ns")


def parse_metrics_csv(text: str) -> pl.DataFrame:
    schema = {"create_time": pl.String, "symbol": pl.String, **dict.fromkeys(_METRIC_VALUES, pl.Float64)}
    raw = pl.read_csv(io.StringIO(_body(text)), has_header=False, schema=pl.Schema(schema))
    return raw.select(_utc_text_ns("create_time"), *_METRIC_VALUES).unique(maintain_order=True).sort("event_ns")


def parse_book_depth_csv(text: str) -> pl.DataFrame:
    # percentage is "-5" in 2023 files and "5.00" in 2026 files (pilot 2026-11-09): read as float
    schema = pl.Schema({"timestamp": pl.String, "percentage": pl.Float64, "depth": pl.Float64, "notional": pl.Float64})
    raw = pl.read_csv(io.StringIO(_body(text)), has_header=False, schema=schema)
    return raw.select(_utc_text_ns("timestamp"), "percentage", "depth", "notional").sort(
        ["event_ns", "percentage"], maintain_order=True
    )


_LIQUIDATION_TEXT = ("side", "order_type", "time_in_force", "order_status")
_LIQUIDATION_NUMBERS = (
    "original_quantity",
    "price",
    "average_price",
    "last_fill_quantity",
    "accumulated_fill_quantity",
)


def parse_liquidation_csv(text: str) -> pl.DataFrame:
    """COIN-M liquidation snapshot rows. Identical rows in one file are kept apart by `seq` (their position in the
    file): two liquidations of one contract in the same millisecond look exactly alike, and the month merge drops
    exact duplicates."""
    schema = {
        "time": pl.Int64,
        "side": pl.String,
        "order_type": pl.String,
        "time_in_force": pl.String,
        "original_quantity": pl.Float64,
        "price": pl.Float64,
        "average_price": pl.Float64,
        "order_status": pl.String,
        "last_fill_quantity": pl.Float64,
        "accumulated_fill_quantity": pl.Float64,
    }
    raw = pl.read_csv(io.StringIO(_body(text)), has_header=False, schema=pl.Schema(schema))
    return raw.with_row_index("seq").select(
        (pl.col("time") * 1_000_000).alias("event_ns"),
        pl.col("seq").cast(pl.Int64),
        *_LIQUIDATION_TEXT,
        *_LIQUIDATION_NUMBERS,
    )


def _minute_ns(ms_column: str) -> pl.Expr:
    return (pl.col(ms_column) // MINUTE_MS * MINUTE_MS * 1_000_000).alias("event_ns")


def parse_book_ticker_1m(text: str) -> pl.DataFrame:
    """UM best bid / ask updates -> one row per minute of `transaction_time` (the raw day is ~7 million rows):
    first and last mid, spread in basis points (mean, max, last), mean top quantities and the update count."""
    schema = pl.Schema(
        {
            "update_id": pl.Int64,
            "best_bid_price": pl.Float64,
            "best_bid_qty": pl.Float64,
            "best_ask_price": pl.Float64,
            "best_ask_qty": pl.Float64,
            "transaction_time": pl.Int64,
            "event_time": pl.Int64,
        }
    )
    raw = pl.read_csv(io.StringIO(_body(text)), has_header=False, schema=schema)
    mid = (pl.col("best_bid_price") + pl.col("best_ask_price")) / 2
    quotes = raw.sort(["transaction_time", "update_id"]).with_columns(
        _minute_ns("transaction_time"),
        mid.alias("mid"),
        ((pl.col("best_ask_price") - pl.col("best_bid_price")) / mid * 1e4).alias("spread_bps"),
    )
    return (
        quotes.group_by("event_ns", maintain_order=True)
        .agg(
            pl.col("mid").first().alias("mid_open"),
            pl.col("mid").last().alias("mid_close"),
            pl.col("spread_bps").mean().alias("spread_bps_mean"),
            pl.col("spread_bps").max().alias("spread_bps_max"),
            pl.col("spread_bps").last().alias("spread_bps_last"),
            pl.col("best_bid_qty").mean().alias("bid_qty_mean"),
            pl.col("best_ask_qty").mean().alias("ask_qty_mean"),
            pl.len().cast(pl.Int64).alias("updates"),
        )
        .sort("event_ns")
    )


def parse_bvol_1m(text: str) -> pl.DataFrame:
    """Option BVOLIndex (one value per second) -> per minute open / high / low / close and the sample count."""
    schema = pl.Schema(
        {
            "calc_time": pl.Int64,
            "symbol": pl.String,
            "base_asset": pl.String,
            "quote_asset": pl.String,
            "index_value": pl.Float64,
        }
    )
    raw = pl.read_csv(io.StringIO(_body(text)), has_header=False, schema=schema)
    return (
        raw.sort("calc_time")
        .with_columns(_minute_ns("calc_time"))
        .group_by("event_ns", maintain_order=True)
        .agg(
            pl.col("index_value").first().alias("open"),
            pl.col("index_value").max().alias("high"),
            pl.col("index_value").min().alias("low"),
            pl.col("index_value").last().alias("close"),
            pl.len().cast(pl.Int64).alias("samples"),
        )
        .sort("event_ns")
    )


_EOH_TEXT = ("symbol", "underlying", "type", "strike")
_EOH_NUMBERS = (
    "open",
    "high",
    "low",
    "close",
    "volume_contracts",
    "volume_usdt",
    "best_bid_price",
    "best_ask_price",
    "best_bid_qty",
    "best_ask_qty",
    "best_buy_iv",
    "best_sell_iv",
    "mark_price",
    "mark_iv",
    "delta",
    "gamma",
    "vega",
    "theta",
    "openinterest_contracts",
    "openinterest_usdt",
)


def parse_eoh_csv(text: str) -> pl.DataFrame:
    """Option EOHSummary: one row per option and UTC hour. `event_ns` is the start of the `date` + `hour` the row
    names; whether a row describes that hour or its end is not documented (the catalog lag covers a full hour).
    Empty fields ("" in the files, e.g. best_buy_iv) are null."""
    schema = {"date": pl.String, "hour": pl.Int64, **dict.fromkeys(_EOH_TEXT, pl.String)}
    schema |= dict.fromkeys(_EOH_NUMBERS, pl.String)
    order = ["date", "hour", "symbol", "underlying", "type", "strike", *_EOH_NUMBERS]
    raw = pl.read_csv(io.StringIO(_body(text)), has_header=False, schema=pl.Schema({k: schema[k] for k in order}))
    day_ns = pl.col("date").str.strptime(pl.Datetime("ns", "UTC"), "%Y-%m-%d").dt.epoch("ns")
    numbers = [
        pl.when(pl.col(c).str.strip_chars() == "").then(None).otherwise(pl.col(c)).cast(pl.Float64).alias(c)
        for c in _EOH_NUMBERS
    ]
    return raw.select((day_ns + pl.col("hour") * 3_600 * 10**9).alias("event_ns"), *_EOH_TEXT, *numbers).sort(
        ["event_ns", "symbol"]
    )


@dataclass(frozen=True, slots=True)
class MarketKind:
    """A bulk kind whose symbols are the folders the source lists under `folder` (not the UM universe).
    `scans` are the listing prefixes that find them (a narrow prefix keeps a delivery scan under one S3 page),
    `symbols` the folder names taken, `suffix` the part of the file path after the symbol (e.g. `1m/`)."""

    dataset_id: str
    folder: str
    scans: tuple[str, ...]
    symbols: re.Pattern[str]
    daily: bool
    parse: Parser
    grid_ns: int | None = None
    suffix: str = ""

    def prefix(self, symbol: str) -> str:
        return f"{self.folder}{symbol}/{self.suffix}"


_CM_LIQ = "data/futures/cm/daily/liquidationSnapshot/"
_CM_KLINES = "data/futures/cm/monthly/klines/"
_CM_FUNDING = "data/futures/cm/monthly/fundingRate/"
_UM_KLINES = "data/futures/um/monthly/klines/"
_BVOL = "data/option/daily/BVOLIndex/"
_EOH = "data/option/daily/EOHSummary/"

MARKET_KINDS: dict[str, MarketKind] = {
    "cmLiquidationSnapshot": MarketKind(
        "binance.cm.bulk.liquidation_snapshot",
        _CM_LIQ,
        (_CM_LIQ,),
        re.compile(r"[A-Z0-9]+USD_(PERP|\d{6})"),
        True,
        parse_liquidation_csv,
    ),
    "cmKlines": MarketKind(
        "binance.cm.bulk.klines",
        _CM_KLINES,
        (_CM_KLINES,),
        re.compile(r"[A-Z0-9]+USD_PERP"),
        False,
        parse_kline_csv,
        MINUTE_NS,
        "1m/",
    ),
    "cmFunding": MarketKind(
        "binance.cm.bulk.funding",
        _CM_FUNDING,
        (_CM_FUNDING,),
        re.compile(r"[A-Z0-9]+USD_PERP"),
        False,
        parse_funding_csv,
    ),
    "umDeliveryKlines": MarketKind(
        "binance.um.bulk.delivery_klines",
        _UM_KLINES,
        (f"{_UM_KLINES}BTCUSDT_", f"{_UM_KLINES}ETHUSDT_"),
        re.compile(r"(BTC|ETH)USDT_\d{6}"),
        False,
        parse_kline_csv,
        None,  # a quarterly trades for a few months only: missing hours outside its life are not gaps
        "1h/",
    ),
    "cmDeliveryKlines": MarketKind(
        "binance.cm.bulk.delivery_klines",
        _CM_KLINES,
        (f"{_CM_KLINES}BTCUSD_", f"{_CM_KLINES}ETHUSD_"),
        re.compile(r"(BTC|ETH)USD_\d{6}"),
        False,
        parse_kline_csv,
        None,
        "1h/",
    ),
    "bvolIndex": MarketKind(
        "binance.option.bulk.bvol_index", _BVOL, (_BVOL,), re.compile(r"[A-Z0-9]+BVOLUSDT"), True, parse_bvol_1m
    ),
    "eohSummary": MarketKind(
        "binance.option.bulk.eoh_summary", _EOH, (_EOH,), re.compile(r"[A-Z0-9]+USDT"), True, parse_eoh_csv
    ),
}


def common_prefixes(xml: str) -> list[str]:
    """The `<CommonPrefixes><Prefix>` entries of one S3 delimiter listing page (the request's own prefix is not one)."""
    return re.findall(r"<CommonPrefixes><Prefix>([^<]+)</Prefix></CommonPrefixes>", xml)


def market_symbols(kind: MarketKind, prefixes: Iterable[str]) -> list[str]:
    """Symbols of the listed folders that the kind takes, BTC first, then ETH, then by name (a pilot's `--top`
    takes the head of this order)."""
    names = {p[len(kind.folder) :].rstrip("/") for p in prefixes if p.startswith(kind.folder)}
    taken = [n for n in names if kind.symbols.fullmatch(n)]
    return sorted(taken, key=lambda s: (0 if s.startswith("BTC") else 1 if s.startswith("ETH") else 2, s))


def file_month(key: str, *, daily: bool) -> str:
    """YYYY-MM of a bulk file key (`...-YYYY-MM-DD.zip` daily, `...-YYYY-MM.zip` monthly)."""
    return key[-14:-7] if daily else key[-11:-4]


def market_months(keys: Iterable[str], *, daily: bool, before: str, since: str | None) -> set[str]:
    """The months a market kind wants for one symbol: every listed month before `before` (the current, unfinished
    UTC month) and, with `since`, not before it. What the source does not list is not wanted: it never existed."""
    months = {file_month(k, daily=daily) for k in keys}
    return {m for m in months if m < before and (since is None or m >= since)}


def fetch_verified_csv(client: httpx.Client, url: str) -> tuple[str, str, int]:
    """(csv text, sha256, zip bytes) of one bulk zip whose `.CHECKSUM` matched; the zip stays in memory."""
    blob = client.get(url)
    blob.raise_for_status()
    check = client.get(url + ".CHECKSUM")
    check.raise_for_status()
    expected = check.text.split()[0].lower()
    digest = hashlib.sha256(blob.content).hexdigest()
    if digest != expected:
        raise ValueError(f"checksum mismatch: {digest} != {expected}")
    with zipfile.ZipFile(io.BytesIO(blob.content)) as z:
        return z.read(z.namelist()[0]).decode("utf-8"), digest, len(blob.content)


def download_month_group(
    group: list[BulkTarget],
    *,
    data_root: Path,
    catalog: Catalog,
    client: httpx.Client,
    parse: Parser,
    grid_ns: int | None,
    pause_s: float = 0.05,
    heavy_allowed: Callable[[], tuple[bool, str]] = always_allowed,
) -> DownloadResult:
    """All source files of one (dataset, symbol, month) -> one lake file. All-or-nothing: a failing file
    fails the month (nothing recorded), so a rerun retries it."""
    result = DownloadResult()
    if not group:
        return result
    first = group[0]
    have = {
        (str(r[0]), str(r[1]))
        for r in catalog.conn.execute(
            "select url, last_modified from bulk_file where dataset_id = ? and symbol = ? and month = ?",
            (first.dataset_id, first.symbol, first.month),
        )
    }
    if all((t.url, t.last_modified) in have for t in group):
        result.already_have = len(group)
        return result
    allowed, why = heavy_allowed()
    if not allowed:
        result.paused_reason = why
        return result
    frames: list[pl.DataFrame] = []
    fetched: list[tuple[BulkTarget, str, int, int]] = []
    for t in sorted(group, key=lambda x: x.url):
        try:
            text, digest, size = fetch_verified_csv(client, t.url)
            frame = parse(text)
        except (httpx.HTTPError, ValueError, zipfile.BadZipFile, pl.exceptions.PolarsError) as e:
            result.failed.append((t.url, f"{type(e).__name__}: {e}"))
            return result
        frames.append(frame)
        fetched.append((t, digest, size, frame.height))
        if pause_s:
            time.sleep(pause_s)
    month = pl.concat(frames, how="vertical_relaxed").unique(maintain_order=True).sort("event_ns")
    if month.height == 0:
        result.failed.append((first.url, "ValueError: no rows in any file of the month"))
        return result
    version = max(t.last_modified for t in group).replace(":", "").replace("-", "").replace(".", "")
    target = data_root / "lake" / first.dataset_id / first.month / f"{first.symbol}-{first.month}-{version}.parquet"
    write_frame(month, target, symbol=first.symbol)
    holes: list[tuple[int, int]] = []
    if grid_ns is not None:
        start_ns, end_ns = month_bounds_ns(first.month)
        stamps = month["event_ns"].unique().to_list()
        holes = missing_minutes(stamps, month_start_ns=start_ns, month_end_ns=end_ns, step_ns=grid_ns)
    now = time.time_ns()
    with catalog.transaction():
        for lo, hi in holes:
            catalog.conn.execute(
                "insert or ignore into gap(source, start_ns, end_ns, cause, detail, recorded_ns) values (?,?,?,?,?,?)",
                (first.dataset_id, lo, hi, "unknown", f"{first.symbol} missing rows in bulk {first.kind}", now),
            )
        for t, digest, size, rows in fetched:
            if (t.url, t.last_modified) in have:
                continue
            catalog.conn.execute(
                "insert into bulk_file(url, last_modified, dataset_id, symbol, month, sha256, zip_bytes, "
                "rows_written, lake_path, fetched_ns) values (?,?,?,?,?,?,?,?,?,?)",
                (t.url, t.last_modified, t.dataset_id, t.symbol, t.month, digest, size, rows, str(target), now),
            )
            result.downloaded += 1
            result.zip_bytes += size
    result.already_have = len(group) - result.downloaded
    result.rows = month.height
    result.gaps = len(holes)
    return result
