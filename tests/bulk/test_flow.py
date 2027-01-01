"""v2.2 B4 tier T5: aggTrades -> 1m taker-flow aggregates (raw trades are not stored), no network."""

from __future__ import annotations

import gzip
import hashlib
import io
import zipfile
import zlib
from pathlib import Path

import httpx
import polars as pl
import pytest

from quant_research.bulk.download import BulkTarget
from quant_research.bulk.flow import (
    AGG_FLOW_DATASET,
    LARGE_QUOTE,
    aggregate_minutes,
    bybit_flow_from_gzip,
    bybit_flow_from_stream,
    download_flow_month,
    fetch_verified_to_file,
    flow_from_zip,
    parse_agg_chunk,
    parse_bybit_chunk,
)
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.data.lake import load_dataset

M = 60 * 10**9
T0_MS = 1_735_689_600_000  # 2025-01-01T00:00Z
HEADER = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker\n"


def _rows(ms_unit: int = 1) -> str:
    """Two minutes: minute 0 has a taker buy 2 @ 100 and a taker sell 1 @ 101 and a large taker buy;
    minute 1 has one taker sell 3 @ 99."""
    rows = [
        (1, 100.0, 2.0, T0_MS + 1_000, "false"),
        (2, 101.0, 1.0, T0_MS + 30_000, "true"),
        (3, 50_000.0, 3.0, T0_MS + 59_999, "False"),  # quote 150k >= LARGE_QUOTE
        (4, 99.0, 3.0, T0_MS + 60_000, "true"),
    ]
    return "".join(f"{i},{p},{q},{i * 10},{i * 10 + 1},{t * ms_unit},{b}\n" for i, p, q, t, b in rows)


