"""tools/preregistration_check.py (ADR-084 decision 6; powerplan P4b-1, step 4): read only, cache only, exit 0 / 3."""

from __future__ import annotations

import json
import runpy
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path
from typing import cast

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.panel import PanelConfig
from quant_research.backtest.panel_store import PanelStore, Window, load_universe_panel
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog, Instrument
from quant_research.data.access import PointInTime
from quant_research.data.lake import write_frame
from quant_research.search import preregistration as pr
from quant_research.search.campaign import CampaignState, Cell
from quant_research.search.campaign_runner import SplitRule, evaluation_span, split_window
from quant_research.search.pipeline import panel_datasets
from quant_research.strategy.ops import KLINES, PREMIUM

ROOT = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(ROOT / "tools" / "preregistration_check.py"))
main = cast(Callable[[Sequence[str] | None], int], TOOL["main"])
run_checks = cast(Callable[..., list[pr.CheckResult]], TOOL["run_checks"])
EXAMPLE = ROOT / "docs" / "examples" / "preregistration.example.json"

M = 60 * 10**9
D = 24 * 60 * M
JAN = 1_767_225_600 * 10**9  # 2026-01-01
FEB = JAN + 31 * D
MAR = FEB + 28 * D
APR = MAR + 31 * D
RULE = "binance.um.pit_top100.v1"
WINDOW = Window(JAN, APR)
WINDOWS = {"w1": WINDOW, "w2": WINDOW}  # one small window for both: the cross split reads the same shards
CONFIG = PanelConfig(D)


def _minutes(start: int, end: int, seed: int) -> pl.DataFrame:
    n = (end - start) // M
    rng = np.random.default_rng(seed)
    price = 100.0 * np.exp(np.cumsum(0.001 * rng.standard_normal(n)))
    return pl.DataFrame(
        {
            "event_ns": start + np.arange(n, dtype=np.int64) * M,
            "open": price,
            "high": price * 1.001,
            "low": price * 0.999,
            "close": price,
            "volume": np.ones(n),
            "quote_volume": np.full(n, 10.0 + seed),
        }
    )


def _write(root: Path, ds: str, symbol: str, month: str, start: int, end: int, seed: int) -> None:
    write_frame(_minutes(start, end, seed), root / "lake" / ds / month / f"{symbol}-{month}-v1.parquet", symbol=symbol)


@pytest.fixture
def data_root(tmp_path: Path) -> Generator[Path]:
    root = tmp_path / "qr-data"
    catalog = Catalog.open(root / "meta" / "catalog.db")
    bootstrap(catalog)
    months = (("2026-01", JAN, FEB), ("2026-02", FEB, MAR), ("2026-03", MAR, APR))
    for i, symbol in enumerate(("AUSDT", "BUSDT")):
        iid = catalog.add_instrument(Instrument("binance", symbol, symbol[:-4], "USDT", "usdm_perp"))
        catalog.add_membership(iid, RULE, from_ns=JAN, to_ns=None)
        for month, lo, hi in months:
            _write(root, KLINES, symbol, month, lo, hi, i)
    for month, lo, hi in months:  # premium for A only: about half of the member rows
        _write(root, PREMIUM, "AUSDT", month, lo, hi, 7)
    pit = PointInTime(catalog)
    store = PanelStore(root / "cache" / "panels")
    for family in ("trend", "premium_basis"):  # the shards a campaign tick would have built
        load_universe_panel(pit, root, store, WINDOW, CONFIG, top_m=100, rule=RULE, datasets=panel_datasets(family))
    catalog.close()
    for leftover in (root / "meta").glob("catalog.db-*"):  # the WAL files of the closed writer, if any
        leftover.unlink()
    yield root


def _registration(**over: object) -> pr.Registration:
    body = json.loads(EXAMPLE.read_bytes())
    body.update(
        {"families": ["trend", "premium_basis"], "timeframes": ["1d"], "top_ms": [100], "windows": ["w1", "w2"]}
    )
    body["campaign"] = {**body["campaign"], "space_version": 2, "universe": "v1"}
    body.update(over)
    return pr.parse_registration(json.dumps(body).encode("utf-8"))


