"""btfix (2026-12-27, ADR-087 decision 6): tools/measure_dead_exposure.py. Hand-made frames only: the real research
panels are read by the user-approved run, never by a test."""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import types
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.panel import Panel, PanelConfig
from quant_research.catalog.universe_load import PIT_RULE_V2, PIT_RULE_V3
from quant_research.strategy.templates import ALL_FAMILIES

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_dead_exposure.py"))
D = 86_400 * 10**9
T0 = 1_577_836_800_000_000_000  # 2020-01-01 00:00 UTC
CONFIG = PanelConfig(D)


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


def _decision(day: int) -> int:
    return T0 + day * D + D + CONFIG.decision_delay_ns  # the decision that reads the bar of `day`


def test_sample_is_every_1d_v5_family_at_each_registered_sizing_first_grid_point() -> None:
    sample = cast("list[tuple[str, str, Any]]", _fn("sample")())
    families = {family for family, _sizing, _spec in sample}
    assert families == {f for f in ALL_FAMILIES if f not in ("trend", "volatility")}  # those two have no 1d v5 space
    assert len(sample) == 12 * 4
    assert [s for f, s, _ in sample if f == "momentum"] == [
        "portfolio_vol_target:20",
        "portfolio_vol_target:40",
        "portfolio_vol_target:60",
        "equal_capped",
    ]
    assert sample == _fn("sample")()  # mechanical: the same list every time
    assert all(spec.timeframe == "1d" for _f, _s, spec in sample)


def test_flags_call_only_the_read_bar_with_zero_volume_dead_and_split_stale_and_no_bar() -> None:
    # ADR-087 addendum 1: dead = the bar the decision reads exists and traded nothing. A carried bar is stale
    # (never dead, even when the bar it carries had zero volume); no bar, or a bar without a volume, is `no_bar`.
    decisions = [_decision(0), _decision(1), _decision(2)]
    frame = pl.DataFrame(
        {
            "decision_ns": decisions * 2,
            "symbol": ["A"] * 3 + ["B"] * 3,
            "bar_start_ns": [T0, T0 + D, T0 + 2 * D, T0, T0, None],  # B: day 1 carries day 0's bar, day 2 has none
            "quote_volume": [5.0, 0.0, None, 0.0, 0.0, None],
        }
    )
    dead, stale, no_bar = _fn("flags")(frame, decisions, ["A", "B"], CONFIG)
    assert dead.tolist() == [[False, True], [True, False], [False, False]]
    assert stale.tolist() == [[False, False], [False, True], [False, False]]
    assert no_bar.tolist() == [[False, False], [False, False], [True, True]]
    assert not (dead & stale).any()
    assert not (dead & no_bar).any()
    assert not (stale & no_bar).any()


def test_flags_take_a_trimmed_frame_and_call_a_grid_cell_without_a_row_no_bar() -> None:
    # the cached shards are cut per symbol (`trim_to_data`): a symbol listed later has no row before its first bar
    decisions = [_decision(0), _decision(1)]
    frame = pl.DataFrame(
        {
            "decision_ns": [decisions[0], decisions[1], decisions[1]],
            "symbol": ["A", "A", "B"],
            "bar_start_ns": [T0, T0 + D, T0 + D],
            "quote_volume": [5.0, 6.0, 7.0],
        }
    )
    dead, stale, no_bar = _fn("flags")(frame, decisions, ["A", "B"], CONFIG)
    assert no_bar.tolist() == [[False, True], [False, False]]
    assert not dead.any()
    assert not stale.any()


def test_flags_refuse_a_frame_with_a_row_outside_the_grid_or_a_repeated_row() -> None:
    row = {"decision_ns": [_decision(0)], "symbol": ["A"], "bar_start_ns": [T0], "quote_volume": [1.0]}
    with pytest.raises(ValueError, match="outside the grid"):
        _fn("flags")(pl.DataFrame(row), [_decision(1)], ["A"], CONFIG)
    twice = pl.concat([pl.DataFrame(row), pl.DataFrame(row)])
    with pytest.raises(ValueError, match="repeated"):
        _fn("flags")(twice, [_decision(0)], ["A"], CONFIG)


