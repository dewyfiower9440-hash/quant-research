"""The paper reader of D0's traded 1m klines (tradepath2b): hourly bars from daily files and parts."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import polars as pl
import pytest

from quant_research.d0 import jobs, store
from quant_research.paper import klines
from quant_research.paper.klines import (
    AVAILABLE_LAG_NS,
    BACKFILL_SOURCE,
    FORWARD_SOURCE,
    KLINE_COLUMNS,
    KlineStore,
)

MINUTE_MS = 60_000
MINUTE_NS = 60 * 10**9
HOUR_NS = 60 * MINUTE_NS
DAY_NS = 24 * HOUR_NS
T0_NS = 1_798_416_000 * 10**9  # 2026-12-28 00:00 UTC, on an hour
FAR = T0_NS + 400 * DAY_NS


def _row(open_ms: int, close: float, *, quote_volume: float = 100.0) -> list[object]:
    """One bar as the endpoint returns it: numbers as strings, times as integers."""
    return [
        open_ms,
        f"{close - 1:.4f}",
        f"{close + 2:.4f}",
        f"{close - 3:.4f}",
        f"{close:.4f}",
        "10.5",
        open_ms + MINUTE_MS - 1,
        f"{quote_volume:.2f}",
        7,
        "4.0",
        f"{quote_volume / 4:.2f}",
        "0",
    ]


def _record(symbol: str, rows: list[list[object]], *, recv_ns: int, columns: tuple[str, ...] = KLINE_COLUMNS):
    payload = {"symbol": symbol, "interval": "1m", "columns": list(columns), "rows": rows}
    return store.Record(recv_ns, 1.0, False, None, payload)  # type: ignore[arg-type]


def _minutes(first_ns: int, n: int, *, base: float = 100.0) -> list[list[object]]:
    return [_row((first_ns + k * MINUTE_NS) // 10**6, base + k) for k in range(n)]


def _part(root: Path, source: str, records: list[store.Record], *, now_ns: int) -> Path:
    path = store.write_part(root, source, "test", records, now_ns=now_ns)
    assert path is not None
    return path


def test_sources_and_columns_are_d0s() -> None:
    assert (FORWARD_SOURCE, BACKFILL_SOURCE) == (jobs.KLINE_SOURCE, jobs.KLINE_BACKFILL_SOURCE)
    assert KLINE_COLUMNS == jobs.KLINE_COLUMNS


def test_hours_aggregates_string_values_into_hourly_bars(tmp_path: Path) -> None:
    rows = _minutes(T0_NS, 120)
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", rows, recv_ns=T0_NS + 3 * HOUR_NS)], now_ns=T0_NS + 3 * HOUR_NS)
    ks = KlineStore(tmp_path)

    out = ks.hours(["BTCUSDT"], T0_NS, T0_NS + 2 * HOUR_NS - 1, now_ns=FAR)

    assert out["event_ns"].to_list() == [T0_NS, T0_NS + HOUR_NS]
    first = out.row(0, named=True)
    assert first["open"] == pytest.approx(99.0)  # the first minute's open
    assert first["close"] == pytest.approx(159.0)  # the last minute's close
    assert first["high"] == pytest.approx(161.0)
    assert first["low"] == pytest.approx(97.0)
    assert first["volume"] == pytest.approx(60 * 10.5)
    assert first["quote_volume"] == pytest.approx(6000.0)
    assert first["taker_buy_quote_volume"] == pytest.approx(1500.0)
    assert first["minutes"] == 60
    assert first["available_ns"] == T0_NS + 59 * MINUTE_NS + AVAILABLE_LAG_NS  # the last minute's open + 2 min
    assert out.schema["open"] == pl.Float64
    assert (ks.dropped, ks.duplicates) == (0, 0)


def test_hours_reads_daily_files_with_several_headers_and_live_parts(tmp_path: Path) -> None:
    day0 = T0_NS + 2 * HOUR_NS
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=day0)], now_ns=day0)
    _part(
        tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS + HOUR_NS, 60), recv_ns=day0 + 1)], now_ns=day0 + 1
    )
    assert store.compact_day(tmp_path, FORWARD_SOURCE, store.utc_day(day0)) == 2
    daily = tmp_path / FORWARD_SOURCE / f"{store.utc_day(day0)}.jsonl.gz"
    with gzip.open(daily, "rt", encoding="utf-8") as fh:
        assert sum(1 for line in fh if line.startswith('{"header"')) == 2
    live = T0_NS + DAY_NS + 2 * HOUR_NS
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS + DAY_NS, 60), recv_ns=live)], now_ns=live)

    out = KlineStore(tmp_path).hours(["BTCUSDT"], T0_NS, T0_NS + 2 * DAY_NS, now_ns=FAR)

    assert out["event_ns"].to_list() == [T0_NS, T0_NS + HOUR_NS, T0_NS + DAY_NS]
    assert out["minutes"].to_list() == [60, 60, 60]


def test_hours_counts_a_bar_stored_twice_once(tmp_path: Path) -> None:
    """A cursor is saved after its part: a killed run leaves the same bars in two parts."""
    at = T0_NS + 2 * HOUR_NS
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=at)], now_ns=at)
    _part(
        tmp_path,
        FORWARD_SOURCE,
        [_record("BTCUSDT", _minutes(T0_NS + 30 * MINUTE_NS, 60), recv_ns=at + 1)],
        now_ns=at + 1,
    )
    ks = KlineStore(tmp_path)

    out = ks.hours(["BTCUSDT"], T0_NS, T0_NS + 2 * HOUR_NS, now_ns=FAR)

    assert out["minutes"].to_list() == [60, 30]
    assert out["quote_volume"].to_list() == pytest.approx([6000.0, 3000.0])
    assert ks.duplicates == 30


def test_hours_joins_the_backfill_and_the_forward_source_inside_one_hour(tmp_path: Path) -> None:
    at = T0_NS + 5 * DAY_NS
    _part(tmp_path, BACKFILL_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 20), recv_ns=at)], now_ns=at)
    _part(
        tmp_path,
        FORWARD_SOURCE,
        [_record("BTCUSDT", _minutes(T0_NS + 20 * MINUTE_NS, 40), recv_ns=T0_NS + HOUR_NS)],
        now_ns=T0_NS + HOUR_NS,
    )
    ks = KlineStore(tmp_path)

    out = ks.hours(["BTCUSDT"], T0_NS, T0_NS + HOUR_NS - 1, now_ns=FAR)

    row = out.row(0, named=True)
    assert (row["minutes"], row["open"], row["close"]) == (60, pytest.approx(99.0), pytest.approx(139.0))
    assert row["available_ns"] == T0_NS + 59 * MINUTE_NS + AVAILABLE_LAG_NS  # modelled, not the backfill's receipt
    assert ks.duplicates == 0


def test_hours_reads_old_bars_from_a_backfill_part_written_today(tmp_path: Path) -> None:
    old = T0_NS - 100 * DAY_NS
    _part(tmp_path, BACKFILL_SOURCE, [_record("ETHUSDT", _minutes(old, 60), recv_ns=T0_NS)], now_ns=T0_NS)

    out = KlineStore(tmp_path).hours(["ETHUSDT"], old, old + HOUR_NS, now_ns=FAR)

    assert out["event_ns"].to_list() == [old]


def test_hours_leaves_out_what_was_not_received_yet_and_other_symbols(tmp_path: Path) -> None:
    at = T0_NS + 2 * HOUR_NS
    _part(
        tmp_path,
        FORWARD_SOURCE,
        [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=at), _record("XRPUSDT", _minutes(T0_NS, 60), recv_ns=at)],
        now_ns=at,
    )
    ks = KlineStore(tmp_path)

    assert ks.hours(["BTCUSDT"], T0_NS, T0_NS + HOUR_NS, now_ns=at - 1).height == 0
    assert ks.hours(["BTCUSDT"], T0_NS, T0_NS + HOUR_NS, now_ns=at)["symbol"].to_list() == ["BTCUSDT"]
    assert ks.hours(["BTCUSDT"], T0_NS + HOUR_NS, T0_NS + 2 * HOUR_NS, now_ns=FAR).height == 0  # outside the window


def test_hours_drops_and_counts_records_it_cannot_read(tmp_path: Path) -> None:
    at = T0_NS + 2 * HOUR_NS
    good = _minutes(T0_NS, 3)
    forming = _row(at // 10**6, 50.0)  # not closed when it was received
    off_minute = _row(T0_NS // 10**6 + 1, 50.0)
    not_a_number = _row((T0_NS + 5 * MINUTE_NS) // 10**6, 50.0)
    not_a_number[4] = "abc"
    infinite = _row((T0_NS + 6 * MINUTE_NS) // 10**6, 50.0)
    infinite[7] = "inf"
    short = [T0_NS // 10**6, "1", "2"]
    records = [
        _record("BTCUSDT", [*good, forming, off_minute, not_a_number, infinite, short, "x"], recv_ns=at),  # type: ignore[list-item]
        _record("BTCUSDT", _minutes(T0_NS + 10 * MINUTE_NS, 2), recv_ns=at, columns=KLINE_COLUMNS[::-1]),
        store.Record(at, 1.0, False, None, {"symbol": 7, "rows": []}),
        store.Record(at, 1.0, False, None, "text"),
    ]
    _part(tmp_path, FORWARD_SOURCE, records, now_ns=at)
    ks = KlineStore(tmp_path)

    out = ks.hours(["BTCUSDT"], T0_NS, at, now_ns=FAR)

    assert out["minutes"].to_list() == [3]
    assert ks.dropped == 6 + 1 + 1 + 1  # six rows, the record with other columns, two unreadable records


def test_hours_caches_a_file_until_its_size_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    at = T0_NS + 2 * HOUR_NS
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=at)], now_ns=at)
    ks = KlineStore(tmp_path)
    first = ks.hours(["BTCUSDT"], T0_NS, at, now_ns=FAR)
    assert ks.files_parsed == 1

    again = ks.hours(["BTCUSDT"], T0_NS, at, now_ns=FAR)
    assert ks.files_parsed == 1 and again.equals(first)

    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS + HOUR_NS, 60), recv_ns=at + 5)], now_ns=at + 5)
    more = ks.hours(["BTCUSDT"], T0_NS, at, now_ns=FAR)
    assert ks.files_parsed == 2 and more.height == 2


def test_hours_survives_a_part_compacted_while_it_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    at = T0_NS + 2 * HOUR_NS
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=at)], now_ns=at)
    ks = KlineStore(tmp_path)
    real = ks.list_files
    calls = {"n": 0}

    def listing(first_ns: int) -> list[Path]:
        files = real(first_ns)
        calls["n"] += 1
        if calls["n"] == 1:  # the 1d job compacts the day between the listing and the read
            store.compact_day(tmp_path, FORWARD_SOURCE, store.utc_day(at))
        return files

    monkeypatch.setattr(ks, "list_files", listing)

    out = ks.hours(["BTCUSDT"], T0_NS, at, now_ns=FAR)

    assert out["minutes"].to_list() == [60] and calls["n"] == 2


def test_hours_skips_a_truncated_file_and_says_so(tmp_path: Path) -> None:
    at = T0_NS + 2 * HOUR_NS
    good = _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=at)], now_ns=at)
    bad = good.with_name("1-1.jsonl.gz")
    bad.write_bytes(good.read_bytes()[:40])
    ks = KlineStore(tmp_path)

    out = ks.hours(["BTCUSDT"], T0_NS, at, now_ns=FAR)

    assert out["minutes"].to_list() == [60]
    assert ks.unreadable == [bad.name]


def test_hours_without_any_file_is_empty(tmp_path: Path) -> None:
    out = KlineStore(tmp_path).hours(["BTCUSDT"], T0_NS, T0_NS + HOUR_NS, now_ns=FAR)
    assert out.height == 0 and "quote_volume" in out.columns


def test_part_lines_are_what_the_reader_expects(tmp_path: Path) -> None:
    """The reader's record shape is D0's: a header line, then records with `recv_ns` and `payload`."""
    path = _part(
        tmp_path,
        FORWARD_SOURCE,
        [_record("BTCUSDT", _minutes(T0_NS, 1), recv_ns=T0_NS + HOUR_NS)],
        now_ns=T0_NS + HOUR_NS,
    )
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        lines = [json.loads(line) for line in fh]
    assert "header" in lines[0] and set(lines[1]) >= {"recv_ns", "payload"}


def _raw_part(root: Path, source: str, name: str, lines: list[str], *, day_ns: int) -> Path:
    """A part written by hand: what a damaged or foreign file can hold."""
    folder = root / source / "_parts" / store.utc_day(day_ns)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.writelines(line + chr(10) for line in lines)
    return path


def _mixed(root: Path) -> None:
    """Three symbols over five hours in several records, one of them stored twice in the same file."""
    at = T0_NS + 6 * HOUR_NS
    records = [
        _record(s, _minutes(T0_NS + h * HOUR_NS, 60, base=100.0 + 7 * h + k), recv_ns=at + h)
        for h in range(5)
        for k, s in enumerate(("AAAUSDT", "BBBUSDT", "CCCUSDT"))
    ]
    records.append(_record("BBBUSDT", _minutes(T0_NS + 2 * HOUR_NS + 30 * MINUTE_NS, 45, base=1.0), recv_ns=at + 99))
    _part(root, FORWARD_SOURCE, records, now_ns=at + 100)


def test_hours_are_the_same_whatever_the_chunk_size(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file is reduced chunk by chunk (never held whole); a minute stored twice in two chunks counts once."""
    _mixed(tmp_path)
    names = ["AAAUSDT", "BBBUSDT", "CCCUSDT"]
    whole = KlineStore(tmp_path)
    expected = whole.hours(names, T0_NS, T0_NS + 6 * HOUR_NS, now_ns=FAR)
    assert expected.height == 15 and whole.duplicates == 45

    monkeypatch.setattr(klines, "CHUNK_ROWS", 50)
    small = KlineStore(tmp_path)
    out = small.hours(names, T0_NS, T0_NS + 6 * HOUR_NS, now_ns=FAR)

    assert out.equals(expected)
    assert small.duplicates == 45
    assert small.chunks_read > 10