SQLITE_SIDE_FILES = ("catalog.db-wal", "catalog.db-shm")


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """Every file with its size and mtime, except the two side files sqlite itself creates when a `mode=ro`
    connection opens a WAL database no writer holds open (no data goes into them: the WAL stays empty)."""
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file() and p.name not in SQLITE_SIDE_FILES
    }


def _no_data_in_the_wal(root: Path) -> bool:
    wal = root / "meta" / "catalog.db-wal"
    return not wal.exists() or wal.stat().st_size == 0


def _by(results: Sequence[pr.CheckResult]) -> dict[str, pr.CheckResult]:
    return {r.check: r for r in results}


def test_the_tool_s_windows_are_the_campaign_s() -> None:
    campaign = runpy.run_path(str(ROOT / "tools" / "run_campaign.py"))
    assert TOOL["WINDOWS"] == campaign["WINDOWS"]
    assert TOOL["TIMEFRAME_S"] == campaign["TIMEFRAME_S"]


def test_cached_shards_give_the_coverage_the_campaign_would_judge(data_root: Path) -> None:
    results = _by(run_checks(_registration(), data_root, windows=WINDOWS, split_rule=SplitRule()))
    rows = cast(list[Mapping[str, object]], results["C1"].detail["rows"])
    assert rows and all(r["status"] != "hold" for r in rows)
    catalog = Catalog.open(data_root / "meta" / "catalog.db")
    try:
        panel = load_universe_panel(
            PointInTime(catalog),
            data_root,
            PanelStore(data_root / "cache" / "panels"),
            WINDOW,
            CONFIG,
            top_m=100,
            rule=RULE,
            datasets=panel_datasets("premium_basis"),
        ).panel
    finally:
        catalog.close()
    sel, _conf = split_window(panel, WINDOW, rule=SplitRule())
    want = pr.input_coverage("premium_basis", sel, require_funding=False)[PREMIUM]
    got = next(r for r in rows if r["family"] == "premium_basis" and r["window"] == "w1" and r["split"] == "selection")
    inputs = cast(list[Mapping[str, object]], got["inputs"])
    assert inputs == [{"dataset": PREMIUM, "coverage": pytest.approx(want, rel=1e-12)}]
    assert got["status"] == ("pass" if want >= 0.8 else "fail")


def test_a_panel_without_cached_shards_holds_its_cells_and_nothing_is_built(data_root: Path) -> None:
    """oi_positioning reads metrics: its shards (another key) were never built, so its rows hold; trend's panel
    is cached and judged."""
    reg = _registration(families=["trend", "oi_positioning"])
    before = _snapshot(data_root)
    results = _by(run_checks(reg, data_root, windows=WINDOWS, split_rule=SplitRule()))
    assert _snapshot(data_root) == before  # no shard was built
    assert _no_data_in_the_wal(data_root)
    rows = cast(list[Mapping[str, object]], results["C1"].detail["rows"])
    assert {r["status"] for r in rows if r["family"] == "oi_positioning"} == {"hold"}
    assert {r["status"] for r in rows if r["family"] == "trend"} == {"pass"}
    assert results["C1"].status == "hold"
    assert results["C3"].status == "hold"
    assert pr.exit_code(list(results.values())) == 3


def test_the_evaluation_cross_span_adds_rows_of_the_whole_evaluation_span(data_root: Path) -> None:
    """Review fix 1: under `cross_span` "evaluation" C1 also gives each window's evaluation-span coverage (cache
    only), the span the cross S3 reads; the default gives none."""
    reg = _registration()
    campaign = {**reg.campaign, "cross_span": "evaluation"}
    results = _by(run_checks(_registration(campaign=campaign), data_root, windows=WINDOWS, split_rule=SplitRule()))
    rows = cast(list[Mapping[str, object]], results["C1"].detail["rows"])
    span = [r for r in rows if r["split"] == "evaluation"]
    assert {(r["family"], r["window"]) for r in span} == {
        (f, w) for f in ("trend", "premium_basis") for w in ("w1", "w2")
    }
    catalog = Catalog.open(data_root / "meta" / "catalog.db")
    try:
        panel = load_universe_panel(
            PointInTime(catalog),
            data_root,
            PanelStore(data_root / "cache" / "panels"),
            WINDOW,
            CONFIG,
            top_m=100,
            rule=RULE,
            datasets=panel_datasets("premium_basis"),
        ).panel
    finally:
        catalog.close()
    want = pr.input_coverage("premium_basis", evaluation_span(panel, WINDOW, rule=SplitRule()), require_funding=False)
    got = next(r for r in span if r["family"] == "premium_basis" and r["window"] == "w1")
    assert got["inputs"] == [{"dataset": PREMIUM, "coverage": pytest.approx(want[PREMIUM], rel=1e-12)}]
    default = _by(run_checks(reg, data_root, windows=WINDOWS, split_rule=SplitRule()))
    assert not [r for r in cast(list[Mapping[str, object]], default["C1"].detail["rows"]) if r["split"] == "evaluation"]


