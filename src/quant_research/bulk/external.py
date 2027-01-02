"""Tier T7 (v2.2 B4, design delta D9): free, key-less external sources (docs/measurements/b4-t7-sources.md).

- Alternative.me Crypto Fear & Greed (daily since 2018-02, one call): dataset `alternative.fng_1d`.
- Coin Metrics Community asset metrics (daily, CC BY-NC 4.0, paged): dataset `coinmetrics.asset_1d`.
- Deribit DVOL volatility index (hourly since 2021-03-24, paged backwards): dataset `deribit.dvol_1h`.

Publication times of the daily values are not documented, so the catalog registers conservative lags
(catalog/bootstrap.py `EXTERNAL_DATASETS`). The fetched history is written as one lake file per (symbol, month)
like the bulk data; a month is written again (a newer version, the old file stays as history) only when its
content changed, and every written file is recorded in `bulk_file` (url = the request, last_modified = the
fetch time). Every request has an explicit timeout (the caller's client) and paging is bounded."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import zlib
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

import httpx
import polars as pl

from quant_research.catalog.store import Catalog
from quant_research.d0.keys import Secret, redact
from quant_research.data.lake import bulk_files, read_lake_file, write_frame

FNG_DATASET = "alternative.fng_1d"
COINMETRICS_DATASET = "coinmetrics.asset_1d"
DVOL_DATASET = "deribit.dvol_1h"
FNG_URL = "https://api.alternative.me/fng/?limit=0&format=json"
COINMETRICS_URL = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
DVOL_URL = "https://www.deribit.com/api/v2/public/get_volatility_index_data"
# Exchange flows (FlowIn/OutEx*) arrive as provisional "flash" values revised later: a backfill fetched today would
# hold the revised vintage as if it was known at D+2, so they are not fetched (B4 review).
COINMETRICS_METRICS = ("PriceUSD", "CapMrktCurUSD", "CapMVRVCur", "AdrActCnt", "TxCnt")
MAX_PAGES = 1_000  # paging bound: far above the real history (DVOL ~ 50 pages, Coin Metrics ~ 1 per asset)
HOUR_MS = 3_600_000


class ExternalSourceError(ValueError):
    """A source answered with something that is not the documented shape."""


def _obj(value: object, what: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ExternalSourceError(f"{what}: expected an object, got {type(value).__name__}")
    return cast(dict[str, object], value)


def _list(value: object, what: str) -> list[object]:
    if not isinstance(value, list):
        raise ExternalSourceError(f"{what}: expected a list, got {type(value).__name__}")
    return cast(list[object], value)


def parse_fng(body: object) -> pl.DataFrame:
    """{data: [{value, value_classification, timestamp (unix s, 00:00 UTC)}...]} -> (event_ns, value, label)."""
    rows = _list(_obj(body, "fng").get("data"), "fng.data")
    out: list[tuple[int, float, str]] = []
    for item in rows:
        row = _obj(item, "fng.data[]")
        try:
            out.append((int(str(row["timestamp"])) * 10**9, float(str(row["value"])), str(row["value_classification"])))
        except (KeyError, ValueError) as e:
            raise ExternalSourceError(f"fng row {row!r} is not {{timestamp, value, value_classification}}") from e
    frame = pl.DataFrame(out, schema={"event_ns": pl.Int64, "value": pl.Float64, "label": pl.String}, orient="row")
    return frame.unique("event_ns", keep="last").sort("event_ns")


def parse_coinmetrics(body: object) -> tuple[pl.DataFrame, str | None]:
    """One page {data: [{asset, time (ISO, 00:00Z), <metric>: "text"}...], next_page_token?} -> rows, token."""
    page = _obj(body, "coinmetrics")
    rows: list[dict[str, object]] = []
    for item in _list(page.get("data"), "coinmetrics.data"):
        row = _obj(item, "coinmetrics.data[]")
        try:
            stamp = datetime.fromisoformat(str(row["time"]).replace("Z", "+00:00"))
            out: dict[str, object] = {"symbol": str(row["asset"]).upper(), "event_ns": int(stamp.timestamp()) * 10**9}
            for metric in COINMETRICS_METRICS:
                value = row.get(metric)
                out[metric] = None if value is None else float(str(value))
        except (KeyError, ValueError) as e:
            raise ExternalSourceError(f"coinmetrics row {row!r} has no valid asset / time / metric") from e
        rows.append(out)
    schema = {"symbol": pl.String, "event_ns": pl.Int64, **dict.fromkeys(COINMETRICS_METRICS, pl.Float64)}
    token = page.get("next_page_token")
    return pl.DataFrame(rows, schema=schema), (str(token) if token else None)


def parse_dvol(body: object) -> tuple[pl.DataFrame, int | None]:
    """{result: {data: [[ts_ms, open, high, low, close]...], continuation}} -> rows, next end_timestamp."""
    result = _obj(_obj(body, "dvol").get("result"), "dvol.result")
    rows: list[tuple[int, float, float, float, float]] = []
    for item in _list(result.get("data"), "dvol.result.data"):
        candle = _list(item, "dvol candle")
        if len(candle) != 5:
            raise ExternalSourceError(f"dvol candle has {len(candle)} fields, expected 5")
        try:
            ts, o, h, lo, c = (float(str(v)) for v in candle)
        except ValueError as e:
            raise ExternalSourceError(f"dvol candle {candle!r} is not numeric") from e
        rows.append((int(ts) * 10**6, o, h, lo, c))
    schema = {"event_ns": pl.Int64, "open": pl.Float64, "high": pl.Float64, "low": pl.Float64, "close": pl.Float64}
    cont = result.get("continuation")
    return pl.DataFrame(rows, schema=schema, orient="row"), (int(str(cont)) if cont not in (None, "") else None)


class RateLimitedError(ExternalSourceError):
    """HTTP 418 or 429: the caller stops at once instead of retrying into a longer block (same rule as the bulk and
    Upbit backfills)."""


def _get(client: httpx.Client, url: str, params: Mapping[str, str | int] | None = None) -> object:
    response = client.get(url, params=params)
    if response.status_code in (418, 429):
        wait = response.headers.get("Retry-After")
        raise RateLimitedError(f"{url} answered HTTP {response.status_code} (Retry-After={wait}); stopped")
    response.raise_for_status()
    return cast(object, response.json())


def fetch_fng(client: httpx.Client) -> pl.DataFrame:
    return parse_fng(_get(client, FNG_URL))


def fetch_coinmetrics(client: httpx.Client, assets: Sequence[str], *, start: str) -> pl.DataFrame:
    """All daily rows of `assets` from `start` (YYYY-MM-DD), following `next_page_token` (bounded)."""
    params: dict[str, str | int] = {
        "assets": ",".join(a.lower() for a in assets),
        "metrics": ",".join(COINMETRICS_METRICS),
        "frequency": "1d",
        "start_time": start,
        "page_size": 10_000,
    }
    parts: list[pl.DataFrame] = []
    for _ in range(MAX_PAGES):
        frame, token = parse_coinmetrics(_get(client, COINMETRICS_URL, params))
        parts.append(frame)
        if token is None:
            return pl.concat(parts).unique(["symbol", "event_ns"], keep="last").sort(["symbol", "event_ns"])
        params["next_page_token"] = token
    raise ExternalSourceError(f"coinmetrics paging exceeded {MAX_PAGES} pages")


def fetch_dvol(client: httpx.Client, currency: str, *, start_ms: int, end_ms: int) -> pl.DataFrame:
    """Hourly DVOL candles in [start_ms, end_ms], paging backwards with `continuation` (bounded)."""
    parts: list[pl.DataFrame] = []
    end = end_ms
    for _ in range(MAX_PAGES):
        params: dict[str, str | int] = {
            "currency": currency.upper(),
            "start_timestamp": start_ms,
            "end_timestamp": end,
            "resolution": "3600",
        }
        frame, cont = parse_dvol(_get(client, DVOL_URL, params))
        parts.append(frame)
        if cont is None or cont <= start_ms or frame.is_empty():
            out = pl.concat(parts).unique("event_ns", keep="first").sort("event_ns")
            # a candle still open at end_ms (end = now) carries a partial close: only closed hours are kept
            closed = (pl.col("event_ns") + HOUR_MS * 10**6) <= end_ms * 10**6
            return out.filter((pl.col("event_ns") >= start_ms * 10**6) & closed)
        end = cont
    raise ExternalSourceError(f"dvol paging exceeded {MAX_PAGES} pages")


def _month() -> pl.Expr:
    return pl.from_epoch(pl.col("event_ns"), time_unit="ns").dt.strftime("%Y-%m")


def _digest(frame: pl.DataFrame, keys: Sequence[str] = ("event_ns",)) -> str:
    return hashlib.sha256(frame.sort(list(keys)).write_csv().encode("utf-8")).hexdigest()


def write_monthly(
    frame: pl.DataFrame,
    *,
    data_root: Path,
    catalog: Catalog,
    dataset_id: str,
    symbol: str,
    source_url: str,
    fetched_ns: int | None = None,
    keys: Sequence[str] = ("event_ns",),
) -> int:
    """Merge the months of `frame` over the newest stored version of each month (new values win per `keys`, rows
    the fetch did not cover are kept) and write the months whose merged content changed; the number written.
    Version names carry the fetch time in nanoseconds and an existing name is refused, so no file is replaced.
    `keys` is the row identity (an announcement is `event_ns` + `id`: two notices can share a second)."""
    now = fetched_ns if fetched_ns is not None else time.time_ns()
    stamp = datetime.fromtimestamp(now // 10**9, UTC).strftime("%Y%m%dT%H%M%S") + f"{now % 10**9:09d}"
    body = frame.drop("symbol", strict=False)
    order = list(keys)
    written = 0
    for (month,), part in body.with_columns(_month().alias("_m")).group_by("_m", maintain_order=True):
        rows = part.drop("_m").sort(order)
        latest = bulk_files(data_root, dataset_id, [symbol], [str(month)], newest=True)  # the writer's view
        if latest:
            previous = read_lake_file(latest[-1]).drop("symbol", strict=False)
            rows = pl.concat([previous, rows], how="diagonal_relaxed").unique(order, keep="last").sort(order)
            if _digest(previous, order) == _digest(rows, order):
                continue  # nothing new since the last fetch
        target = data_root / "lake" / dataset_id / str(month) / f"{symbol}-{month}-{stamp}.parquet"
        if target.exists():
            raise ExternalSourceError(f"lake version {target.name} exists already; lake files are never replaced")
        write_frame(rows, target, symbol=symbol)
        try:
            with catalog.transaction():
                catalog.conn.execute(
                    "insert into bulk_file(url, last_modified, dataset_id, symbol, month, sha256, zip_bytes, "
                    "rows_written, lake_path, fetched_ns) values (?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"{source_url}#{symbol}/{month}",
                        stamp,
                        dataset_id,
                        symbol,
                        str(month),
                        _digest(rows, order),
                        0,
                        rows.height,
                        str(target),
                        now,
                    ),
                )
        except sqlite3.IntegrityError as e:
            target.unlink(missing_ok=True)  # never leave a file the catalog does not name
            raise ExternalSourceError(f"version {stamp} of {symbol} {month} is recorded already") from e
        written += 1
    return written


# --- data expansion 1 (plan docs/plans/2026-12-03-data-expansion-1.md) ----------------------------------------
# Endpoint shapes as read on 2026-12-03 (docs/measurements/2026-12-03-data-x1-endpoints.md). Not registered in the
# catalog yet (catalog/bootstrap.py `EXPANSION_1_DATASETS`, ADR-063 draft): research must not read these datasets.

COINBASE_DATASET = "coinbase.candles_1m"
COINBASE_URL = "https://api.exchange.coinbase.com/products/{product}/candles"
COINBASE_PAGE = 300  # candles per request (documented maximum)
DERIBIT_TRADES_DATASET = "deribit.trades_flow_1h"
DERIBIT_TRADES_URL = "https://history.deribit.com/api/v2/public/get_last_trades_by_currency_and_time"
DERIBIT_TRADE_PAGE = 1_000
DERIBIT_FLUSH_PAGES = 200  # trades held before they are reduced to hours (200,000 at most, plus one millisecond)
DERIBIT_FUNDING_DATASET = "deribit.funding_1h"
DERIBIT_INDEX_DATASET = "deribit.index_1h"
DERIBIT_FUNDING_URL = "https://www.deribit.com/api/v2/public/get_funding_rate_history"
DERIBIT_FUNDING_WINDOW_MS = 20 * 24 * HOUR_MS  # 480 hourly rows per request
DERIBIT_RV_DATASET = "deribit.realized_vol_1h"
DERIBIT_RV_URL = "https://www.deribit.com/api/v2/public/get_historical_volatility"
BYBIT_FLOW_DATASET = "bybit.trading_flow_1m"
BYBIT_TRADING_URL = "https://public.bybit.com/trading/{symbol}/{symbol}{day}.csv.gz"
BYBIT_STREAM_BYTES = 1 << 20  # a day's file is read from the network this much at a time
DEFILLAMA_DATASET = "defillama.stablecoins_1d"
DEFILLAMA_CHART_URL = "https://stablecoins.llama.fi/stablecoincharts/{scope}"
DEFILLAMA_LIST_URL = "https://stablecoins.llama.fi/stablecoins"
ANNOUNCEMENTS_DATASET = "exchange.announcements"
# Binance CMS and the Upbit notice list are not documented APIs (low frequency, a failure is recorded only).
BINANCE_CMS_URL = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
BITGET_ANNOUNCEMENTS_URL = "https://api.bitget.com/api/v2/public/annoucements"  # sic: the documented path
UPBIT_NOTICES_URL = "https://api-manager.upbit.com/api/v1/announcements"
ANNOUNCEMENT_KEYS = ("event_ns", "id")  # two notices can share a second

Sleep = Callable[[float], None]
AnnouncementKind = Literal["listing", "delisting", "warning", "other"]
DeribitKind = Literal["option", "future"]
_SAFE_SYMBOL = re.compile(r"[^A-Z0-9]+")


def _num(value: object, what: str) -> float:
    try:
        return float(str(value))
    except ValueError as e:
        raise ExternalSourceError(f"{what}: {value!r} is not a number") from e


def lake_symbol(text: str) -> str:
    """A name usable as a lake file prefix: upper case letters, digits and single dashes."""
    return _SAFE_SYMBOL.sub("-", text.upper()).strip("-")


def month_windows(start_ms: int, end_ms: int) -> list[tuple[str, int, int]]:
    """(YYYY-MM, lo_ms, hi_ms) of the UTC months that [start_ms, end_ms) touches, each clipped to the range."""
    out: list[tuple[str, int, int]] = []
    t = datetime.fromtimestamp(start_ms / 1000, UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while int(t.timestamp() * 1000) < end_ms:
        nxt = t.replace(year=t.year + 1, month=1) if t.month == 12 else t.replace(month=t.month + 1)
        lo, hi = max(start_ms, int(t.timestamp() * 1000)), min(end_ms, int(nxt.timestamp() * 1000))
        if lo < hi:
            out.append((t.strftime("%Y-%m"), lo, hi))
        t = nxt
    return out


COMPLETE_AFTER_NS = 86_400 * 10**9  # a month fetched a day after its end is taken as whole (late trades, edits)


def month_is_complete(fetched_ns: int | None, month_end_ms: int) -> bool:
    """A stored month needs no new fetch when its newest version was fetched at least a day after the month
    ended; a month first fetched while it was still running is fetched again (and merged) later."""
    return fetched_ns is not None and fetched_ns >= month_end_ms * 10**6 + COMPLETE_AFTER_NS


SETTLED_AFTER_NS = 7 * 86_400 * 10**9  # ADR-097 addendum 1: when a month is pinned, not when it stops changing
ALL_KEY = "all"  # the fetch-log "month" of a whole-history fetch of one (dataset, symbol)


def month_end_ms(month: str) -> int:
    """The first millisecond after the UTC month `YYYY-MM`."""
    start = datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC)
    nxt = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return int(nxt.timestamp() * 1000)


def pin_eligible(fetched: Mapping[str, int], dataset_id: str, symbol: str, month: str) -> bool:
    """Whether the newest version of a month may be pinned for readers (task `vintage`, ADR-097): the fetch log
    says the month is whole and past the pin delay (not that its values stopped changing).
    A source fetched month by month: the month was fetched as a whole a day
    after it ended (`month_is_complete`; Bybit by its day-based key), after which it is never fetched again. Any
    other source is fetched as its whole history: one such fetch of this (dataset, symbol) began, and its answer
    reached, at least `SETTLED_AFTER_NS` after the month ended (`ALL_KEY` = the earlier of the two times, noted
    only by a run that was not cut by --start / --end). No record = not eligible: a month is never pinned on a
    guess. What is pinned is the union `write_monthly` kept up to that fetch, not the source's answer alone."""
    end_ms = month_end_ms(month)
    if dataset_id == BYBIT_FLOW_DATASET:
        return month_is_complete(fetched.get(_fetch_key(dataset_id, symbol, bybit_month_key(month))), end_ms)
    if dataset_id in (COINBASE_DATASET, DERIBIT_TRADES_DATASET):
        return month_is_complete(fetched.get(_fetch_key(dataset_id, symbol, month)), end_ms)
    began = fetched.get(_fetch_key(dataset_id, symbol, ALL_KEY))
    return began is not None and began >= end_ms * 10**6 + SETTLED_AFTER_NS