def _hand_panel(days: int = 120, names: int = 24, late: int = 30, dead_from: int = 90) -> Panel:
    """A daily panel in the cached form: symbol S00 starts `late` days in (trimmed), S01 stops trading at
    `dead_from` (zero volume, fixed price), the others move by a fixed pattern."""
    rows: list[dict[str, object]] = []
    for i in range(names):
        symbol = f"S{i:02d}"
        price = 100.0 + i
        for day in range(days):
            if i == 0 and day < late:
                continue
            is_dead = i == 1 and day >= dead_from
            if not is_dead:
                price *= 1.0 + 0.01 * (((day * (i + 3)) % 7) - 3) / 3.0 + 0.0005 * i
            rows.append(
                {
                    "decision_ns": _decision(day),
                    "symbol": symbol,
                    "bar_start_ns": T0 + day * D,
                    "open": price,
                    "high": price * 1.01,
                    "low": price * 0.99,
                    "close": price,
                    "quote_volume": 0.0 if is_dead else 1e6 * (i + 1),
                    "exec_open": price,
                    "exec_high": price * 1.01,
                    "exec_low": price * 0.99,
                    "mark_exec_high": price * 1.01,
                    "mark_exec_low": price * 0.99,
                    "exec_minutes": 1440,
                    "complete": True,
                    "member": True,
                }
            )
    return Panel(pl.DataFrame(rows), pl.DataFrame(), [], CONFIG)


def test_measure_reads_a_trimmed_panel_end_to_end_and_sees_the_dead_name() -> None:
    sample = cast("list[tuple[str, str, Any]]", _fn("sample")())
    spec = next(s for f, z, s in sample if f == "low_vol" and z == "equal_capped")
    out = cast("dict[str, float | int]", _fn("measure")(_hand_panel(), spec))
    assert out["weighted_rows"] > 0
    assert out["gross"] > 0
    assert out["dead_rows"] == 30  # S01 is held on each of its 30 dead days under the rule before ADR-087
    assert 0.0 < out["dead_share"] < 1.0
    assert out["stale_rows"] == 0  # every row carries the bar its decision reads
    assert out["no_bar_rows"] == 0  # a name without a row cannot carry weight
    assert out["tradable_dead_rows"] == 30  # the rule before ADR-087 lets every dead bar trade


def test_measure_on_a_panel_marked_real_finds_no_weight_on_dead_bars_or_zero_volatility_names() -> None:
    """ADR-087 decision 6, the confirmation after the fix: under the real-panel rule nothing is held on a dead bar,
    no dead bar is tradable and no name without volatility carries weight."""
    sample = cast("list[tuple[str, str, Any]]", _fn("sample")())
    for sizing in ("equal_capped", "portfolio_vol_target:40"):
        spec = next(s for f, z, s in sample if f == "low_vol" and z == sizing)
        old = cast("dict[str, float | int]", _fn("measure")(_hand_panel(), spec))
        new = cast("dict[str, float | int]", _fn("measure")(replace(_hand_panel(), universe=PIT_RULE_V2), spec))
        assert old["dead_rows"] > 0  # precondition: the unmarked panel still shows the defect
        assert (new["dead_rows"], new["dead_share"], new["tradable_dead_rows"]) == (0, 0.0, 0)
        assert (new["zero_vol_rows"], new["zero_vol_share"]) == (0, 0.0)
        assert new["weighted_rows"] > 0


def test_run_marks_the_panel_with_the_universe_rule_so_that_the_real_panel_rules_apply(tmp_path: Path) -> None:
    # ADR-087 addendum 1: a real panel is one whose `universe` is a registered rule; `audit_values.read_cached`
    # builds its panels without one, so the tool names the rule it loaded them under
    seen: list[str | None] = []
    measure = _fn("measure")

    def spy(panel: Panel, spec: object) -> dict[str, float | int]:
        seen.append(panel.universe)
        return cast("dict[str, float | int]", measure(panel, spec))

    def loader(_root: Path) -> dict[str, tuple[Panel, list[str]]]:
        return {"w1": (_hand_panel(), [])}

    assert _hand_panel().universe is None
    rows = cast("list[dict[str, object]]", _fn("run")(tmp_path, loader, measure=spy))
    assert set(seen) == {PIT_RULE_V2}
    assert rows[-1]["universe"] == PIT_RULE_V2