def test_a_c7_failure_prints_only_the_statuses_and_never_the_candidate_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review fix 6: the previous campaign's candidate cell is in the new grid; C3 would name it (its coverage is
    unknown here), so C7 fails and the output keeps only each item's status and C7's own problems."""
    root = tmp_path / "root"
    (root / "run").mkdir(parents=True)
    candidate = "trend@1d|top100|w2"
    state = CampaignState.new("c3", [Cell.parse(candidate)], max_pulls=3)
    state.candidates.append(candidate)
    state.history.append({"cell": candidate, "cause": "candidate", "reward": 0.0, "summary": {"s3_sr": 2.0}})
    (root / "run" / "campaign-c3.json").write_text(json.dumps({"state": state.to_json()}), encoding="utf-8")
    monkeypatch.setenv("DATA_ROOT", str(root))
    spec = tmp_path / "registration.json"
    spec.write_text(_registration().model_dump_json(), encoding="utf-8")
    assert main(["--registration", str(spec)]) == 3
    text = capsys.readouterr().out
    assert candidate not in text and "s3_sr" not in text
    out = json.loads(text)
    checks = {c["check"]: c for c in out["checks"]}
    assert checks["C7"]["status"] == "fail"
    assert checks["C3"]["status"] == "hold" and checks["C3"]["problems"] == []
    assert set(checks["C1"]) == {"check", "status", "problems"}  # no rows re-printed


def test_one_missing_shard_holds_the_whole_panel(data_root: Path) -> None:
    next(iter(sorted((data_root / "cache" / "panels").glob("*.json")))).unlink()
    results = _by(run_checks(_registration(), data_root, windows=WINDOWS, split_rule=SplitRule()))
    rows = cast(list[Mapping[str, object]], results["C1"].detail["rows"])
    assert {r["status"] for r in rows} == {"hold"}
    assert not list((data_root / "cache" / "panels").glob("*.tmp"))


def test_the_tool_writes_nothing_and_prints_only_whitelisted_keys(
    data_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(data_root))
    spec = tmp_path / "spec" / "registration.json"
    spec.parent.mkdir()
    spec.write_text(_registration().model_dump_json(), encoding="utf-8")
    before = _snapshot(data_root)
    code = main(["--registration", str(spec)])
    assert _snapshot(data_root) == before
    assert _no_data_in_the_wal(data_root)
    assert not (data_root / "run" / "research.lock").exists()
    out = json.loads(capsys.readouterr().out)
    assert code == 3  # the real windows have no cached shard in this folder
    assert pr.check_output(out, forbidden=[]).status == "pass"


def test_the_example_on_an_empty_data_root_exits_3_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("DATA_ROOT", str(empty))
    assert main(["--registration", str(EXAMPLE)]) == 3
    assert list(empty.iterdir()) == []
    out = json.loads(capsys.readouterr().out)
    assert out["result"] == "hold"
    checks = {c["check"]: c for c in out["checks"]}
    assert checks["C1"]["status"] == "hold"
    assert checks["C2"]["status"] == "fail"  # no previous campaign file


def test_an_unreadable_registration_exits_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "empty"))
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert main(["--registration", str(bad)]) == 3
    assert json.loads(capsys.readouterr().out)["result"] == "hold"


def test_the_help_names_the_registration_option(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--help"])
    assert stop.value.code == 0
    assert "--registration" in capsys.readouterr().out