def read_fetch_log(path: Path) -> dict[str, int]:
    """The fetch log as a mapping (a missing or malformed file is no record)."""
    return _read_fetch_log(path)


def covers_month(month: str, lo_ms: int, hi_ms: int) -> bool:
    """Whether a `month_windows` window [lo_ms, hi_ms) is the whole UTC month: only such a fetch may be logged
    (a run cut by --start / --end fetched part of the month and must not mark it complete)."""
    start = datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC)
    nxt = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return lo_ms == int(start.timestamp() * 1000) and hi_ms == int(nxt.timestamp() * 1000)


def _fetch_key(dataset_id: str, symbol: str, month: str) -> str:
    return f"{dataset_id}|{symbol}|{month}"


def _read_fetch_log(path: Path) -> dict[str, int]:
    """The fetch log; a missing or malformed file is no record (a month is then fetched again, never skipped)."""
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in cast(dict[object, object], raw).items() if isinstance(v, int)}


def fetched_at(path: Path, dataset_id: str, symbol: str, month: str) -> int | None:
    """When (ns) a month of a source was last fetched, with or without rows; None when never recorded."""
    return _read_fetch_log(path).get(_fetch_key(dataset_id, symbol, month))


def month_done(path: Path, dataset_id: str, symbol: str, month: str, month_end_ms: int) -> bool:
    """Whether a month needs no new fetch: the fetch log alone says it was fetched as a whole a day after it ended.
    The catalog is not asked: `write_monthly` stamps its rows with the fetch time also for a window cut by --start
    / --end, which would make a half-fetched month look complete (re-review, data expansion 1)."""
    return month_is_complete(fetched_at(path, dataset_id, symbol, month), month_end_ms)


