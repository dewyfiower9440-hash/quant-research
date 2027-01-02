"""srcaudit: tools/audit_sources.py. Only hand-made lake files and a tiny catalog under temporary folders: the real
research windows are read by the user-approved run, never by a test."""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import sqlite3
import types
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "audit_sources.py"))
M = 60 * 10**9
H = 60 * M
D = 24 * H
T0 = 1_577_836_800_000_000_000  # 2020-01-01 00:00 UTC
FAR = 4_102_444_800_000_000_000  # 2100-01-01
FNG = "alternative.fng_1d"
COINBASE = "coinbase.candles_1m"
KLINES = "binance.um.bulk.klines_1m"
FLOW = "binance.um.bulk.agg_flow_1m"
BYBIT = "bybit.trading_flow_1m"
OLD = "20261204T101501652831800"
NEW = "20261231T101501652831800"
ODD = 12345.678  # a value no count can equal: it must never reach the output
SEALED = (
    FNG,
    COINBASE,
    KLINES,
    FLOW,
    BYBIT,
    "binance.cm.bulk.klines",
    "coinmetrics.asset_1d",
    "defillama.stablecoins_1d",
    "deribit.dvol_1h",
    "deribit.funding_1h",
    "deribit.trades_flow_1h",
)


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def make_root(root: Path, *, research_to: int = FAR, without: str | None = None) -> Path:
    (root / "meta").mkdir(parents=True)
    conn = sqlite3.connect(root / "meta" / "catalog.db")
    conn.executescript(
        "create table seal_policy(dataset_id text, epoch integer, research_until_ns integer, "
        "holdout_until_ns integer, rationale text);"
        "create table seal_window(dataset_id text, epoch integer, from_ns integer, to_ns integer, role text);"
    )
    for dataset in SEALED:
        if dataset == without:
            continue
        conn.execute("insert into seal_policy values (?, 1, ?, ?, 'test')", (dataset, research_to, research_to + D))
        conn.execute("insert into seal_window values (?, 1, 0, ?, 'research')", (dataset, research_to))
    conn.commit()
    conn.close()
    return root


def write(root: Path, dataset: str, symbol: str, month: str, version: str, frame: pl.DataFrame) -> None:
    folder = root / "lake" / dataset / month
    folder.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(folder / f"{symbol}-{month}-{version}.parquet")


def daily(values: list[float | None], column: str = "value") -> pl.DataFrame:
    return pl.DataFrame(
        {"event_ns": [T0 + i * D for i in range(len(values))], column: values},
        schema={"event_ns": pl.Int64, column: pl.Float64},
    )


def closes(start: int, count: int, close: float) -> pl.DataFrame:
    return pl.DataFrame(
        {"event_ns": [start + i * M for i in range(count)], "close": [close] * count},
        schema={"event_ns": pl.Int64, "close": pl.Float64},
    )


