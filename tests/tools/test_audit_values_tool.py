"""dataval (2026-12-27): tools/audit_values.py. Only hand-made lake files and a tiny catalog under temporary
folders: the real research windows are read by the user-approved run, never by a test."""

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

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.catalog.epochs import EPOCH2_WINDOWS
from quant_research.catalog.universe_load import PIT_RULE_V3

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "audit_values.py"))
M = 60 * 10**9
D = 1440 * M
H = 60 * M
T0 = 1_577_836_800_000_000_000  # 2020-01-01 00:00 UTC
JAN_END = T0 + 31 * D
RESEARCH = [(w.from_ns, w.to_ns) for w in EPOCH2_WINDOWS if w.role == "research"]
KLINES = "binance.um.bulk.klines_1m"
FUNDING = "binance.um.bulk.funding"


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def minutes(days: int, *, extra: list[int] | None = None) -> pl.DataFrame:
    times = [T0 + k * M for k in range(days * 1440)] + (extra or [])
    return pl.DataFrame(
        {
            "event_ns": times,
            "open": [100.0] * len(times),
            "high": [101.0] * len(times),
            "low": [99.0] * len(times),
            "close": [100.0 + (t - T0) / D for t in times],
            "volume": [1.0] * len(times),
            "symbol": ["AUSDT"] * len(times),
        },
        schema_overrides={"event_ns": pl.Int64},
    )


def write(root: Path, dataset: str, version: str, frame: pl.DataFrame, month: str = "2020-01") -> None:
    folder = root / "lake" / dataset / month
    folder.mkdir(parents=True, exist_ok=True)
    frame.write_parquet(folder / f"AUSDT-{month}-{version}.parquet")


def make_root(root: Path, *, member_to: int | None = JAN_END) -> Path:
    (root / "meta").mkdir(parents=True)
    conn = sqlite3.connect(root / "meta" / "catalog.db")
    conn.executescript(
        "create table instrument(instrument_id integer primary key, venue_symbol text);"
        "create table universe_membership(instrument_id integer, rule_version text, from_ns integer, to_ns integer);"
        "create table gap(source text, start_ns integer, end_ns integer, detail text);"
    )
    conn.execute("insert into instrument values (1, 'AUSDT')")
    conn.execute("insert into universe_membership values (1, 'binance.um.pit_top100.v2', ?, ?)", (T0, member_to))
    conn.execute("insert into universe_membership values (1, 'binance.um.pit_top100.v1', ?, null)", (T0,))
    conn.execute(
        "insert into gap values (?, ?, ?, 'AUSDT missing funding settlement (2)')", (FUNDING, T0 + 16 * H, T0 + 40 * H)
    )
    conn.commit()
    conn.close()
    return root


def fake_panels(root: Path) -> dict[str, tuple[Panel, list[str]]]:
    cfg = PanelConfig(D)
    frame = minutes(4).with_columns((pl.col("event_ns") + 2 * M).alias("available_ns"))
    panel = Panel(assemble(decision_grid(T0, T0 + 2 * D, cfg), ["AUSDT"], frame, cfg), settlements(None, None), [], cfg)
    return {"w1": (panel, ["ZZZUSDT"]), "w2": (panel, [])}


def _run(argv: list[str]) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = MAIN(argv)
    return int(code), cast(dict[str, Any], json.loads(out.getvalue()))


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setitem(MAIN.__globals__, "LOAD_PANELS", fake_panels)
    return make_root(tmp_path / "data")


def test_months_of_the_research_windows_and_nothing_else() -> None:
    months_of, problem = _fn("months_of"), _fn("month_problem")
    assert (len(months_of("w1")), months_of("w1")[0], months_of("w1")[-1]) == (36, "2020-01", "2022-12")
    assert (len(months_of("w2")), months_of("w2")[0], months_of("w2")[-1]) == (19, "2024-12", "2026-06")
    for month in months_of("w1") + months_of("w2"):
        assert problem(month, RESEARCH) is None
    for month in ("2019-12", "2023-01", "2024-11", "2026-07"):
        assert "outside the research periods" in problem(month, RESEARCH)


