"""datafill: tools/count_dead_bars.py on a temp root (hand-made 1m files, no network)."""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import types
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import numpy as np
import polars as pl

from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog, Instrument
from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3
from quant_research.data.lake import write_frame

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "count_dead_bars.py"))
KLINES = "binance.um.bulk.klines_1m"
MINUTE = 60 * 10**9
DAY = 1440 * MINUTE


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


def _ns(year: int, month: int) -> int:
    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def _month(root: Path, symbol: str, year: int, month: int, volumes: np.ndarray) -> None:
    n = volumes.shape[0]
    frame = pl.DataFrame(
        {
            "event_ns": _ns(year, month) + np.arange(n, dtype=np.int64) * MINUTE,
            "open": np.full(n, 100.0),
            "high": np.full(n, 100.0),
            "low": np.full(n, 100.0),
            "close": np.full(n, 100.0),
            "volume": volumes,
            "quote_volume": volumes * 100.0,
        }
    )
    name = f"{year}-{month:02d}"
    write_frame(frame, root / "lake" / KLINES / name / f"{symbol}-{name}-v1.parquet", symbol=symbol)


def _root(tmp_path: Path) -> Path:
    """AUSDT: 2022-04 two days, the second day's first 4 hours untraded (a live gap). BUSDT: 2022-04 two days,
    traded on the first only (a tail); a member in 2022-05 without a file. Holdout month 2023-01 has a file."""
    (tmp_path / "meta").mkdir(parents=True)
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    a = catalog.add_instrument(Instrument("binance", "AUSDT", "A", "USDT", "usdm_perp"))
    b = catalog.add_instrument(Instrument("binance", "BUSDT", "B", "USDT", "usdm_perp"))
    catalog.add_membership(a, PIT_RULE_V2, from_ns=_ns(2022, 4), to_ns=_ns(2022, 5))
    catalog.add_membership(b, PIT_RULE_V2, from_ns=_ns(2022, 4), to_ns=_ns(2022, 6))
    catalog.close()
    live = np.ones(2880)
    live[1440 : 1440 + 240] = 0.0
    _month(tmp_path, "AUSDT", 2022, 4, live)
    tail = np.ones(2880)
    tail[1440:] = 0.0
    _month(tmp_path, "BUSDT", 2022, 4, tail)
    _month(tmp_path, "BUSDT", 2023, 1, np.zeros(1440))  # a holdout month: never a key
    return tmp_path


def _summary(result: dict[str, object], timeframe: str, window: str = "w1") -> dict[str, object]:
    rows = cast("list[dict[str, object]]", result["summary"])
    return next(r for r in rows if r["timeframe"] == timeframe and r["window"] == window)


def test_plan_only_reads_nothing_and_names_the_member_months(tmp_path: Path) -> None:
    root = _root(tmp_path)
    result = cast("dict[str, object]", _fn("run")(root, write=False, limit=None))
    assert result == {"universe": PIT_RULE_V2, "keys": 3, "done": 0, "to_read": 3}
    assert not (root / "run").exists()


def test_run_counts_live_gaps_and_tails_at_each_timeframe(tmp_path: Path) -> None:
    root = _root(tmp_path)
    result = cast("dict[str, object]", _fn("run")(root, write=True, limit=None))
    assert result["complete"] is True and result["done"] == 3
    hour = _summary(result, "1h")
    assert hour["member_bars"] == 96  # two symbols x two days of 24 bars
    assert hour["dead_bars"] == 4 + 24
    assert hour["live_gap_bars"] == 4 and hour["tail_bars"] == 24
    assert hour["live_gap_symbols"] == ["AUSDT"]
    assert hour["dead_symbol_days"] == 2 and hour["dead_symbols"] == 2
    assert hour["member_months_without_file"] == 1  # BUSDT 2022-05
    four = _summary(result, "4h")
    assert (four["dead_bars"], four["live_gap_bars"], four["tail_bars"]) == (1 + 6, 1, 6)
    day = _summary(result, "1d")
    assert (day["member_bars"], day["dead_bars"], day["live_gap_bars"], day["tail_bars"]) == (4, 1, 0, 1)
    assert _summary(result, "1h", "w2")["member_bars"] == 0
    state = (root / "run" / "dead-bars" / "rows.jsonl").read_text(encoding="utf-8").splitlines()
    assert {(json.loads(x)["symbol"], json.loads(x)["month"]) for x in state} == {
        ("AUSDT", "2022-04"),
        ("BUSDT", "2022-04"),
        ("BUSDT", "2022-05"),
    }  # the holdout file was never a key