def _run(argv: list[str]) -> tuple[int, dict[str, Any], str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = MAIN(argv)
    return int(code), cast(dict[str, Any], json.loads(out.getvalue())), out.getvalue()


def state_rows(root: Path) -> dict[str, dict[str, Any]]:
    path = root / "run" / "source-audit" / "rows.jsonl"
    return {row["key"]: row for row in map(json.loads, path.read_text(encoding="utf-8").splitlines())}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return make_root(tmp_path / "data")


def test_the_windows_are_the_campaign_s_months() -> None:
    months_of = _fn("months_of")
    assert (len(months_of("w1")), months_of("w1")[0], months_of("w1")[-1]) == (36, "2020-01", "2022-12")
    assert (len(months_of("w2")), months_of("w2")[0], months_of("w2")[-1]) == (19, "2024-12", "2026-06")
    assert _fn("stamp_ns")("20200101T000001000000005") == T0 + 10**9 + 5


def test_a_month_outside_a_dataset_s_research_periods_is_refused_before_any_read(tmp_path: Path) -> None:
    root = make_root(tmp_path / "data", research_to=T0 + 400 * D)  # the research period ends inside w1
    write(root, FNG, "MARKET", "2020-01", OLD, daily([50.0, 51.0]))

    code, out, _ = _run(["--root", str(root), "--run"])

    assert code == 3
    assert "reaches outside the dataset's research periods" in out["refused"]
    assert not (root / "run").exists()


def test_a_dataset_without_a_seal_policy_is_refused(tmp_path: Path) -> None:
    root = make_root(tmp_path / "data", without=FNG)

    code, out, _ = _run(["--root", str(root), "--run"])

    assert code == 3 and "no seal policy" in out["refused"]
    assert not (root / "run").exists()


def test_without_a_catalog_nothing_is_read(tmp_path: Path) -> None:
    code, out, _ = _run(["--root", str(tmp_path), "--run"])

    assert code == 3 and "no catalog" in out["refused"]


def test_the_dry_run_names_the_keys_and_writes_nothing(root: Path) -> None:
    write(root, FNG, "MARKET", "2020-01", OLD, daily([50.0]))
    write(root, FNG, "MARKET", "2020-01", NEW, daily([50.0, 51.0]))
    write(root, BYBIT, "BTCUSDT", "2025-04", NEW, closes(T0, 1, 1.0))

    code, out, _ = _run(["--root", str(root)])

    # ten market series and one Bybit symbol in 55 months, one month with two fetch-stamped versions
    assert (code, out) == (0, {"keys": 607, "by_kind": {"series": 605, "revision": 1, "rpi": 1}, "done": 0})
    assert not (root / "run").exists()


def test_a_run_resumes_and_the_report_waits_for_every_key(root: Path) -> None:
    write(root, FNG, "MARKET", "2020-01", OLD, daily([50.0, None, 150.0]))

    code, out, _ = _run(["--root", str(root), "--run", "--limit", "100"])
    assert (code, out) == (0, {"written": 100, "done": 100, "keys": 550})
    code, report, _ = _run(["--root", str(root), "--report"])
    assert code == 3 and report["incomplete"] == 450

    code, out, _ = _run(["--root", str(root), "--run"])
    assert (code, out["written"], out["done"]) == (0, 450, 550)
    code, out, _ = _run(["--root", str(root), "--run"])
    assert (code, out["written"]) == (0, 0)

    code, report, _ = _run(["--root", str(root), "--report"])
    assert code == 0
    assert report["months_with_file"][f"{FNG}|MARKET|w1"] == 1
    assert report["series"][f"{FNG}|MARKET|w1|value"] == {
        "longest_run": 1,
        "missing_points": 28,
        "nulls": 1,
        "out_of_range": 1,
        "rows": 3,
    }
    flagged = report["open_columns"][f"{FNG}|MARKET|value|w1"]
    assert flagged["months_without_file"] == 35 and flagged["flag"] is True
    assert report["settle_days"] == 7  # no revision: no evidence, the value stays


def test_the_series_is_read_at_the_pinned_version_and_the_revision_at_every_version(root: Path) -> None:
    import hashlib

    write(root, FNG, "MARKET", "2020-01", OLD, daily([50.0, None]))
    write(root, FNG, "MARKET", "2020-01", NEW, daily([50.0, 60.0, 70.0]))
    old = root / "lake" / FNG / "2020-01" / f"MARKET-2020-01-{OLD}.parquet"
    record = {
        "format": 2,
        "entries": [[FNG, "MARKET", "2020-01", OLD, old.stat().st_size, hashlib.sha256(old.read_bytes()).hexdigest()]],
    }
    (root / "run").mkdir()
    (root / "run" / "research-vintage.json").write_text(json.dumps(record), encoding="utf-8")

    assert _run(["--root", str(root), "--run"])[0] == 0
    rows = state_rows(root)

    assert rows[f"series|{FNG}|MARKET|2020-01"]["value"]["rows"] == 2  # the pin, not the newest
    revision = rows[f"revision|{FNG}|MARKET|2020-01"]
    assert revision["versions"] == 2
    assert {k: revision["value"][k] for k in ("compared", "changed", "added", "removed")} == {
        "compared": 2,
        "changed": 1,
        "added": 1,
        "removed": 0,
    }
    assert revision["value"]["ages"] == {"31+": 1} and revision["value"]["sizes"] == {"null": 1}
    code, report, _ = _run(["--root", str(root), "--report"])
    assert code == 0
    assert report["settled_within"][FNG] == -1 and report["settle_days"] == -1


def test_a_close_from_another_venue_is_held_to_the_contract_s_close(root: Path) -> None:
    write(root, COINBASE, "SHIB-USD", "2020-01", NEW, closes(T0, 3, 0.001))  # the day's last minute is 00:02
    perp = pl.concat([closes(T0, 2, 1.0), closes(T0 + 2 * M, 1, 1.2)])  # 1000SHIBUSDT: x 1000
    write(root, KLINES, "1000SHIBUSDT", "2020-01", "20200201T000000000Z", perp)

    assert _run(["--root", str(root), "--run"])[0] == 0
    row = state_rows(root)[f"series|{COINBASE}|SHIB-USD|2020-01"]

    assert (row["close_days"], row["stale_close_days"]) == (1, 1)
    assert (row["both_minutes"], row["diverging_minutes"]) == (3, 1)
    assert row["close"]["days_without_rows"] == 30


def test_the_rpi_comparison_reads_thirty_days_on_each_side(root: Path) -> None:
    day = 1_744_761_600_000_000_000  # 2025-04-16 00:00 UTC

    def flow(before: float, after: float) -> pl.DataFrame:
        times = [day - D, day - D + M, day, day + D]
        values = [before, before, after, after]
        return pl.DataFrame(
            {"event_ns": times, "buy_quote": values, "sell_quote": values},
            schema={"event_ns": pl.Int64, "buy_quote": pl.Float64, "sell_quote": pl.Float64},
        )

    for dataset, version, after in ((BYBIT, NEW, 30.0), (FLOW, "20250501T000000000Z", 2.0)):
        write(root, dataset, "BTCUSDT", "2025-04", version, flow(1.0, after))

    assert _run(["--root", str(root), "--run"])[0] == 0
    row = state_rows(root)["rpi|BTCUSDT"]
    assert row["bybit"] == {"days_before": 1, "days_after": 2, "minutes_ratio": 0.5, "total_ratio": 15.0}
    assert row["binance"]["total_ratio"] == 1.0
    code, report, _ = _run(["--root", str(root), "--report"])
    assert code == 0
    assert report["rpi"]["BTCUSDT"]["between_sources"] == 15.0 and report["rpi"]["BTCUSDT"]["changed"] is True


def test_no_value_reaches_the_state_or_the_output(root: Path) -> None:
    write(root, FNG, "MARKET", "2020-01", OLD, daily([ODD, ODD + 1]))
    write(root, FNG, "MARKET", "2020-01", NEW, daily([ODD, ODD + 2]))
    write(root, COINBASE, "BTC-USD", "2020-01", NEW, closes(T0, 2, ODD))
    write(root, KLINES, "BTCUSDT", "2020-01", "20200201T000000000Z", closes(T0, 2, ODD))

    code, _, printed = _run(["--root", str(root), "--run"])
    assert code == 0
    code, _, report = _run(["--root", str(root), "--report"])
    assert code == 0
    state = (root / "run" / "source-audit" / "rows.jsonl").read_text(encoding="utf-8")
    for text in (printed, report, state):
        assert "12345" not in text and "12346" not in text and "12347" not in text


def test_a_refusal_comes_before_any_file_is_opened(tmp_path: Path) -> None:
    root = make_root(tmp_path / "data", research_to=T0 + 400 * D)
    folder = root / "lake" / FNG / "2020-01"
    folder.mkdir(parents=True)
    (folder / f"MARKET-2020-01-{OLD}.parquet").write_bytes(b"not a parquet file")  # opening it would fail loudly

    code, out, _ = _run(["--root", str(root), "--run"])

    assert code == 3 and "research periods" in out["refused"]


@pytest.mark.parametrize("dataset", [KLINES, FLOW, BYBIT, "deribit.trades_flow_1h"])
def test_every_dataset_the_run_can_open_is_checked(tmp_path: Path, dataset: str) -> None:
    root = make_root(tmp_path / "data")
    conn = sqlite3.connect(root / "meta" / "catalog.db")  # this dataset alone: research only up to the holdout
    conn.execute("update seal_window set to_ns = ? where dataset_id = ?", (T0 + 1096 * D, dataset))
    conn.commit()
    conn.close()

    code, out, _ = _run(["--root", str(root), "--run"])

    assert code == 3 and out["refused"].startswith(f"{dataset}: month 2024-12")
    assert not (root / "run").exists()


def test_a_month_half_inside_a_research_period_is_refused(tmp_path: Path) -> None:
    root = make_root(tmp_path / "data", research_to=T0 + 15 * D)  # the period ends in the middle of 2020-01

    code, out, _ = _run(["--root", str(root), "--run"])

    assert code == 3 and "month 2020-01 reaches outside" in out["refused"]


def test_a_failure_names_the_key_and_the_error_type_only(root: Path) -> None:
    text = pl.DataFrame({"event_ns": [T0, T0 + D], "value": ["abc987", "5"]})
    write(root, FNG, "MARKET", "2020-01", OLD, text)
    folder = root / "lake" / FNG / "2020-02"
    folder.mkdir(parents=True)
    (folder / f"MARKET-2020-02-{OLD}.parquet").write_bytes(b"abc987 is not a parquet file")

    code, out, printed = _run(["--root", str(root), "--run"])

    assert code == 3
    assert out["key"] == f"series|{FNG}|MARKET|2020-02" and set(out) == {"refused", "key", "written"}
    assert "abc987" not in printed
    row = state_rows(root)[f"series|{FNG}|MARKET|2020-01"]
    assert row["value"] == {"not_numeric": True}  # a text column is counted as such, never cast
    assert "abc987" not in (root / "run" / "source-audit" / "rows.jsonl").read_text(encoding="utf-8")


def test_a_file_without_the_column_is_reported_and_flags_an_open_column(root: Path) -> None:
    for month in TOOL["months_of"]("w1"):
        write(root, FNG, "MARKET", month, OLD, daily([1.0], column="other"))

    assert _run(["--root", str(root), "--run"])[0] == 0
    code, report, _ = _run(["--root", str(root), "--report"])

    assert code == 0
    assert report["months_without_column"][f"{FNG}|MARKET|w1|value"] == 36
    flagged = report["open_columns"][f"{FNG}|MARKET|value|w1"]
    assert flagged["months_without_column"] == 36 and flagged["flag"] is True


def test_a_version_that_appears_after_the_run_makes_the_report_incomplete(root: Path) -> None:
    write(root, FNG, "MARKET", "2020-01", OLD, daily([50.0]))
    write(root, FNG, "MARKET", "2020-02", OLD, daily([50.0]))
    assert _run(["--root", str(root), "--run"])[0] == 0
    assert _run(["--root", str(root), "--report"])[0] == 0

    write(root, FNG, "MARKET", "2020-01", NEW, daily([50.0, 60.0]))  # a fetch wrote beside the audit

    code, report, _ = _run(["--root", str(root), "--report"])
    assert code == 3
    assert report["incomplete"] == 2  # the series row read another version; the revision key is new
    code, out, _ = _run(["--root", str(root), "--run"])
    assert (code, out["written"]) == (0, 2)
    assert state_rows(root)[f"series|{FNG}|MARKET|2020-01"]["value"]["rows"] == 2
    assert _run(["--root", str(root), "--report"])[0] == 0


def test_a_close_row_is_stale_when_the_contract_s_klines_arrive_later(root: Path) -> None:
    write(root, COINBASE, "BTC-USD", "2020-01", NEW, closes(T0, 2, 1.0))
    assert _run(["--root", str(root), "--run"])[0] == 0
    write(root, KLINES, "BTCUSDT", "2020-01", "20200201T000000000Z", closes(T0, 2, 1.0))

    code, report, _ = _run(["--root", str(root), "--report"])

    assert code == 3 and report["first_missing"] == [f"series|{COINBASE}|BTC-USD|2020-01"]


def test_a_pair_of_versions_that_cannot_be_compared_is_counted(root: Path) -> None:
    write(root, FNG, "MARKET", "2020-01", OLD, daily([1.0], column="other"))
    write(root, FNG, "MARKET", "2020-01", NEW, daily([1.0]))

    assert _run(["--root", str(root), "--run"])[0] == 0
    code, report, _ = _run(["--root", str(root), "--report"])

    assert code == 0
    total = report["revisions"][f"{FNG}|value"]
    assert (total["months"], total["compared"], total["skipped_pairs"]) == (1, 0, 1)


def test_an_rpi_comparison_without_the_other_source_says_so(root: Path) -> None:
    day = 1_744_761_600_000_000_000
    flow = pl.DataFrame(
        {"event_ns": [day - D, day], "buy_quote": [1.0, 2.0], "sell_quote": [1.0, 2.0]},
        schema={"event_ns": pl.Int64, "buy_quote": pl.Float64, "sell_quote": pl.Float64},
    )
    write(root, BYBIT, "BTCUSDT", "2025-04", NEW, flow)

    assert _run(["--root", str(root), "--run"])[0] == 0
    code, report, _ = _run(["--root", str(root), "--report"])

    assert code == 0
    assert report["rpi"]["BTCUSDT"]["binance"] is None
    assert report["rpi"]["BTCUSDT"]["between_sources"] is None and report["rpi"]["BTCUSDT"]["changed"] is None


def test_the_contract_prefixes_are_the_universe_s() -> None:
    from quant_research.catalog import universe_load

    known = cast("dict[str, float]", vars(universe_load)["_MULTIPLIER"])
    assert set(TOOL["PREFIXES"]) == {"", *known}


def test_a_close_without_a_contract_is_counted(root: Path) -> None:
    write(root, COINBASE, "DOGE-USD", "2020-01", NEW, closes(T0, 2, 1.0))  # no USDT klines for it in the month
    write(root, COINBASE, "PEPE-USD", "2020-01", NEW, closes(T0, 2, 0.001))
    write(root, KLINES, "1000000PEPEUSDT", "2020-01", "20200201T000000000Z", closes(T0, 2, 1000.0))

    assert _run(["--root", str(root), "--run"])[0] == 0
    rows = state_rows(root)

    assert rows[f"series|{COINBASE}|DOGE-USD|2020-01"]["no_contract"] is True
    assert rows[f"series|{COINBASE}|PEPE-USD|2020-01"]["both_minutes"] == 2  # every prefix the universe knows
    code, report, _ = _run(["--root", str(root), "--report"])
    assert code == 0 and report["close"][f"{COINBASE}|DOGE-USD|w1"]["months_without_contract"] == 1


def test_a_cut_last_state_line_is_read_as_missing_and_a_broken_one_is_refused(root: Path) -> None:
    write(root, FNG, "MARKET", "2020-01", OLD, daily([50.0]))
    assert _run(["--root", str(root), "--run", "--limit", "3"])[0] == 0
    state = root / "run" / "source-audit" / "rows.jsonl"
    whole = state.read_text(encoding="utf-8")

    state.write_text(whole + '{"key": "series|cut', encoding="utf-8")  # the process died inside a write
    code, out, _ = _run(["--root", str(root)])
    assert (code, out["done"]) == (0, 3)
    code, out, _ = _run(["--root", str(root), "--run", "--limit", "1"])
    assert (code, out["done"]) == (0, 4)
    assert len(state_rows(root)) == 4  # the cut line was dropped before the new row was appended

    state.write_text("{broken\n" + whole, encoding="utf-8")
    code, out, _ = _run(["--root", str(root), "--report"])
    assert code == 3 and "state" in out["refused"]


def test_a_catalog_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    (tmp_path / "meta").mkdir()
    sqlite3.connect(tmp_path / "meta" / "catalog.db").close()  # no table at all

    code, out, _ = _run(["--root", str(tmp_path), "--run"])

    assert code == 3 and "refused" in out


def test_the_report_gives_the_longest_run_of_the_window_not_the_sum_of_the_months(root: Path) -> None:
    write(root, FNG, "MARKET", "2020-01", OLD, daily([5.0, 5.0, 5.0, 6.0]))
    february = daily([7.0, 7.0]).with_columns(pl.col("event_ns") + 31 * D)
    write(root, FNG, "MARKET", "2020-02", OLD, february)

    assert _run(["--root", str(root), "--run"])[0] == 0
    code, report, _ = _run(["--root", str(root), "--report"])

    assert code == 0
    counts = report["series"][f"{FNG}|MARKET|w1|value"]
    assert (counts["rows"], counts["longest_run"]) == (6, 3)