def test_main_refuses_a_window_outside_research_before_reading(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(MAIN.__globals__, "WINDOWS", {"w1": ((2022, 12), (2023, 2))})
    code, out = _run(["--root", str(root), "--run"])
    assert code == 3 and "2023-01" in out["refused"]
    assert not (root / "run").exists()


def test_plan_names_member_months_only(root: Path) -> None:
    code, out = _run(["--root", str(root)])
    assert code == 0 and out == {"keys": 4, "by_kind": {"bars": 1, "funding": 1, "panel": 2}, "done": 0}
    assert not (root / "run").exists()  # a dry run writes nothing
    spans = {"AUSDT": [(T0, JAN_END + D)], "BUSDT": [(T0 - 400 * D, T0 - 300 * D)]}
    keys = _fn("plan")(spans)
    assert ("bars", "AUSDT", "2020-01") in keys and ("bars", "AUSDT", "2020-02") in keys
    assert not [k for k in keys if k[1] == "BUSDT"]
    assert [k for k in keys if k[0] == "bars" and k[2] == "2020-03"] == []


def test_run_reads_the_newest_version_and_resumes(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(root, KLINES, "20200301T000000000Z", minutes(31, extra=[T0, T0 + M]))  # older: two duplicates
    write(root, KLINES, "20210301T000000000Z", minutes(31, extra=[T0]))  # newer: one
    times = [T0, T0 + 8 * H, T0 + 16 * H, T0 + 40 * H, T0 + 48 * H, T0 + 56 * H, T0 + 104 * H, T0 + 112 * H]
    write(root, FUNDING, "20210301T000000000Z", pl.DataFrame({"event_ns": times, "last_funding_rate": [0.0001] * 8}))
    code, out = _run(["--root", str(root), "--run", "--limit", "1"])
    assert (code, out) == (0, {"written": 1, "done": 1, "keys": 4})
    read: list[str] = []
    original = _fn("read_one")

    def counting(root_: Path, dataset: str, symbol: str, months: list[str]) -> pl.DataFrame | None:
        read.append(dataset)
        return cast("pl.DataFrame | None", original(root_, dataset, symbol, months))

    monkeypatch.setitem(MAIN.__globals__, "read_one", counting)
    code, out = _run(["--root", str(root), "--run"])
    assert (code, out) == (0, {"written": 3, "done": 4, "keys": 4})
    assert FUNDING not in read  # the funding key was written by the first call
    code, out = _run(["--root", str(root), "--run"])
    assert out["written"] == 0
    code, report = _run(["--root", str(root), "--report"])
    assert code == 0
    klines = report["totals"]["w1"][KLINES]
    assert klines["duplicates"] == 1 and klines["member_days"] == 31 and klines["low_coverage_days"] == 0
    assert report["where"][f"{KLINES}:duplicates"]["keys"] == ["bars|AUSDT|2020-01"]
    assert report["missing"]["binance.um.bulk.mark_klines_1m"]["keys"] == ["bars|AUSDT|2020-01"]
    assert "binance.um.bulk.metrics_5m" not in report["missing"]  # w1 reads no metrics
    assert report["funding"]["w1"]["gaps_in_catalog"] == 1 and report["funding"]["w1"]["gaps_not_in_catalog"] == 1
    w1 = report["panels"]["w1"]
    assert w1["missing_members"] == ["ZZZUSDT"]
    assert (w1["close_compared"], w1["close_mismatch"], w1["minutes_mismatch"]) == (3, 0, 0)


def test_report_is_refused_until_every_key_is_there(root: Path) -> None:
    write(root, KLINES, "20210301T000000000Z", minutes(31))
    _run(["--root", str(root), "--run", "--limit", "2"])
    code, out = _run(["--root", str(root), "--report"])
    assert code == 3 and out["incomplete"] == 2 and out["first"] == ["panel|w1|", "panel|w2|"]


def test_missing_funding_file_is_listed(root: Path) -> None:
    write(root, KLINES, "20210301T000000000Z", minutes(31))
    _run(["--root", str(root), "--run"])
    code, report = _run(["--root", str(root), "--report"])
    assert code == 0 and report["missing"][FUNDING]["keys"] == ["funding|AUSDT|w1"]


def test_a_member_month_without_a_funding_file_is_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(MAIN.__globals__, "LOAD_PANELS", fake_panels)
    root = make_root(tmp_path / "data", member_to=JAN_END + 29 * D)  # a member in January and February
    for month in ("2020-01", "2020-02"):
        write(root, KLINES, "20210301T000000000Z", minutes(31), month)
    times = [T0 + k * 8 * H for k in range(93)]
    write(root, FUNDING, "20210301T000000000Z", pl.DataFrame({"event_ns": times, "last_funding_rate": [0.0] * 93}))
    _run(["--root", str(root), "--run"])
    code, report = _run(["--root", str(root), "--report"])
    assert code == 0 and report["missing"][FUNDING]["keys"] == ["funding|AUSDT|2020-02"]


def test_a_broken_file_ends_the_run_with_its_key(root: Path) -> None:
    folder = root / "lake" / KLINES / "2020-01"
    folder.mkdir(parents=True)
    (folder / "AUSDT-2020-01-20210301T000000000Z.parquet").write_bytes(b"not a parquet file")
    code, out = _run(["--root", str(root), "--run"])
    assert code == 3 and "bars|AUSDT|2020-01" in out["refused"]


def test_a_frame_without_its_columns_ends_the_run_with_its_key(root: Path) -> None:
    write(root, KLINES, "20210301T000000000Z", minutes(31).drop("event_ns"))
    code, out = _run(["--root", str(root), "--run"])
    assert code == 3 and "bars|AUSDT|2020-01" in out["refused"]


def test_cached_only_refuses_a_shard_that_would_be_built() -> None:
    cached_only = _fn("cached_only")
    state = {"AUSDT": (True, True), "BUSDT": (False, False), "CUSDT": (True, False)}
    assert cached_only(state) == (["AUSDT", "CUSDT"], ["BUSDT"])  # no kline file: a missing member, nothing built
    with pytest.raises(ValueError, match=r"not in the panel cache.*DUSDT"):
        cached_only({**state, "DUSDT": (False, True)})


def test_main_refuses_a_root_without_a_catalog_or_members(tmp_path: Path) -> None:
    code, out = _run(["--root", str(tmp_path)])
    assert code == 3 and "no catalog" in out["refused"]
    (tmp_path / "meta").mkdir()
    conn = sqlite3.connect(tmp_path / "meta" / "catalog.db")
    conn.executescript(
        "create table instrument(instrument_id integer primary key, venue_symbol text);"
        "create table universe_membership(instrument_id integer, rule_version text, from_ns integer, to_ns integer);"
        "create table gap(source text, start_ns integer, end_ns integer, detail text);"
    )
    conn.close()
    code, out = _run(["--root", str(tmp_path)])
    assert code == 3 and "pit_top100.v2" in out["refused"]


JAN26 = 1_767_225_600 * 10**9  # 2026-01-01: research under the bootstrap prior
RULE_V1 = "binance.um.pit_top100.v1"


def _lake_minutes(root: Path, symbol: str, month: str, start: int, days: int, version: str = "v1") -> None:
    from quant_research.data.lake import write_frame

    n = days * 1440
    frame = pl.DataFrame(
        {
            "event_ns": [start + k * M for k in range(n)],
            "open": [100.0] * n,
            "high": [101.0] * n,
            "low": [99.0] * n,
            "close": [100.0 + k * 0.001 for k in range(n)],
            "volume": [1.0] * n,
            "quote_volume": [5.0] * n,
        },
        schema_overrides={"event_ns": pl.Int64},
    )
    write_frame(frame, root / "lake" / KLINES / month / f"{symbol}-{month}-{version}.parquet", symbol=symbol)


def test_read_cached_reuses_shards_and_never_builds_one(tmp_path: Path) -> None:
    from quant_research.backtest.panel_store import PanelStore, Window
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog, Instrument
    from quant_research.data.access import PointInTime

    catalog = Catalog.open(tmp_path / "c.db")
    try:
        bootstrap(catalog)
        for symbol in ("AUSDT", "BUSDT", "CUSDT"):
            iid = catalog.add_instrument(Instrument("binance", symbol, symbol[:-4], "USDT", "usdm_perp"))
            catalog.add_membership(iid, RULE_V1, from_ns=JAN26, to_ns=None)
        for symbol in ("AUSDT", "BUSDT"):  # CUSDT is a member without kline files
            _lake_minutes(tmp_path, symbol, "2026-01", JAN26, 31)
        pit = PointInTime(catalog)
        store = PanelStore(tmp_path / "cache")
        window = Window(JAN26, JAN26 + 31 * D)
        config = PanelConfig(D)
        read_cached = _fn("read_cached")
        with pytest.raises(ValueError, match=r"2 shards are not in the panel cache"):
            read_cached(pit, tmp_path, store, window, config, RULE_V1)
        assert not (tmp_path / "cache").exists()  # refused before anything was built
        built = {s: store.shard(pit, tmp_path, s, window, config, rule=RULE_V1)[0] for s in ("AUSDT", "BUSDT")}
        panel, missing = read_cached(pit, tmp_path, store, window, config, RULE_V1)
        assert missing == ["CUSDT"]
        assert sorted(panel.frame["symbol"].unique().to_list()) == ["AUSDT", "BUSDT"]
        assert panel.frame.height == sum(m.rows for m in built.values())
        before = sorted(p.name for p in (tmp_path / "cache").iterdir())
        _lake_minutes(tmp_path, "AUSDT", "2026-01", JAN26, 30, version="v2")  # the lake moved: the key changes
        with pytest.raises(ValueError, match=r"not in the panel cache.*AUSDT"):
            read_cached(pit, tmp_path, store, window, config, RULE_V1)
        assert sorted(p.name for p in (tmp_path / "cache").iterdir()) == before  # nothing built
    finally:
        catalog.close()


# --- univ3: `--rule v2|v3` ---------------------------------------------------------------------------------------


def _with_v3(root: Path) -> Path:
    """Rule v3 beside `make_root`'s v2 row: BUSDT, a member in January and February 2020 (two bars keys, not one)."""
    conn = sqlite3.connect(root / "meta" / "catalog.db")
    conn.execute("insert into instrument values (2, 'BUSDT')")
    conn.execute("insert into universe_membership values (2, ?, ?, ?)", (PIT_RULE_V3, T0, JAN_END + 29 * D))
    conn.commit()
    conn.close()
    return root


def test_rule_v3_plans_the_v3_members_and_a_rule_without_rows_is_refused_by_its_name(root: Path) -> None:
    code, out = _run(["--root", str(root), "--rule", "v3"])
    assert code == 3 and PIT_RULE_V3 in out["refused"]  # `make_root` holds v1 and v2 rows only
    _with_v3(root)
    assert _run(["--root", str(root)]) == _run(["--root", str(root), "--rule", "v2"])
    assert _run(["--root", str(root)])[1]["keys"] == 4  # the default still plans v2's AUSDT
    code, out = _run(["--root", str(root), "--rule", "v3"])
    assert code == 0 and out == {"keys": 5, "by_kind": {"bars": 2, "funding": 1, "panel": 2}, "done": 0}
    assert not (root / "run").exists()


def test_rule_v3_keeps_its_own_state_and_loads_the_panels_of_its_rule(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_v3(root)
    write(root, KLINES, "20210301T000000000Z", minutes(31))
    loaded: list[str] = []

    def panels_of(root_: Path, *, rule: str) -> dict[str, tuple[Panel, list[str]]]:
        loaded.append(rule)
        return fake_panels(root_)

    monkeypatch.setitem(MAIN.__globals__, "load_panels", panels_of)
    code, out = _run(["--root", str(root), "--run"])  # the default: v2, the old path, the v2 loader (`LOAD_PANELS`)
    assert (code, out) == (0, {"written": 4, "done": 4, "keys": 4})
    v2_state = root / "run" / "value-audit" / "rows.jsonl"
    before = v2_state.read_bytes()
    assert loaded == [] and [p.name for p in (root / "run").iterdir()] == ["value-audit"]
    code, out = _run(["--root", str(root), "--run", "--rule", "v3"])
    assert (code, out) == (0, {"written": 5, "done": 5, "keys": 5})  # nothing of the v2 state counts as done
    assert loaded == [PIT_RULE_V3]
    v3_state = root / "run" / "value-audit-v3" / "rows.jsonl"
    keys = [json.loads(line)["key"] for line in v3_state.read_text(encoding="utf-8").splitlines()]
    assert sorted(keys) == ["bars|BUSDT|2020-01", "bars|BUSDT|2020-02", "funding|BUSDT|w1", "panel|w1|", "panel|w2|"]
    assert v2_state.read_bytes() == before
    assert _run(["--root", str(root), "--report", "--rule", "v3"])[0] == 0
    assert _run(["--root", str(root), "--rule", "v3"])[1]["done"] == 5 and _run(["--root", str(root)])[1]["done"] == 4