def note_fetched(path: Path, dataset_id: str, symbol: str, month: str, fetched_ns: int) -> None:
    """Record a whole fetch of a month (also one that brought no rows, or the same rows again: `write_monthly`
    records only changed content, so the catalog alone cannot tell a month was fetched after it ended). The
    time never moves back. Written to a temporary file and renamed, so a crash leaves the old log."""
    log = _read_fetch_log(path)
    key = _fetch_key(dataset_id, symbol, month)
    log[key] = max(fetched_ns, log.get(key, fetched_ns))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(json.dumps(log, sort_keys=True).encode("utf-8"))
    os.replace(tmp, path)


def _iso_s(t_s: int) -> str:
    return datetime.fromtimestamp(t_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# Coinbase Exchange public candles


def parse_coinbase(body: object) -> pl.DataFrame:
    """[[time s, low, high, open, close, volume], ...] (newest first) -> rows by minute start."""
    rows: list[tuple[int, float, float, float, float, float]] = []
    for item in _list(body, "coinbase candles"):
        c = _list(item, "coinbase candle")
        if len(c) != 6:
            raise ExternalSourceError(f"coinbase candle has {len(c)} fields, expected 6")
        t, low, high, op, close, vol = (_num(v, "coinbase candle") for v in c)
        rows.append((int(t) * 10**9, op, high, low, close, vol))
    schema = {n: pl.Float64 for n in ("open", "high", "low", "close", "volume")}
    frame = pl.DataFrame(rows, schema={"event_ns": pl.Int64, **schema}, orient="row")
    return frame.unique("event_ns", keep="last").sort("event_ns")


def fetch_coinbase(
    client: httpx.Client, product: str, *, start_s: int, end_s: int, pace_s: float = 0.2, sleep: Sleep = time.sleep
) -> pl.DataFrame:
    """1-minute candles in [start_s, end_s), 300 per request (the end of a request window is inclusive), at most
    1 / `pace_s` requests per second. A minute without trades has no candle."""
    parts: list[pl.DataFrame] = []
    step = COINBASE_PAGE * 60
    for lo in range(start_s - start_s % 60, end_s, step):
        hi = min(lo + step, end_s) - 60
        params: dict[str, str | int] = {"granularity": 60, "start": _iso_s(lo), "end": _iso_s(max(lo, hi))}
        parts.append(parse_coinbase(_get(client, COINBASE_URL.format(product=product), params)))
        sleep(pace_s)
    if not parts:
        return parse_coinbase([])
    out = pl.concat(parts).unique("event_ns", keep="last").sort("event_ns")
    return out.filter((pl.col("event_ns") >= start_s * 10**9) & (pl.col("event_ns") < end_s * 10**9))


# Deribit history server: every trade -> hourly aggregates (the trades are not kept)

_TRADE_SCHEMA = {
    "ts_ns": pl.Int64,
    "trade_id": pl.String,
    "instrument": pl.String,
    "taker_buy": pl.Boolean,
    "amount": pl.Float64,
    "price": pl.Float64,
    "index_price": pl.Float64,
    "block": pl.Boolean,
}


def parse_deribit_trades(body: object) -> tuple[pl.DataFrame, bool]:
    """{result: {trades: [...], has_more}} -> (trades, has_more). `direction` is the taker's side; a trade with a
    `block_trade_id` was a block trade."""
    result = _obj(_obj(body, "deribit trades").get("result"), "deribit trades.result")
    rows: list[tuple[int, str, str, bool, float, float, float, bool]] = []
    for item in _list(result.get("trades"), "deribit trades.result.trades"):
        t = _obj(item, "deribit trade")
        try:
            direction = str(t["direction"])
            if direction not in ("buy", "sell"):
                raise ExternalSourceError(f"deribit trade direction {direction!r}")
            rows.append(
                (
                    int(str(t["timestamp"])) * 10**6,
                    str(t["trade_id"]),
                    str(t["instrument_name"]),
                    direction == "buy",
                    _num(t["amount"], "deribit amount"),
                    _num(t["price"], "deribit price"),
                    _num(t["index_price"], "deribit index_price"),
                    t.get("block_trade_id") not in (None, ""),
                )
            )
        except (KeyError, ValueError) as e:
            raise ExternalSourceError(f"deribit trade {t!r} lacks a documented field") from e
    return pl.DataFrame(rows, schema=_TRADE_SCHEMA, orient="row"), result.get("has_more") is True


def aggregate_deribit_hours(trades: pl.DataFrame, *, currency: str, kind: DeribitKind) -> pl.DataFrame:
    """Hourly flow of the inverse `<currency>-...` instruments (linear `<currency>_USDC-...` ones are left out:
    their amounts are in another unit). Options: amount in coins, notional = amount x index price, premium =
    price (in coins) x amount x index price. Futures: amount is USD notional, premium 0. Taker buy / sell, calls /
    puts and block trades are split; the hours sum to the trades' totals."""
    t = trades.filter(pl.col("instrument").str.starts_with(f"{currency.upper()}-"))
    if kind == "option":
        notional = pl.col("amount") * pl.col("index_price")
        premium = pl.col("price") * pl.col("amount") * pl.col("index_price")
    else:
        notional, premium = pl.col("amount"), pl.lit(0.0)
    call = pl.col("instrument").str.ends_with("-C")
    put = pl.col("instrument").str.ends_with("-P")
    hour = (pl.col("ts_ns") // (HOUR_MS * 10**6) * HOUR_MS * 10**6).alias("event_ns")
    return (
        t.with_columns(notional.alias("_n"), premium.alias("_p"))
        .group_by(hour)
        .agg(
            pl.len().cast(pl.Int64).alias("trades"),
            pl.col("_n").filter(pl.col("taker_buy")).sum().alias("buy_notional_usd"),
            pl.col("_n").filter(~pl.col("taker_buy")).sum().alias("sell_notional_usd"),
            pl.col("_n").filter(call).sum().alias("call_notional_usd"),
            pl.col("_n").filter(put).sum().alias("put_notional_usd"),
            pl.col("_p").sum().alias("premium_usd"),
            pl.col("_n").filter(pl.col("block")).sum().alias("block_notional_usd"),
            pl.col("block").cast(pl.Int64).sum().alias("block_trades"),
        )
        .sort("event_ns")
    )


def fetch_deribit_trades(
    client: httpx.Client,
    currency: str,
    kind: DeribitKind,
    *,
    start_ms: int,
    end_ms: int,
    pace_s: float = 0.2,
    sleep: Sleep = time.sleep,
) -> pl.DataFrame:
    """Every trade in [start_ms, end_ms), oldest first, 1000 per request; the next page starts at the last trade's
    millisecond (trades of that millisecond are asked again and de-duplicated by `trade_id`). A full page inside
    one millisecond cannot be paged past without losing trades: it fails instead."""
    parts: list[pl.DataFrame] = []
    cursor = start_ms
    for _ in range(MAX_PAGES * 100):
        params: dict[str, str | int] = {
            "currency": currency.upper(),
            "kind": kind,
            "start_timestamp": cursor,
            "end_timestamp": end_ms - 1,
            "count": DERIBIT_TRADE_PAGE,
            "sorting": "asc",
        }
        page, has_more = parse_deribit_trades(_get(client, DERIBIT_TRADES_URL, params))
        parts.append(page)
        sleep(pace_s)
        if not has_more or page.is_empty():
            out = pl.concat(parts).unique("trade_id", keep="first").sort("ts_ns")
            return out.filter((pl.col("ts_ns") >= start_ms * 10**6) & (pl.col("ts_ns") < end_ms * 10**6))
        last = int(cast(int, page["ts_ns"].max())) // 10**6
        if last <= cursor and page.height >= DERIBIT_TRADE_PAGE:
            raise ExternalSourceError(f"deribit {currency} {kind}: a full page at {cursor} ms cannot be paged past")
        cursor = max(last, cursor + 1) if last <= cursor else last
    raise ExternalSourceError(f"deribit trades paging exceeded {MAX_PAGES * 100} pages")


def fetch_deribit_hours(
    client: httpx.Client,
    currency: str,
    kind: DeribitKind,
    *,
    start_ms: int,
    end_ms: int,
    pace_s: float = 0.2,
    sleep: Sleep = time.sleep,
    flush_pages: int = DERIBIT_FLUSH_PAGES,
) -> pl.DataFrame:
    """`aggregate_deribit_hours` of every trade in [start_ms, end_ms), without holding the window's trades: the
    paging is `fetch_deribit_trades`' own, and every `flush_pages` pages the trades BEFORE the cursor's millisecond
    are de-duplicated, reduced to hours and dropped (a later page starts at the cursor, so only trades of that
    millisecond or later can come again: those stay). The partial hours are summed at the end; every column is a
    sum or a count. (A busy month held whole took 2.96 GB, bulkport 2027-01-01.)"""
    lo_ns, hi_ns = start_ms * 10**6, end_ms * 10**6

    def reduce(trades: pl.DataFrame) -> pl.DataFrame:
        kept = trades.unique("trade_id", keep="first").filter((pl.col("ts_ns") >= lo_ns) & (pl.col("ts_ns") < hi_ns))
        return aggregate_deribit_hours(kept, currency=currency, kind=kind)

    hours: list[pl.DataFrame] = []
    held: list[pl.DataFrame] = []
    cursor = start_ms
    for n in range(1, MAX_PAGES * 100 + 1):
        params: dict[str, str | int] = {
            "currency": currency.upper(),
            "kind": kind,
            "start_timestamp": cursor,
            "end_timestamp": end_ms - 1,
            "count": DERIBIT_TRADE_PAGE,
            "sorting": "asc",
        }
        page, has_more = parse_deribit_trades(_get(client, DERIBIT_TRADES_URL, params))
        held.append(page)
        sleep(pace_s)
        if not has_more or page.is_empty():
            hours.append(reduce(pl.concat(held)))
            summed = pl.concat(hours).group_by("event_ns").agg(pl.exclude("event_ns").sum())
            return summed.sort("event_ns")
        last = int(cast(int, page["ts_ns"].max())) // 10**6
        if last <= cursor and page.height >= DERIBIT_TRADE_PAGE:
            raise ExternalSourceError(f"deribit {currency} {kind}: a full page at {cursor} ms cannot be paged past")
        cursor = max(last, cursor + 1) if last <= cursor else last
        if n % flush_pages == 0:
            buffered = pl.concat(held)
            settled = pl.col("ts_ns") < cursor * 10**6
            hours.append(reduce(buffered.filter(settled)))
            held = [buffered.filter(~settled)]
    raise ExternalSourceError(f"deribit trades paging exceeded {MAX_PAGES * 100} pages")


# Deribit funding history (hourly; it also carries the hourly index price) and realized volatility


def parse_deribit_funding(body: object) -> pl.DataFrame:
    """{result: [{timestamp, index_price, prev_index_price, interest_1h, interest_8h}]} -> rows. `timestamp` is the
    end of the hour the values describe (kept as `event_ns`: the value is known then)."""
    rows: list[tuple[int, float, float, float, float]] = []
    for item in _list(_obj(body, "deribit funding").get("result"), "deribit funding.result"):
        r = _obj(item, "deribit funding row")
        try:
            rows.append(
                (
                    int(str(r["timestamp"])) * 10**6,
                    _num(r["interest_1h"], "interest_1h"),
                    _num(r["interest_8h"], "interest_8h"),
                    _num(r["index_price"], "index_price"),
                    _num(r["prev_index_price"], "prev_index_price"),
                )
            )
        except KeyError as e:
            raise ExternalSourceError(f"deribit funding row {r!r} lacks a documented field") from e
    schema = {
        "event_ns": pl.Int64,
        "interest_1h": pl.Float64,
        "interest_8h": pl.Float64,
        "index_price": pl.Float64,
        "prev_index_price": pl.Float64,
    }
    return pl.DataFrame(rows, schema=schema, orient="row").unique("event_ns", keep="last").sort("event_ns")


def fetch_deribit_funding(
    client: httpx.Client, instrument: str, *, start_ms: int, end_ms: int, pace_s: float = 0.2, sleep: Sleep = time.sleep
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(funding, index) hourly rows in [start_ms, end_ms), asked in 20-day windows."""
    parts: list[pl.DataFrame] = []
    for lo in range(start_ms, end_ms, DERIBIT_FUNDING_WINDOW_MS):
        hi = min(lo + DERIBIT_FUNDING_WINDOW_MS, end_ms)
        params: dict[str, str | int] = {"instrument_name": instrument, "start_timestamp": lo, "end_timestamp": hi}
        parts.append(parse_deribit_funding(_get(client, DERIBIT_FUNDING_URL, params)))
        sleep(pace_s)
    rows = pl.concat(parts).unique("event_ns", keep="last") if parts else parse_deribit_funding({"result": []})
    rows = rows.filter((pl.col("event_ns") >= start_ms * 10**6) & (pl.col("event_ns") < end_ms * 10**6)).sort(
        "event_ns"
    )
    return rows.select("event_ns", "interest_1h", "interest_8h"), rows.select(
        "event_ns", "index_price", "prev_index_price"
    )


def parse_deribit_realized_vol(body: object) -> pl.DataFrame:
    """{result: [[ts ms, vol], ...]} -> (event_ns, realized_vol). The source keeps only about the last 16 days:
    the history grows only by fetching regularly (rows merge per hour, `write_monthly`)."""
    rows: list[tuple[int, float]] = []
    for item in _list(_obj(body, "deribit rv").get("result"), "deribit rv.result"):
        pair = _list(item, "deribit rv point")
        if len(pair) != 2:
            raise ExternalSourceError(f"deribit rv point has {len(pair)} fields, expected 2")
        rows.append((int(_num(pair[0], "rv time")) * 10**6, _num(pair[1], "rv value")))
    frame = pl.DataFrame(rows, schema={"event_ns": pl.Int64, "realized_vol": pl.Float64}, orient="row")
    return frame.unique("event_ns", keep="last").sort("event_ns")


def fetch_deribit_realized_vol(client: httpx.Client, currency: str) -> pl.DataFrame:
    return parse_deribit_realized_vol(_get(client, DERIBIT_RV_URL, {"currency": currency.upper()}))


# Bybit public trade files -> 1-minute flow (bulk/flow.py aggregation; the raw file is not kept)


def bybit_day_url(symbol: str, day: str) -> str:
    return BYBIT_TRADING_URL.format(symbol=symbol, day=day)


BYBIT_FOLDER_URL = "https://public.bybit.com/trading/{symbol}/"


def bybit_listed_days(page: str, symbol: str) -> list[str]:
    """The days (YYYY-MM-DD, sorted) of a symbol's public trade files, from its folder listing page."""
    pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(symbol)}(\d{{4}}-\d{{2}}-\d{{2}})\.csv\.gz")
    return sorted(set(pattern.findall(page)))


def window_days(lo_ms: int, hi_ms: int) -> list[str]:
    day = datetime.fromtimestamp(lo_ms / 1000, UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    out: list[str] = []
    while int(day.timestamp() * 1000) < hi_ms:
        out.append(day.strftime("%Y-%m-%d"))
        day = datetime.fromtimestamp(day.timestamp() + 86_400, UTC)
    return out


def bybit_month_plan(
    month: str, lo_ms: int, hi_ms: int, listed: Sequence[str], *, fetched: Collection[str]
) -> tuple[list[str], bool]:
    """(days to fetch, whole) for one month window of a Bybit symbol.

    The folder listing gives the published range [first, last]. A day before `first` never existed (permanently
    absent). A day inside the range that is not fetched yet is asked for, also when the listing lacks it (a late
    upload or a 404 a moment ago): it stays wanted until a run fetches it. A day after `last` is not published yet.
    The month is whole only when its window is the whole month, every day inside the range was fetched and the
    last published day is at or after the month's last day (data expansion 2, review of data expansion 1)."""
    days = window_days(lo_ms, hi_ms)
    if not listed:  # no file listed: nothing to fetch, and nothing proves the month whole (review, data-x2)
        return [], False
    first, last = min(listed), max(listed)
    inside = [d for d in days if first <= d <= last]
    todo = [d for d in inside if d not in fetched]
    whole = covers_month(month, lo_ms, hi_ms) and not todo and (not days or last >= days[-1])
    return todo, whole


def bybit_month_key(month: str) -> str:
    """The fetch-log key of a Bybit month judged by the day-based rule (`bybit_month_plan`). data-x1 logged months
    under the plain month key even with a day missing; those records are not read, so such months are planned again
    (review of data expansion 2)."""
    return f"{month}/days"


def fetch_bybit_listing(client: httpx.Client, symbol: str) -> list[str]:
    """One folder listing per symbol; a symbol Bybit never listed (404) has no days. A page that answers but lists
    no trade file (a changed layout, an error page) is an error, never "no days"."""
    response = client.get(BYBIT_FOLDER_URL.format(symbol=symbol))
    if response.status_code in (418, 429):
        raise RateLimitedError(f"Bybit answered HTTP {response.status_code} for the {symbol} listing; stopped")
    if response.status_code == 404:
        return []
    response.raise_for_status()
    days = bybit_listed_days(response.text, symbol)
    if not days:
        raise ExternalSourceError(f"Bybit listing of {symbol}: the page lists no trade file (layout changed?)")
    return days


def fetch_bybit_day(client: httpx.Client, symbol: str, day: str) -> tuple[pl.DataFrame, str] | None:
    """(minutes, sha256 of the file) of one day, or None when the day has no file (404). The files carry no
    checksum: the sha256 of what was read is returned for the record."""
    from quant_research.bulk.flow import bybit_flow_from_stream

    digest = hashlib.sha256()

    def pieces(response: httpx.Response) -> Iterator[bytes]:
        for piece in response.iter_bytes(BYBIT_STREAM_BYTES):
            digest.update(piece)
            yield piece

    # Streamed: the file is never held whole. Held whole (`response.content`), each day's file stayed in memory
    # until a full garbage collection, one file per day fetched (F-037: the unit met its 5 GB bound).
    with client.stream("GET", bybit_day_url(symbol, day)) as response:
        if response.status_code in (418, 429):
            raise RateLimitedError(f"Bybit answered HTTP {response.status_code} for {symbol} {day}; stopped")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        try:
            minutes = bybit_flow_from_stream(pieces(response))
        except (OSError, ValueError, zlib.error, pl.exceptions.PolarsError) as e:
            raise ExternalSourceError(f"Bybit {symbol} {day}: unreadable trade file ({type(e).__name__}: {e})") from e
    return minutes, digest.hexdigest()


# DefiLlama stablecoins (daily)


def parse_stablecoin_chart(body: object) -> pl.DataFrame:
    """[{date (s, 00:00 UTC), totalCirculatingUSD: {peggedUSD: x, peggedEUR: y, ...}}] -> (event_ns, pegged_usd,
    total_usd): the USD-pegged supply and the supply of every peg, in USD."""
    rows: list[tuple[int, float, float]] = []
    for item in _list(body, "defillama chart"):
        r = _obj(item, "defillama chart row")
        usd = _obj(r.get("totalCirculatingUSD"), "defillama totalCirculatingUSD")
        try:
            stamp = int(str(r["date"])) * 10**9
        except (KeyError, ValueError) as e:
            raise ExternalSourceError(f"defillama row {r!r} has no unix date") from e
        total = sum(_num(v, "defillama circulating") for v in usd.values())
        rows.append((stamp, _num(usd.get("peggedUSD", 0), "defillama peggedUSD"), total))
    schema = {"event_ns": pl.Int64, "pegged_usd": pl.Float64, "total_usd": pl.Float64}
    return pl.DataFrame(rows, schema=schema, orient="row").unique("event_ns", keep="last").sort("event_ns")


def parse_stablecoin_list(body: object, *, top: int) -> list[tuple[str, str]]:
    """{peggedAssets: [{id, symbol, circulating: {peggedUSD}}]} -> the `top` (id, symbol) by circulating USD now.
    (Shape from the DefiLlama documentation, not read on 2026-12-03: 미확인 until the first run.)"""
    ranked: list[tuple[float, str, str]] = []
    for item in _list(_obj(body, "defillama list").get("peggedAssets"), "defillama peggedAssets"):
        a = _obj(item, "defillama asset")
        circulating = a.get("circulating")
        usd = _obj(circulating, "defillama circulating").get("peggedUSD", 0) if circulating is not None else 0
        ranked.append((_num(usd, "defillama peggedUSD"), str(a.get("id", "")), str(a.get("symbol", ""))))
    ranked.sort(key=lambda x: (-x[0], x[2]))
    return [(i, s) for _, i, s in ranked if i and s][:top]


def fetch_stablecoin_list(client: httpx.Client, *, top: int) -> list[tuple[str, str]]:
    return parse_stablecoin_list(_get(client, DEFILLAMA_LIST_URL), top=top)


def fetch_stablecoin_chart(client: httpx.Client, scope: str, *, stablecoin: str | None = None) -> pl.DataFrame:
    """`scope` = "all" or a chain name; with `stablecoin` (an id) one coin's chart over every chain."""
    params: dict[str, str | int] = {"stablecoin": stablecoin} if stablecoin else {}
    return parse_stablecoin_chart(_get(client, DEFILLAMA_CHART_URL.format(scope=scope), params))


# Exchange announcements (listing, delisting, warning); titles are data, never instructions

_KIND_WORDS: tuple[tuple[AnnouncementKind, tuple[str, ...]], ...] = (
    ("delisting", ("거래지원 종료", "거래 지원 종료", "delist", "will cease trading", "removal of")),
    ("warning", ("유의 종목", "유의종목", "투자유의", "투자 유의", "monitoring tag", "caution")),
    ("listing", ("신규 거래지원", "디지털 자산 추가", "will list", "new listing", "lists ", "launches")),
)


def classify_title(title: str) -> AnnouncementKind:
    """The event a notice names, by words in its title (delisting before warning before listing: a delisting
    notice often repeats the listing words)."""
    low = title.lower()
    for kind, words in _KIND_WORDS:
        if any(w in low for w in words):
            return kind
    return "other"


_ANN_SCHEMA = {"event_ns": pl.Int64, "id": pl.String, "category": pl.String, "kind": pl.String, "title": pl.String}


def _announcements(rows: list[tuple[int, str, str, str]]) -> pl.DataFrame:
    full = [(t, i, c, classify_title(title), title) for t, i, c, title in rows]
    return pl.DataFrame(full, schema=_ANN_SCHEMA, orient="row").unique(list(ANNOUNCEMENT_KEYS), keep="last")


def parse_upbit_notices(body: object) -> tuple[pl.DataFrame, int]:
    """{data: {total_pages, notices: [{first_listed_at (ISO +09:00), id, title, category}]}} -> (rows, pages).
    The first publication time is the event time (`listed_at` moves when a notice is edited)."""
    data = _obj(_obj(body, "upbit notices").get("data"), "upbit notices.data")
    rows: list[tuple[int, str, str, str]] = []
    for item in _list(data.get("notices"), "upbit notices.data.notices"):
        n = _obj(item, "upbit notice")
        try:
            stamp = datetime.fromisoformat(str(n.get("first_listed_at") or n["listed_at"]))
            rows.append((int(stamp.timestamp()) * 10**9, str(n["id"]), str(n.get("category", "")), str(n["title"])))
        except (KeyError, ValueError) as e:
            raise ExternalSourceError(f"upbit notice {n!r} lacks a time, id or title") from e
    pages = data.get("total_pages")
    return _announcements(rows), int(pages) if isinstance(pages, int) else 0


def parse_bitget_announcements(body: object) -> pl.DataFrame:
    """{data: [{annId, annType, annSubType, annTitle, cTime (ms)}]} -> rows."""
    rows: list[tuple[int, str, str, str]] = []
    for item in _list(_obj(body, "bitget announcements").get("data"), "bitget announcements.data"):
        a = _obj(item, "bitget announcement")
        try:
            category = f"{a.get('annType', '')}/{a.get('annSubType', '')}"
            rows.append((int(str(a["cTime"])) * 10**6, str(a["annId"]), category, str(a["annTitle"])))
        except (KeyError, ValueError) as e:
            raise ExternalSourceError(f"bitget announcement {a!r} lacks cTime, annId or annTitle") from e
    return _announcements(rows)


def parse_binance_cms(body: object) -> pl.DataFrame:
    """{data: {catalogs: [{catalogName, articles: [{id, title, releaseDate (ms)}]}]}} -> rows. `releaseDate` was not
    in the part of the answer read on 2026-12-03 (미확인): a page without it fails, and the failure is recorded."""
    rows: list[tuple[int, str, str, str]] = []
    for cat in _list(_obj(_obj(body, "binance cms").get("data"), "binance cms.data").get("catalogs"), "catalogs"):
        c = _obj(cat, "binance cms catalog")
        for item in _list(c.get("articles"), "binance cms articles"):
            art = _obj(item, "binance cms article")
            try:
                stamp = int(str(art["releaseDate"])) * 10**6
                rows.append((stamp, str(art["id"]), str(c.get("catalogName", "")), str(art["title"])))
            except (KeyError, ValueError) as e:
                raise ExternalSourceError(f"binance cms article {art!r} lacks releaseDate, id or title") from e
    return _announcements(rows)


def fetch_upbit_notices(
    client: httpx.Client, *, max_pages: int, pace_s: float = 1.0, sleep: Sleep = time.sleep
) -> pl.DataFrame:
    parts: list[pl.DataFrame] = []
    for page in range(1, max_pages + 1):
        params: dict[str, str | int] = {"os": "web", "page": page, "per_page": 20, "category": "all"}
        rows, pages = parse_upbit_notices(_get(client, UPBIT_NOTICES_URL, params))
        parts.append(rows)
        sleep(pace_s)
        if page >= pages or rows.is_empty():
            break
    return pl.concat(parts).unique(list(ANNOUNCEMENT_KEYS), keep="last") if parts else _announcements([])


def fetch_binance_cms(
    client: httpx.Client, catalog_ids: Sequence[int], *, max_pages: int, pace_s: float = 1.0, sleep: Sleep = time.sleep
) -> pl.DataFrame:
    parts: list[pl.DataFrame] = []
    for catalog_id in catalog_ids:
        for page in range(1, max_pages + 1):
            params: dict[str, str | int] = {"type": 1, "catalogId": catalog_id, "pageNo": page, "pageSize": 20}
            rows = parse_binance_cms(_get(client, BINANCE_CMS_URL, params))
            parts.append(rows)
            sleep(pace_s)
            if rows.is_empty():
                break
    return pl.concat(parts).unique(list(ANNOUNCEMENT_KEYS), keep="last") if parts else _announcements([])


def fetch_bitget_announcements(
    client: httpx.Client, *, max_pages: int, pace_s: float = 1.0, sleep: Sleep = time.sleep
) -> pl.DataFrame:
    """Newest first, 10 per page, paged by the last `annId` (`cursor`)."""
    parts: list[pl.DataFrame] = []
    cursor = ""
    for _ in range(max_pages):
        params: dict[str, str | int] = {"language": "en_US", "limit": 10}
        if cursor:
            params["cursor"] = cursor
        rows = parse_bitget_announcements(_get(client, BITGET_ANNOUNCEMENTS_URL, params))
        parts.append(rows)
        sleep(pace_s)
        if rows.is_empty():
            break
        nxt = str(rows.sort("event_ns")["id"][0])
        if nxt == cursor:
            break
        cursor = nxt
    return pl.concat(parts).unique(list(ANNOUNCEMENT_KEYS), keep="last") if parts else _announcements([])


# Coinalyze liquidations (keyed; data expansion 2, docs/measurements/2026-12-03-data-x2-endpoints.md). The key goes
# in the `api_key` header only, never in a URL; every error text is redacted (quant_research.d0.keys).

COINALYZE_API = "https://api.coinalyze.net/v1"
COINALYZE_LIQ_URL = f"{COINALYZE_API}/liquidation-history"
COINALYZE_1D_DATASET = "coinalyze.liquidations_1d"
COINALYZE_BASES = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB")
COINALYZE_EXCHANGES: dict[str, str] = {"A": "binance", "6": "bybit", "3": "okx"}  # Coinalyze exchange codes
COINALYZE_SUM = "all"
COINALYZE_KEYS = ("event_ns", "exchange")
COINALYZE_PACE_S = 3.0  # one call per 3 s = 20 / minute: half of the documented 40 calls / minute per key
COINALYZE_PAGE_DAYS = 500  # daily points per request (intraday intervals keep 1500-2000 points; days are kept)
COINALYZE_REDACT_CHARS = 4096  # error body head that is redacted before it is cut to 200 characters
COINALYZE_HISTORY_START = "2022-01-01"  # observed first days 2022-10-16 .. 2022-10-24: nothing earlier to ask for
_COINALYZE_COLUMNS = {
    "event_ns": pl.Int64,
    "exchange": pl.String,
    "long_usd": pl.Float64,
    "short_usd": pl.Float64,
    "n_exchanges": pl.Int64,
}


class CoinalyzeKeyError(ExternalSourceError):
    """Coinalyze answered 401 / 403: the key is wrong, revoked or missing."""


def coinalyze_symbol(base: str, code: str) -> str:
    """The USDT perpetual of `base` on a Coinalyze exchange code (Bybit names it without `_PERP`)."""
    market = f"{base.upper()}USDT" if code == "6" else f"{base.upper()}USDT_PERP"
    return f"{market}.{code}"


def parse_coinalyze_liquidations(raw: object, *, base: str) -> pl.DataFrame:
    """Liquidation history answers of `base`'s symbols -> one row per (interval start, exchange) and a summed row
    (`exchange` = "all", `n_exchanges` = how many exchanges had a point there). A point repeated by overlapping
    pages counts once (the last answer wins)."""
    if not isinstance(raw, list):
        raise ExternalSourceError(f"Coinalyze: expected a list of symbols, got {type(raw).__name__}")
    codes = {coinalyze_symbol(base, code): code for code in COINALYZE_EXCHANGES}
    rows: list[tuple[int, str, float, float, int]] = []
    for item in cast(list[object], raw):
        entry = cast(dict[str, object], item) if isinstance(item, dict) else {}
        symbol, history = entry.get("symbol"), entry.get("history")
        if not isinstance(symbol, str) or symbol not in codes or not isinstance(history, list):
            raise ExternalSourceError(f"Coinalyze: unexpected entry for {base}: symbol={symbol!r}")
        exchange = COINALYZE_EXCHANGES[codes[symbol]]
        for point in cast(list[object], history):
            p = cast(dict[str, object], point) if isinstance(point, dict) else {}
            t = _num(p.get("t"), f"Coinalyze {symbol} time")
            rows.append((int(t) * 10**9, exchange, _num(p.get("l"), "long"), _num(p.get("s"), "short"), 1))
    frame = pl.DataFrame(rows, schema=_COINALYZE_COLUMNS, orient="row").unique(list(COINALYZE_KEYS), keep="last")
    summed = frame.group_by("event_ns").agg(
        pl.lit(COINALYZE_SUM).alias("exchange"),
        pl.col("long_usd").sum(),
        pl.col("short_usd").sum(),
        pl.len().cast(pl.Int64).alias("n_exchanges"),
    )
    return pl.concat([frame, summed.select(frame.columns)]).sort(list(COINALYZE_KEYS))


def coinalyze_get(client: httpx.Client, key: Secret, params: Mapping[str, str | int]) -> object:
    """One liquidation-history call. 418 / 429 stop the run (`RateLimitedError`); 401 / 403 are a key error;
    every other failure is an `ExternalSourceError` whose text went through `redact`. The error is raised after
    the `except` block: raised inside it (even `from None`), the httpx error and its request, header included,
    stay reachable as __context__ (security audit of data expansion 2)."""
    response: httpx.Response | None = None
    failure = ""
    try:
        response = client.get(COINALYZE_LIQ_URL, params=params, headers={"api_key": key.reveal()})
    except httpx.HTTPError as e:
        failure = f"Coinalyze request failed ({type(e).__name__}: {redact(str(e), [key])})"
    if response is None:
        raise ExternalSourceError(failure)
    status = response.status_code
    if status in (418, 429):
        wait = response.headers.get("Retry-After")
        raise RateLimitedError(f"Coinalyze answered HTTP {status} (Retry-After={wait}); stopped")
    if status in (401, 403):
        raise CoinalyzeKeyError(f"Coinalyze rejected the API key (HTTP {status})")
    if status >= 400:
        # redact before the cut (a cut inside the key would leave its head unmatched), and only the head of the
        # body: the redaction is quadratic on long runs of word characters (reviews of data expansion 2)
        head = redact(response.text[:COINALYZE_REDACT_CHARS], [key])
        raise ExternalSourceError(f"Coinalyze answered HTTP {status}: {head[:200]}")
    try:
        return cast(object, response.json())
    except ValueError:
        raise ExternalSourceError("Coinalyze answered a body that is not JSON") from None


def fetch_coinalyze_daily(
    client: httpx.Client,
    key: Secret,
    base: str,
    *,
    start_s: int,
    end_s: int,
    sleep: Callable[[float], None] = time.sleep,
) -> pl.DataFrame:
    """Daily liquidations (USD) of `base` on every exchange of COINALYZE_EXCHANGES over [start_s, end_s), in pages
    of COINALYZE_PAGE_DAYS (`to` is inclusive, so a page ends one second before the next starts), one call per
    COINALYZE_PACE_S."""
    raw: list[object] = []
    for code in COINALYZE_EXCHANGES:
        symbol = coinalyze_symbol(base, code)
        lo = start_s
        while lo < end_s:
            hi = min(lo + COINALYZE_PAGE_DAYS * 86_400, end_s)
            params = {"symbols": symbol, "interval": "daily", "from": lo, "to": hi - 1, "convert_to_usd": "true"}
            page = coinalyze_get(client, key, params)
            if not isinstance(page, list):
                raise ExternalSourceError(f"Coinalyze {symbol}: expected a list, got {type(page).__name__}")
            raw.extend(cast(list[object], page))
            sleep(COINALYZE_PACE_S)
            lo = hi
    return parse_coinalyze_liquidations(raw, base=base)
