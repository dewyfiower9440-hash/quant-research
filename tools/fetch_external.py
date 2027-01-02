"""v2.2 B4 tier T7: fetch the key-less external sources into the lake (docs/measurements/b4-t7-sources.md).

    uv run python tools/fetch_external.py --sources fng coinmetrics dvol [--assets btc eth] [--start 2020-01-01]

Data expansion 1 (docs/plans/2026-12-03-data-expansion-1.md; the data queue's external tier names fng /
coinmetrics / dvol itself):
- coinbase            1m candles of --coinbase-products (USD pairs), <= 5 requests / s
- deribit-trades      option and future trades of --assets from the history server -> hourly flow (since 2026-12-10
                      the server keeps the last two years only; an older month comes back empty and is still
                      logged as fetched, F-041)
- deribit-funding     hourly funding of <ASSET>-PERPETUAL, and the hourly index price it carries (deribit.index_1h)
- deribit-rv          realized volatility, the last ~16 days the source keeps (fetch regularly to build history)
- bybit               Bybit public trade files of --bybit-symbols -> 1-minute flow (raw files are not kept)
- defillama           stablecoin supply: all, --defillama-chains, the --defillama-top coins
- announcements       Binance CMS and Upbit notice lists (undocumented paths) and Bitget announcements; a
                      failure here is recorded only (it does not fail the run)
Data expansion 2 (docs/plans/2026-12-03-data-expansion-2.md):
- coinalyze           daily liquidations (USD) of --coinalyze-bases on Binance, Bybit and OKX USDT perps, per
                      exchange and summed (coinalyze.liquidations_1d), from 2022-01 (or --start if later); keyed:
                      COINALYZE_API_KEY from --coinalyze-env (default C:/dev/secrets/coinalyze.env). A missing
                      file or empty variable skips this source with one warn line (exit code unaffected); the key
                      is never printed. One call per 3 s (half the documented 40 / minute)
Months already fetched a day after they ended are skipped (bulk/external.py `month_is_complete`; every fetch is
logged in run/external-fetched.json, an empty one or one with unchanged rows included), so a rerun resumes.
`--sources` has no default (task `vintage`): name what to fetch. The datasets are registered (2026-12-05) and a
reader gets a month at the version `run/research-vintage.json` pins once the month is whole and past the pin delay
(`tools/research_vintage.py`), so a later fetch that writes a revised month (`write_monthly` keeps every version)
does not change what research reads (ADR-097). A whole-history source notes each fetch that was not cut by
--start / --end in the fetch log (`<dataset>|<symbol>|all`): that is what lets its months be pinned.

Idempotent: a month is written again only when its content changed (bulk/external.py `write_monthly`).
Attribution (Fear & Greed: Alternative.me; Coin Metrics Community data, CC BY-NC 4.0) goes with any shared result.
Exit codes: 0 done, 1 a source failed (the others still ran) or a source answered 418 / 429 (everything stopped).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

SOURCES = ("fng", "coinmetrics", "dvol")
EXPANSION_SOURCES = (
    "coinbase",
    "deribit-trades",
    "deribit-funding",
    "deribit-rv",
    "bybit",
    "defillama",
    "announcements",
    "coinalyze",
)
COINBASE_PRODUCTS = [
    "BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "DOGE-USD", "ADA-USD", "LINK-USD", "AVAX-USD", "LTC-USD", "BCH-USD",
]  # fmt: skip
DEFILLAMA_CHAINS = ["Ethereum", "Tron", "BSC", "Solana", "Arbitrum"]
TOLERATED = ("announcements",)  # undocumented paths: a failure is recorded, the run does not fail


def main() -> int:
    ap = argparse.ArgumentParser()
    # no default (task `vintage`, F-036): the old one asked three whole-history sources whenever a caller forgot
    ap.add_argument("--sources", nargs="+", required=True, choices=[*SOURCES, *EXPANSION_SOURCES])
    ap.add_argument("--assets", nargs="*", default=["btc", "eth"])
    ap.add_argument("--start", default="2020-01-01")
    ap.add_argument("--end", default=None, help="YYYY-MM-DD (exclusive; default now)")
    ap.add_argument("--coinbase-products", nargs="*", default=COINBASE_PRODUCTS)
    ap.add_argument("--bybit-symbols", nargs="*", default=["BTCUSDT", "ETHUSDT"])
    ap.add_argument("--defillama-chains", nargs="*", default=DEFILLAMA_CHAINS)
    ap.add_argument("--defillama-top", type=int, default=10)
    ap.add_argument("--announcement-pages", type=int, default=50, help="max pages per announcement list")
    ap.add_argument("--binance-catalogs", nargs="*", type=int, default=[48, 161])
    ap.add_argument("--coinalyze-env", type=Path, default=Path("C:/dev/secrets/coinalyze.env"))
    ap.add_argument("--coinalyze-bases", nargs="*", default=None, help="default bulk/external.py COINALYZE_BASES")
    a = ap.parse_args()
    import httpx
    import polars as pl

    from quant_research.bulk import external as ex
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog
    from quant_research.config import load_settings
    from quant_research.d0.keys import COINALYZE_KEY_NAMES, KeyMissingError, load_keys

    root = load_settings().data_root
    catalog = Catalog.open(root / "meta" / "catalog.db")
    report: dict[str, object] = {}
    failed = False
    start_ms = int(datetime.fromisoformat(a.start).replace(tzinfo=UTC).timestamp()) * 1000
    end_ms = (
        int(datetime.fromisoformat(a.end).replace(tzinfo=UTC).timestamp()) * 1000 if a.end else int(time.time() * 1000)
    )

    def write(frame: pl.DataFrame, dataset: str, symbol: str, url: str, keys: tuple[str, ...] = ("event_ns",)) -> int:
        if frame.is_empty():
            return 0
        return ex.write_monthly(
            frame, data_root=root, catalog=catalog, dataset_id=dataset, symbol=symbol, source_url=url, keys=keys
        )

    fetch_log = root / "run" / "external-fetched.json"
    # a run cut by --start / --end did not ask for the whole history: it must not certify old months (`vintage`)
    whole_run = a.start == ap.get_default("start") and a.end is None

    def write_all(
        frame: pl.DataFrame, dataset: str, symbol: str, url: str, began: int, keys: tuple[str, ...] = ("event_ns",)
    ) -> int:
        """Write a whole-history fetch and, after the write, note how far it certifies: the time it began, or
        the time of its last row when the answer ends earlier (a source that lags, stopped or cut a page short
        must not certify months it did not cover; review). `ex.pin_eligible` pins a month for readers once that
        time is a week after the month ended. An empty answer certifies nothing. A time, never a value."""
        written = write(frame, dataset, symbol, url, keys)
        if whole_run and not frame.is_empty():
            last = frame.select(pl.col("event_ns").max().cast(pl.Int64)).item()
            if isinstance(last, int):
                ex.note_fetched(fetch_log, dataset, symbol, ex.ALL_KEY, min(began, last))
        return written

    def complete(dataset: str, symbol: str, month: str, month_end_ms: int) -> bool:
        """Fetched as a whole a day after the month ended, by the fetch log alone (bulk/external.py `month_done`)."""
        return ex.month_done(fetch_log, dataset, symbol, month, month_end_ms)

    def by_month(dataset: str, symbol: str, url: str, fetch: Callable[[int, int], pl.DataFrame]) -> tuple[int, int]:
        """Fetch and write each month not yet complete; (rows, months written). The fetch is logged with the time
        it started, after the write succeeded (a failed month is not logged, so it is fetched again)."""
        rows = written = 0
        for month, lo, hi in ex.month_windows(start_ms, end_ms):
            if complete(dataset, symbol, month, hi):
                continue
            began = time.time_ns()
            frame = fetch(lo, hi)
            rows += frame.height
            written += write(frame, dataset, symbol, url)
            if ex.covers_month(month, lo, hi):  # a window cut by --start / --end is not the whole month
                ex.note_fetched(fetch_log, dataset, symbol, month, began)
        return rows, written

    def run_source(source: str, client: httpx.Client) -> dict[str, object]:
        rows = written = 0
        if source == "fng":
            began = time.time_ns()
            frame = ex.fetch_fng(client)
            months = write_all(frame, ex.FNG_DATASET, "MARKET", ex.FNG_URL, began)
            return {"rows": frame.height, "months_written": months}
        if source == "coinmetrics":
            began = time.time_ns()
            frame = ex.fetch_coinmetrics(client, a.assets, start=a.start)
            for (symbol,), part in frame.group_by("symbol"):
                written += write_all(part, ex.COINMETRICS_DATASET, str(symbol), ex.COINMETRICS_URL, began)
            return {"rows": frame.height, "months_written": written}
        if source == "dvol":
            for asset in a.assets:
                began = time.time_ns()
                frame = ex.fetch_dvol(client, asset, start_ms=start_ms, end_ms=end_ms)
                rows += frame.height
                written += write_all(frame, ex.DVOL_DATASET, asset.upper(), ex.DVOL_URL, began)
        elif source == "coinbase":
            for product in a.coinbase_products:
                url = ex.COINBASE_URL.format(product=product)

                def candles(lo: int, hi: int, p: str = product) -> pl.DataFrame:
                    return ex.fetch_coinbase(client, p, start_s=lo // 1000, end_s=hi // 1000)

                r, w = by_month(ex.COINBASE_DATASET, ex.lake_symbol(product), url, candles)
                rows, written = rows + r, written + w
        elif source == "deribit-trades":
            kinds: tuple[ex.DeribitKind, ...] = ("option", "future")
            for asset in a.assets:
                for kind in kinds:
                    symbol = f"{asset.upper()}-{kind.upper()}"

                    def fetch(lo: int, hi: int, cur: str = asset, k: ex.DeribitKind = kind) -> pl.DataFrame:
                        return ex.fetch_deribit_hours(client, cur, k, start_ms=lo, end_ms=hi)

                    r, w = by_month(ex.DERIBIT_TRADES_DATASET, symbol, ex.DERIBIT_TRADES_URL, fetch)
                    rows, written = rows + r, written + w
        elif source == "deribit-funding":
            for asset in a.assets:
                instrument = f"{asset.upper()}-PERPETUAL"
                began = time.time_ns()
                funding, index = ex.fetch_deribit_funding(client, instrument, start_ms=start_ms, end_ms=end_ms)
                rows += funding.height
                url = ex.DERIBIT_FUNDING_URL
                written += write_all(funding, ex.DERIBIT_FUNDING_DATASET, asset.upper(), url, began)
                written += write_all(index, ex.DERIBIT_INDEX_DATASET, asset.upper(), url, began)
        elif source == "deribit-rv":
            for asset in a.assets:
                frame = ex.fetch_deribit_realized_vol(client, asset)
                rows += frame.height
                written += write(frame, ex.DERIBIT_RV_DATASET, asset.upper(), ex.DERIBIT_RV_URL)
        elif source == "bybit":
            ds = ex.BYBIT_FLOW_DATASET
            for symbol in a.bybit_symbols:
                listed = ex.fetch_bybit_listing(client, symbol)  # published range: first and last day
                time.sleep(0.2)
                for month, lo, hi in ex.month_windows(start_ms, end_ms):
                    if complete(ds, symbol, ex.bybit_month_key(month), hi):
                        continue
                    began = time.time_ns()
                    done = {d for d in ex.window_days(lo, hi) if ex.fetched_at(fetch_log, ds, symbol, d) is not None}
                    todo, _ = ex.bybit_month_plan(month, lo, hi, listed, fetched=done)
                    days: list[pl.DataFrame] = []
                    digests: list[str] = []
                    got_days: list[str] = []
                    for day in todo:
                        try:
                            got = ex.fetch_bybit_day(client, symbol, day)
                        except httpx.HTTPStatusError as e:  # a 5xx a moment ago: the day stays wanted
                            print(json.dumps({"bybit_day_failed": f"{symbol} {day}", "status": e.response.status_code}))
                            got = None
                        if got is not None:  # None: 404 (late upload); asked again by the next run
                            days.append(got[0])
                            digests.append(got[1])
                            got_days.append(day)
                        time.sleep(0.2)
                    if days:
                        combined = hashlib.sha256("".join(digests).encode()).hexdigest()
                        url = f"{ex.bybit_day_url(symbol, month)}?files={len(digests)}&sha256={combined}"
                        frame = pl.concat(days).sort("event_ns")
                        rows += frame.height
                        written += write(frame, ds, symbol, url)
                    for day in got_days:  # after the write: a failed write leaves the days wanted
                        ex.note_fetched(fetch_log, ds, symbol, day, began)
                    # whole only when every published day of the month is fetched and the month has ended there
                    _, whole = ex.bybit_month_plan(month, lo, hi, listed, fetched=done | set(got_days))
                    if whole:
                        ex.note_fetched(fetch_log, ds, symbol, ex.bybit_month_key(month), began)
        elif source == "defillama":
            began = time.time_ns()
            frame = ex.fetch_stablecoin_chart(client, "all")
            rows += frame.height
            written += write_all(frame, ex.DEFILLAMA_DATASET, "ALL", ex.DEFILLAMA_CHART_URL, began)
            for chain in a.defillama_chains:
                began = time.time_ns()
                frame = ex.fetch_stablecoin_chart(client, chain)
                rows += frame.height
                symbol = ex.lake_symbol(f"chain-{chain}")
                written += write_all(frame, ex.DEFILLAMA_DATASET, symbol, ex.DEFILLAMA_CHART_URL, began)
                time.sleep(1.0)
            for coin_id, coin in ex.fetch_stablecoin_list(client, top=a.defillama_top):
                began = time.time_ns()
                frame = ex.fetch_stablecoin_chart(client, "all", stablecoin=coin_id)
                rows += frame.height
                symbol = ex.lake_symbol(f"coin-{coin}")
                written += write_all(frame, ex.DEFILLAMA_DATASET, symbol, ex.DEFILLAMA_CHART_URL, began)
                time.sleep(1.0)
        elif source == "announcements":
            lists = {
                "UPBIT": (lambda: ex.fetch_upbit_notices(client, max_pages=a.announcement_pages), ex.UPBIT_NOTICES_URL),
                "BINANCE": (
                    lambda: ex.fetch_binance_cms(client, a.binance_catalogs, max_pages=a.announcement_pages),
                    ex.BINANCE_CMS_URL,
                ),
                "BITGET": (
                    lambda: ex.fetch_bitget_announcements(client, max_pages=a.announcement_pages),
                    ex.BITGET_ANNOUNCEMENTS_URL,
                ),
            }
            errors: dict[str, str] = {}
            for venue, (fetch_list, url) in lists.items():
                try:
                    frame = fetch_list()
                except ex.RateLimitedError:
                    raise
                except (httpx.HTTPError, ex.ExternalSourceError) as e:
                    errors[venue] = f"{type(e).__name__}: {e}"
                    continue
                rows += frame.height
                written += write(frame, ex.ANNOUNCEMENTS_DATASET, venue, url, ex.ANNOUNCEMENT_KEYS)
            return {"rows": rows, "months_written": written, "tolerated_errors": errors}
        elif source == "coinalyze":
            try:
                key = load_keys(a.coinalyze_env, COINALYZE_KEY_NAMES)[COINALYZE_KEY_NAMES[0]]
            except KeyMissingError as e:  # names the file and variable only, never a value
                print(json.dumps({"warn": f"coinalyze skipped: {e}"}))
                return {"skipped": str(e)}
            history = int(datetime.fromisoformat(ex.COINALYZE_HISTORY_START).replace(tzinfo=UTC).timestamp())
            lo_s, hi_s = max(start_ms // 1000, history), end_ms // 1000
            for given in a.coinalyze_bases or ex.COINALYZE_BASES:
                base = given.upper()
                if not base.isascii() or not base.isalnum():  # a request parameter and a lake file name
                    raise ex.ExternalSourceError(f"--coinalyze-bases: {given!r} is not letters and digits")
                began = time.time_ns()
                frame = ex.fetch_coinalyze_daily(client, key, base, start_s=lo_s, end_s=hi_s)
                rows += frame.height
                liq = ex.COINALYZE_1D_DATASET
                written += write_all(frame, liq, base, ex.COINALYZE_LIQ_URL, began, ex.COINALYZE_KEYS)
        return {"rows": rows, "months_written": written}

    try:
        bootstrap(catalog)  # registers the T7 datasets, their conservative lags and the epoch-2 seal (not the new ones)
        with httpx.Client(timeout=30, headers={"User-Agent": "external-fetch"}) as client:
            for source in a.sources:
                t0 = time.monotonic()
                try:
                    report[source] = {**run_source(source, client), "s": round(time.monotonic() - t0, 1)}
                except ex.RateLimitedError as e:  # 418 / 429: stop everything, never retry into a longer block
                    failed = True
                    report[source] = {"error": f"{type(e).__name__}: {e}", "stopped": True}
                    break
                except (httpx.HTTPError, ex.ExternalSourceError) as e:
                    report[source] = {"error": f"{type(e).__name__}: {e}"}
                    failed = failed or source not in TOLERATED
    finally:
        catalog.close()
    print(json.dumps(report, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
