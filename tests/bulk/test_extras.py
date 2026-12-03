"""Phase-1 completion step 4: T1 extra bulk data (funding, metrics, bookDepth, spot klines), no network."""

import hashlib
import io
import zipfile
from pathlib import Path

import httpx
import polars as pl
import pytest

from quant_research.bulk.download import BulkTarget
from quant_research.bulk.extras import (
    FIVE_MIN_NS,
    MARKET_KINDS,
    common_prefixes,
    download_month_group,
    file_month,
    market_months,
    market_symbols,
    parse_book_depth_csv,
    parse_book_ticker_1m,
    parse_bvol_1m,
    parse_eoh_csv,
    parse_funding_csv,
    parse_liquidation_csv,
    parse_metrics_csv,
)
from quant_research.bulk.s3 import listing, wanted_months
from quant_research.catalog.store import Catalog
from quant_research.data.lake import load_dataset

FUNDING = "calc_time,funding_interval_hours,last_funding_rate\n1577836800000,8,-0.00012359\n1577865600000,8,0.0001\n"
METRICS_HEADER = (
    "create_time,symbol,sum_open_interest,sum_open_interest_value,count_toptrader_long_short_ratio,"
    "sum_toptrader_long_short_ratio,count_long_short_ratio,sum_taker_long_short_vol_ratio\n"
)
DEPTH = (
    "timestamp,percentage,depth,notional\n"
    "2023-01-01 00:06:05,-5,16770.3,271987123.35\n"
    "2023-01-01 00:06:05,5.00,1.5,2.5\n"  # 2023 files write -5, 2026 files write 5.00 (pilot)
)
SEP_1_2020_NS = 1_598_918_400 * 10**9


def _metrics_day(day: int, slots: range) -> str:
    rows = [
        f"2020-09-{day:02d} {s // 12:02d}:{s % 12 * 5:02d}:00,BTCUSDT,39080.2,456144339.2,1.17,1.23,1.35,0.78"
        for s in slots
    ]
    return METRICS_HEADER + "\n".join(rows) + "\n"


def test_parse_funding_converts_ms_to_ns_and_keeps_interval_and_rate() -> None:
    f = parse_funding_csv(FUNDING)
    assert f.row(0, named=True) == {
        "event_ns": 1577836800000 * 10**6,
        "funding_interval_hours": 8,
        "last_funding_rate": pytest.approx(-0.00012359),
    }
    assert f.height == 2


def test_parse_metrics_reads_utc_text_times_and_drops_exact_duplicate_rows() -> None:
    text = _metrics_day(1, range(3))
    doubled = text + text.split("\n", 1)[1]  # the 2020-09-01 file repeats its rows (Phase 0 finding)
    m = parse_metrics_csv(doubled)
    assert m.height == 3
    assert m["event_ns"].to_list() == [SEP_1_2020_NS + i * FIVE_MIN_NS for i in range(3)]
    assert "symbol" not in m.columns  # the symbol column is added once when the lake file is written


def test_parse_book_depth_keeps_each_level_of_a_snapshot_in_both_percentage_formats() -> None:
    d = parse_book_depth_csv(DEPTH)
    assert d["percentage"].to_list() == [-5.0, 5.0]
    assert d["event_ns"].to_list() == [1_672_531_565 * 10**9] * 2