def test_run_stops_on_a_frame_the_flags_refuse_instead_of_recording_a_skip(tmp_path: Path) -> None:
    good = _hand_panel()
    doubled = Panel(pl.concat([good.frame, good.frame.head(1)]), pl.DataFrame(), [], CONFIG)

    def loader(_root: Path) -> dict[str, tuple[Panel, list[str]]]:
        return {"w1": (doubled, [])}

    with pytest.raises((ValueError, pl.exceptions.PolarsError)):  # `prepare` or `flags`, whichever sees it first
        _fn("run")(tmp_path, loader)


def test_shares_split_the_gross_target_weight() -> None:
    weight = np.array([[0.1, -0.1], [0.2, 0.0], [0.0, -0.3]])
    dead = np.array([[False, False], [True, False], [False, True]])
    stale = np.array([[False, True], [False, False], [False, False]])
    zero_vol = np.array([[False, False], [False, True], [False, True]])
    no_bar = np.array([[True, False], [False, False], [False, False]])
    out = _fn("shares")(weight, dead, stale, zero_vol, no_bar)
    assert out["no_bar_share"] == pytest.approx(0.1 / 0.7)
    assert out["no_bar_rows"] == 1
    assert out["gross"] == pytest.approx(0.7)
    assert out["dead_share"] == pytest.approx(0.5 / 0.7)
    assert out["stale_share"] == pytest.approx(0.1 / 0.7)
    assert out["zero_vol_share"] == pytest.approx(0.3 / 0.7)  # weight 0 on a zero-volatility name adds nothing
    assert (out["dead_rows"], out["stale_rows"], out["zero_vol_rows"], out["weighted_rows"]) == (2, 1, 1, 4)


def test_shares_of_a_book_without_weight_are_zero_not_nan() -> None:
    zeros = np.zeros((2, 2))
    flags = np.ones((2, 2), dtype=np.bool_)
    out = _fn("shares")(zeros, flags, flags, flags, flags)
    assert (out["gross"], out["dead_share"], out["stale_share"], out["zero_vol_share"]) == (0.0, 0.0, 0.0, 0.0)


def test_run_records_a_point_the_panel_cannot_feed_as_skipped_and_keeps_every_row(tmp_path: Path) -> None:
    panel = _hand_panel()  # klines columns only, as the cached default shards: no OI, taker or spot input

    def loader(_root: Path) -> dict[str, tuple[Panel, list[str]]]:
        return {"w1": (panel, ["GONE"])}

    rows = cast("list[dict[str, object]]", _fn("run")(tmp_path, loader))
    assert len(rows) == 12 * 4 + 1
    skipped = [row for row in rows[:-1] if "skipped" in row]
    assert {row["family"] for row in skipped} >= {"oi_positioning", "taker_flow", "spot_basis"}
    assert all("no column" in str(row["skipped"]) for row in skipped)
    measured = [row for row in rows[:-1] if "skipped" not in row]
    assert {row["family"] for row in measured} >= {"momentum", "low_vol", "xs_reversal"}
    assert all("gross" in row for row in measured)
    assert rows[-1] == {"window": "w1", "members_without_klines": 1, "universe": PIT_RULE_V2}


def test_main_refuses_a_root_without_a_catalog_and_writes_nothing(tmp_path: Path) -> None:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = _fn("main")(["--root", str(tmp_path)])
    assert code == 3
    assert "no catalog" in json.loads(buffer.getvalue())["refused"]
    assert list(tmp_path.iterdir()) == []


# --- datafix: the building loader and the month check ---------------------------------------------------------------


def _ns(year: int, month: int) -> int:
    from datetime import UTC, datetime

    return int(datetime(year, month, 1, tzinfo=UTC).timestamp()) * 10**9


def test_outside_months_names_the_lake_months_no_research_window_covers() -> None:
    windows = [(_ns(2020, 1), _ns(2023, 1)), (_ns(2024, 12), _ns(2026, 7))]
    files = [
        ("lake/binance.um.bulk.klines_1m/2022-12/AUSDT-2022-12-v1.parquet", 1),
        ("lake/binance.um.bulk.funding/2023-01/AUSDT-2023-01-v1.parquet", 1),
        ("lake/binance.um.bulk.klines_1m/2026-07/AUSDT-2026-07-v1.parquet", 1),
        ("lake/binance.um.bulk.klines_1m/2026-06/AUSDT-2026-06-v1.parquet", 1),
    ]
    assert _fn("outside_months")(files, windows) == ["2023-01", "2026-07"]
    assert _fn("outside_months")(files[:1], windows) == []