def test_hours_drops_values_that_overflow_instead_of_failing(tmp_path: Path) -> None:
    at = T0_NS + 2 * HOUR_NS
    huge_value = _row((T0_NS + MINUTE_NS) // 10**6, 50.0)
    huge_value[4] = 10**400  # float() of it overflows
    huge_time = _row(10**30, 50.0)
    negative_time = _row(-MINUTE_MS, 50.0)
    good = json.dumps({"recv_ns": at, "payload": {"symbol": "BTCUSDT", "columns": list(KLINE_COLUMNS), "rows": []}})
    lines = [
        json.dumps(
            {
                "recv_ns": at,
                "payload": {
                    "symbol": "BTCUSDT",
                    "columns": list(KLINE_COLUMNS),
                    "rows": [*_minutes(T0_NS, 1), huge_value, huge_time, negative_time],
                },
            }
        ),
        good.replace(str(at), str(10**30)),  # a receipt time no clock gives
        good.replace(str(at), "-5"),
    ]
    _raw_part(tmp_path, FORWARD_SOURCE, "1-1.jsonl.gz", lines, day_ns=at)
    ks = KlineStore(tmp_path)

    out = ks.hours(["BTCUSDT"], T0_NS, at, now_ns=FAR)

    assert out["minutes"].to_list() == [1]
    assert (ks.dropped, ks.unreadable) == (5, [])


def test_hours_skips_a_file_with_a_bottomless_or_endless_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    at = T0_NS + 2 * HOUR_NS
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=at)], now_ns=at)
    deep = _raw_part(tmp_path, FORWARD_SOURCE, "2-deep.jsonl.gz", ["[" * 200_000], day_ns=at)
    monkeypatch.setattr(klines, "MAX_LINE_CHARS", 100_000)
    long = _raw_part(tmp_path, FORWARD_SOURCE, "3-long.jsonl.gz", ['{"x": "' + "y" * 100_001 + '"}'], day_ns=at)
    ks = KlineStore(tmp_path)

    out = ks.hours(["BTCUSDT"], T0_NS, at, now_ns=FAR)

    assert out["minutes"].to_list() == [60]
    assert ks.unreadable == [deep.name, long.name]
    assert ks.report() == klines.KlineReport(unreadable=(deep.name, long.name), dropped=0, duplicates=0)


