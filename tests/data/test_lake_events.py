"""D4-1 (ADR-077): reading a day-folder event lake (the T0 one-second quotes) only through the research guard."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import polars as pl
import pytest

from quant_research.catalog.store import Catalog, Dataset, LagPolicy, SealEpoch, SealWindow
from quant_research.data.access import PointInTime, SealViolationError
from quant_research.data.lake import load_events, write_frame

S = 10**9
DAY = 86_400 * S
D0 = 1_794_009_600 * S  # 2026-11-07 00:00:00Z
DS = "binance.um.book_ticker_1s"


def _day(ns: int) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(ns // S, tz=UTC).strftime("%Y-%m-%d")


def _write(root: Path, day_ns: int, symbols: list[str], name: str = "seg") -> None:
    rows = {
        "symbol": [s for s in symbols for _ in range(3)],
        "event_ns": [day_ns + k * 3_600 * S for _ in symbols for k in range(3)],
        "received_ns": [day_ns + k * 3_600 * S + S for _ in symbols for k in range(3)],
        "bid_price": [99.9] * 3 * len(symbols),
        "ask_price": [100.1] * 3 * len(symbols),
    }
    write_frame(pl.DataFrame(rows), root / "lake" / DS / _day(day_ns) / f"{name}.parquet")


@pytest.fixture
def catalog(tmp_path: Path) -> Iterator[Catalog]:
    """Research window [D0 + 1 day, D0 + 3 days), holdout after it."""
    c = Catalog.open(tmp_path / "catalog.db")
    c.register_dataset(Dataset(DS, "binance", "event", None, "T0 quotes"))
    c.add_lag_policy(LagPolicy(DS, 0, "received"))
    c.add_seal_windows(
        SealEpoch(DS, 1, research_until_ns=D0 + 3 * DAY, holdout_until_ns=D0 + 5 * DAY, rationale="test"),
        [SealWindow("research", D0 + DAY, D0 + 3 * DAY), SealWindow("holdout_fwd", D0 + 3 * DAY, D0 + 5 * DAY)],
    )
    yield c
    c.close()


def test_load_events_reads_the_day_folders_and_only_the_asked_symbols(tmp_path: Path) -> None:
    for d in range(3):
        _write(tmp_path, D0 + d * DAY, ["AAAUSDT", "BBBUSDT"])
    read = load_events(tmp_path, DS, [_day(D0), _day(D0 + 2 * DAY)], symbols=["AAAUSDT"])
    assert read.frame["symbol"].unique().to_list() == ["AAAUSDT"] and read.frame.height == 6
    assert len(read.files) == 2
    assert load_events(tmp_path, DS, [_day(D0 + 9 * DAY)]).frame.height == 0  # a missing day reads nothing


def test_the_guarded_read_returns_only_rows_inside_the_research_window(catalog: Catalog, tmp_path: Path) -> None:
    for d in range(4):
        _write(tmp_path, D0 + d * DAY, ["AAAUSDT"])
    pit = PointInTime(catalog)
    frame = pit.load_events(tmp_path, DS, D0 + DAY, D0 + 3 * DAY - S, symbols=["AAAUSDT"])
    assert frame.height == 6
    events = [int(v) for v in frame["event_ns"].to_list()]
    assert min(events) >= D0 + DAY and max(events) < D0 + 3 * DAY
    assert "available_ns" in frame.columns


@pytest.mark.parametrize(
    ("first", "last"),
    [(D0, D0 + 2 * DAY), (D0 + 2 * DAY, D0 + 4 * DAY)],  # before the window, into the holdout
)
def test_the_guarded_read_refuses_a_span_outside_one_research_window(
    catalog: Catalog, tmp_path: Path, first: int, last: int
) -> None:
    _write(tmp_path, D0 + 2 * DAY, ["AAAUSDT"])
    with pytest.raises(SealViolationError):
        PointInTime(catalog).load_events(tmp_path, DS, first, last, symbols=["AAAUSDT"])


def test_an_event_received_after_midnight_in_the_next_day_folder_is_still_read(
    catalog: Catalog, tmp_path: Path
) -> None:
    """Review finding 2: the lake's day folders are by RECEIVE time, so an event of 23:59:59.9 received after
    midnight sits in the next day's folder; the guarded read looks one day further on both sides."""
    late_event = D0 + 2 * DAY - S // 10  # day 2, 23:59:59.9
    rows = {
        "symbol": ["AAAUSDT"],
        "event_ns": [late_event],
        "received_ns": [late_event + S // 5],  # received 00:00:00.1 of day 3
        "bid_price": [99.9],
        "ask_price": [100.1],
    }
    write_frame(pl.DataFrame(rows), tmp_path / "lake" / DS / _day(D0 + 2 * DAY) / "next.parquet")
    frame = PointInTime(catalog).load_events(tmp_path, DS, D0 + DAY, late_event, symbols=["AAAUSDT"])
    assert [int(v) for v in frame["event_ns"].to_list()] == [late_event]


def test_the_guarded_read_always_reads_the_columns_the_guard_needs(catalog: Catalog, tmp_path: Path) -> None:
    """Review finding 3: asking for a few columns must not drop symbol / event_ns / received_ns (a missing
    received_ns would loosen the guard to event + lag); an empty read keeps the asked schema."""
    _write(tmp_path, D0 + DAY, ["AAAUSDT"])
    pit = PointInTime(catalog)
    frame = pit.load_events(tmp_path, DS, D0 + DAY, D0 + 2 * DAY - S, symbols=["AAAUSDT"], columns=["bid_price"])
    assert {"symbol", "event_ns", "received_ns", "bid_price", "available_ns"} <= set(frame.columns)
    empty = pit.load_events(tmp_path, DS, D0 + 2 * DAY, D0 + 3 * DAY - S, symbols=["ZZZUSDT"], columns=["bid_price"])
    assert empty.height == 0 and {"symbol", "event_ns", "bid_price", "available_ns"} <= set(empty.columns)