def _zip(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("BTCUSDT-aggTrades-2025-01.csv", text)
    return buf.getvalue()


def test_parse_reads_files_with_and_without_a_header_and_ms_or_us_times() -> None:
    plain = parse_agg_chunk(_rows().encode())
    assert plain.height == 4 and plain["ts_ns"][0] == (T0_MS + 1_000) * 10**6
    assert parse_agg_chunk((HEADER + _rows()).encode()).equals(plain)
    assert parse_agg_chunk(_rows(ms_unit=1_000).encode()).equals(plain)  # microsecond stamps
    assert plain["taker_buy"].to_list() == [True, False, True, False]  # is_buyer_maker true = taker sell
    with pytest.raises(ValueError, match="columns"):
        parse_agg_chunk(b"1,2,3\n")


def test_minutes_carry_taker_buy_and_sell_volume_counts_and_large_trades() -> None:
    m = aggregate_minutes(parse_agg_chunk(_rows().encode()))
    first, second = m.row(0, named=True), m.row(1, named=True)
    assert first["event_ns"] == T0_MS * 10**6 and second["event_ns"] == T0_MS * 10**6 + M
    assert (first["buy_qty"], first["sell_qty"], first["trades"]) == (5.0, 1.0, 3)
    assert first["buy_quote"] == pytest.approx(200.0 + 150_000.0) and first["sell_quote"] == pytest.approx(101.0)
    assert first["large_buy_quote"] == pytest.approx(150_000.0) and first["large_sell_quote"] == 0.0
    assert (second["sell_qty"], second["buy_qty"], second["trades"]) == (3.0, 0.0, 1)
    assert LARGE_QUOTE == 100_000.0


def test_streaming_a_zip_in_tiny_chunks_gives_the_same_minutes(tmp_path: Path) -> None:
    path = tmp_path / "a.zip"
    path.write_bytes(_zip(HEADER + _rows()))
    whole = aggregate_minutes(parse_agg_chunk((HEADER + _rows()).encode()))
    for chunk in (7, 33, 1 << 20):  # lines and minutes split across chunks
        assert flow_from_zip(path, chunk_bytes=chunk).equals(whole)


def _client(files: dict[str, bytes], *, bad_checksum: bool = False) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith(".CHECKSUM"):
            body = files[path.removesuffix(".CHECKSUM")]
            digest = "0" * 64 if bad_checksum else hashlib.sha256(body).hexdigest()
            return httpx.Response(200, text=f"{digest}  x.zip\n")
        return httpx.Response(200, content=files[path])

    return httpx.Client(transport=httpx.MockTransport(handler))


PATH = "/data/futures/um/monthly/aggTrades/BTCUSDT/BTCUSDT-aggTrades-2025-01.zip"


def test_fetch_streams_to_a_file_and_refuses_a_checksum_mismatch(tmp_path: Path) -> None:
    blob = _zip(_rows())
    with _client({PATH: blob}) as client:
        digest, size = fetch_verified_to_file(client, f"https://h{PATH}", tmp_path / "ok.zip")
    assert (tmp_path / "ok.zip").read_bytes() == blob and size == len(blob)
    assert digest == hashlib.sha256(blob).hexdigest()
    with _client({PATH: blob}, bad_checksum=True) as client, pytest.raises(ValueError, match="checksum"):
        fetch_verified_to_file(client, f"https://h{PATH}", tmp_path / "bad.zip")
    assert not list(tmp_path.glob("bad.zip*"))  # nothing left behind


def test_a_month_becomes_one_aggregated_lake_file_recorded_once_without_the_raw_zip(tmp_path: Path) -> None:
    data = tmp_path / "data"
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    target = BulkTarget(AGG_FLOW_DATASET, "aggTrades", "BTCUSDT", "2025-01", f"https://h{PATH}", 1, "2025-02-01T00:00Z")
    try:
        assert catalog.seal(AGG_FLOW_DATASET).epoch == 2  # sealed like every bulk dataset (ADR-040)
        with _client({PATH: _zip(HEADER + _rows())}) as client:
            done = download_flow_month(target, data_root=data, catalog=catalog, client=client, work_dir=tmp_path / "w")
            again = download_flow_month(target, data_root=data, catalog=catalog, client=client, work_dir=tmp_path / "w")
        assert (done.downloaded, done.rows, again.downloaded, again.already_have) == (1, 2, 0, 1)
        lake = load_dataset(data, AGG_FLOW_DATASET)
        assert lake.height == 2 and set(lake["symbol"].to_list()) == {"BTCUSDT"}
        assert not list((tmp_path / "w").glob("*"))  # the raw zip is deleted after aggregation
        rows = catalog.conn.execute("select rows_written from bulk_file where dataset_id = ?", (AGG_FLOW_DATASET,))
        assert [r[0] for r in rows] == [2]
    finally:
        catalog.close()


def test_a_paused_gate_downloads_nothing(tmp_path: Path) -> None:
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    target = BulkTarget(AGG_FLOW_DATASET, "aggTrades", "BTCUSDT", "2025-01", f"https://h{PATH}", 1, "L")
    try:
        with _client({PATH: _zip(_rows())}) as client:
            done = download_flow_month(
                target,
                data_root=tmp_path / "data",
                catalog=catalog,
                client=client,
                work_dir=tmp_path / "w",
                heavy_allowed=lambda: (False, "hot"),
            )
        assert done.paused_reason == "hot" and done.downloaded == 0
        assert pl.DataFrame(catalog.conn.execute("select * from bulk_file").fetchall()).height == 0
    finally:
        catalog.close()


def test_crlf_a_missing_final_newline_and_blank_lines_parse_to_the_same_minutes(tmp_path: Path) -> None:
    """B4 review 3: a blank line became an all-null row that passed the width check and wrote a minute with
    event_ns None and one trade."""
    whole = aggregate_minutes(parse_agg_chunk(_rows().encode()))
    variants = {
        "crlf": (HEADER + _rows()).replace("\n", "\r\n"),
        "no_final_newline": _rows().rstrip("\n"),
        "blank_lines": _rows().replace("\n", "\n\n", 1) + "\n\n",
    }
    for name, text in variants.items():
        path = tmp_path / f"{name}.zip"
        path.write_bytes(_zip(text))
        for chunk in (5, 1 << 20):
            got = flow_from_zip(path, chunk_bytes=chunk)
            assert got.equals(whole), (name, chunk)
    with pytest.raises(ValueError, match="missing"):
        parse_agg_chunk(b"1,100.0,1.0,1,1,,true\n")  # a row without a time is an error, not a minute


def test_milliseconds_and_microseconds_are_told_apart_per_row() -> None:
    """B4 review 4: the unit was decided by the chunk's largest stamp, so ms rows next to us rows became 1970."""
    mixed = "1,100.0,1.0,1,1,1735689601000,false\n2,100.0,1.0,2,2,1735689602000000,true\n"
    assert parse_agg_chunk(mixed.encode())["ts_ns"].to_list() == [1735689601000 * 10**6, 1735689602000000 * 10**3]


def test_an_empty_zip_or_checksum_fails_the_month_without_recording_anything(tmp_path: Path) -> None:
    """B4 review 5: IndexError from an empty zip / empty .CHECKSUM escaped the handled errors and crashed the
    tool; a bad checksum must also record nothing and leave no file behind."""
    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w"):
        pass
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    work = tmp_path / "w"
    work.mkdir()
    (work / "old.zip.123.abc.part").write_bytes(b"x" * 10)  # left by a killed run (review 6)
    target = BulkTarget(AGG_FLOW_DATASET, "aggTrades", "BTCUSDT", "2025-01", f"https://h{PATH}", 1, "L")
    try:
        for files, bad in (({PATH: empty.getvalue()}, False), ({PATH: _zip(_rows())}, True)):
            with _client(files, bad_checksum=bad) as client:
                done = download_flow_month(
                    target, data_root=tmp_path / "d", catalog=catalog, client=client, work_dir=work
                )
            assert done.downloaded == 0 and len(done.failed) == 1
        assert catalog.conn.execute("select count(*) from bulk_file").fetchone()[0] == 0
        assert not list(work.glob("*"))  # no zip, no partial download, the stale .part cleaned
    finally:
        catalog.close()

    def blank_checksum(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="")

    with httpx.Client(transport=httpx.MockTransport(blank_checksum)) as client, pytest.raises(ValueError):
        fetch_verified_to_file(client, f"https://h{PATH}", tmp_path / "x.zip")


# --- data expansion 1: Bybit public trade files (format read on 2026-12-03) ----------------------------------

BYBIT_HEADER = "timestamp,symbol,side,size,price,tickDirection,trdMatchID,grossValue,homeNotional,foreignNotional\n"


def _bybit_rows(trades: list[tuple[float, str, float, float]]) -> str:
    return "".join(
        f"{t},BTCUSDT,{side},{size},{price},PlusTick,id-{i},1.0,{size},{size * price}\n"
        for i, (t, side, size, price) in enumerate(trades)
    )


def test_bybit_rows_newest_first_aggregate_to_minutes_and_keep_the_totals() -> None:
    minute = 1_585_180_680  # 2020-03-26 00:00 UTC is not needed: any minute boundary
    trades = [
        (minute + 119.5, "Sell", 0.5, 6700.0),  # next minute, newest first as in the files
        (minute + 59.9999, "Buy", 20.0, 6699.0),  # large: 133,980 USDT >= LARGE_QUOTE
        (minute + 0.0647, "Buy", 0.042, 6698.5),
        (minute + 0.02, "Sell", 0.072, 6698.0),
    ]
    flow = bybit_flow_from_gzip(gzip.compress((BYBIT_HEADER + _bybit_rows(trades)).encode()), chunk_bytes=64)
    assert flow["event_ns"].to_list() == [minute * 10**9, (minute + 60) * 10**9]
    first = flow.row(0, named=True)
    assert first["trades"] == 3
    assert first["buy_qty"] == pytest.approx(20.042) and first["sell_qty"] == pytest.approx(0.072)
    assert first["large_buy_quote"] == pytest.approx(20.0 * 6699.0) and LARGE_QUOTE <= 20.0 * 6699.0
    raw_quote = sum(size * price for _, _, size, price in trades)
    flow_quote = sum(flow["buy_quote"].to_list()) + sum(flow["sell_quote"].to_list())
    assert flow_quote == pytest.approx(raw_quote)
    assert int(flow["trades"].sum()) == len(trades)


def test_bybit_chunks_split_inside_a_line_lose_nothing() -> None:
    base = 1_700_000_000
    trades = [(base + i * 7.3, "Buy" if i % 3 else "Sell", 0.01 * (i + 1), 30_000.0 + i) for i in range(50)]
    blob = gzip.compress((BYBIT_HEADER + _bybit_rows(trades)).encode())
    whole, chunked = bybit_flow_from_gzip(blob), bybit_flow_from_gzip(blob, chunk_bytes=97)
    assert whole["event_ns"].to_list() == chunked["event_ns"].to_list()
    assert whole["trades"].to_list() == chunked["trades"].to_list()
    for column in ("buy_qty", "sell_qty", "buy_quote", "sell_quote"):  # sums in another order: last-bit differences
        assert whole[column].to_list() == pytest.approx(chunked[column].to_list())
    assert int(whole["trades"].sum()) == 50


def _whole_file_reference(blob: bytes, *, chunk_bytes: int) -> pl.DataFrame:
    """The reader before the stream (bulkport, 2027-01-01), kept as the reference: the whole file held, GzipFile."""
    parts: list[pl.DataFrame] = []
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as member:
        rest = b""
        while block := member.read(chunk_bytes):
            data = rest + block
            cut = data.rfind(b"\n")
            if cut < 0:
                rest = data
                continue
            rest = data[cut + 1 :]
            parts.append(aggregate_minutes(parse_bybit_chunk(data[: cut + 1])))
        if rest.strip():
            parts.append(aggregate_minutes(parse_bybit_chunk(rest)))
    combined = pl.concat(parts, how="vertical")
    return combined.group_by("event_ns").agg(pl.exclude("event_ns").sum()).sort("event_ns")


@pytest.mark.parametrize("piece", [1, 7, 64, 10_000])
def test_a_bybit_file_arriving_in_pieces_gives_the_frame_of_the_whole_file(piece: int) -> None:
    base = 1_700_000_000
    trades = [(base + i * 7.3, "Buy" if i % 3 else "Sell", 0.01 * (i + 1), 30_000.0 + i) for i in range(200)]
    blob = gzip.compress((BYBIT_HEADER + _bybit_rows(trades)).encode())
    pieces = [blob[i : i + piece] for i in range(0, len(blob), piece)]
    for chunk_bytes in (97, 4096, 1 << 20):  # the same blocks as the old reader cut: equal to the last bit
        reference = _whole_file_reference(blob, chunk_bytes=chunk_bytes)
        assert bybit_flow_from_stream(iter(pieces), chunk_bytes=chunk_bytes).equals(reference)
        assert bybit_flow_from_gzip(blob, chunk_bytes=chunk_bytes).equals(reference)
    assert int(bybit_flow_from_stream(iter(pieces))["trades"].sum()) == 200


def test_a_bybit_stream_reads_every_gzip_member_and_no_bytes_are_no_minutes() -> None:
    base = 1_700_000_000
    first = [(base + i * 1.0, "Buy", 0.5, 30_000.0) for i in range(5)]
    second = [(base + 600.0 + i, "Sell", 0.25, 30_001.0) for i in range(7)]
    blob = gzip.compress((BYBIT_HEADER + _bybit_rows(first)).encode()) + gzip.compress(_bybit_rows(second).encode())
    flow = bybit_flow_from_stream(iter([blob[:30], blob[30:]]))
    assert int(flow["trades"].sum()) == 12
    assert bybit_flow_from_stream(iter([])).is_empty() and bybit_flow_from_stream(iter([b""])).is_empty()
    padded = blob + bytes(512)  # zero padding after the last member: skipped, as the old reader did
    reference = _whole_file_reference(padded, chunk_bytes=4096)
    assert bybit_flow_from_stream(iter([padded]), chunk_bytes=4096).equals(reference)
    assert bybit_flow_from_stream(iter([blob, bytes(300), bytes(212)]), chunk_bytes=4096).equals(reference)


def test_a_bybit_stream_that_ends_inside_the_file_or_is_not_gzip_is_refused() -> None:
    blob = gzip.compress((BYBIT_HEADER + _bybit_rows([(1_700_000_000.0, "Buy", 1.0, 1.0)] * 50)).encode())
    with pytest.raises(ValueError, match="ended inside"):
        bybit_flow_from_stream(iter([blob[: len(blob) // 2]]))
    with pytest.raises((ValueError, zlib.error)):
        bybit_flow_from_stream(iter([b"not gzip at all"]))
    for zeros_first in ([bytes(64)], [bytes(10) + blob], [bytes(10), blob]):  # never "a day without trades"
        with pytest.raises(zlib.error):
            bybit_flow_from_stream(iter(zeros_first))


def test_bybit_files_with_the_rpi_column_give_the_same_minutes() -> None:
    """From 2025-04 the files carry an eleventh column, RPI (seen in the headers on 2027-01-01): every row is still a
    trade, and the four fields the flow reads are where they were."""
    base = 1_700_000_000
    trades = [(base + i * 7.3, "Buy" if i % 3 else "Sell", 0.01 * (i + 1), 30_000.0 + i) for i in range(60)]
    old = BYBIT_HEADER + _bybit_rows(trades)
    new = BYBIT_HEADER.rstrip("\n") + ",RPI\n" + "".join(line + ",0\n" for line in _bybit_rows(trades).splitlines())
    with_rpi = bybit_flow_from_gzip(gzip.compress(new.encode()))  # one block each: the same order of sums
    assert with_rpi.equals(bybit_flow_from_gzip(gzip.compress(old.encode())))
    assert int(bybit_flow_from_gzip(gzip.compress(new.encode()), chunk_bytes=97)["trades"].sum()) == 60
    assert int(with_rpi["trades"].sum()) == 60


def test_a_bybit_header_or_width_the_parser_does_not_know_is_refused() -> None:
    row = _bybit_rows([(1.0, "Buy", 1.0, 1.0)])
    with pytest.raises(ValueError, match="header"):
        parse_bybit_chunk((BYBIT_HEADER.replace("size,price", "price,size") + row).encode())
    with pytest.raises(ValueError, match="header"):
        parse_bybit_chunk((BYBIT_HEADER.rstrip("\n") + ",RPI,extra\n" + row).encode())
    with pytest.raises(ValueError, match="columns"):
        parse_bybit_chunk((row.rstrip("\n") + ",0,0\n").encode())
    with pytest.raises(pl.exceptions.ComputeError):  # wider rows after narrower ones are never cut to fit
        parse_bybit_chunk((row + row.rstrip("\n") + ",0\n").encode())
    crlf = BYBIT_HEADER.rstrip("\n") + ",RPI\r\n" + row.rstrip("\n") + ",0\r\n"
    assert parse_bybit_chunk(crlf.encode()).height == 1


def test_bybit_rows_with_an_unknown_side_or_wrong_width_are_refused() -> None:
    with pytest.raises(ValueError, match="neither Buy nor Sell"):
        parse_bybit_chunk(_bybit_rows([(1.0, "Long", 1.0, 1.0)]).encode())
    with pytest.raises(ValueError, match="columns"):
        parse_bybit_chunk(b"1.0,BTCUSDT,Buy,1.0\n")
    assert parse_bybit_chunk(BYBIT_HEADER.encode()).is_empty()