def test_a_file_written_before_the_window_is_not_opened(tmp_path: Path) -> None:
    """A file holds only bars that had closed when it was written, in the backfill source too."""
    old = T0_NS - 100 * DAY_NS
    _part(tmp_path, BACKFILL_SOURCE, [_record("ETHUSDT", _minutes(old - DAY_NS, 60), recv_ns=old)], now_ns=old)
    _part(tmp_path, FORWARD_SOURCE, [_record("ETHUSDT", _minutes(old - DAY_NS, 60), recv_ns=old)], now_ns=old)
    ks = KlineStore(tmp_path)

    out = ks.hours(["ETHUSDT"], T0_NS, T0_NS + HOUR_NS, now_ns=FAR)

    assert out.height == 0 and ks.files_parsed == 0


def test_parts_are_listed_before_the_daily_files(tmp_path: Path) -> None:
    """The compaction writes the daily file, then removes the parts: listed in this order a part that went into
    a daily file meanwhile is missed when it is read (and listed again), never left out without a word."""
    at = T0_NS + 2 * HOUR_NS
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=at)], now_ns=at)
    assert store.compact_day(tmp_path, FORWARD_SOURCE, store.utc_day(at)) == 1
    live = at + DAY_NS
    _part(tmp_path, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS + DAY_NS, 60), recv_ns=live)], now_ns=live)

    files = KlineStore(tmp_path).list_files(T0_NS)

    assert [f.parent.name for f in files] == [store.utc_day(live), FORWARD_SOURCE]


