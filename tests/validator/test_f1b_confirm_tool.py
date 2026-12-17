"""ADR-079 decision 5: tools/measure_f1b_confirm.py (start checks, seeds, memory stop, resume, provenance, and the
2-1 closed-session bug of 2026-12-09)."""

from __future__ import annotations

import hashlib
import json
import runpy
import types
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator.f1b_confirm import (
    ALPHAS,
    CELL_FAMILY,
    E1,
    F1B,
    NULL_MARKETS,
    PAIRS_PER_ALPHA,
    REGISTRATION_DOC,
    digest,
    digest_f1b,
    null_key,
    signal_key,
)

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
    name = REGISTRATION_DOC
    assert start(tmp_path, name, sha, _fake_git(ok)) == []
    assert any("uncommitted" in p for p in start(tmp_path, name, sha, _fake_git(ok | {"status": " M src/x.py"})))
    assert any(
        "not the registration commit" in p for p in start(tmp_path, name, sha, _fake_git(ok | {"log": "d" * 40}))
    )
    assert any("does not hash" in p for p in start(tmp_path, name, "0" * 64, _fake_git(ok)))
    assert any("not registered yet" in p for p in start(tmp_path, name, "", _fake_git(ok)))
    doc.unlink()
    assert any("missing" in p for p in start(tmp_path, name, sha, _fake_git(ok)))


def test_main_refuses_a_registered_call_when_a_start_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """`main` runs the start checks before anything is read: an unregistered sha (or any failed check) is exit 3."""
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", {"f1b": "", "e1": ""})
    assert MAIN(["--check-only"]) == 3
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", {"f1b": "0" * 64, "e1": ""})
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


# ---- powerplan P2: the tool takes an experiment ("f1b" default, "e1" = ADR-083 decision 5); F1b's output stays


