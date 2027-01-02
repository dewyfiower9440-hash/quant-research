"""srcaudit: the counts of the source value audit, on frames made for each case."""

from __future__ import annotations

import math
from collections.abc import Sequence

import polars as pl
import pytest

from quant_research.data import source_audit as sa

DAY = sa.DAY_NS
HOUR = sa.HOUR_NS
MINUTE = sa.MINUTE_NS
LO = 19_000 * DAY  # a "month" of ten days, on the day grid
HI = LO + 10 * DAY
LEVEL = sa.Column("x.level_1d", "S", "v", DAY, nonneg=True, jump=0.5, run=7)


def frame(times: Sequence[int], values: Sequence[float | None]) -> pl.DataFrame:
    return pl.DataFrame({"event_ns": times, "v": values}, schema={"event_ns": pl.Int64, "v": pl.Float64})


def days(n: int) -> list[int]:
    return [LO + i * DAY for i in range(n)]


def test_series_counts_of_a_clean_month_are_all_zero() -> None:
    counts = sa.series_counts(frame(days(10), [float(i + 100) for i in range(10)]), LEVEL, LO, HI)

    assert counts.rows == 10
    assert counts.problems() == {}


def test_series_counts_of_an_empty_month_miss_every_point() -> None:
    counts = sa.series_counts(frame([], []), LEVEL, LO, HI)

    assert counts.rows == 0
    assert counts.problems() == {"missing_points": 10}


def test_series_counts_count_time_defects() -> None:
    times = [LO, LO, LO + 2 * DAY, LO + DAY, LO + 3 * DAY + HOUR, HI, LO - DAY]
    counts = sa.series_counts(frame(times, [1.0] * 7), LEVEL, LO, HI)

    assert counts.duplicates == 1
    assert counts.reversed == 2  # day 2 -> day 1, and the last row before the month
    assert counts.off_grid == 1
    assert counts.outside == 2
    assert counts.missing_points == 7  # days 0, 1, 2 are there


def test_series_counts_count_value_defects() -> None:
    values = [-2.0, None, math.nan, math.inf, 1.0, 1.0, 1.6, 1.0, 1.5, 1.5]
    counts = sa.series_counts(frame(days(10), values), LEVEL, LO, HI)

    assert counts.nulls == 1
    assert counts.non_finite == 2
    assert counts.negative == 1
    assert counts.jumps == 1  # 1.0 -> 1.6; 1.0 -> 1.5 is exactly the limit and is not counted


def test_series_counts_hold_a_range_only_when_the_column_has_one() -> None:
    fng = sa.Column("x.index_1d", "S", "v", DAY, nonneg=True, low=0.0, high=100.0)
    counts = sa.series_counts(frame(days(4), [0.0, 100.0, 100.5, 50.0]), fng, LO, HI)

    assert counts.out_of_range == 1
    assert sa.series_counts(frame(days(4), [0.0, 100.0, 100.5, 50.0]), LEVEL, LO, HI).out_of_range == 0


@pytest.mark.parametrize(("length", "long_runs"), [(6, 0), (7, 1)])
def test_series_counts_count_a_run_of_equal_values_from_the_limit_on(length: int, long_runs: int) -> None:
    values = [300.0] * length + [float(i + 100) for i in range(10 - length)]
    counts = sa.series_counts(frame(days(10), values), LEVEL, LO, HI)

    assert counts.longest_run == length
    assert counts.long_runs == long_runs
    assert counts.run_points == length * long_runs


def test_series_counts_form_no_run_of_missing_or_non_finite_values() -> None:
    for value in (None, math.nan, math.inf):
        counts = sa.series_counts(frame(days(10), [value] * 10), LEVEL, LO, HI)

        assert (counts.longest_run, counts.long_runs, counts.run_points) == (0, 0, 0)
        assert counts.nulls + counts.non_finite == 10


def test_series_counts_of_minute_data_count_minutes_and_empty_days() -> None:
    flow = sa.Column("x.flow_1m", "S", "v", MINUTE, nonneg=True)
    times = [LO, LO + MINUTE, LO + 2 * DAY + 5 * MINUTE]
    counts = sa.series_counts(frame(times, [1.0, 2.0, 3.0]), flow, LO, HI)

    assert counts.rows == 3
    assert counts.missing_points == 0  # a minute without a trade has no row: not a gap
    assert counts.days_without_rows == 8
    assert counts.long_runs == 0


def test_stale_close_days_counts_days_whose_last_minute_is_over_an_hour_old() -> None:
    fresh = LO + DAY - 60 * MINUTE  # exactly an hour before the day's end: not stale
    stale = LO + 2 * DAY - 61 * MINUTE
    assert sa.stale_close_days(frame([LO, fresh, LO + DAY, stale], [1.0] * 4)) == (2, 1)
    assert sa.stale_close_days(frame([], [])) == (0, 0)


