"""Rule v3 (univ3): reading the source's 1d bars into known days and zero-volume days."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from quant_research.catalog.universe_v3 import day_from_key, day_key, day_of, days_of_klines, month_key, needed_months

DAY_MS = 86_400_000
HEADER = "open_time,open,high,low,close,volume,close_time,quote_volume,count,tbv,tbqv,ignore"


def ns(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp()) * 10**9


def d(day: str) -> int:
    return day_of(ns(day))


def row(opened: int, quote_volume: str) -> str:
    return f"{opened},1,1,1,1,5,{opened + DAY_MS - 1},{quote_volume},3,1,1,0"


def test_days_of_klines_reads_bars_and_zero_volume_days_in_both_time_units() -> None:
    ms = ns("2025-01-03") // 10**6
    lines = [HEADER, row(ms, "12.5"), row(ms + DAY_MS, "0.0"), row((ms + 2 * DAY_MS) * 1000, "0")]
    known, zero = days_of_klines("\r\n".join(lines) + "\r\n")
    assert known == {d("2025-01-03"), d("2025-01-04"), d("2025-01-05")}
    assert zero == {d("2025-01-04"), d("2025-01-05")}
    assert days_of_klines("") == (set(), set())
    assert days_of_klines(HEADER) == (set(), set())


def test_days_of_klines_refuses_rows_it_cannot_read() -> None:
    ms = ns("2025-01-03") // 10**6
    with pytest.raises(ValueError, match="fields"):
        days_of_klines(f"{ms},1,1,1")
    with pytest.raises(ValueError):
        days_of_klines(row(ms, "abc"))
    with pytest.raises(ValueError, match="quote volume"):
        days_of_klines(row(ms, "nan"))
    with pytest.raises(ValueError, match="quote volume"):
        days_of_klines(row(ms, "-1"))


def test_needed_months_cover_the_eve_of_a_span_and_stop_at_the_as_of_day() -> None:
    assert needed_months([(ns("2025-03-01"), ns("2025-05-01"))], as_of_day=d("2026-01-01")) == [
        "2025-02",
        "2025-03",
        "2025-04",
    ]
    assert needed_months([(ns("2025-11-01"), None)], as_of_day=d("2026-01-10")) == [
        "2025-10",
        "2025-11",
        "2025-12",
        "2026-01",
    ]
    assert needed_months([(ns("2025-11-01"), ns("2026-06-01"))], as_of_day=d("2025-12-05")) == [
        "2025-10",
        "2025-11",
        "2025-12",
    ]
    assert needed_months([(ns("2026-03-01"), None)], as_of_day=d("2026-01-10")) == []


def test_day_keys_round_trip() -> None:
    assert day_key(d("2025-02-28")) == "2025-02-28"
    assert day_from_key("2025-02-28") == d("2025-02-28")
    assert month_key(ns("2025-02-28")) == "2025-02"
