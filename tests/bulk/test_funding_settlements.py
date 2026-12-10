"""c3prep H3-a (audit §5a-1 ~ 3): the bulk funding has no QA grid (`grid_ns=None`), so a missing settlement time was
never found (2026-06-24 04:00 UTC, 108 of 113 symbols on the 4h interval). `missing_settlements` finds the
settlement times between two rows of a symbol that the interval says should be there."""

from __future__ import annotations

import runpy
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import polars as pl

from quant_research.bulk.extras import interval_boundaries, missing_settlements

H = 3_600 * 10**9


def ns(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp()) * 10**9


def test_missing_settlements_finds_a_skipped_four_hour_settlement() -> None:
    times = [ns("2026-06-24T00:00"), ns("2026-06-24T08:00"), ns("2026-06-24T12:00")]
    assert missing_settlements(times, [4, 4, 4]) == [(times[0], times[1], 1)]
    # calc_time carries milliseconds past the hour: still one settlement per 4 h
    jitter = [t + 7_000_000 for t in times]
    assert missing_settlements(jitter, [4, 4, 4]) == [(jitter[0], jitter[1], 1)]
    two = [ns("2026-06-24T00:00"), ns("2026-06-24T12:00")]
    assert missing_settlements(two, [4, 4]) == [(two[0], two[1], 2)]


def test_a_regular_series_and_the_eight_hour_grid_have_no_gap() -> None:
    eight = [ns("2026-01-01T00:00") + k * 8 * H for k in range(10)]
    assert missing_settlements(eight, [8] * 10) == []
    assert missing_settlements([], []) == [] and missing_settlements(eight[:1], [8]) == []


def test_an_interval_change_boundary_is_not_a_gap() -> None:
    """1h -> 4h: the first 4h row comes 1-3 h after the last 1h row and says 4 (audit §5a-3); 4h -> 8h likewise
    (XAU / XAG / TSLA 2026-01-30 16:00). Neither is a missing settlement; they are counted as boundaries."""
    one_to_four = [ns("2026-03-01T21:00"), ns("2026-03-01T22:00"), ns("2026-03-02T00:00"), ns("2026-03-02T04:00")]
    hours = [1, 1, 4, 4]
    assert missing_settlements(one_to_four, hours) == []
    assert interval_boundaries(one_to_four, hours) == [one_to_four[2]]
    four_to_eight = [ns("2026-01-30T08:00"), ns("2026-01-30T12:00"), ns("2026-01-30T16:00"), ns("2026-01-31T00:00")]
    assert missing_settlements(four_to_eight, [4, 4, 8, 8]) == []
    assert interval_boundaries(four_to_eight, [4, 4, 8, 8]) == [four_to_eight[2]]


def test_listing_and_delisting_edges_are_not_gaps() -> None:
    """The series starts at its first row and ends at its last: no month edge is a gap."""
    mid_month = [ns("2026-06-17T08:00") + k * 4 * H for k in range(5)]
    assert missing_settlements(mid_month, [4] * 5) == []


def test_a_gap_across_a_month_boundary_is_found() -> None:
    times = [ns("2026-06-30T16:00"), ns("2026-06-30T20:00"), ns("2026-07-01T04:00")]
    assert missing_settlements(times, [4, 4, 4]) == [(times[1], times[2], 1)]


def test_the_rows_must_be_sorted_and_paired() -> None:
    import pytest

    with pytest.raises(ValueError, match="sorted"):
        missing_settlements([ns("2026-01-02T00:00"), ns("2026-01-01T00:00")], [8, 8])
    with pytest.raises(ValueError, match="interval"):
        missing_settlements([ns("2026-01-01T00:00")], [])
    with pytest.raises(ValueError, match="interval"):
        missing_settlements([ns("2026-01-01T00:00")], [0])


TOOL = runpy.run_path(str(Path(__file__).resolve().parents[2] / "tools" / "funding_scan.py"))


def _lake(root: Path, symbol: str, month: str, times: list[int], hours: list[int], version: str = "1") -> None:
    folder = root / "lake" / "binance.um.bulk.funding" / month
    folder.mkdir(parents=True, exist_ok=True)
    frame = pl.DataFrame(
        {
            "event_ns": times,
            "funding_interval_hours": hours,
            "last_funding_rate": [0.0001] * len(times),
            "symbol": [symbol] * len(times),
        },
        schema={
            "event_ns": pl.Int64,
            "funding_interval_hours": pl.Int64,
            "last_funding_rate": pl.Float64,
            "symbol": pl.String,
        },
    )
    frame.write_parquet(folder / f"{symbol}-{month}-{version}.parquet")


def test_the_scan_reads_the_newest_file_of_each_month_across_months(tmp_path: Path) -> None:
    scan = cast(Callable[[Path], dict[str, Any]], TOOL["scan"])
    june = [ns("2026-06-30T12:00"), ns("2026-06-30T16:00"), ns("2026-06-30T20:00")]
    july = [ns("2026-07-01T04:00"), ns("2026-07-01T08:00")]  # 07-01 00:00 is missing, across the month edge
    _lake(tmp_path, "AAAUSDT", "2026-06", june, [4, 4, 4])
    _lake(tmp_path, "AAAUSDT", "2026-07", july, [4, 4])
    _lake(tmp_path, "BBBUSDT", "2026-06", june[:1], [4], version="1")  # an old version with a hole ...
    _lake(tmp_path, "BBBUSDT", "2026-06", june, [4, 4, 4], version="2")  # ... the newest is whole
    out = scan(tmp_path)
    assert out["gaps"] == [("AAAUSDT", june[2], july[0], 1)]
    assert out["symbols"] == 2 and out["rows"] == 8 and out["boundaries"] == [] and out["uncovered"] == []


def test_months_without_a_file_are_out_of_scope_not_gaps(tmp_path: Path) -> None:
    """The download takes a symbol's universe months only: a symbol that left and came back has whole months
    without a file. That span is reported as uncovered, never as missing settlements (dry run 2026-12-10: 367 such
    spans against 110 real holes)."""
    scan = cast(Callable[[Path], dict[str, Any]], TOOL["scan"])
    may = [ns("2026-05-31T16:00"), ns("2026-05-31T20:00")]
    july = [ns("2026-07-01T00:00"), ns("2026-07-01T04:00")]
    _lake(tmp_path, "CCCUSDT", "2026-05", may, [4, 4])
    _lake(tmp_path, "CCCUSDT", "2026-07", july, [4, 4])  # no 2026-06 file: out of the download's scope
    out = scan(tmp_path)
    assert out["gaps"] == [] and out["uncovered"] == [("CCCUSDT", may[1], july[0], ["2026-06"])]


def test_the_scan_records_each_gap_once_and_only_with_write(tmp_path: Path) -> None:
    from quant_research.catalog.store import Catalog

    record = cast(Callable[[Any, list[tuple[str, int, int, int]], int], int], TOOL["record_gaps"])
    catalog = Catalog.open(tmp_path / "catalog.db")
    try:
        gaps = [("AAAUSDT", ns("2026-06-24T00:00"), ns("2026-06-24T08:00"), 1)]
        assert record(catalog, gaps, 123) == 1
        assert record(catalog, gaps, 456) == 0  # the same gap again: nothing new
        rows = catalog.conn.execute("select source, start_ns, end_ns, cause, detail from gap").fetchall()
        assert [tuple(r) for r in rows] == [
            (
                "binance.um.bulk.funding",
                gaps[0][1],
                gaps[0][2],
                "unknown",
                "AAAUSDT missing funding settlement (1)",
            )
        ]
    finally:
        catalog.close()
