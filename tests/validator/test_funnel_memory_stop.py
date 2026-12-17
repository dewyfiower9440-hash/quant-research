"""ADR-083 (common rule) / ADR-084 code bundle A (P1a, item H): tools/measure_funnel_power.py stops with exit 3 when
free memory is below 3,000 MB, before a replication starts. The tool has no test of its own main (it reads the
lake), so two things are verified here and nothing more: `guard` itself exits 3 below the floor, and - read from the
source - each of the four replication loops calls it after the skip of finished keys and before the replication's
work and its append to the state file. That a stopped run keeps its rows follows from that position (a stop never
falls between a replication's work and its append; rows are only ever appended); no run is executed to show it."""

from __future__ import annotations

import ast
import runpy
import types
from pathlib import Path

import pytest

from quant_research.validator.f1b_confirm import MIN_FREE_MB

PATH = Path(__file__).resolve().parents[2] / "tools" / "measure_funnel_power.py"
TOOL = runpy.run_path(str(PATH))
GUARD = TOOL["guard"]
assert isinstance(GUARD, types.FunctionType)
WORK = ("replicate", "probe_z", "holdout")  # what a replication runs


def _function(name: str) -> ast.FunctionDef:
    tree = ast.parse(PATH.read_text(encoding="utf-8"))
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _is_guard(node: ast.stmt) -> bool:
    return isinstance(node, ast.Expr) and ast.unparse(node.value) == "guard()"


def _guarded_loops() -> list[ast.For]:
    """The `for` loops of main whose body calls guard() as a statement of its own."""
    return [n for n in ast.walk(_function("main")) if isinstance(n, ast.For) and any(_is_guard(s) for s in n.body)]


def _mentions(tree: ast.AST) -> set[str]:
    """Every name, attribute and string constant of the code (comments and docstrings of other words aside)."""
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    return names | {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def test_measure_funnel_power_stops_with_exit_3_below_the_free_memory_floor(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert MIN_FREE_MB == 3_000
    monkeypatch.setitem(GUARD.__globals__, "free_mb", lambda: 2_999.0)
    with pytest.raises(SystemExit) as stop:
        GUARD()
    assert stop.value.code == 3
    assert capsys.readouterr().out.startswith("STOP: free memory 2999 MB < 3000 MB")
    monkeypatch.setitem(GUARD.__globals__, "free_mb", lambda: 3_000.0)
    GUARD()  # at the floor the run goes on
    assert capsys.readouterr().out == ""


def test_the_memory_stop_is_at_the_start_of_each_of_the_four_replication_loops() -> None:
    """From the source: the normal run, M2, the repetition and the probe each call guard() after the `continue`
    that skips finished keys (so a finished run still reports under low memory) and before the replication's work
    and its one append to the state file; no replication runs outside these loops."""
    loops = _guarded_loops()
    assert len(loops) == 4
    ran: set[str] = set()
    for loop in loops:
        at = next(i for i, s in enumerate(loop.body) if _is_guard(s))
        before, after = loop.body[:at], loop.body[at + 1 :]
        skips = [s for s in before if isinstance(s, ast.If) and any(isinstance(b, ast.Continue) for b in s.body)]
        assert skips, ast.unparse(loop)[:80]
        calls_before = [c for s in before for c in ast.walk(s) if isinstance(c, ast.Call)]
        assert [c for c in calls_before if ast.unparse(c.func) in WORK] == []
        calls_after = [c for s in after for c in ast.walk(s) if isinstance(c, ast.Call)]
        ran |= {ast.unparse(c.func) for c in calls_after if ast.unparse(c.func) in WORK}
        appends = [
            w
            for s in after
            for w in ast.walk(s)
            if isinstance(w, ast.With) and ast.unparse(w.items[0].context_expr).startswith("state_path.open('a'")
        ]
        assert len(appends) == 1
    assert {"replicate", "probe_z"} <= ran
    main = _function("main")
    replicating = [n for n in ast.walk(main) if isinstance(n, ast.Call) and ast.unparse(n.func) == "replicate"]
    probing = [n for n in ast.walk(main) if isinstance(n, ast.Call) and ast.unparse(n.func) == "probe_z"]
    assert len(replicating) == 3 and len(probing) == 1  # one per guarded loop
    opens = [
        ast.unparse(c) for c in ast.walk(main) if isinstance(c, ast.Call) and ast.unparse(c.func) == "state_path.open"
    ]
    assert len(opens) == 4 and all(o.startswith("state_path.open('a'") for o in opens)  # rows are only appended


def test_the_memory_floor_is_in_no_settings_digest_and_on_no_row() -> None:
    """The floor is an operating stop: the registered settings (tools/m1_settings.py) do not name it, and in the
    tool only `guard` reads the free memory (no row field, no setup field)."""
    settings = ast.parse(PATH.with_name("m1_settings.py").read_text(encoding="utf-8"))
    assert not {"MIN_FREE_MB", "free_mb", "guard"} & _mentions(settings)
    tree = ast.parse(PATH.read_text(encoding="utf-8"))
    users = [
        f.name
        for f in ast.walk(tree)
        if isinstance(f, ast.FunctionDef)
        and any(isinstance(n, ast.Name) and n.id in ("free_mb", "MIN_FREE_MB") for n in ast.walk(f))
    ]
    assert users == ["guard"]
    strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert "free_mb" not in strings and "MIN_FREE_MB" not in strings  # no key of a row or of the setup