def test_run_resumes_from_the_state_and_decides_complete_from_the_plan(tmp_path: Path) -> None:
    root = _root(tmp_path)
    run = _fn("run")
    first = cast("dict[str, object]", run(root, write=True, limit=1))
    assert first["done"] == 1 and first["complete"] is False and "summary" not in first
    second = cast("dict[str, object]", run(root, write=True, limit=None))
    assert second["done"] == 3 and second["complete"] is True
    lines = (root / "run" / "dead-bars" / "rows.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3  # the first key was not read again
    whole = cast("dict[str, object]", run(_root(tmp_path / "again"), write=True, limit=None))
    assert second["summary"] == whole["summary"]


def test_count_one_refuses_a_month_outside_the_windows(tmp_path: Path) -> None:
    root = _root(tmp_path)
    try:
        _fn("count_one")(root, "BUSDT", "2023-01", [(0, None)])
    except ValueError as e:
        assert "no research window" in str(e)
    else:
        raise AssertionError("a holdout month was read")


def test_main_refuses_a_root_without_a_catalog_and_writes_nothing(tmp_path: Path) -> None:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _fn("main")(["--root", str(tmp_path), "--write"])
    assert code == 3 and "no catalog" in json.loads(buffer.getvalue())["refused"]
    assert list(tmp_path.iterdir()) == []


def test_main_prints_the_summary_when_every_key_has_a_row(tmp_path: Path) -> None:
    root = _root(tmp_path)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _fn("main")(["--root", str(root), "--write"])
    assert code == 0
    printed = json.loads(buffer.getvalue())
    assert printed["complete"] is True and len(printed["summary"]) == 6


def test_a_tail_in_one_window_is_not_a_live_gap_because_the_name_trades_again_in_the_other(tmp_path: Path) -> None:
    root = _root(tmp_path)
    catalog = Catalog.open(root / "meta" / "catalog.db")
    row = catalog.conn.execute("select instrument_id from instrument where venue_symbol = 'BUSDT'").fetchone()
    catalog.add_membership(int(row[0]), PIT_RULE_V2, from_ns=_ns(2025, 3), to_ns=_ns(2025, 4))
    catalog.close()
    _month(root, "BUSDT", 2025, 3, np.ones(1440))  # the same name trades in w2
    result = cast("dict[str, object]", _fn("run")(root, write=True, limit=None))
    day = _summary(result, "1d")
    assert (day["dead_bars"], day["live_gap_bars"], day["tail_bars"]) == (1, 0, 1)
    hour = _summary(result, "1h")
    assert (hour["live_gap_bars"], hour["tail_bars"]) == (4, 24) and hour["live_gap_symbols"] == ["AUSDT"]
    assert _summary(result, "1h", "w2")["dead_bars"] == 0


def test_a_line_cut_off_by_a_crash_is_dropped_and_its_key_read_again(tmp_path: Path) -> None:
    root = _root(tmp_path)
    run = _fn("run")
    whole = cast("dict[str, object]", run(root, write=True, limit=None))
    state = root / "run" / "dead-bars" / "rows.jsonl"
    lines = state.read_text(encoding="utf-8").splitlines()
    state.write_text(lines[0] + "\n" + lines[1][: len(lines[1]) // 2], encoding="utf-8")  # died mid-line
    plan_only = cast("dict[str, object]", run(root, write=False, limit=None))
    assert plan_only["done"] == 1 and plan_only["to_read"] == 2
    again = cast("dict[str, object]", run(root, write=True, limit=None))
    assert again["complete"] is True and again["summary"] == whole["summary"]
    text = state.read_text(encoding="utf-8")
    assert text.endswith("\n") and len(text.splitlines()) == 3
    assert all(json.loads(line)["symbol"] for line in text.splitlines())  # no broken line left behind


def test_summary_counts_bars_without_a_volume_value_apart_from_dead_bars(tmp_path: Path) -> None:
    root = _root(tmp_path)
    name = "2022-04"
    frame = pl.DataFrame(
        {
            "event_ns": _ns(2022, 4) + np.arange(120, dtype=np.int64) * MINUTE,
            "close": np.full(120, 100.0),
            "quote_volume": pl.Series([None] * 60 + [1.0] * 60, dtype=pl.Float64),
        }
    )
    write_frame(frame, root / "lake" / KLINES / name / f"AUSDT-{name}-v2.parquet", symbol="AUSDT")  # newer version
    result = cast("dict[str, object]", _fn("run")(root, write=True, limit=None))
    hour = _summary(result, "1h")
    assert hour["unknown_bars"] == 1 and hour["live_gap_bars"] == 0 and hour["tail_bars"] == 24
    state = (root / "run" / "dead-bars" / "rows.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(state[0])["file"] == f"AUSDT-{name}-v2.parquet"  # the row names the version it read


def test_run_refuses_windows_outside_the_research_windows(tmp_path: Path) -> None:
    root = _root(tmp_path)
    run = _fn("run")
    saved = run.__globals__["WINDOWS"]
    run.__globals__["WINDOWS"] = {"h": ((2023, 1), (2023, 3))}
    try:
        run(root, write=False, limit=None)
    except ValueError as e:
        assert "not inside a research window" in str(e)
    else:
        raise AssertionError("a holdout window was accepted")
    finally:
        run.__globals__["WINDOWS"] = saved


def test_main_exits_2_while_another_research_process_holds_the_lock(tmp_path: Path) -> None:
    from quant_research.capture.lock import InstanceLock

    root = _root(tmp_path)
    buffer = io.StringIO()
    with InstanceLock(root / "run" / "research.lock"), contextlib.redirect_stdout(buffer):
        code = _fn("main")(["--root", str(root), "--write"])
    assert code == 2 and "research.lock" in json.loads(buffer.getvalue())["refused"]
    assert not (root / "run" / "dead-bars" / "rows.jsonl").exists()


def test_main_refuses_a_negative_limit(tmp_path: Path) -> None:
    root = _root(tmp_path)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _fn("main")(["--root", str(root), "--write", "--limit", "-1"])
    assert code == 3 and "limit" in json.loads(buffer.getvalue())["refused"]


def test_a_line_cut_inside_a_multibyte_symbol_is_dropped_too(tmp_path: Path) -> None:
    root = _root(tmp_path)
    run = _fn("run")
    whole = cast("dict[str, object]", run(root, write=True, limit=None))
    state = root / "run" / "dead-bars" / "rows.jsonl"
    first = state.read_bytes().split(b"\x0a")[0]
    cut = json.dumps({"month": "2022-04", "symbol": "币安人生USDT"}, ensure_ascii=False).encode("utf-8")
    at = cut.index("币".encode()) + 1  # inside the first character's bytes
    state.write_bytes(first + b"\x0a" + cut[:at])
    before = state.read_bytes()
    plan_only = cast("dict[str, object]", run(root, write=False, limit=None))
    assert plan_only["done"] == 1 and state.read_bytes() == before  # the plan-only call changes nothing
    again = cast("dict[str, object]", run(root, write=True, limit=None))
    assert again["complete"] is True and again["summary"] == whole["summary"]


def test_main_refuses_a_limit_of_zero(tmp_path: Path) -> None:
    root = _root(tmp_path)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _fn("main")(["--root", str(root), "--write", "--limit", "0"])
    assert code == 3 and "limit" in json.loads(buffer.getvalue())["refused"]


# --- univ3: `--rule v2|v3` ---------------------------------------------------------------------------------------


def _root_v3(tmp_path: Path) -> Path:
    """`_root` plus rule v3: AUSDT alone, 2022-04 (v3 cut BUSDT, whose April ends in a tail)."""
    root = _root(tmp_path)
    catalog = Catalog.open(root / "meta" / "catalog.db")
    row = catalog.conn.execute("select instrument_id from instrument where venue_symbol = 'AUSDT'").fetchone()
    catalog.add_membership(int(row[0]), PIT_RULE_V3, from_ns=_ns(2022, 4), to_ns=_ns(2022, 5))
    catalog.close()
    return root


def test_rule_v3_plans_the_v3_member_months_and_the_default_stays_v2(tmp_path: Path) -> None:
    root = _root_v3(tmp_path)
    run = _fn("run")
    assert run(root, write=False, limit=None) == {"universe": PIT_RULE_V2, "keys": 3, "done": 0, "to_read": 3}
    assert run(root, write=False, limit=None, rule=PIT_RULE_V3) == {
        "universe": PIT_RULE_V3,
        "keys": 1,
        "done": 0,
        "to_read": 1,
    }


def test_rule_v3_keeps_its_own_state_file_and_never_touches_the_v2_rows(tmp_path: Path) -> None:
    root = _root_v3(tmp_path)
    main = _fn("main")
    v2_state = root / "run" / "dead-bars" / "rows.jsonl"
    v3_state = root / "run" / "dead-bars-v3" / "rows.jsonl"
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert main(["--root", str(root), "--write", "--rule", "v3"]) == 0
    printed = json.loads(buffer.getvalue())
    assert (printed["universe"], printed["keys"], printed["complete"]) == (PIT_RULE_V3, 1, True)
    assert [json.loads(line)["symbol"] for line in v3_state.read_text(encoding="utf-8").splitlines()] == ["AUSDT"]
    assert not v2_state.exists()
    before = v3_state.read_bytes()
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        assert main(["--root", str(root), "--write"]) == 0  # the default: rule v2, the old path, all 3 keys read
    printed = json.loads(buffer.getvalue())
    assert (printed["universe"], printed["keys"], printed["done"]) == (PIT_RULE_V2, 3, 3)
    assert len(v2_state.read_text(encoding="utf-8").splitlines()) == 3
    assert v3_state.read_bytes() == before


def test_a_catalog_without_rows_of_the_chosen_rule_is_refused_by_its_name(tmp_path: Path) -> None:
    root = _root(tmp_path)  # v2 rows only
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _fn("main")(["--root", str(root), "--write", "--rule", "v3"])
    assert code == 3 and PIT_RULE_V3 in json.loads(buffer.getvalue())["refused"]
    assert not (root / "run").exists()
