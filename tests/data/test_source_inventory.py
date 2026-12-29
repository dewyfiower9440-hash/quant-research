"""srcloop1: the source inventory counts months, symbols and coverage from file names alone."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from quant_research.data.source_inventory import bulk_symbol, folder_kind, outside_months, summary, window_count


def _ns(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


W1 = (_ns(2020, 1), _ns(2023, 1))
W2 = (_ns(2024, 12), _ns(2026, 7))
WINDOWS = {"w1": W1, "w2": W2}


def test_bulk_symbol_reads_the_symbol_before_the_month_and_keeps_dashes() -> None:
    assert bulk_symbol("BTCUSDT-2022-05-20260101T000000000Z.parquet", "2022-05") == "BTCUSDT"
    assert bulk_symbol("BTC-USD-2022-05-v1.parquet", "2022-05") == "BTC-USD"


@pytest.mark.parametrize(
    "name",
    ["BTCUSDT-2022-06-v1.parquet", "BTCUSDT-2022-05-v1.csv", "-2022-05-v1.parquet", "notes.txt", "BTCUSDT.parquet"],
)
def test_bulk_symbol_refuses_a_name_of_another_month_or_shape(name: str) -> None:
    assert bulk_symbol(name, "2022-05") is None


def test_folder_kind_tells_month_day_and_other_folders_apart() -> None:
    assert [folder_kind(n) for n in ("2022-05", "2022-05-17", "2022-13", "2022-5", "tmp", "2022-05-32")] == [
        "month",
        "day",
        "other",
        "other",
        "other",
        "other",
    ]


def test_window_count_counts_months_with_files_and_member_coverage() -> None:
    files = {"2022-11": {"AUSDT", "BUSDT"}, "2022-12": {"AUSDT"}, "2023-01": {"AUSDT", "BUSDT"}}
    members = {
        "AUSDT": [(_ns(2022, 11), None)],
        "BUSDT": [(_ns(2022, 11), _ns(2023, 1))],
        "CUSDT": [(_ns(2022, 12), None)],
    }
    got = window_count(files, W1, members)
    assert (got.months, got.with_files, got.first, got.last, got.symbols) == (36, 2, "2022-11", "2022-12", 2)
    # member months inside w1: A 2022-11, 2022-12; B 2022-11, 2022-12; C 2022-12 -> 5, with a file: A, A, B -> 3
    assert (got.member_months, got.covered) == (5, 3)


def test_window_count_of_a_dataset_not_keyed_by_contract_covers_no_member_month() -> None:
    files = {"2022-12": {"BTC-USD"}}
    got = window_count(files, W1, {"BTCUSDT": [(_ns(2020, 1), None)]})
    assert (got.with_files, got.member_months, got.covered, got.symbols) == (1, 36, 0, 1)


def test_window_count_of_no_files_has_no_first_or_last() -> None:
    got = window_count({}, W2, {})
    assert (got.months, got.with_files, got.first, got.last, got.member_months, got.covered) == (
        19,
        0,
        None,
        None,
        0,
        0,
    )


def test_outside_months_split_before_between_and_after_the_windows() -> None:
    files = {m: {"X"} for m in ("2019-12", "2020-01", "2022-12", "2023-01", "2024-11", "2024-12", "2026-06", "2026-07")}
    assert outside_months(files, list(WINDOWS.values())) == {
        "before": ["2019-12"],
        "between": ["2023-01", "2024-11"],
        "after": ["2026-07"],
    }


def test_summary_is_a_json_row_with_windows_outside_and_readable_months() -> None:
    files = {"2022-12": {"AUSDT"}, "2023-06": {"AUSDT"}, "2025-01": {"AUSDT", "BUSDT"}, "2026-08": {"BUSDT"}}
    members = {"AUSDT": [(_ns(2022, 12), _ns(2023, 1))]}
    row = summary("d", files, WINDOWS, members, research=[W1, W2])
    assert row["dataset"] == "d"
    assert (row["months"], row["first"], row["last"], row["symbols"]) == (4, "2022-12", "2026-08", 2)
    assert row["windows"] == {
        "w1": {
            "months": 36,
            "with_files": 1,
            "first": "2022-12",
            "last": "2022-12",
            "symbols": 1,
            "member_months": 1,
            "covered": 1,
            "coverage": 1.0,
        },
        "w2": {
            "months": 19,
            "with_files": 1,
            "first": "2025-01",
            "last": "2025-01",
            "symbols": 2,
            "member_months": 0,
            "covered": 0,
            "coverage": None,
        },
    }
    assert row["outside"] == {"before": 0, "between": 1, "after": 1}
    assert row["readable_months"] == 2
    assert row["symbol_sample"] == ["AUSDT", "BUSDT"]


def test_summary_without_research_windows_does_not_guess_the_readable_months() -> None:
    row = summary("d", {"2022-12": {"A"}}, WINDOWS, {}, research=None)
    assert row["readable_months"] is None


def test_summary_readable_months_follow_the_datasets_own_research_windows() -> None:
    """A dataset whose research window is narrower than w1 reads fewer months than lie inside w1."""
    files = {"2021-01": {"A"}, "2022-01": {"A"}}
    row = summary("d", files, WINDOWS, {}, research=[(_ns(2022, 1), _ns(2023, 1))])
    assert row["readable_months"] == 1


def test_summary_caps_the_symbol_sample_and_keeps_the_count() -> None:
    files = {"2022-12": {f"S{i:03d}" for i in range(40)}}
    row = summary("d", files, WINDOWS, {}, research=None)
    assert row["symbols"] == 40
    assert row["symbol_sample"] == [f"S{i:03d}" for i in range(12)]


def test_a_month_held_under_no_symbol_counts_as_held_with_zero_symbols() -> None:
    """Review: a capture day adds its month under "" (no symbol); that is a month with files, not a symbol."""
    got = window_count({"2022-12": {""}}, W1, {})
    assert (got.with_files, got.symbols) == (1, 0)
    row = summary("d", {"2022-12": {""}, "2025-01": {"", "A"}}, WINDOWS, {}, research=None)
    assert (row["months"], row["symbols"], row["symbol_sample"]) == (2, 1, ["A"])
