"""ADR-084 code bundle A (P1a, item B): registered seeds 56..92 at the tools (91 since powerplan P4b-3: the
cost-underestimate defect measurement; 92 since fimpl: the funding-omission defect). The three null tools have no
registered mode, so they refuse the whole range; `brain_replay.py` replays FINISHED registered measurements and must
accept it; no tool's seed argument defaults into the range."""

from __future__ import annotations

import ast
import runpy
import sys
import types
from pathlib import Path

import pytest

from quant_research.validator import funnel_power
from quant_research.validator.funnel_power import REGISTERED_SEEDS

TOOLS = Path(__file__).resolve().parents[2] / "tools"
SEEDS = ["56", "70", "71", "90", "91", "92"]


def _refused(
    tool: str, seed: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], empty_root: Path
) -> str:
    """The tool's argparse error for `--seed <seed>` (exit 2: before any setting, lock or file is read). The data
    root is an empty folder: a tool that did NOT refuse would otherwise start a real measurement on the lake."""
    monkeypatch.setenv("DATA_ROOT", str(empty_root))
    main = runpy.run_path(str(TOOLS / tool))["main"]
    assert isinstance(main, types.FunctionType)
    monkeypatch.setattr(sys, "argv", [tool, "--seed", seed])
    with pytest.raises(SystemExit) as stop:
        main()
    assert stop.value.code == 2
    return capsys.readouterr().err


@pytest.mark.parametrize("seed", SEEDS)
def test_run_null_pipeline_refuses_a_registered_seed(
    seed: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert "56..92" in _refused("run_null_pipeline.py", seed, monkeypatch, capsys, tmp_path)


@pytest.mark.parametrize("seed", SEEDS)
def test_run_null_v2_refuses_a_registered_seed(
    seed: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert "56..92" in _refused("run_null_v2.py", seed, monkeypatch, capsys, tmp_path)


@pytest.mark.parametrize("seed", SEEDS)
def test_measure_combined_null_refuses_a_registered_seed(
    seed: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert "56..92" in _refused("measure_combined_null.py", seed, monkeypatch, capsys, tmp_path)


def test_brain_replay_accepts_a_registered_seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The replay reproduces the markets of a finished registered measurement (seed 57 in its own usage line): its
    argument check lets the seed through and the run goes on to read the setup file (absent here: no replay runs)."""
    main = runpy.run_path(str(TOOLS / "brain_replay.py"))["main"]
    assert isinstance(main, types.FunctionType)
    setup = tmp_path / "no-such.setup.json"
    args = ["--setup", str(setup), "--base", str(tmp_path / "base.parquet"), "--alpha", "slow_reversion"]
    args += ["--z", "6", "--rep", "0", "--family", "mean_reversion", "--space-version", "4", "--n-rule", "cell"]
    args += ["--seed", "57", "--out", str(tmp_path / "replay.json")]
    assert 57 in REGISTERED_SEEDS
    monkeypatch.setattr(sys, "argv", ["brain_replay.py", *args])
    with pytest.raises(FileNotFoundError) as stop:  # past the arguments, at the first file it reads
        main()
    assert stop.value.filename == str(setup) and not (tmp_path / "replay.json").exists()


def _seed_defaults(path: Path) -> list[tuple[str, int | None]]:
    """(option, default) of every argparse option of the file whose name holds 'seed'; a default given by a name is
    looked up in the file's own constants, then in `funnel_power` (TRIAL_SEED)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    constants: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and type(node.value.value) is int:
            constants |= {t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)}
    out: list[tuple[str, int | None]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "add_argument" or not node.args:
            continue
        name = node.args[0]
        if not (isinstance(name, ast.Constant) and isinstance(name.value, str) and "seed" in name.value):
            continue
        default = next((k.value for k in node.keywords if k.arg == "default"), None)
        if default is None or (isinstance(default, ast.Constant) and default.value is None):
            out.append((name.value, None))
        elif isinstance(default, ast.Constant) and type(default.value) is int:
            out.append((name.value, default.value))
        else:
            assert isinstance(default, ast.Name), f"{path.name} {name.value}: default {ast.unparse(default)}"
            value = constants.get(default.id, getattr(funnel_power, default.id, None))
            assert type(value) is int, f"{path.name} {name.value}: default {default.id} is no known integer"
            out.append((name.value, value))
    return out


def test_no_tool_defaults_to_a_registered_seed() -> None:
    found = {(p.name, option): default for p in sorted(TOOLS.glob("*.py")) for option, default in _seed_defaults(p)}
    assert len(found) >= 8  # the scan sees the tools' seed options (10 at the time of writing)
    assert found[("run_null_pipeline.py", "--seed")] == 7 and found[("measure_funnel_power.py", "--seed")] is None
    inside = {key: default for key, default in found.items() if default is not None and default in REGISTERED_SEEDS}
    assert inside == {}


def test_precheck_synthetic_seeds_are_outside_the_registered_range() -> None:
    """`--trial --synthetic` markets of tools/precheck_ingredients.py: 73 / 74 were the numbers of E2's registered
    seeds (another generator, so not the same markets, but the same numbers)."""
    tree = ast.parse((TOOLS / "precheck_ingredients.py").read_text(encoding="utf-8"))
    values = [
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "SYNTHETIC_SEEDS" for t in node.targets)
    ]
    assert values == [{"w1": 1073, "w2": 1074}]
    assert not set(values[0].values()) & REGISTERED_SEEDS
