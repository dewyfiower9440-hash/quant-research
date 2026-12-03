"""A setup file of the funnel power measurement is written only when the run changed it, and never by V1.

Before this, every start of the tool wrote the file again (same content): the setup V0' fixed got a new
modification time on each restart of V1 (2026-12-02), so the file could not show that nothing had changed."""

from __future__ import annotations

import ast
import copy
import json
import os
from pathlib import Path
from typing import get_args

import pytest

from quant_research.validator.funnel_power import RunKind, save_setup, setup_changed

OLD_NS = 1_700_000_000 * 10**9  # a modification time far from now: any write moves it


def a_setup() -> dict[str, object]:
    return {
        "design": {"seed": 58, "shapes": {"w2": [330, 149], "w1": [700, 305]}, "budget": [60, 5, 0.05]},
        "quote_volume": {"BTCUSDT": 1.5e9, "ETHUSDT": 7.25e8},
        "start_n": {"w2": 220, "w1": 221},
        "start_pairs": ["a|b", "c|d"],
        "symbols": ["BTCUSDT", "ETHUSDT"],
        "fixed_utc": "2026-12-01T04:50:37+00:00",
        "strengths": {"slow_reversion:6": 0.4389051151514285, "cross:4": 0.0048944525706883756},
    }


def written(path: Path, setup: dict[str, object]) -> dict[str, object]:
    """The file as an earlier run left it, with an old modification time; returns what a later run loads."""
    path.write_text(json.dumps(setup, indent=1), encoding="utf-8")
    os.utime(path, ns=(OLD_NS, OLD_NS))
    loaded: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def test_a_first_run_writes_the_setup(tmp_path: Path) -> None:
    path = tmp_path / "run.setup.json"
    assert setup_changed(None, a_setup())
    assert save_setup(path, a_setup(), loaded=None, kind="v0p") is True
    assert json.loads(path.read_text(encoding="utf-8")) == a_setup()


@pytest.mark.parametrize("kind", get_args(RunKind))
def test_a_run_that_changed_nothing_leaves_bytes_and_mtime_alone(kind: RunKind, tmp_path: Path) -> None:
    path = tmp_path / "run.setup.json"
    loaded = written(path, a_setup())
    before = path.read_bytes()
    setup = copy.deepcopy(loaded)
    setup["design"] = copy.deepcopy(loaded["design"])  # the tool assigns the design again on every start
    setup["strengths"] = copy.deepcopy(a_setup()["strengths"])  # and the strengths, rebuilt from the same values
    for _ in range(2):  # a restart, then another
        assert save_setup(path, setup, loaded=loaded, kind=kind) is False
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == OLD_NS


def test_tuples_and_the_lists_they_are_saved_as_are_the_same_setup(tmp_path: Path) -> None:
    path = tmp_path / "run.setup.json"
    loaded = written(path, a_setup())
    setup = copy.deepcopy(loaded)
    setup["design"] = {"seed": 58, "shapes": {"w2": (330, 149), "w1": (700, 305)}, "budget": (60, 5, 0.05)}
    assert not setup_changed(loaded, setup)
    assert save_setup(path, setup, loaded=loaded, kind="after") is False
    assert path.stat().st_mtime_ns == OLD_NS


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("strengths", {"slow_reversion:6": 0.4389051151514285, "cross:4": 0.0048944525706883756, "cross:3": 0.003}),
        ("quote_volume", {"BTCUSDT": 1.5e9, "ETHUSDT": 7.25e8, "SOLUSDT": 2.0e8}),
        ("start_n", {"w2": 221, "w1": 221}),
    ],
)
def test_a_run_that_added_or_changed_a_value_writes(key: str, value: object, tmp_path: Path) -> None:
    path = tmp_path / "run.setup.json"
    loaded = written(path, a_setup())
    setup = {**copy.deepcopy(loaded), key: value}
    assert setup_changed(loaded, setup)
    assert save_setup(path, setup, loaded=loaded, kind="v0p") is True
    assert json.loads(path.read_text(encoding="utf-8"))[key] == value
    assert path.stat().st_mtime_ns != OLD_NS


def test_a_removed_key_is_a_change() -> None:
    loaded = a_setup()
    setup = {k: v for k, v in loaded.items() if k != "start_pairs"}
    assert setup_changed(loaded, setup)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("strengths", {"slow_reversion:6": 0.4389051151514285, "cross:4": 0.0048944525706883756, "cross:3": 0.003}),
        ("quote_volume", {"BTCUSDT": 1.0}),
        ("start_n", {"w2": 999, "w1": 999}),
        ("fixed_utc", "2026-12-02T00:41:29+00:00"),
    ],
)
def test_v1_never_writes_and_a_v1_that_would_change_the_setup_is_refused(
    key: str, value: object, tmp_path: Path
) -> None:
    path = tmp_path / "v0p.setup.json"
    loaded = written(path, a_setup())
    before = path.read_bytes()
    with pytest.raises(ValueError, match=f"V1 only reads the setup V0' fixed.*{key}"):
        save_setup(path, {**copy.deepcopy(loaded), key: value}, loaded=loaded, kind="v1")
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == OLD_NS


def test_v1_without_a_setup_file_writes_none(tmp_path: Path) -> None:
    path = tmp_path / "missing.setup.json"
    with pytest.raises(ValueError, match="V1 only reads"):
        save_setup(path, a_setup(), loaded=None, kind="v1")
    assert not path.exists()


def test_the_written_file_is_what_the_tool_always_wrote(tmp_path: Path) -> None:
    path = tmp_path / "run.setup.json"
    save_setup(path, a_setup(), loaded=None, kind="v0p")
    assert path.read_text(encoding="utf-8") == json.dumps(a_setup(), indent=1)


def test_the_tool_writes_its_setup_only_through_save_setup() -> None:
    """The measurement tool has no test of its own main: this holds it to the one tested writer."""
    tool = Path(__file__).resolve().parents[2] / "tools" / "measure_funnel_power.py"
    tree = ast.parse(tool.read_text(encoding="utf-8"))
    writes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("write_text", "write_bytes")
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "setup_path"
    ]
    assert writes == []
    saves = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "save_setup"
    ]
    assert len(saves) == 1
    keywords = {k.arg: ast.unparse(k.value) for k in saves[0].keywords}
    assert keywords == {"loaded": "loaded_setup", "kind": "kind"}
    assert [ast.unparse(arg) for arg in saves[0].args] == ["setup_path", "setup"]