def _lake_month(root: Path, symbol: str, year: int, month: int, days: int) -> None:
    from quant_research.data.lake import write_frame

    start = _ns(year, month)
    n = days * 1440
    price = 100.0 + np.arange(n, dtype=np.float64) % 50
    frame = pl.DataFrame(
        {
            "event_ns": start + np.arange(n, dtype=np.int64) * 60 * 10**9,
            "open": price,
            "high": price + 0.5,
            "low": price - 0.5,
            "close": price,
            "volume": np.ones(n),
            "quote_volume": np.full(n, 1000.0),
        }
    )
    name = f"{year}-{month:02d}"
    write_frame(
        frame, root / "lake" / "binance.um.bulk.klines_1m" / name / f"{symbol}-{name}-v1.parquet", symbol=symbol
    )


def test_build_panels_builds_the_shards_and_opens_no_holdout_month(tmp_path: Path) -> None:
    """The loader `--build` uses: shards are built once, then reused, and although the month after each research
    window has a file, no panel names it."""
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog, Instrument

    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    for symbol in ("AUSDT", "BUSDT"):
        iid = catalog.add_instrument(Instrument("binance", symbol, symbol[:-4], "USDT", "usdm_perp"))
        catalog.add_membership(iid, PIT_RULE_V2, from_ns=_ns(2020, 1), to_ns=None)
        for year, month in ((2022, 12), (2023, 1), (2026, 6), (2026, 7)):  # 2023-01 and 2026-07 are holdout months
            _lake_month(tmp_path, symbol, year, month, 3)
    catalog.close()
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        first = cast("dict[str, tuple[Panel, list[str]]]", _fn("build_panels")(tmp_path))
        again = cast("dict[str, tuple[Panel, list[str]]]", _fn("build_panels")(tmp_path))
    lines = [json.loads(line) for line in buffer.getvalue().splitlines()]
    assert [(x["panel"], x["built"], x["reused"]) for x in lines] == [
        ("w1", 2, 0),
        ("w2", 2, 0),
        ("w1", 0, 2),
        ("w2", 0, 2),
    ]
    for name, months in (("w1", {"2022-12"}), ("w2", {"2026-06"})):
        panel, missing = first[name]
        assert missing == []
        assert {path.split("/")[2] for path, _size in panel.files} == months
        assert panel.frame.height > 0 and "bar_stale" in panel.frame.columns
        assert again[name][0].frame.equals(panel.frame)


def test_main_with_build_uses_the_building_loader_and_refuses_a_panel_outside_the_windows(tmp_path: Path) -> None:
    main = _fn("main")
    (tmp_path / "meta").mkdir()
    (tmp_path / "meta" / "catalog.db").write_bytes(b"")
    called: list[Path] = []

    def refuse(root: Path) -> dict[str, tuple[Panel, list[str]]]:
        called.append(root)
        raise ValueError("panel w1 read lake months outside the research windows: ['2023-01']")

    saved = main.__globals__["build_panels"]
    main.__globals__["build_panels"] = refuse
    try:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(["--root", str(tmp_path), "--build", "--write"])
    finally:
        main.__globals__["build_panels"] = saved
    assert code == 3 and called == [tmp_path]
    assert "outside the research windows" in json.loads(buffer.getvalue())["refused"]
    assert not (tmp_path / "run").exists()


def test_build_panels_refuses_a_panel_whose_files_lie_outside_the_tools_own_window(tmp_path: Path) -> None:
    """The second, independent month check: the catalog's windows allow 2022-12, the tool's w2 window does not."""
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog, Instrument

    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    iid = catalog.add_instrument(Instrument("binance", "AUSDT", "A", "USDT", "usdm_perp"))
    catalog.add_membership(iid, PIT_RULE_V2, from_ns=_ns(2020, 1), to_ns=None)
    _lake_month(tmp_path, "AUSDT", 2022, 12, 3)
    catalog.close()
    build = _fn("build_panels")
    saved = build.__globals__["WINDOWS"]
    build.__globals__["WINDOWS"] = {"w1": ((2022, 12), (2023, 1))}
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            assert set(build(tmp_path)) == {"w1"}  # precondition: inside its own window the panel is accepted
    finally:
        build.__globals__["WINDOWS"] = saved

    # a later klines epoch whose research window also covers 2023-01: the catalog now lets the loader open that
    # month's file (the day after the window's last bar), and only the tool's own window refuses it
    from quant_research.catalog.store import SealEpoch, SealWindow

    klines = "binance.um.bulk.klines_1m"
    _lake_month(tmp_path, "AUSDT", 2023, 1, 3)
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    seal = catalog.seal(klines)
    catalog.add_seal_windows(
        SealEpoch(klines, seal.epoch + 1, seal.research_until_ns, seal.holdout_until_ns, "test: a wider window"),
        [SealWindow("research", _ns(2020, 1), _ns(2023, 2))],
    )
    catalog.close()
    build.__globals__["WINDOWS"] = {"w1": ((2022, 12), (2023, 1))}
    try:
        with contextlib.redirect_stdout(io.StringIO()), pytest.raises(ValueError, match="2023-01"):
            build(tmp_path)
    finally:
        build.__globals__["WINDOWS"] = saved


