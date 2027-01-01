"""datafill: tools/reconcile_missing_months.py on a temp root with a fake source listing (no network)."""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import httpx

from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog, Instrument
from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "reconcile_missing_months.py"))
KLINES = "binance.um.bulk.klines_1m"
MARK = "binance.um.bulk.mark_klines_1m"
FUNDING = "binance.um.bulk.funding"


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


def _ns(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def _touch(root: Path, dataset: str, symbol: str, month: str) -> None:
    folder = root / "lake" / dataset / month
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{symbol}-{month}-20260101T000000000Z.parquet").touch()


def _root(tmp_path: Path) -> Path:
    """AUSDT a member 2022-04 .. 2022-06 (its files end 2022-05), BUSDT a member 2022-05 with every file."""
    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    a = catalog.add_instrument(Instrument("binance", "AUSDT", "A", "USDT", "usdm_perp"))
    b = catalog.add_instrument(Instrument("binance", "BUSDT", "B", "USDT", "usdm_perp"))
    catalog.add_membership(a, PIT_RULE_V2, from_ns=_ns(2022, 4), to_ns=_ns(2022, 7))
    catalog.add_membership(b, PIT_RULE_V2, from_ns=_ns(2022, 5), to_ns=_ns(2022, 6))
    catalog.close()
    for dataset in tuple(cast("dict[str, object]", TOOL["SOURCES"])):
        _touch(tmp_path, dataset, "BUSDT", "2022-05")
        _touch(tmp_path, dataset, "AUSDT", "2022-04")
        if dataset != MARK:
            _touch(tmp_path, dataset, "AUSDT", "2022-05")
    return tmp_path


def _lister(asked: list[str]) -> object:
    def keys(prefix: str) -> list[str]:
        asked.append(prefix)
        symbol = prefix.split("/")[5]
        if "/monthly/markPriceKlines/" in prefix:  # the source HAS the month the lake lacks
            return [f"{prefix}{symbol}-1m-2022-04.zip", f"{prefix}{symbol}-1m-2022-05.zip"]
        if "/daily/klines/" in prefix:  # a daily archive in a month without a monthly one
            return [f"{prefix}{symbol}-1m-2022-06-02.zip"]
        if "/monthly/" in prefix:
            name = "fundingRate" if "fundingRate" in prefix else "1m"
            return [f"{prefix}{symbol}-{name}-2022-04.zip", f"{prefix}{symbol}-{name}-2022-05.zip"]
        return []

    return keys


def test_run_classifies_every_missing_member_month_and_asks_only_for_symbols_with_one(tmp_path: Path) -> None:
    root = _root(tmp_path)
    asked: list[str] = []
    result = cast("dict[str, object]", _fn("run")(root, _lister(asked), pause=0.0))
    rows = cast("list[dict[str, object]]", result["rows"])
    got = {(r["dataset"], r["symbol"], r["month"]): r["class"] for r in rows}
    assert got[(MARK, "AUSDT", "2022-05")] == "monthly_available"
    assert got[(MARK, "AUSDT", "2022-06")] == "source_absent"
    assert got[(KLINES, "AUSDT", "2022-06")] == "daily_only"
    assert got[(FUNDING, "AUSDT", "2022-06")] == "source_absent"
    assert not [key for key in got if key[1] == "BUSDT"]  # nothing missing, so never listed
    assert asked and all("/AUSDT/" in prefix for prefix in asked)
    assert not [p for p in asked if "/daily/fundingRate/" in p]  # funding has no daily archive
    counts = cast("dict[str, dict[str, int]]", result["counts"])
    assert counts[MARK] == {"monthly_available": 1, "daily_only": 0, "source_absent": 1, "listing_contradiction": 0}
    assert counts[KLINES] == {"monthly_available": 0, "daily_only": 1, "source_absent": 0, "listing_contradiction": 0}
    klines_row = next(r for r in rows if r["dataset"] == KLINES)
    assert klines_row["source_last_month"] == "2022-05" and klines_row["source_last_day"] == "2022-06-02"
    assert result["member_months"] == 4  # AUSDT 2022-04..06 and BUSDT 2022-05


def test_run_never_counts_a_month_outside_the_research_windows(tmp_path: Path) -> None:
    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    a = catalog.add_instrument(Instrument("binance", "AUSDT", "A", "USDT", "usdm_perp"))
    catalog.add_membership(a, PIT_RULE_V2, from_ns=_ns(2022, 12), to_ns=_ns(2023, 3))  # into the holdout
    catalog.close()
    asked: list[str] = []
    result = cast("dict[str, object]", _fn("run")(tmp_path, _lister(asked), pause=0.0))
    months = {r["month"] for r in cast("list[dict[str, object]]", result["rows"])}
    assert months == {"2022-12"}


def test_main_refuses_a_listing_failure_and_writes_nothing(tmp_path: Path) -> None:
    root = _root(tmp_path)
    main = _fn("main")

    def broken(prefix: str) -> list[str]:
        raise httpx.HTTPError(f"S3 listing of {prefix!r} is not a ListBucketResult")

    saved = main.__globals__["source_lister"]
    main.__globals__["source_lister"] = lambda: contextlib.nullcontext(broken)
    try:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(["--root", str(root), "--write"])
    finally:
        main.__globals__["source_lister"] = saved
    assert code == 3
    assert "ListBucketResult" in json.loads(buffer.getvalue())["refused"]
    assert not (root / "run").exists()


def test_main_writes_one_result_file_and_never_overwrites(tmp_path: Path) -> None:
    root = _root(tmp_path)
    main = _fn("main")
    asked: list[str] = []
    saved = main.__globals__["source_lister"]
    main.__globals__["source_lister"] = lambda: contextlib.nullcontext(_lister(asked))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["--root", str(root), "--write", "--pause", "0"]) == 0
        files = sorted((root / "run" / "missing-months").iterdir())
        assert len(files) == 1 and files[0].name.startswith("reconcile-")
        saved_rows = json.loads(files[0].read_text(encoding="utf-8"))
        assert saved_rows["counts"][MARK]["monthly_available"] == 1
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):  # dry run: prints, writes nothing more
            assert main(["--root", str(root), "--pause", "0"]) == 0
        assert sorted((root / "run" / "missing-months").iterdir()) == files
        assert json.loads(buffer.getvalue())["counts"] == saved_rows["counts"]
    finally:
        main.__globals__["source_lister"] = saved


