"""tradepath3a (ADR-093): the paper process's readers of D0's mark 1m klines and funding settlements
(`paper.klines.MinuteStore`): files as D0 writes them, damaged files, duplicates, empty sources."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import polars as pl

from quant_research.d0.jobs import KLINE_COLUMNS
from quant_research.paper.feed import FeedWindow, LakeFeed
from quant_research.paper.klines import (
    FUNDING_SOURCE,
    MARK_SCHEMA,
    MARK_SOURCE,
    SETTLEMENT_SCHEMA,
    MinuteStore,
)

DAY = "2026-07-01"
T0 = 1_782_864_000_000_000_000  # 2026-07-01 00:00 UTC
M = 60 * 10**9
H = 60 * M


def _bar(open_ns: int, o: float, hi: float, lo: float, c: float) -> list[object]:
    ms = open_ns // 10**6
    return [ms, str(o), str(hi), str(lo), str(c), "0", ms + 59_999, "0", 60, "0", "0", "0"]


def _part(root: Path, source: str, name: str, records: list[dict[str, object]], *, day: str = DAY) -> Path:
    folder = root / source / "_parts" / day
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.jsonl.gz"
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write(json.dumps({"header": {"source": source}}) + "\n")
        for rec in records:
            fh.write(json.dumps(rec) + "\n")
    return path


def _marks(symbol: str, recv_ns: int, bars: list[list[object]]) -> dict[str, object]:
    payload = {"symbol": symbol, "interval": "1m", "columns": list(KLINE_COLUMNS), "rows": bars}
    return {"recv_ns": recv_ns, "payload": payload}


def _funding(symbol: str, recv_ns: int, rows: list[dict[str, object]]) -> dict[str, object]:
    return {"recv_ns": recv_ns, "payload": {"symbol": symbol, "rows": rows}}


def _row(symbol: str, t_ns: int, rate: str = "0.0001", mark: object = "100.5") -> dict[str, object]:
    return {"symbol": symbol, "fundingTime": t_ns // 10**6, "fundingRate": rate, "markPrice": mark, "rateType": "R"}


def test_mark_minutes_are_read_once_each_inside_the_window_and_by_now(tmp_path: Path) -> None:
    bars = [_bar(T0 + k * M, 100 + k, 101 + k, 99 + k, 100.5 + k) for k in range(5)]
    _part(tmp_path, MARK_SOURCE, "a", [_marks("AAAUSDT", T0 + 6 * M, bars), _marks("BBBUSDT", T0 + 6 * M, bars[:2])])
    # received again later with other values: the first receipt stays
    _part(tmp_path, MARK_SOURCE, "b", [_marks("AAAUSDT", T0 + 9 * M, [_bar(T0 + 2 * M, 1, 2, 0.5, 1)])])
    store = MinuteStore(tmp_path)
    got = store.mark_minutes(["AAAUSDT"], T0 + M, T0 + 3 * M, now_ns=T0 + H)
    assert got.schema == pl.Schema(MARK_SCHEMA)
    assert got["event_ns"].to_list() == [T0 + M, T0 + 2 * M, T0 + 3 * M]
    assert got["low"].to_list() == [100.0, 101.0, 102.0] and got["high"].to_list() == [102.0, 103.0, 104.0]
    assert got["open"].to_list() == [101.0, 102.0, 103.0]
    assert store.report().duplicates == 1 and store.report().unreadable == ()
    # nothing received after `now` is shown
    assert store.mark_minutes(["AAAUSDT"], T0, T0 + H, now_ns=T0 + 5 * M).height == 0
    both = store.mark_minutes(["AAAUSDT", "BBBUSDT"], T0, T0 + H, now_ns=T0 + H)
    assert both.group_by("symbol").len().sort("symbol")["len"].to_list() == [5, 2]
    # the traded klines are another source: never read as marks
    _part(tmp_path, "binance.klines_1m", "c", [_marks("AAAUSDT", T0 + 6 * M, [_bar(T0 + 30 * M, 5, 6, 4, 5)])])
    assert store.mark_minutes(["AAAUSDT"], T0, T0 + H, now_ns=T0 + H).height == 5


def test_a_damaged_mark_file_and_rows_that_are_no_bar_are_named_and_skipped(tmp_path: Path) -> None:
    good = [_bar(T0, 100, 101, 99, 100)]
    bad_rows: list[list[object]] = [
        _bar(T0 + M + 1_000_000, 1, 2, 0.5, 1),  # not on a minute
        [T0 // 10**6 + 120_000, "x", "2", "1", "1", "0", 0, "0", 60, "0", "0", "0"],  # no number
        _bar(T0 + 20 * M, 1, 2, 0.5, 1),  # had not closed when it was received
    ]
    _part(tmp_path, MARK_SOURCE, "a", [_marks("AAAUSDT", T0 + 6 * M, good + bad_rows), {"recv_ns": T0, "payload": 1}])
    broken = tmp_path / MARK_SOURCE / "_parts" / DAY / "z.jsonl.gz"
    broken.write_bytes(b"not gzip")
    store = MinuteStore(tmp_path)
    got = store.mark_minutes(["AAAUSDT"], T0, T0 + H, now_ns=T0 + H)
    assert got["event_ns"].to_list() == [T0]
    report = store.report()
    assert report.unreadable == ("z.jsonl.gz",) and report.dropped == 4


def test_without_the_sources_both_readers_are_empty_frames(tmp_path: Path) -> None:
    store = MinuteStore(tmp_path)
    marks = store.mark_minutes(["AAAUSDT"], T0, T0 + H, now_ns=T0 + H)
    funding = store.settlements(["AAAUSDT"], T0, T0 + H, now_ns=T0 + H)
    assert marks.height == 0 and marks.schema == pl.Schema(MARK_SCHEMA)
    assert funding.height == 0 and funding.schema == pl.Schema(SETTLEMENT_SCHEMA)
    assert store.report().unreadable == ()


def test_settlements_are_read_once_each_with_the_exchanges_time(tmp_path: Path) -> None:
    late = T0 + 8 * H + 1_000_000  # a millisecond past the hour, as the exchange gives it
    _part(
        tmp_path,
        FUNDING_SOURCE,
        "a",
        [
            _funding("AAAUSDT", T0 + 9 * H, [_row("AAAUSDT", T0), _row("AAAUSDT", late, "-0.0002", "101.25")]),
            _funding("BBBUSDT", T0 + 9 * H, [_row("BBBUSDT", T0, "0.0003", "")]),  # no mark price in the record
        ],
    )
    # the same settlement stored again by a later run (a crash between the write and the cursor)
    _part(tmp_path, FUNDING_SOURCE, "b", [_funding("AAAUSDT", T0 + 10 * H, [_row("AAAUSDT", late, "0.9", "1")])])
    store = MinuteStore(tmp_path)
    got = store.settlements(["AAAUSDT", "BBBUSDT"], T0, T0 + 12 * H, now_ns=T0 + 12 * H)
    assert got.schema == pl.Schema(SETTLEMENT_SCHEMA)
    assert got.select("symbol", "event_ns", "rate", "mark_price").rows() == [
        ("AAAUSDT", T0, 0.0001, 100.5),
        ("AAAUSDT", late, -0.0002, 101.25),
        ("BBBUSDT", T0, 0.0003, None),
    ]
    assert store.report().duplicates == 1
    assert store.settlements(["AAAUSDT"], T0 + 1, T0 + 12 * H, now_ns=T0 + 12 * H)["event_ns"].to_list() == [late]
    assert store.settlements(["AAAUSDT"], T0, T0 + 12 * H, now_ns=T0 + H).height == 0  # not received yet


def test_settlement_rows_that_are_no_settlement_are_dropped_and_counted(tmp_path: Path) -> None:
    rows: list[dict[str, object]] = [
        _row("AAAUSDT", T0),
        _row("BBBUSDT", T0),  # another symbol's row inside this symbol's record
        {"symbol": "AAAUSDT", "fundingTime": "x", "fundingRate": "0.1"},
        {"symbol": "AAAUSDT", "fundingTime": (T0 + 8 * H) // 10**6, "fundingRate": "nan"},
        {"symbol": "AAAUSDT", "fundingTime": (T0 + 16 * H) // 10**6, "fundingRate": "0.0001", "markPrice": "-1"},
    ]
    _part(tmp_path, FUNDING_SOURCE, "a", [_funding("AAAUSDT", T0 + 20 * H, rows), {"recv_ns": T0, "payload": []}])
    store = MinuteStore(tmp_path)
    got = store.settlements(["AAAUSDT", "BBBUSDT"], T0, T0 + 24 * H, now_ns=T0 + 24 * H)
    # a mark price that is no positive number reads as missing: the settlement itself stays
    assert got.select("symbol", "event_ns", "mark_price").rows() == [
        ("AAAUSDT", T0, 100.5),
        ("AAAUSDT", T0 + 16 * H, None),
    ]
    assert store.report().dropped == 4


def test_a_file_is_parsed_once_and_files_before_the_window_are_not_opened(tmp_path: Path) -> None:
    _part(tmp_path, MARK_SOURCE, "a", [_marks("AAAUSDT", T0 + 6 * M, [_bar(T0, 100, 101, 99, 100)])])
    _part(tmp_path, MARK_SOURCE, "old", [_marks("AAAUSDT", T0 - H, [_bar(T0 - 2 * H, 1, 2, 0.5, 1)])], day="2026-06-30")
    store = MinuteStore(tmp_path)
    for _ in range(3):
        assert store.mark_minutes(["AAAUSDT"], T0, T0 + H, now_ns=T0 + H).height == 1
    assert store.files_parsed == 1


def test_the_lake_feed_reads_marks_and_settlements_from_d0(tmp_path: Path) -> None:
    d0 = tmp_path / "d0"
    _part(d0, MARK_SOURCE, "a", [_marks("AAAUSDT", T0 + 6 * M, [_bar(T0, 100, 101, 99, 100)])])
    _part(d0, FUNDING_SOURCE, "a", [_funding("AAAUSDT", T0 + 6 * M, [_row("AAAUSDT", T0)])])
    feed = LakeFeed(tmp_path)
    window = FeedWindow(T0, T0 + H)
    assert feed.mark_minutes(["AAAUSDT"], window)["low"].to_list() == [99.0]
    assert feed.settlements(["AAAUSDT"], window)["rate"].to_list() == [0.0001]
    assert feed.settlements(["AAAUSDT"], FeedWindow(T0, T0 + M)).height == 0  # received after this window's end
