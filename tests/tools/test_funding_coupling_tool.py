"""fcal (ADR-084 addendum 2026-12-27): tools/measure_funding_coupling.py. Only synthetic panels under temporary
folders: the real research windows are read by the user-approved run, never by a test."""

from __future__ import annotations

import contextlib
import io
import json
import runpy
import types
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.catalog.epochs import EPOCH2_WINDOWS
from quant_research.validator.funnel_power import REGISTERED_SEEDS
from quant_research.validator.null_pipeline import Plant, SyntheticSpec, synthetic_panel

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_funding_coupling.py"))
NAMES = [f"S{k:02d}USDT" for k in range(24)]
VOLUMES = {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)}
BARS = 200
C = 0.0005  # a test value
RESEARCH = [(w.from_ns, w.to_ns) for w in EPOCH2_WINDOWS if w.role == "research"]


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


@pytest.fixture(scope="module")
def panels() -> dict[str, Panel]:
    """Two "windows" of a market whose settled funding follows the momentum tilt with size C."""
    cfg = PanelConfig(D)
    days = BARS // 2
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/tool.parquet", 1)], cfg)
    spec = SyntheticSpec(
        block_len=5, null="neutral", hours=BARS, prefix_stable=True, plants=(Plant("xs_momentum", 0.004),),
        settle_funding=True, funding_coupling=("xs_momentum", C),
    )  # fmt: skip
    return {
        "w1": synthetic_panel(base, spec, seed=3, inputs=True, quote_volume=VOLUMES),
        "w2": synthetic_panel(base, replace(spec, block_len=7), seed=5, inputs=True, quote_volume=VOLUMES),
    }


def _run(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = MAIN(argv)
    return int(code), out.getvalue()


def test_measure_reports_every_window_and_shape_and_the_rules_c(panels: dict[str, Panel]) -> None:
    result = cast(dict[str, Any], _fn("measure")(panels))
    json.dumps(result)  # the record is JSON as it stands
    assert set(result["windows"]) == {"w1", "w2"}
    for window in result["windows"].values():
        assert window["intervals"] == BARS - 1 and window["symbols"] == len(NAMES)
        assert set(window["shapes"]) == {"cross", "xs_momentum", "xs_short_reversal"}
        momentum = window["shapes"]["xs_momentum"]
        assert momentum["months"] >= 6 and momentum["mean_names_a_day"] == len(NAMES)
        assert 0.9 * C <= momentum["mean"] <= 1.05 * C and momentum["t"] > 10
    assert result["grounded"]["xs_momentum"] is True
    assert 0.9 * C <= result["c"]["xs_momentum"] <= C  # cut down, never up
    smallest = min(w["shapes"]["xs_momentum"]["mean"] for w in result["windows"].values())
    assert result["c"]["xs_momentum"] <= smallest


def test_a_dry_run_writes_nothing_and_a_written_result_is_never_replaced(
    panels: dict[str, Panel], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_load(root: Path) -> tuple[dict[str, Panel], dict[str, list[str]]]:
        assert root == tmp_path
        return panels, {"w1": ["ZZZUSDT"], "w2": []}

    monkeypatch.setitem(MAIN.__globals__, "load_panels", fake_load)
    code, out = _run(["--root", str(tmp_path)])
    assert code == 0 and "xs_momentum" in json.loads(out)["c"]
    assert (
        json.loads(out)["windows"]["w1"]["missing"] == ["ZZZUSDT"] and json.loads(out)["windows"]["w2"]["missing"] == []
    )
    assert list(tmp_path.iterdir()) == []
    code, out = _run(["--root", str(tmp_path), "--write"])
    written = Path(json.loads(out)["written"])
    assert code == 0 and written.parent == tmp_path / "run" / "funding-coupling"
    assert json.loads(written.read_text(encoding="utf-8"))["c"] == json.loads(out)["c"]
    now = datetime(2026, 12, 27, 3, 4, 5, tzinfo=UTC)
    first = _fn("write_result")(tmp_path / "out", {"a": 1}, now)
    assert first.name == "funding-coupling-20261227T030405Z.json"
    with pytest.raises(FileExistsError):
        _fn("write_result")(tmp_path / "out", {"a": 2}, now)
    assert json.loads(first.read_text(encoding="utf-8")) == {"a": 1}


def test_only_a_span_inside_one_research_window_may_be_read() -> None:
    problem = _fn("window_problem")
    for name in ("w1", "w2"):
        first, end = _fn("window_ns")(name)
        assert problem(first, end, RESEARCH) is None
    first, end = _fn("window_ns")("w1")
    assert "outside the research periods" in problem(first, end + D, RESEARCH)  # one day into the holdout
    w2_first, _ = _fn("window_ns")("w2")
    assert "outside the research periods" in problem(first, w2_first, RESEARCH)  # across the holdout


def test_a_window_outside_research_is_refused_before_anything_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(_fn("load_panels").__globals__, "WINDOWS", {"h": ((2023, 1), (2024, 12))})
    code, out = _run(["--root", str(tmp_path), "--write"])
    assert code == 3 and "outside the research periods" in json.loads(out)["refused"]
    assert list(tmp_path.iterdir()) == []


def test_a_root_without_a_catalog_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    code, out = _run(["--root", str(tmp_path), "--write"])
    assert code == 3 and "no catalog" in json.loads(out)["refused"]
    assert list(tmp_path.iterdir()) == []


def test_the_data_root_must_be_named() -> None:
    with pytest.raises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
        MAIN([])
    assert stop.value.code == 2


def test_the_example_registration_reserves_only_free_seeds() -> None:
    """fimpl reserved seed 92: the example a registration is copied from must not name a registered seed."""
    example = json.loads((REPO / "docs" / "examples" / "preregistration.example.json").read_bytes())
    assert example["reserved_seeds"] == [93, 94]
    assert not set(example["reserved_seeds"]) & REGISTERED_SEEDS


def test_a_refused_read_ends_with_exit_3_and_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The seal's refusal (a span outside research) and a missing lake file are `refused`, not a traceback."""
    from quant_research.errors import AppError

    for error in (AppError("span reaches the holdout"), FileNotFoundError("lake file gone")):

        def failing(root: Path, error: Exception = error) -> tuple[dict[str, Panel], dict[str, list[str]]]:
            raise error

        monkeypatch.setitem(MAIN.__globals__, "load_panels", failing)
        code, out = _run(["--root", str(tmp_path), "--write"])
        assert code == 3 and type(error).__name__ in json.loads(out)["refused"]
    assert list(tmp_path.iterdir()) == []