def _twice(root: Path) -> None:
    at = T0_NS + 2 * HOUR_NS
    _part(root, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS, 60), recv_ns=at)], now_ns=at)
    _part(
        root, FORWARD_SOURCE, [_record("BTCUSDT", _minutes(T0_NS + 30 * MINUTE_NS, 60), recv_ns=at + 1)], now_ns=at + 1
    )


def test_minutes_stored_twice_are_read_again_once_not_at_every_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _twice(tmp_path)
    real = klines.read_chunks
    again: list[str] = []

    def counting(path: Path, *, only: frozenset[tuple[str, int]] | None = None):
        if only is not None:
            again.append(path.name)
        return real(path, only=only)

    monkeypatch.setattr(klines, "read_chunks", counting)
    ks = KlineStore(tmp_path)

    first = ks.hours(["BTCUSDT"], T0_NS, T0_NS + 2 * HOUR_NS, now_ns=FAR)
    second = ks.hours(["BTCUSDT"], T0_NS, T0_NS + 2 * HOUR_NS, now_ns=FAR)

    assert first["minutes"].to_list() == [60, 30] and second.equals(first)
    assert len(again) == 2  # the two parts, once each
    assert ks.duplicates == 30  # counted at every call, read once


def test_a_part_that_goes_while_its_minutes_are_read_again_is_listed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _twice(tmp_path)
    real = klines.read_chunks
    state = {"failed": False}

    def vanishing(path: Path, *, only: frozenset[tuple[str, int]] | None = None):
        if only is not None and not state["failed"]:
            state["failed"] = True
            raise FileNotFoundError(path)
        return real(path, only=only)

    monkeypatch.setattr(klines, "read_chunks", vanishing)

    out = KlineStore(tmp_path).hours(["BTCUSDT"], T0_NS, T0_NS + 2 * HOUR_NS, now_ns=FAR)

    assert out["minutes"].to_list() == [60, 30] and state["failed"]
