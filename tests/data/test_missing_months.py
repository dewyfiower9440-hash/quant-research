"""datafill: member months without a lake file, classified against the source's own listing."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from quant_research.data.missing_months import classify, member_months, source_periods, source_summary


def ns(year: int, month: int, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp()) * 10**9


W1 = (ns(2020, 1), ns(2023, 1))
W2 = (ns(2024, 12), ns(2026, 7))


def test_member_months_are_the_window_months_a_span_overlaps() -> None:
    spans = [(ns(2022, 3, 15), ns(2022, 7))]
    assert member_months(spans, [W1, W2]) == ["2022-03", "2022-04", "2022-05", "2022-06"]


def test_member_months_never_name_a_month_outside_the_windows() -> None:
    # a member from late 2022 with no end: the holdout months 2023-01 .. 2024-11 are not produced
    months = member_months([(ns(2022, 11), None)], [W1, W2])
    assert months[:2] == ["2022-11", "2022-12"]
    assert months[2] == "2024-12" and months[-1] == "2026-06"
    assert not [m for m in months if "2023-01" <= m <= "2024-11"]
    assert len(months) == 2 + 19


def test_member_months_of_a_symbol_that_was_never_a_member_in_a_window_are_empty() -> None:
    assert member_months([(ns(2023, 5), ns(2024, 2))], [W1, W2]) == []
    assert member_months([], [W1, W2]) == []


def test_a_span_that_ends_at_a_month_start_does_not_reach_into_that_month() -> None:
    assert member_months([(ns(2022, 4), ns(2022, 6))], [W1]) == ["2022-04", "2022-05"]


def test_source_periods_reads_months_and_days_of_the_symbol_only() -> None:
    keys = [
        "data/futures/um/monthly/klines/LUNAUSDT/1m/LUNAUSDT-1m-2022-04.zip",
        "data/futures/um/monthly/klines/LUNAUSDT/1m/LUNAUSDT-1m-2022-05.zip",
        "data/futures/um/daily/klines/LUNAUSDT/1m/LUNAUSDT-1m-2022-05-13.zip",
        "data/futures/um/monthly/fundingRate/LUNAUSDT/LUNAUSDT-fundingRate-2022-05.zip",
        "data/futures/um/monthly/klines/LUNA2USDT/1m/LUNA2USDT-1m-2022-09.zip",  # another contract
        "data/futures/um/monthly/klines/LUNAUSDT/1m/readme.txt",
    ]
    months, days = source_periods(keys, "LUNAUSDT")
    assert months == {"2022-04", "2022-05"}
    assert days == {"2022-05-13"}


def test_classify_tells_a_month_the_source_lacks_from_one_it_has() -> None:
    months = {"2022-04", "2022-05"}
    days = {"2022-05-13", "2022-07-02"}
    got = classify(["2022-05", "2022-06", "2022-07"], months, days)
    assert got == {"2022-05": "monthly_available", "2022-06": "source_absent", "2022-07": "daily_only"}


def test_classify_prefers_the_monthly_file_when_both_exist() -> None:
    assert classify(["2022-05"], {"2022-05"}, {"2022-05-01"}) == {"2022-05": "monthly_available"}


def test_classify_of_nothing_missing_is_empty() -> None:
    assert classify([], {"2022-05"}, set()) == {}


def test_source_summary_gives_the_last_month_and_day() -> None:
    assert source_summary({"2022-04", "2022-05"}, {"2022-05-12", "2022-05-13"}) == ("2022-05", "2022-05-13")
    assert source_summary(set(), set()) == (None, None)


@pytest.mark.parametrize("bad", ["2022-13", "22-05", "2022-5"])
def test_classify_refuses_a_month_that_is_not_yyyy_mm(bad: str) -> None:
    with pytest.raises(ValueError, match="month"):
        classify([bad], set(), set())


def test_absent_kind_tells_why_the_source_lacks_a_month() -> None:
    from quant_research.data.missing_months import absent_kind

    months = {"2022-03", "2022-05"}
    days = {"2022-06-02"}
    assert absent_kind("2022-07", months, days) == "after_last"  # after everything the source has
    assert absent_kind("2022-02", months, days) == "before_first"
    assert absent_kind("2022-04", months, days) == "gap_inside"
    assert absent_kind("2022-04", set(), set()) == "no_listing"
    # the last DAY counts as source coverage: a month after the last monthly file but before the last day
    assert absent_kind("2022-06", {"2022-03"}, {"2022-07-01"}) == "gap_inside"