def test_main_refuses_a_root_without_a_catalog(tmp_path: Path) -> None:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _fn("main")(["--root", str(tmp_path)])
    assert code == 3 and "no catalog" in json.loads(buffer.getvalue())["refused"]
    assert list(tmp_path.iterdir()) == []


def test_run_refuses_an_empty_listing_for_a_symbol_the_lake_holds(tmp_path: Path) -> None:
    """A wrong folder name gives a valid empty listing: that is a contradiction, never "the source has nothing"."""
    root = _root(tmp_path)

    def nothing(prefix: str) -> list[str]:
        return []

    result = cast("dict[str, object]", _fn("run")(root, nothing, pause=0.0))
    rows = cast("list[dict[str, object]]", result["rows"])
    assert rows and all(r["class"] == "listing_contradiction" and r["absent"] is None for r in rows)
    counts = cast("dict[str, dict[str, int]]", result["counts"])
    assert counts[FUNDING]["source_absent"] == 0 and counts[FUNDING]["listing_contradiction"] == 1
    assert "AUSDT" in str(result["refused"]) and "lists nothing" in str(result["refused"])
    # the run went on to the end (every dataset has its rows) and main refuses it without saving
    assert {r["dataset"] for r in rows} == set(cast("dict[str, object]", TOOL["SOURCES"]))
    main = _fn("main")
    saved = main.__globals__["source_lister"]
    main.__globals__["source_lister"] = lambda: contextlib.nullcontext(nothing)
    try:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(["--root", str(root), "--write", "--pause", "0"])
    finally:
        main.__globals__["source_lister"] = saved
    assert code == 3 and json.loads(buffer.getvalue())["rows"]
    assert not (root / "run").exists()