def _zip(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    return buf.getvalue()


def _server(files: dict[str, bytes], bad: frozenset[str] = frozenset()) -> httpx.Client:
    def handler(r: httpx.Request) -> httpx.Response:
        path = r.url.path
        if path.endswith(".CHECKSUM"):
            body = files[path.removesuffix(".CHECKSUM")]
            digest = "0" * 64 if path.removesuffix(".CHECKSUM") in bad else hashlib.sha256(body).hexdigest()
            return httpx.Response(200, text=f"{digest}  x.zip\n")
        return httpx.Response(200, content=files[path])

    return httpx.Client(transport=httpx.MockTransport(handler))


def _day_target(day: int, last_modified: str = "2020-10-01T00:00:00.000Z") -> BulkTarget:
    path = f"/data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2020-09-{day:02d}.zip"
    return BulkTarget(
        "binance.um.bulk.metrics_5m", "metrics", "BTCUSDT", "2020-09", f"https://h{path}", 1, last_modified
    )


def test_daily_files_of_a_month_become_one_lake_file_with_grid_gaps_and_resume(tmp_path: Path) -> None:
    files = {
        f"/data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2020-09-0{d}.zip": _zip("m.csv", _metrics_day(d, s))
        for d, s in ((1, range(288)), (2, range(0, 288, 2)))  # day 2 lost every second slot
    }
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    try:
        with _server(files) as client:
            group = [_day_target(1), _day_target(2)]
            done = download_month_group(
                group, data_root=tmp_path, catalog=catalog, client=client, parse=parse_metrics_csv, grid_ns=FIVE_MIN_NS
            )
            assert (done.downloaded, done.rows, done.failed) == (2, 288 + 144, [])
            # odd slots 1..285 of day 2 are single-slot gaps; slot 287 joins the rest of September
            assert done.gaps == 143 + 1
            again = download_month_group(
                group, data_root=tmp_path, catalog=catalog, client=client, parse=parse_metrics_csv, grid_ns=FIVE_MIN_NS
            )
            assert (again.downloaded, again.already_have) == (0, 2)
            # day 2 regenerated upstream: the month is written again as a newer version, the old file stays
            regenerated = [_day_target(1), _day_target(2, "2020-12-01T00:00:00.000Z")]
            third = download_month_group(
                regenerated,
                data_root=tmp_path,
                catalog=catalog,
                client=client,
                parse=parse_metrics_csv,
                grid_ns=FIVE_MIN_NS,
            )
            assert third.downloaded == 1
        assert len(list((tmp_path / "lake" / "binance.um.bulk.metrics_5m").rglob("*.parquet"))) == 2
        frame = load_dataset(tmp_path, "binance.um.bulk.metrics_5m")
        assert frame.height == 288 + 144 and set(frame["symbol"].to_list()) == {"BTCUSDT"}  # newest version only
        assert catalog.conn.execute("select count(*) from bulk_file").fetchone()[0] == 3
    finally:
        catalog.close()


def test_a_checksum_mismatch_fails_the_whole_month_and_records_nothing(tmp_path: Path) -> None:
    path = "/data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2020-09-01.zip"
    other = "/data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-2020-09-02.zip"
    files = {path: _zip("m.csv", _metrics_day(1, range(3))), other: _zip("m.csv", _metrics_day(2, range(3)))}
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    try:
        with _server(files, bad=frozenset({other})) as client:
            done = download_month_group(
                [_day_target(1), _day_target(2)],
                data_root=tmp_path,
                catalog=catalog,
                client=client,
                parse=parse_metrics_csv,
                grid_ns=FIVE_MIN_NS,
            )
        assert done.downloaded == 0 and len(done.failed) == 1 and "checksum mismatch" in done.failed[0][1]
        assert catalog.conn.execute("select count(*) from bulk_file").fetchone()[0] == 0
        assert not (tmp_path / "lake").exists()
    finally:
        catalog.close()


def test_a_blocked_gate_pauses_before_any_download(tmp_path: Path) -> None:
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    try:
        with _server({}) as client:
            done = download_month_group(
                [_day_target(1)],
                data_root=tmp_path,
                catalog=catalog,
                client=client,
                parse=parse_metrics_csv,
                grid_ns=None,
                heavy_allowed=lambda: (False, "SSD critical"),
            )
        assert done.paused_reason == "SSD critical" and done.downloaded == 0
    finally:
        catalog.close()


def test_spot_bulk_lake_reads_only_the_newest_version_of_each_month(tmp_path: Path) -> None:
    folder = tmp_path / "lake" / "binance.spot.bulk.klines_1m" / "2025-01"
    folder.mkdir(parents=True)
    pl.DataFrame({"event_ns": [1], "close": [1.0], "symbol": ["BTCUSDT"]}).write_parquet(
        folder / "BTCUSDT-2025-01-20250201T000000000Z.parquet"
    )
    pl.DataFrame({"event_ns": [1], "close": [2.0], "symbol": ["BTCUSDT"]}).write_parquet(
        folder / "BTCUSDT-2025-01-20250301T000000000Z.parquet"
    )
    assert load_dataset(tmp_path, "binance.spot.bulk.klines_1m")["close"].to_list() == [2.0]


def test_listing_follows_s3_pagination_and_keeps_only_zips() -> None:
    pages = {
        "": "<ListBucketResult><IsTruncated>true</IsTruncated>"
        "<Contents><Key>p/a.zip</Key><Size>3</Size><LastModified>L1</LastModified></Contents>"
        "<Contents><Key>p/a.zip.CHECKSUM</Key><Size>1</Size><LastModified>L1</LastModified></Contents>"
        "</ListBucketResult>",
        "p/a.zip": "<ListBucketResult><IsTruncated>false</IsTruncated>"
        "<Contents><Key>p/b.zip</Key><Size>4</Size><LastModified>L2</LastModified></Contents></ListBucketResult>",
    }
    markers: list[str] = []

    def handler(r: httpx.Request) -> httpx.Response:
        markers.append(r.url.params["marker"])
        return httpx.Response(200, text=pages[r.url.params["marker"]])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert listing(client, "p/") == [("p/a.zip", 3, "L1"), ("p/b.zip", 4, "L2")]
    assert markers == ["", "p/a.zip"]  # the marker is the last listed zip key


@pytest.mark.parametrize("body", ["", "<html><body>Sign in to the network</body></html>", '{"error": "x"}'])
def test_listing_refuses_an_answer_that_is_not_a_bucket_listing(body: str) -> None:
    """Review (v2.5 step 2): a 200 that is not a listing (captive portal, proxy page, empty body) read as 'the
    source has no files', which now would be recorded as unavailable months and hide the symbol for a week."""

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client, pytest.raises(httpx.HTTPError):
        listing(client, "p/")


def test_listing_of_a_prefix_without_files_is_an_empty_list() -> None:
    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<ListBucketResult><IsTruncated>false</IsTruncated></ListBucketResult>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert listing(client, "p/") == []


def test_wanted_months_adds_warmup_and_treats_the_end_month_as_exclusive() -> None:
    months = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05"]
    assert wanted_months([["2026-03", "2026-05"]], months, 1) == {"2026-02", "2026-03", "2026-04"}
    assert wanted_months([["2026-01", None]], months, 3) == set(months)


# --- data expansion 1: formats as read from one file of each kind on 2026-12-03 --------------------------------

LIQ = (
    "time,side,order_type,time_in_force,original_quantity,price,average_price,order_status,last_fill_quantity,"
    "accumulated_fill_quantity\n"
    "1728866962145,SELL,LIMIT,IOC,1,62246.2,62472.0,FILLED,1,1\n"
    "1728866962145,SELL,LIMIT,IOC,1,62246.2,62472.0,FILLED,1,1\n"
    "1728867000000,BUY,LIMIT,IOC,3,63000.5,62900.0,FILLED,3,3\n"
)
TICKER_HEADER = "update_id,best_bid_price,best_bid_qty,best_ask_price,best_ask_qty,transaction_time,event_time\n"
T0_MS = 1_711_756_800_000  # 2024-03-30 00:00 UTC


def test_liquidation_rows_keep_identical_liquidations_apart_and_convert_ms_to_ns() -> None:
    frame = parse_liquidation_csv(LIQ)
    assert frame.height == 3
    assert frame["seq"].to_list() == [0, 1, 2]
    assert frame["event_ns"].to_list()[0] == 1_728_866_962_145 * 10**6
    assert frame["side"].to_list() == ["SELL", "SELL", "BUY"]
    assert frame["average_price"].to_list() == [62472.0, 62472.0, 62900.0]
    assert frame.unique().height == 3  # the month merge drops exact duplicates only


def test_identical_liquidations_survive_the_month_merge(tmp_path: Path) -> None:
    path = "/data/futures/cm/daily/liquidationSnapshot/BTCUSD_PERP/BTCUSD_PERP-liquidationSnapshot-2024-10-14.zip"
    dataset = "binance.cm.bulk.liquidation_snapshot"
    modified = "2024-10-15T00:00:00.000Z"
    target = BulkTarget(dataset, "cmLiquidationSnapshot", "BTCUSD_PERP", "2024-10", f"https://h{path}", 1, modified)
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    try:
        with _server({path: _zip("l.csv", LIQ)}) as client:
            done = download_month_group(
                [target], data_root=tmp_path, catalog=catalog, client=client, parse=parse_liquidation_csv, grid_ns=None
            )
        assert (done.downloaded, done.rows, done.failed) == (1, 3, [])
    finally:
        catalog.close()


def test_book_ticker_updates_become_one_row_per_minute_with_spread_in_bps() -> None:
    rows = [
        (1, 100.0, 2.0, 100.2, 4.0, T0_MS + 1_000),
        (3, 100.1, 1.0, 100.3, 1.0, T0_MS + 59_999),  # out of order in the file: sorted by time, then update id
        (2, 100.0, 1.0, 100.4, 2.0, T0_MS + 30_000),
        (4, 101.0, 1.0, 101.1, 1.0, T0_MS + 60_000),  # first update of the next minute
    ]
    text = TICKER_HEADER + "".join(f"{u},{b},{bq},{a},{aq},{t},{t + 6}\n" for u, b, bq, a, aq, t in rows)
    frame = parse_book_ticker_1m(text)
    assert frame["event_ns"].to_list() == [T0_MS * 10**6, (T0_MS + 60_000) * 10**6]
    first = frame.row(0, named=True)
    assert first["updates"] == 3
    assert first["mid_open"] == pytest.approx(100.1) and first["mid_close"] == pytest.approx(100.2)
    spreads = [0.2 / 100.1 * 1e4, 0.4 / 100.2 * 1e4, 0.2 / 100.2 * 1e4]
    assert first["spread_bps_mean"] == pytest.approx(sum(spreads) / 3)
    assert first["spread_bps_max"] == pytest.approx(spreads[1])
    assert first["spread_bps_last"] == pytest.approx(spreads[2])
    assert first["bid_qty_mean"] == pytest.approx(4 / 3) and first["ask_qty_mean"] == pytest.approx(7 / 3)
    assert frame.row(1, named=True)["updates"] == 1


def test_bvol_seconds_become_minute_candles() -> None:
    header = "calc_time,symbol,base_asset,quote_asset,index_value\n"
    values = [(5, 51.0), (1_000, 52.5), (59_000, 50.5), (61_000, 49.0)]
    text = header + "".join(f"{T0_MS + ms},BTCBVOLUSDT,BTCBVOL,USDT,{v}\n" for ms, v in values)
    frame = parse_bvol_1m(text)
    assert frame.rows() == [
        (T0_MS * 10**6, 51.0, 52.5, 50.5, 50.5, 3),
        ((T0_MS + 60_000) * 10**6, 49.0, 49.0, 49.0, 49.0, 1),
    ]


def test_eoh_rows_take_the_hour_they_name_and_read_empty_fields_as_null() -> None:
    header = (
        "date,hour,symbol,underlying,type,strike,open,high,low,close,volume_contracts,volume_usdt,best_bid_price,"
        "best_ask_price,best_bid_qty,best_ask_qty,best_buy_iv,best_sell_iv,mark_price,mark_iv,delta,gamma,vega,theta,"
        "openinterest_contracts,openinterest_usdt\n"
    )
    row = (
        "2023-10-23,05,BTC-231027-33000-C,BTCUSDT,C,231027-33000,75.0,100.0,65.0,90.0,29.71,29.71,80.0,90.0,8.71,"
        '16.48,"",0.629,84.9,0.6198,0.0925,0.00008,5.41,-39.08,44.79,0E-8\n'
    )
    frame = parse_eoh_csv(header + row)
    got = frame.row(0, named=True)
    assert got["event_ns"] == (1_698_019_200 + 5 * 3600) * 10**9  # 2023-10-23 05:00 UTC
    assert (got["symbol"], got["type"], got["strike"]) == ("BTC-231027-33000-C", "C", "231027-33000")
    assert got["best_buy_iv"] is None
    assert got["best_sell_iv"] == pytest.approx(0.629) and got["openinterest_usdt"] == 0.0


def test_market_kinds_take_the_listed_folders_they_name_btc_and_eth_first() -> None:
    kind = MARKET_KINDS["cmLiquidationSnapshot"]
    xml = (
        "<ListBucketResult><Prefix>data/futures/cm/daily/liquidationSnapshot/</Prefix>"
        + "".join(
            f"<CommonPrefixes><Prefix>data/futures/cm/daily/liquidationSnapshot/{s}/</Prefix></CommonPrefixes>"
            for s in ("ADAUSD_PERP", "ETHUSD_PERP", "BTCUSD_240329", "BTCUSD_PERP", "odd name", "ADAUSDT")
        )
        + "</ListBucketResult>"
    )
    prefixes = common_prefixes(xml)
    assert len(prefixes) == 6
    assert market_symbols(kind, prefixes) == ["BTCUSD_240329", "BTCUSD_PERP", "ETHUSD_PERP", "ADAUSD_PERP"]
    klines = MARKET_KINDS["cmKlines"]
    as_klines = [p.replace("liquidationSnapshot", "klines").replace("daily", "monthly") for p in prefixes]
    assert market_symbols(klines, as_klines) == ["BTCUSD_PERP", "ETHUSD_PERP", "ADAUSD_PERP"]
    assert klines.prefix("BTCUSD_PERP") == "data/futures/cm/monthly/klines/BTCUSD_PERP/1m/"
    delivery = MARKET_KINDS["umDeliveryKlines"]
    listed = [f"data/futures/um/monthly/klines/{s}/" for s in ("BTCUSDT_240329", "BTCUSDT_", "ETHUSDT_PERP")]
    assert market_symbols(delivery, listed) == ["BTCUSDT_240329"]
    assert delivery.prefix("BTCUSDT_240329").endswith("BTCUSDT_240329/1h/")


def test_there_is_no_usdt_margined_liquidation_kind() -> None:
    # data.binance.vision has no UM liquidationSnapshot files (checked 2026-12-03): no kind asks for them
    assert all("futures/um" not in k.folder for k in MARKET_KINDS.values() if "liquidation" in k.dataset_id)
    assert not any(k.dataset_id.startswith("binance.um.bulk.liquidation") for k in MARKET_KINDS.values())


def test_market_months_are_the_listed_finished_months_from_since() -> None:
    keys = [
        "x/BTCUSD_PERP-liquidationSnapshot-2024-09-30.zip",
        "x/BTCUSD_PERP-liquidationSnapshot-2024-10-01.zip",
        "x/BTCUSD_PERP-liquidationSnapshot-2024-10-14.zip",
    ]
    assert file_month(keys[0], daily=True) == "2024-09"
    assert file_month("x/BTCUSD_PERP-1m-2026-11.zip", daily=False) == "2026-11"
    assert market_months(keys, daily=True, before="2026-12", since=None) == {"2024-09", "2024-10"}
    assert market_months(keys, daily=True, before="2026-12", since="2024-10") == {"2024-10"}
    assert market_months(["x/BTCUSD_PERP-1m-2026-12.zip"], daily=False, before="2026-12", since=None) == set()
    assert market_months([], daily=True, before="2026-12", since=None) == set()