def test_revision_counts_tell_changed_added_and_removed_rows() -> None:
    old = frame(days(4), [1.0, 2.0, 3.0, None])
    new = frame([*days(3)[1:], LO + 3 * DAY, LO + 5 * DAY], [2.0, 3.3, 4.0, 9.0])
    fetched = LO + 12 * DAY  # day 2 is 10 days old, day 3 is 9

    counts = sa.revision_counts(old, new, "v", fetched)

    assert (counts.compared, counts.changed, counts.added, counts.removed) == (3, 2, 1, 1)
    assert counts.ages == {"8-30": 2}
    assert counts.sizes == {">1e-2": 1, "null": 1}


@pytest.mark.parametrize(
    ("age_days", "label"),
    [(0, "0"), (1, "1"), (2, "2"), (3, "3-7"), (7, "3-7"), (8, "8-30"), (30, "8-30"), (31, "31+")],
)
def test_revision_counts_bucket_the_age_of_a_changed_row(age_days: int, label: str) -> None:
    fetched = LO + age_days * DAY + HOUR
    counts = sa.revision_counts(frame([LO], [1.0]), frame([LO], [2.0]), "v", fetched)

    assert counts.ages == {label: 1}


@pytest.mark.parametrize(
    ("new", "label"),
    [(1.0 + 1e-7, "<=1e-6"), (1.0005, "<=1e-3"), (1.005, "<=1e-2"), (1.5, ">1e-2")],
)
def test_revision_counts_bucket_the_size_of_a_change(new: float, label: str) -> None:
    counts = sa.revision_counts(frame([LO], [1.0]), frame([LO], [new]), "v", LO + DAY)

    assert counts.sizes == {label: 1}


def test_revision_counts_of_equal_versions_change_nothing() -> None:
    same = frame(days(3), [1.0, None, 3.0])

    counts = sa.revision_counts(same, same, "v", HI)

    assert (counts.compared, counts.changed, counts.added, counts.removed) == (3, 0, 0, 0)
    assert counts.ages == {} and counts.sizes == {}


@pytest.mark.parametrize(
    ("ages", "expected"),
    [
        ({}, None),
        ({"0": 99, "1": 1}, 0),
        ({"0": 98, "1": 2}, 1),
        ({"2": 50, "3-7": 50}, 7),
        ({"3-7": 98, "8-30": 2}, 30),
        ({"0": 98, "31+": 2}, sa.NEVER),
    ],
)
def test_settled_within_is_the_smallest_bucket_end_holding_99_percent(
    ages: dict[str, int], expected: int | None
) -> None:
    assert sa.settled_within(ages) == expected


def test_settle_rule_keeps_seven_days_unless_a_source_needs_more() -> None:
    assert sa.settle_days({"a": {"0": 10}, "b": {"3-7": 5}, "c": {}}) == 7
    assert sa.settle_days({"a": {"0": 10}, "b": {"8-30": 5}}) == 30
    assert sa.settle_days({"a": {"31+": 1}, "b": {"0": 100}}) == sa.NEVER
    assert sa.settle_days({"a": {}}) == 7  # no evidence changes nothing


def test_level_shift_is_the_ratio_of_the_medians_after_and_before() -> None:
    assert sa.level_shift([1.0, 2.0, 3.0], [4.0, 4.0, 10.0]) == pytest.approx(2.0)
    assert sa.level_shift([], [1.0]) is None
    assert sa.level_shift([0.0, 0.0], [1.0]) is None


def test_daily_activity_gives_minutes_and_sums_per_day() -> None:
    rows = pl.DataFrame(
        {"event_ns": [LO, LO + MINUTE, LO + DAY], "a": [1.0, 2.0, 5.0], "b": [1.0, None, 5.0]},
        schema={"event_ns": pl.Int64, "a": pl.Float64, "b": pl.Float64},
    )

    assert sa.daily_activity(rows, ("a", "b"), LO, LO + 2 * DAY) == ([2.0, 1.0], [4.0, 10.0])
    assert sa.daily_activity(rows, ("a", "b"), LO + DAY, LO + 2 * DAY) == ([1.0], [10.0])


def test_the_audited_series_are_the_panel_s_columns() -> None:
    from quant_research.backtest.panel import MARKET_DATASETS, SYMBOL_DATASETS

    market = {
        (dataset, symbol, lake)
        for dataset, source in MARKET_DATASETS.items()
        for symbol, columns in source.series
        for lake, _ in columns
    }
    assert {(c.dataset, c.symbol, c.column) for c in sa.MARKET_COLUMNS} == market
    per_symbol = {(dataset, lake) for dataset, source in SYMBOL_DATASETS.items() for lake, _, _ in source.columns}
    assert {(c.dataset, c.column) for c in sa.SYMBOL_COLUMNS} == per_symbol
    assert all(c.symbol == "" and c.step_ns == MINUTE for c in sa.SYMBOL_COLUMNS)