def test_an_absent_month_is_after_the_contract_only_when_the_futures_listing_ended_before_it(tmp_path: Path) -> None:
    """Funding has no daily listing: its `after_last` alone cannot say the contract was gone that month."""
    root = _root(tmp_path)
    _touch(root, KLINES, "AUSDT", "2022-06")  # the lake has the futures bars of the month funding lacks
    asked: list[str] = []
    result = cast("dict[str, object]", _fn("run")(root, _lister(asked), pause=0.0))
    rows = cast("list[dict[str, object]]", result["rows"])
    funding = next(r for r in rows if r["dataset"] == FUNDING and r["month"] == "2022-06")
    # the fake source lists futures days up to 2022-06-02: the contract was alive in 2022-06
    assert funding["absent"] == "after_last" and funding["contract_last"] == "2022-06"
    assert funding["after_contract"] is False
    mark = next(r for r in rows if r["dataset"] == MARK and r["month"] == "2022-06")
    assert mark["after_contract"] is False
    ended = cast("dict[str, dict[str, int]]", result["contract_counts"])
    assert ended[FUNDING] == {"after_contract": 0, "contract_listed": 1, "unknown": 0}
    assert len(asked) == len(set(asked))  # one request per prefix, the futures listing is not asked twice


def test_an_absent_month_after_the_last_futures_archive_is_after_the_contract(tmp_path: Path) -> None:
    root = _root(tmp_path)
    inner = cast("types.FunctionType", _lister([]))

    def lister(prefix: str) -> list[str]:
        return [] if "/daily/klines/" in prefix else cast("list[str]", inner(prefix))  # futures end 2022-05

    result = cast("dict[str, object]", _fn("run")(root, lister, pause=0.0))
    rows = cast("list[dict[str, object]]", result["rows"])
    funding = next(r for r in rows if r["dataset"] == FUNDING and r["month"] == "2022-06")
    assert funding["contract_last"] == "2022-05" and funding["after_contract"] is True
    assert (funding["source_first"], funding["source_last"]) == ("2022-04", "2022-05")
    ended = cast("dict[str, dict[str, int]]", result["contract_counts"])
    assert ended[FUNDING] == {"after_contract": 1, "contract_listed": 0, "unknown": 0}


def test_run_gives_the_span_the_absent_kind_was_decided_on(tmp_path: Path) -> None:
    """`before_first` and `gap_inside` at tool level, with the covered span (months and days) in the row."""
    root = _root(tmp_path)

    def lister(prefix: str) -> list[str]:
        if "/monthly/fundingRate/" in prefix:  # the source starts after the missing month
            return [f"{prefix}AUSDT-fundingRate-2022-07.zip", f"{prefix}AUSDT-fundingRate-2022-09.zip"]
        if "/monthly/markPriceKlines/" in prefix:
            return [f"{prefix}AUSDT-1m-2022-04.zip"]
        if "/daily/markPriceKlines/" in prefix:  # a day after the missing months: they are a gap inside
            return [f"{prefix}AUSDT-1m-2022-08-01.zip"]
        if "/monthly/" in prefix:
            return [f"{prefix}AUSDT-1m-2022-04.zip", f"{prefix}AUSDT-1m-2022-05.zip"]
        return []

    result = cast("dict[str, object]", _fn("run")(root, lister, pause=0.0))
    rows = cast("list[dict[str, object]]", result["rows"])
    funding = next(r for r in rows if r["dataset"] == FUNDING)
    assert (funding["absent"], funding["source_first"], funding["source_last"]) == (
        "before_first",
        "2022-07",
        "2022-09",
    )
    mark = [r for r in rows if r["dataset"] == MARK]
    assert {(r["month"], r["absent"]) for r in mark} == {("2022-05", "gap_inside"), ("2022-06", "gap_inside")}
    assert {(r["source_first"], r["source_last"]) for r in mark} == {("2022-04", "2022-08")}