def test_the_tools_windows_are_the_campaigns_windows() -> None:
    campaign = runpy.run_path(str(REPO / "tools" / "run_campaign.py"))
    audit = runpy.run_path(str(REPO / "tools" / "audit_values.py"))
    assert TOOL["WINDOWS"] == campaign["WINDOWS"] == audit["WINDOWS"]


# --- univ3: `--rule v2|v3` ---------------------------------------------------------------------------------------


def test_build_panels_reads_the_members_of_the_rule_it_is_given(tmp_path: Path) -> None:
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog, Instrument

    (tmp_path / "meta").mkdir()
    catalog = Catalog.open(tmp_path / "meta" / "catalog.db")
    bootstrap(catalog)
    for symbol, rules in (("AUSDT", (PIT_RULE_V2, PIT_RULE_V3)), ("BUSDT", (PIT_RULE_V2,))):  # v3 cut BUSDT
        iid = catalog.add_instrument(Instrument("binance", symbol, symbol[:-4], "USDT", "usdm_perp"))
        for rule in rules:
            catalog.add_membership(iid, rule, from_ns=_ns(2020, 1), to_ns=None)
        for year, month in ((2022, 12), (2026, 6)):
            _lake_month(tmp_path, symbol, year, month, 3)
    catalog.close()
    build = _fn("build_panels")
    with contextlib.redirect_stdout(io.StringIO()):
        v2 = cast("dict[str, tuple[Panel, list[str]]]", build(tmp_path))
        v3 = cast("dict[str, tuple[Panel, list[str]]]", build(tmp_path, rule=PIT_RULE_V3))
    for name in ("w1", "w2"):
        assert sorted(v2[name][0].frame["symbol"].unique().to_list()) == ["AUSDT", "BUSDT"]
        assert v3[name][0].frame["symbol"].unique().to_list() == ["AUSDT"]
    assert (v2["w1"][0].universe, v3["w1"][0].universe) == (PIT_RULE_V2, PIT_RULE_V3)


def test_main_with_rule_v3_loads_marks_and_saves_under_v3_and_the_default_stays_v2(tmp_path: Path) -> None:
    main = _fn("main")
    (tmp_path / "meta").mkdir()
    (tmp_path / "meta" / "catalog.db").write_bytes(b"")
    asked: list[str] = []

    def loader(_root: Path, *, rule: str = PIT_RULE_V2) -> dict[str, tuple[Panel, list[str]]]:
        asked.append(rule)
        return {"w1": (_hand_panel(), [])}

    def rows_of(folder: str) -> tuple[Path, list[dict[str, object]]]:
        files = sorted((tmp_path / "run" / folder).iterdir())
        assert len(files) == 1 and files[0].name.startswith("exposure-")
        return files[0], cast("list[dict[str, object]]", json.loads(files[0].read_text(encoding="utf-8"))["rows"])

    saved = main.__globals__["build_panels"]
    main.__globals__["build_panels"] = loader
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["--root", str(tmp_path), "--build", "--write"]) == 0  # the default: v2, the old folder
            old, v2 = rows_of("dead-exposure")
            before = old.read_bytes()
            assert main(["--root", str(tmp_path), "--build", "--write", "--rule", "v3"]) == 0
    finally:
        main.__globals__["build_panels"] = saved
    assert asked == [PIT_RULE_V2, PIT_RULE_V3]
    own, v3 = rows_of("dead-exposure-v3")
    assert v2[-1]["universe"] == PIT_RULE_V2 and v3[-1]["universe"] == PIT_RULE_V3
    assert rows_of("dead-exposure")[0] == old and old.read_bytes() == before and own != old