def _arm(r0: bool, r1: bool, passed: bool | None = None) -> dict[str, object]:
    arm: dict[str, object] = {"cause": "below_bar", "r0": r0, "r1": r1, "r2": r1}
    if passed is not None:
        arm["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return arm


def _whole(settings_digest: str) -> dict[str, list[dict[str, object]]]:
    """The whole registered key set as the tool's three state files, with a few candidates and passes in it."""
    prov: dict[str, object] = {
        "code_sha": "c" * 40,
        "settings_digest": settings_digest,
        "registration_sha256": "r" * 64,
        "trial": False,
    }
    out, r0_hit, r1_hit, r1_miss = (
        _arm(False, False),
        _arm(True, True, True),
        _arm(False, True, True),
        _arm(False, True, False),
    )
    files: dict[str, list[dict[str, object]]] = {"signal": [], "null-neutral": [], "null-bootstrap": []}
    for alpha in ALPHAS:
        for k in range(PAIRS_PER_ALPHA):
            a = r0_hit if k < 2 else r1_hit if k < 7 else _arm(True, True, False) if k < 9 else out
            b = r0_hit if k < 12 else r1_hit if k < 36 else r1_miss if k < 40 else out
            row: dict[str, object] = {"key": signal_key(alpha, k), "a": a, "b": b, "oracle_true_sr": 0.16}
            if k % 3:
                row |= {"true_a": 0.06 + 0.0001 * k, "true_b": 0.09 - 0.0002 * k}
            files["signal"].append(row | prov)
    for kind in ("neutral", "bootstrap"):
        for family in CELL_FAMILY.values():
            for k in range(NULL_MARKETS):
                b = out
                if kind == "bootstrap" and family == "low_vol" and k < 6:
                    b = r0_hit if k == 0 else _arm(True, True, False) if k < 3 else r1_miss
                files[f"null-{kind}"].append({"key": null_key(kind, family, k), "a": out, "b": b} | prov)
    return files


def _write(folder: Path, files: Mapping[str, list[dict[str, object]]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in files.items():
        (folder / f"{name}.jsonl").write_bytes("".join(json.dumps(r) + chr(10) for r in rows).encode("utf-8"))


# sha256 of the report the tool wrote from `_whole(digest_f1b())` before it took an experiment (commit 7d30899)
F1B_REPORT_SHA256 = "136ecd08aebd0c5ae44421836593979b853db84af30560a81728619cbfd6620a"


def test_the_f1b_report_text_is_unchanged(tool: Path) -> None:
    """The finished measurement's report, rendered from the same rows, is byte for byte the text of the tool
    before it took an experiment: verdict, counts at R1, both nulls."""
    sd = tool / "run" / "f1b-confirm"
    _write(sd, _whole(digest_f1b()))
    for argv in (["--report"], ["--report", "--experiment", "f1b"]):
        assert MAIN([*argv, "--root", str(tool)]) == 0
        report = (sd / "report.md").read_bytes()
        assert hashlib.sha256(report).hexdigest() == F1B_REPORT_SHA256
        (sd / "report.md").unlink()
    text = report.decode("utf-8")
    assert text.startswith("# F1b 확인 측정 판정 (ADR-079, 등록 문서 " + REGISTRATION_DOC + ")")
    assert "통과 A 14 / B 72" in text and "팔 B R1 6 / 통과 1" in text and "(c)" not in text
    assert not (tool / "run" / "e1-f1b-r0").exists()


def test_the_e1_report_judges_the_same_rows_at_r0(tool: Path) -> None:
    """E1's report: its own folder and digest, passes and null candidates counted at R0, the (c) line and the two
    shares of ADR-083 addendum 2."""
    sd = tool / "run" / "e1-f1b-r0"
    _write(sd, _whole(digest(E1)))
    assert MAIN(["--report", "--experiment", "e1", "--root", str(tool)]) == 0
    text = (sd / "report.md").read_bytes().decode("utf-8")
    assert text.startswith("# E1 (F1b + R0) 측정 판정 (ADR-083, 1단 규칙 R0, 등록 문서 " + E1.registration_doc + ")")
    assert "- 판정: **예**" in text  # R0: A 4 / B 24, gain 20 / 258, bootstrap arm B R0 3 with 1 pass
    assert "통과 A 4 / B 24" in text and "팔 B R0 3 / 통과 1" in text and "R1 6" in text
    assert "(c) 충족" in text and "4/258" in text
    assert "팔 B만 R0 후보인 짝의 C4 통과 16/16" in text and "팔 A R0 후보의 C4 통과 4/8" in text
    assert "잠정" in text
    assert not (tool / "run" / "f1b-confirm").exists()


def test_the_e1_report_refuses_a_partial_design(tool: Path) -> None:
    sd = tool / "run" / "e1-f1b-r0"
    files = _whole(digest(E1))
    _write(sd, files | {"signal": files["signal"][:-1]})
    assert MAIN(["--report", "--experiment", "e1", "--root", str(tool)]) == 3
    assert not (sd / "report.md").exists()
    _write(sd, files)
    assert MAIN(["--report", "--root", str(tool)]) == 3  # F1b's report never reads E1's folder
    _write(sd, _whole(digest_f1b()))  # rows of another experiment's settings are not E1's
    assert MAIN(["--report", "--experiment", "e1", "--root", str(tool)]) == 3
    assert not (sd / "report.md").exists() and not (tool / "run" / "f1b-confirm").exists()


@pytest.mark.parametrize("seed", ["71", "72"])
def test_a_trial_may_not_use_71_or_72(seed: str, tool: Path) -> None:
    for argv in (
        ["signal", "--alpha", "cross", "--trial", "--experiment", "e1", "--seed", seed],
        ["null", "--kind", "bootstrap", "--trial", "--experiment", "e1", "--seed", seed],
        ["signal", "--alpha", "cross", "--trial", "--seed", seed],
    ):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--small", "--limit", "1", "--root", str(tool)])
        assert stop.value.code == 2
    assert not (tool / "run").exists()


def test_the_registered_seeds_come_from_the_experiment() -> None:
    base = _fn("base_seed")

    assert [base(F1B, w, k, None) for w, k in (("signal", None), ("null", "neutral"), ("null", "bootstrap"))] == [
        69,
        69,
        70,
    ]
    assert [base(E1, w, k, None) for w, k in (("signal", None), ("null", "neutral"), ("null", "bootstrap"))] == [
        71,
        71,
        72,
    ]
    assert base(E1, "signal", None, 9) == 9 and base(E1, "null", "bootstrap", 11) == 11  # a trial's own seed


def test_an_unregistered_experiment_s_registered_call_is_refused(tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a pinned document sha256 every non-trial call of that experiment exits 3 before any read (E1 was in
    this state until its registration commit)."""
    f1b = cast(dict[str, str], MAIN.__globals__["REGISTRATION_SHA256"])["f1b"]
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", {"f1b": f1b, "e1": ""})
    assert MAIN(["--check-only", "--experiment", "e1"]) == 3
    assert MAIN(["signal", "--alpha", "cross", "--experiment", "e1", "--limit", "1", "--root", str(tool)]) == 3
    assert not (tool / "run").exists()


def test_a_registered_e1_call_needs_the_registered_setup_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The setup file decides the R0 bar's N and the planted strengths and is in no digest: E1 pins its sha256."""
    problems = _fn("setup_problems")
    name = cast(str, MAIN.__globals__["SETUP_NAME"])
    assert any("missing" in p for p in problems(tmp_path, "e1"))
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / name).write_bytes(b'{"start_n": {}}\n')
    assert any("does not hash" in p for p in problems(tmp_path, "e1"))
    sha = _fn("sha256_file")(tmp_path / "run" / name)
    monkeypatch.setitem(MAIN.__globals__, "SETUP_SHA256", {"e1": sha})
    assert problems(tmp_path, "e1") == []
    (tmp_path / "run" / name).write_bytes(b'{"start_n": {"w2": 1}}\n')
    assert any("does not hash" in p for p in problems(tmp_path, "e1"))
    assert problems(tmp_path, "f1b") == []  # F1b registered no setup hash: its start checks are as they were


def test_start_problems_checks_the_experiment_s_own_document(tmp_path: Path) -> None:
    """The start checks hash and `git log` the document they are given: E1's, not F1b's."""
    doc = tmp_path / E1.registration_doc
    doc.parent.mkdir(parents=True)
    doc.write_bytes(b"e1 registered" + bytes([10]))
    sha = _fn("sha256_file")(doc)
    asked: list[tuple[str, ...]] = []

    def git(_repo: Path, *args: str) -> str:
        asked.append(args)
        return {"status": "", "rev-parse": "c" * 40, "log": "c" * 40}[args[0]]

    start = _fn("start_problems")
    assert start(tmp_path, E1.registration_doc, sha, git) == []
    assert [a[-1] for a in asked if a[0] == "log"] == [E1.registration_doc]
    problems = start(tmp_path, REGISTRATION_DOC, sha, git)  # F1b's document is not in this tree
    assert any("missing" in p and REGISTRATION_DOC in p for p in problems)
    assert E1.registration_doc != REGISTRATION_DOC


def test_the_e1_state_folder_and_provenance_digest(tool: Path) -> None:
    """A small E1 trial end to end: rows under run/e1-f1b-r0-trial with E1's settings digest and the trial seed's
    markets; F1b's folders are not touched and the ruler cache has its own name."""
    argv = ["signal", "--alpha", "cross", "--trial", "--small", "--limit", "1", "--experiment", "e1"]
    assert MAIN([*argv, "--root", str(tool)]) == 0
    sd = tool / "run" / "e1-f1b-r0-trial"
    rows = [cast(dict[str, Any], json.loads(line)) for line in (sd / "signal.jsonl").read_text("utf-8").splitlines()]
    assert len(rows) == 1
    row = rows[0]
    assert row["key"] == "signal|cross|0" and row["trial"] is True
    assert row["settings_digest"] == digest(E1) != digest_f1b()
    assert row["seed"] == _fn("seed_of")(9, "signal", "cross", 0)
    for arm in ("a", "b"):
        assert {"cause", "r0", "r1", "r2"} <= set(row[arm])
        assert ("verdict" in row[arm]) == bool(row[arm]["r1"])  # the run path is F1b's: R1 candidates are judged
        assert not row[arm]["r0"] or row[arm]["r1"]  # an R0 candidate is an R1 candidate
    assert (sd / "ruler_e1_cross_trial.npz").exists()
    assert sorted(p.name for p in (tool / "run").iterdir()) == ["e1-f1b-r0-trial"]
    assert any("trial" in p for p in _fn("report_problems")(rows, E1))  # never judged