def test_run_marks_why_each_absent_month_is_absent(tmp_path: Path) -> None:
    root = _root(tmp_path)
    catalog = Catalog.open(root / "meta" / "catalog.db")
    c = catalog.add_instrument(Instrument("binance", "CUSDT", "C", "USDT", "usdm_perp"))
    catalog.add_membership(c, PIT_RULE_V2, from_ns=_ns(2022, 5), to_ns=_ns(2022, 6))  # no lake file at all
    catalog.close()
    inner = cast("types.FunctionType", _lister([]))

    def lister(prefix: str) -> list[str]:
        return [] if "/CUSDT/" in prefix else cast("list[str]", inner(prefix))

    result = cast("dict[str, object]", _fn("run")(root, lister, pause=0.0))
    rows = cast("list[dict[str, object]]", result["rows"])
    kinds = {(r["dataset"], r["symbol"], r["month"]): r["absent"] for r in rows}
    assert kinds[(FUNDING, "AUSDT", "2022-06")] == "after_last"
    assert kinds[(FUNDING, "CUSDT", "2022-05")] == "no_listing"
    assert kinds[(MARK, "AUSDT", "2022-05")] is None  # monthly_available: not absent
    row = next(r for r in rows if r["dataset"] == FUNDING and r["symbol"] == "AUSDT")
    assert row["source_first"] == "2022-04"
    absent = cast("dict[str, dict[str, int]]", result["absent_counts"])
    assert absent[FUNDING] == {"after_last": 1, "before_first": 0, "gap_inside": 0, "no_listing": 1}
    # CUSDT has no futures listing either: unknown, never "the contract was listed"; and with no futures file in the
    # lake that empty listing is no contradiction
    assert "refused" not in result
    ended = cast("dict[str, dict[str, int]]", result["contract_counts"])
    assert ended[FUNDING] == {"after_contract": 0, "contract_listed": 1, "unknown": 1}


def test_a_month_before_the_futures_listing_starts_is_not_counted_as_contract_listed(tmp_path: Path) -> None:
    root = _root(tmp_path)

    def lister(prefix: str) -> list[str]:
        if "/monthly/klines/" in prefix:  # the futures listing starts after the missing months
            return [f"{prefix}AUSDT-1m-2022-08.zip"]
        if "/monthly/fundingRate/" in prefix:
            return [f"{prefix}AUSDT-fundingRate-2022-04.zip", f"{prefix}AUSDT-fundingRate-2022-05.zip"]
        if "/monthly/" in prefix:
            return [f"{prefix}AUSDT-1m-2022-04.zip", f"{prefix}AUSDT-1m-2022-05.zip"]
        return []

    result = cast("dict[str, object]", _fn("run")(root, lister, pause=0.0))
    rows = cast("list[dict[str, object]]", result["rows"])
    funding = next(r for r in rows if r["dataset"] == FUNDING and r["month"] == "2022-06")
    assert (funding["contract_first"], funding["contract_last"]) == ("2022-08", "2022-08")
    assert funding["after_contract"] is False
    ended = cast("dict[str, dict[str, int]]", result["contract_counts"])
    assert ended[FUNDING] == {"after_contract": 0, "contract_listed": 0, "unknown": 1}


def test_an_empty_futures_listing_read_only_as_the_reference_is_a_contradiction_too(tmp_path: Path) -> None:
    """Futures files all in the lake, another dataset missing, and the futures listing comes back empty."""
    root = _root(tmp_path)
    _touch(root, KLINES, "AUSDT", "2022-06")  # no futures month is missing
    inner = cast("types.FunctionType", _lister([]))

    def lister(prefix: str) -> list[str]:
        return [] if "/klines/" in prefix else cast("list[str]", inner(prefix))

    result = cast("dict[str, object]", _fn("run")(root, lister, pause=0.0))
    assert "AUSDT" in str(result["refused"]) and KLINES in str(result["refused"])
    rows = cast("list[dict[str, object]]", result["rows"])
    assert all(r["contract_last"] is None and r["after_contract"] is None for r in rows)


def test_run_refuses_windows_outside_the_research_windows(tmp_path: Path) -> None:
    root = _root(tmp_path)
    run = _fn("run")
    saved = run.__globals__["WINDOWS"]
    run.__globals__["WINDOWS"] = {"h": ((2023, 1), (2023, 3))}  # a holdout span
    try:
        run(root, _lister([]), pause=0.0)
    except ValueError as e:
        assert "not inside a research window" in str(e)
    else:
        raise AssertionError("a holdout window was accepted")
    finally:
        run.__globals__["WINDOWS"] = saved


