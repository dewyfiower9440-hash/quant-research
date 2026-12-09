"""ADR-079 decision 5: tools/measure_f1b_confirm.py (start checks, seeds, memory stop, resume, provenance, and the
2-1 closed-session bug of 2026-12-09)."""

from __future__ import annotations

import json
import runpy
import types
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator.f1b_confirm import REGISTRATION_DOC, digest_f1b

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_f1b_confirm.py"))
NAMES = [f"G{k}USDT" for k in range(4)]


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def _fake_git(outputs: Mapping[str, str]) -> Callable[..., str]:
    def git(_repo: Path, *args: str) -> str:
        return outputs[args[0]]

    return git


def test_start_checks_pass_only_on_a_clean_registration_commit(tmp_path: Path) -> None:
    doc = tmp_path / REGISTRATION_DOC
    doc.parent.mkdir(parents=True)
    doc.write_bytes(b"registered\n")
    sha = _fn("sha256_file")(doc)
    start = _fn("start_problems")
    ok = {"status": "", "rev-parse": "c" * 40, "log": "c" * 40}
    assert start(tmp_path, sha, _fake_git(ok)) == []
    assert any("uncommitted" in p for p in start(tmp_path, sha, _fake_git(ok | {"status": " M src/x.py"})))
    assert any("not the registration commit" in p for p in start(tmp_path, sha, _fake_git(ok | {"log": "d" * 40})))
    assert any("does not hash" in p for p in start(tmp_path, "0" * 64, _fake_git(ok)))
    assert any("not registered yet" in p for p in start(tmp_path, "", _fake_git(ok)))
    doc.unlink()
    assert any("missing" in p for p in start(tmp_path, sha, _fake_git(ok)))


def test_main_refuses_a_registered_call_when_a_start_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """`main` runs the start checks before anything is read: an unregistered sha (or any failed check) is exit 3."""
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", "")
    assert MAIN(["--check-only"]) == 3
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", "0" * 64)
    assert MAIN(["--check-only"]) == 3


@pytest.mark.parametrize(
    "argv", [["signal", "--alpha", "cross", "--trial", "--seed", "69"], ["--trial", "--seed", "70"]]
)
def test_a_trial_may_not_use_a_registered_seed(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        MAIN(argv)
    assert stop.value.code == 2


def test_seed_and_small_are_for_trials_only() -> None:
    for argv in (["signal", "--alpha", "cross", "--seed", "11"], ["signal", "--alpha", "cross", "--small"]):
        with pytest.raises(SystemExit) as stop:
            MAIN(argv)
        assert stop.value.code == 2


def _inputs() -> Any:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/f1b-tool.parquet", 1)], cfg)
    setup = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": 0.02, "slow_reversion:4": 0.2},
    }
    return TOOL["Inputs"](base, setup, None)


def _load(_root: Path) -> Any:
    return _inputs()


@pytest.fixture
def tool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The tool with synthetic inputs and plenty of memory; its data root is a temporary folder."""
    monkeypatch.setitem(MAIN.__globals__, "load_inputs", _load)
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 10_000.0)
    monkeypatch.setitem(MAIN.__globals__, "peak_mb", lambda: 500.0)
    return tmp_path


def test_the_memory_stop_exits_3_before_any_market(tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 2_999.0)
    with pytest.raises(SystemExit) as stop:
        MAIN(["signal", "--alpha", "cross", "--trial", "--small", "--limit", "1", "--root", str(tool)])
    assert stop.value.code == 3
    assert not (tool / "run" / "f1b-confirm-trial" / "signal.jsonl").exists()


def test_a_closed_session_cannot_be_read(tool: Path) -> None:
    """The 2-1 bug (2026-12-09): a trial looked up after its batch session closed. The session refuses it loudly."""
    h = TOOL["Harness"](_inputs(), tool / "w")
    with h.session() as ses:
        pass
    with pytest.raises(RuntimeError, match="closed"):
        ses.spec_of(1)
    with pytest.raises(RuntimeError, match="closed"):
        ses.tags_of(1)


def test_one_trial_pair_runs_end_to_end_and_resumes(tool: Path) -> None:
    argv = ["signal", "--alpha", "cross", "--trial", "--small", "--limit", "1", "--root", str(tool)]
    assert MAIN(argv) == 0
    state = tool / "run" / "f1b-confirm-trial" / "signal.jsonl"
    rows = [cast(dict[str, Any], json.loads(line)) for line in state.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    row = rows[0]
    assert row["key"] == "signal|cross|0" and row["trial"] is True
    assert row["settings_digest"] == digest_f1b() and len(str(row["code_sha"]).removesuffix("+dirty")) == 40
    assert "registration_sha256" in row
    for arm in ("a", "b"):
        assert {"cause", "r0", "r1", "r2"} <= set(row[arm])
        assert ("verdict" in row[arm]) == bool(row[arm]["r1"])  # only R1 candidates are judged
    assert row["b"]["spec_family"] == "low_vol"  # ADR-079 decision 3 (this market's arm B combines points)
    assert 1 <= len(row["b"]["members"]) <= 5
    assert row["true_b"] is not None
    assert row["oracle_true_sr"] is not None
    # resume: the finished key is skipped, the next one is written
    assert MAIN(argv) == 0
    keys = [json.loads(line)["key"] for line in state.read_text(encoding="utf-8").splitlines()]
    assert keys == ["signal|cross|0", "signal|cross|1"]
    assert not (tool / "run" / "f1b-confirm-trial" / "tmp" / "signal-cross").exists()  # temporary databases removed


def test_a_cut_last_line_is_dropped_so_the_key_runs_again(tmp_path: Path) -> None:
    """A process killed while appending leaves a last line without its newline: it is not a finished row."""
    state = tmp_path / "signal.jsonl"
    whole = json.dumps({"key": "signal|cross|0"}) + "\n"
    state.write_text(whole + '{"key": "signal|cross|1", "a": {', encoding="utf-8")
    assert [r["key"] for r in _fn("read_rows")(state)] == ["signal|cross|0"]
    _fn("append_row")(state, {"key": "signal|cross|1"})  # the cut line goes before the next row is written
    assert state.read_text(encoding="utf-8") == whole + json.dumps({"key": "signal|cross|1"}) + "\n"
    state.write_text(whole + "{broken}\n", encoding="utf-8")  # a damaged FINISHED line is refused, never skipped
    with pytest.raises(ValueError):
        _fn("read_rows")(state)


def test_report_refuses_rows_that_are_not_the_whole_design(tool: Path) -> None:
    sd = tool / "run" / "f1b-confirm"
    sd.mkdir(parents=True)
    (sd / "signal.jsonl").write_text(json.dumps({"key": "signal|cross|0"}) + "\n", encoding="utf-8")
    assert MAIN(["--report", "--root", str(tool)]) == 3
    assert not (sd / "report.md").exists()