def test_main_prints_the_result_even_when_it_cannot_be_saved(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "run").mkdir()
    (root / "run" / "missing-months").write_text("in the way", encoding="utf-8")  # a file where the folder goes
    main = _fn("main")
    saved = main.__globals__["source_lister"]
    main.__globals__["source_lister"] = lambda: contextlib.nullcontext(_lister([]))
    try:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(["--root", str(root), "--write", "--pause", "0"])
    finally:
        main.__globals__["source_lister"] = saved
    assert code == 3
    printed = json.loads(buffer.getvalue())
    assert printed["counts"][MARK]["monthly_available"] == 1 and "not saved" in printed["refused"]


# --- univ3: `--rule v2|v3` ---------------------------------------------------------------------------------------


def _root_v3(tmp_path: Path) -> Path:
    """`_root` plus rule v3: AUSDT a member 2022-04 .. 2022-05 only (v3 cut the month its files end before)."""
    root = _root(tmp_path)
    catalog = Catalog.open(root / "meta" / "catalog.db")
    row = catalog.conn.execute("select instrument_id from instrument where venue_symbol = 'AUSDT'").fetchone()
    catalog.add_membership(int(row[0]), PIT_RULE_V3, from_ns=_ns(2022, 4), to_ns=_ns(2022, 6))
    catalog.close()
    return root


def test_rule_v3_takes_the_v3_member_months_and_the_default_stays_v2(tmp_path: Path) -> None:
    root = _root_v3(tmp_path)
    run = _fn("run")
    v2 = cast("dict[str, object]", run(root, _lister([]), pause=0.0))
    v3 = cast("dict[str, object]", run(root, _lister([]), pause=0.0, rule=PIT_RULE_V3))
    assert (v2["universe"], v2["members"], v2["member_months"]) == (PIT_RULE_V2, 2, 4)
    assert (v3["universe"], v3["members"], v3["member_months"]) == (PIT_RULE_V3, 1, 2)
    months = {(r["dataset"], r["month"]) for r in cast("list[dict[str, object]]", v3["rows"])}
    assert months == {(MARK, "2022-05")}  # 2022-06 is no member month of v3, so it is not missing there
    assert (KLINES, "2022-06") in {(r["dataset"], r["month"]) for r in cast("list[dict[str, object]]", v2["rows"])}


def test_rule_v3_saves_under_its_own_folder_and_a_rule_without_rows_is_refused_by_its_name(tmp_path: Path) -> None:
    (tmp_path / "both").mkdir()
    (tmp_path / "v2").mkdir()
    root = _root_v3(tmp_path / "both")
    main = _fn("main")
    saved = main.__globals__["source_lister"]
    main.__globals__["source_lister"] = lambda: contextlib.nullcontext(_lister([]))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["--root", str(root), "--write", "--pause", "0"]) == 0  # the default: v2, the old folder
        old = sorted((root / "run" / "missing-months").iterdir())
        before = old[0].read_bytes()
        assert len(old) == 1 and json.loads(before)["universe"] == PIT_RULE_V2
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["--root", str(root), "--write", "--pause", "0", "--rule", "v3"]) == 0
        own = sorted((root / "run" / "missing-months-v3").iterdir())
        assert len(own) == 1 and own[0].name.startswith("reconcile-")
        assert json.loads(own[0].read_text(encoding="utf-8"))["universe"] == PIT_RULE_V3
        assert sorted((root / "run" / "missing-months").iterdir()) == old and old[0].read_bytes() == before
        only_v2 = _root(tmp_path / "v2")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(["--root", str(only_v2), "--write", "--pause", "0", "--rule", "v3"])
        assert code == 3 and PIT_RULE_V3 in json.loads(buffer.getvalue())["refused"]
        assert not (only_v2 / "run").exists()
    finally:
        main.__globals__["source_lister"] = saved
