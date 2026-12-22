"""Powerplan P3c: tools/measure_e2.py (E2 = the effective-N bar M-rho; ADR-083 decision 4). Not registered: every
non-trial call is refused. The trials run on small synthetic inputs under a temporary data root, never on the real
one."""

from __future__ import annotations

import hashlib
import json
import math
import runpy
import types
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.search.multiplicity import expected_max_sr
from quant_research.validator import paired_harness as ph
from quant_research.validator.e2_effective_n import (
    ALPHAS,
    ARM_KEY,
    CELL_FAMILY,
    NULL_MARKETS,
    NULLS,
    PAIRS_PER_ALPHA,
    REGISTRATION_DOC,
    arm_flags,
    digest_e2,
    m_rho_bar,
    null_key,
    report_problems,
    signal_key,
)
from quant_research.validator.paired_harness import SMALL_HOLDOUT, SMALL_SHAPES, ArmRead, Harness, Inputs, seed_of

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_e2.py"))
NAMES = [f"G{k}USDT" for k in range(4)]
RHO = 0.5
SIGNAL = ["signal", "--alpha", "cross", "--trial", "--small", "--rho-bar", "0.5", "--limit", "1"]
NULL = ["null", "--kind", "bootstrap", "--trial", "--small", "--rho-bar", "0.5", "--limit", "1"]
TRIAL_DIR = "e2-effective-n-trial"


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def _inputs() -> Inputs:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/e2-tool.parquet", 1)], cfg)
    setup = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": 0.02, "slow_reversion:4": 0.2},
    }
    return Inputs(base, setup, None)


def _load(_root: Path) -> Inputs:
    return _inputs()


def _no_problems(*_a: object, **_k: object) -> list[str]:
    return []


def _patch(mp: pytest.MonkeyPatch) -> None:
    """Synthetic inputs and plenty of memory: nothing of the real data root is read."""
    mp.setitem(MAIN.__globals__, "load_inputs", _load)
    mp.setitem(MAIN.__globals__, "free_mb", lambda: 10_000.0)
    mp.setitem(MAIN.__globals__, "peak_mb", lambda: 500.0)


@pytest.fixture
def tool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    _patch(monkeypatch)
    return tmp_path


def _rows(path: Path) -> list[dict[str, Any]]:
    return [cast(dict[str, Any], json.loads(line)) for line in path.read_bytes().decode("utf-8").splitlines()]


@pytest.fixture(scope="module")
def trial(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """One small signal trial batch (seed 9, cross, k 0, rho-bar 0.5), shared by the tests that read it."""
    root = tmp_path_factory.mktemp("e2-trial")
    with pytest.MonkeyPatch.context() as mp:
        _patch(mp)
        assert MAIN([*SIGNAL, "--root", str(root)]) == 0
        yield root


# ---- refusals


def test_e2_is_registered_on_its_document_the_harness_setup_and_rho_bar() -> None:
    """ADR-083 addendum 9: the tool pins the registration document as it is in the repository, the harness v2.1
    setup file E1 and E3 ran on, and the rho-bar computed once from c1 / c2."""
    doc = REPO / REGISTRATION_DOC
    assert REGISTRATION_DOC == "docs/measurements/2026-12-22-e2-registration.md"
    assert hashlib.sha256(doc.read_bytes()).hexdigest() == MAIN.__globals__["REGISTRATION_SHA256"]
    assert MAIN.__globals__["SETUP_SHA256"] == "70a0df42c08a617554c6feef3ed34552086e2c5086dfecd3acaf3bd0600833d4"
    assert MAIN.__globals__["RHO_BAR"] == 0.09191609165990049


def test_an_unregistered_e2_run_is_refused(
    tool: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No registration document sha256 and no rho-bar: every non-trial call exits 3 before anything is read. (E2 is
    registered now; the constants are emptied here so the refusal stays tested.)"""
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", "")
    monkeypatch.setitem(MAIN.__globals__, "SETUP_SHA256", "")
    monkeypatch.setitem(MAIN.__globals__, "RHO_BAR", None)
    assert MAIN(["--check-only", "--root", str(tool)]) == 3
    assert MAIN(["signal", "--alpha", "cross", "--limit", "1", "--root", str(tool)]) == 3
    for kind in NULLS:
        assert MAIN(["null", "--kind", kind, "--limit", "1", "--root", str(tool)]) == 3
    out = capsys.readouterr().out
    assert "not registered yet" in out and "RHO_BAR" in out and "SETUP_SHA256" in out
    assert MAIN(["--report", "--root", str(tool)]) == 3  # nothing is judged without a rho-bar either
    assert "RHO_BAR" in capsys.readouterr().out
    assert not (tool / "run").exists()


def test_a_pinned_document_alone_does_not_register_e2(
    tool: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With every start check of the document passing, the missing rho-bar still refuses the call; with all three
    set, the start checks pass."""
    monkeypatch.setitem(MAIN.__globals__, "start_problems", _no_problems)
    monkeypatch.setitem(MAIN.__globals__, "setup_problems", _no_problems)
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", "0" * 64)
    monkeypatch.setitem(MAIN.__globals__, "SETUP_SHA256", "1" * 64)
    monkeypatch.setitem(MAIN.__globals__, "RHO_BAR", None)
    assert MAIN(["--check-only", "--root", str(tool)]) == 3
    out = capsys.readouterr().out
    assert "RHO_BAR" in out and "SETUP_SHA256" not in out
    monkeypatch.setitem(MAIN.__globals__, "RHO_BAR", 0.96)  # outside the range is no rho-bar either
    assert MAIN(["--check-only", "--root", str(tool)]) == 3
    assert "[0, 0.95]" in capsys.readouterr().out
    monkeypatch.setitem(MAIN.__globals__, "RHO_BAR", 0.5)
    assert MAIN(["--check-only", "--root", str(tool)]) == 0
    assert "start checks passed" in capsys.readouterr().out
    assert not (tool / "run").exists()


@pytest.mark.parametrize("seed", ["56", "73", "74", "90"])
def test_a_trial_may_not_use_a_registered_seed(seed: str, tool: Path) -> None:
    for argv in (["signal", "--alpha", "cross"], ["null", "--kind", "neutral"], ["--check-only"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--trial", "--seed", seed, "--small", "--rho-bar", "0.5", "--limit", "1", "--root", str(tool)])
        assert stop.value.code == 2
    assert not (tool / "run").exists()


def test_the_trial_options_are_for_trials_only(tool: Path) -> None:
    for argv in (
        ["signal", "--alpha", "cross", "--seed", "11"],
        ["signal", "--alpha", "cross", "--small"],
        ["signal", "--alpha", "cross", "--rho-bar", "0.5"],  # a registered run reads the registered rho-bar only
        ["signal"],
        ["null"],
        ["signal", "--alpha", "cross", "--trial", "--small"],  # a trial names its rho-bar
        ["signal", "--alpha", "cross", "--trial", "--small", "--rho-bar", "0.96"],
        ["signal", "--alpha", "cross", "--trial", "--small", "--rho-bar", "-0.1"],
        ["--report", "--trial"],
        ["null", "--kind", "block1", "--trial", "--rho-bar", "0.5"],
    ):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--root", str(tool)])
        assert stop.value.code == 2, argv
    assert not (tool / "run").exists()


def test_the_memory_stop_exits_3_before_any_market(tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 2_999.0)
    for argv in (SIGNAL, NULL):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--root", str(tool)])
        assert stop.value.code == 3
    assert not (tool / "run" / TRIAL_DIR / "signal.jsonl").exists()
    assert not (tool / "run" / TRIAL_DIR / "null-bootstrap.jsonl").exists()


def test_help_names_the_calls(tool: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        MAIN(["--help"])
    assert stop.value.code == 0
    out = capsys.readouterr().out
    assert "--rho-bar" in out and "--report" in out
    assert "REGISTERED 2026-12-22" in out and "NOT REGISTERED" not in out


# ---- one trial batch, end to end


def test_one_trial_batch_runs_end_to_end(trial: Path) -> None:
    sd = trial / "run" / TRIAL_DIR
    row = _rows(sd / "signal.jsonl")[0]
    assert row["key"] == "signal|cross|0" and row["kind"] == "signal" and row["trial"] is True
    assert row["seed"] == seed_of(9, "signal", "cross", 0) and row["rho_bar"] == RHO
    assert row["settings_digest"] == digest_e2(RHO) and len(str(row["code_sha"]).removesuffix("+dirty")) == 40
    assert row["registration_sha256"] == MAIN.__globals__["REGISTRATION_SHA256"]  # the row names the document
    arm = row[ARM_KEY]
    assert {"cause", "r0", "r1", "r2", "pooled_sr", "pooled_threshold", "pooled_days", "cross_sr"} <= set(arm)
    assert arm["pooled_n"] == 220 + 219 + 13 + 2 and arm["pooled_days"] == 120  # this market reached the pooled bar
    # the M-rho bar shrinks the very bar the runner judged R0 at
    assert arm["pooled_threshold"] == pytest.approx(expected_max_sr(454, 1.0 / 120), rel=1e-12)
    assert arm["bar_m_rho"] == m_rho_bar(454, 120, 0.5)
    assert arm["bar_m_rho"] == pytest.approx(math.sqrt(0.5) * arm["pooled_threshold"], rel=1e-12)
    assert arm["bar_cover"] == m_rho_bar(454, 120, 0.6) < arm["bar_m_rho"]
    flags = arm_flags(arm, RHO)
    assert {name: arm[name] for name in flags} == flags  # the stored flags are the rule's
    assert arm["reached"] is True and arm["m_rho"] == (arm["pooled_sr"] > arm["bar_m_rho"])
    assert ("verdict" in arm) == bool(arm["r1"] or arm["m_cover"])  # the verdict coverage
    assert not arm["r0"] or (arm["m_rho"] and arm["r1"])  # an R0 candidate is a candidate at every lower bar
    assert arm["m_cover"] is True and "verdict" in arm  # this market's batch is judged
    assert not (sd / "tmp" / "signal-cross").exists()  # temporary databases removed
    assert sorted(p.name for p in (trial / "run").iterdir()) == [TRIAL_DIR]
    assert any("trial" in p for p in report_problems(_rows(sd / "signal.jsonl"), digest_e2(RHO), RHO))  # never judged


def test_a_trial_resumes_and_the_null_runs_both_cells(trial: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    sd = trial / "run" / TRIAL_DIR
    assert MAIN([*SIGNAL, "--root", str(trial)]) == 0  # the finished key is skipped, the next one is written
    assert [r["key"] for r in _rows(sd / "signal.jsonl")] == ["signal|cross|0", "signal|cross|1"]
    assert MAIN([*NULL, "--root", str(trial)]) == 0
    null = _rows(sd / "null-bootstrap.jsonl")
    assert [r["key"] for r in null] == [
        null_key("bootstrap", "mean_reversion", 0),
        null_key("bootstrap", "low_vol", 0),
    ]  # one market, two cells
    for r in null:
        assert r["kind"] == "null_bootstrap" and r["seed"] == seed_of(9, "null", "bootstrap", 0) and r["trial"] is True
        arm = r[ARM_KEY]
        assert {"cause", "r0", "r1", "reached", "m_rho", "m_cover", "pooled_n"} <= set(arm)
        assert ("verdict" in arm) == bool(arm["r1"] or arm["m_cover"])
    assert not (sd / "null-neutral.jsonl").exists()
    assert not (sd / "tmp").exists() or not list((sd / "tmp").iterdir())


# ---- the verdict coverage


def _read(pooled_sr: float | None, *, r1: bool = False, cross_sr: float | None = 0.01) -> ArmRead:
    summary: dict[str, object] = {
        "pooled_sr": pooled_sr,
        "pooled_threshold": m_rho_bar(454, 120, 0.0),
        "pooled_days": 120,
        "cross_sr": cross_sr,
        "s3_sr": 0.05,
    }
    return ArmRead("below_bar", summary, {"r0": False, "r1": r1, "r2": r1}, None, (), fold="t:c:0", batch_seed=1)


def test_every_batch_over_the_lower_bar_has_a_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rho-bar 0.5: a batch that is not an R1 candidate is judged when its pooled SR is over the M-rho bar, and
    also when it is over the bar of rho-bar + 0.1 only; under that it is not judged."""
    judged: list[str] = []

    def fake_judge(_h: Harness, read: ArmRead, *_a: object) -> dict[str, object]:
        judged.append(read.fold)
        return {"passed": False, "reasons": ["test"], "insufficient": False}

    monkeypatch.setattr(ph, "judge", fake_judge)
    h = Harness(_inputs(), tmp_path / "work", shapes=SMALL_SHAPES, holdout_days=SMALL_HOLDOUT)
    record = _fn("arm_record")
    bars = {rho: m_rho_bar(454, 120, rho) for rho in (0.0, 0.5, 0.6)}

    over = record(h, _read((bars[0.5] + bars[0.0]) / 2), "cross", 0.02, 9, RHO)
    assert (over["r1"], over["m_rho"], over["m_cover"]) == (False, True, True)
    assert over["verdict"] == {"passed": False, "reasons": ["test"], "insufficient": False}
    margin = record(h, _read((bars[0.6] + bars[0.5]) / 2), "cross", 0.02, 9, RHO)
    assert (margin["m_rho"], margin["m_cover"]) == (False, True) and "verdict" in margin
    assert len(judged) == 2
    under = record(h, _read(bars[0.6] * 0.99), "cross", 0.02, 9, RHO)
    assert (under["reached"], under["m_rho"], under["m_cover"]) == (True, False, False) and "verdict" not in under
    unreached = record(h, _read(bars[0.0] * 2, cross_sr=-0.01), "cross", 0.02, 9, RHO)
    assert (unreached["reached"], unreached["m_cover"]) == (False, False) and "verdict" not in unreached
    assert len(judged) == 2
    by_r1 = record(h, _read(bars[0.6] * 0.99, r1=True), "cross", 0.02, 9, RHO)
    assert by_r1["m_cover"] is False and "verdict" in by_r1 and len(judged) == 3


def test_a_bar_that_is_not_the_runner_s_stops_the_run(tmp_path: Path) -> None:
    """The tool's N must be the N the runner judged R0 with: otherwise the M-rho bar would shrink another bar."""
    h = Harness(_inputs(), tmp_path / "work", shapes=SMALL_SHAPES, holdout_days=SMALL_HOLDOUT)
    read = _read(0.01)
    read.summary["pooled_threshold"] = m_rho_bar(455, 120, 0.0)
    with pytest.raises(RuntimeError, match="R0 bar"):
        _fn("arm_record")(h, read, "cross", 0.02, 9, RHO)


# ---- the report

N, DAYS = 481, 454


def _arm(kind: str, passed: bool | None = None) -> dict[str, object]:
    """One arm record: "out" = the batch never reached the pooled comparison; "m" = over the M-rho bar of 0.5 and
    under R0's; "r0" = an R0 candidate."""
    if kind == "out":
        arm: dict[str, object] = {"cause": "sparse", "r0": False, "r1": False, "pooled_sr": None, "pooled_days": None}
        arm |= {"cross_sr": None, "not_cell_best": False, "pooled_n": N}
    else:
        between = (m_rho_bar(N, DAYS, 0.5) + m_rho_bar(N, DAYS, 0.4)) / 2
        level = 1.5 * m_rho_bar(N, DAYS, 0.0) if kind == "r0" else between
        arm = {
            "cause": "candidate" if kind == "r0" else "below_bar",
            "r0": kind == "r0",
            "r1": kind == "r0",
            "pooled_sr": level,
            "pooled_days": DAYS,
            "cross_sr": 0.01,
            "not_cell_best": False,
            "pooled_n": N,
        }
    arm |= arm_flags(arm, RHO)
    if passed is not None:
        arm["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return arm


def _whole(settings_digest: str) -> dict[str, list[dict[str, object]]]:
    """The whole registered key set as the tool's three state files: 8 batches pass at M-rho only and 2 at both
    bars; the bootstrap null has one false R0 candidate and two more at M-rho (one passes)."""
    prov: dict[str, object] = {
        "code_sha": "c" * 40,
        "settings_digest": settings_digest,
        "registration_sha256": "r" * 64,
        "trial": False,
    }
    files: dict[str, list[dict[str, object]]] = {"signal": [], "null-neutral": [], "null-bootstrap": []}
    for alpha in ALPHAS:
        for k in range(PAIRS_PER_ALPHA):
            arm = _arm("out")
            if alpha == "cross" and k < 8:
                arm = _arm("m", True)
            elif alpha == "slow_reversion" and k < 2:
                arm = _arm("r0", True)
            files["signal"].append({"key": signal_key(alpha, k), ARM_KEY: arm} | prov)
    hits = [_arm("r0", False), _arm("m", True), _arm("m", False)]
    for kind in NULLS:
        for family in CELL_FAMILY.values():
            for k in range(NULL_MARKETS):
                hit = kind == "bootstrap" and family == "low_vol" and k < len(hits)
                files[f"null-{kind}"].append(
                    {"key": null_key(kind, family, k), ARM_KEY: hits[k] if hit else _arm("out")} | prov
                )
    return files


def _write(folder: Path, files: Mapping[str, list[dict[str, object]]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in files.items():
        (folder / f"{name}.jsonl").write_bytes("".join(json.dumps(r) + chr(10) for r in rows).encode("utf-8"))


def test_report_refuses_rows_that_are_not_the_whole_design(
    tool: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(MAIN.__globals__, "RHO_BAR", RHO)
    sd = tool / "run" / "e2-effective-n"
    files = _whole(digest_e2(RHO))
    _write(sd, files | {"null-bootstrap": files["null-bootstrap"][:-1]})
    assert MAIN(["--report", "--root", str(tool)]) == 3
    assert "1 registered keys have no row yet" in capsys.readouterr().out
    _write(sd, _whole(digest_e2(0.4)))  # rows of another rho-bar are not this E2's
    assert MAIN(["--report", "--root", str(tool)]) == 3
    assert "settings digest" in capsys.readouterr().out
    unjudged = {**files["signal"][0], ARM_KEY: _arm("m")}  # an M-rho candidate that was never judged
    _write(sd, files | {"signal": [unjudged, *files["signal"][1:]]})
    assert MAIN(["--report", "--root", str(tool)]) == 3
    assert "1 candidates have no verdict" in capsys.readouterr().out
    _write(tool / "run" / "e2-effective-n-trial", files)  # the report never reads the trial folder
    for name in files:
        (sd / f"{name}.jsonl").unlink()
    assert MAIN(["--report", "--root", str(tool)]) == 3
    assert not (sd / "report.md").exists()


def test_the_report_judges_at_rho_bar_and_reports_the_sensitivity(tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(MAIN.__globals__, "RHO_BAR", RHO)
    sd = tool / "run" / "e2-effective-n"
    _write(sd, _whole(digest_e2(RHO)))
    assert MAIN(["--report", "--root", str(tool)]) == 0
    text = (sd / "report.md").read_bytes().decode("utf-8")
    assert text.startswith("# E2 (유효 N 문턱 M-rho) 측정 판정")
    assert "- 판정: **예** (rho-bar = 0.5 하나로만 판정한다)" in text
    assert "신호 258배치: 1단 후보 현행 2 / M-rho 10, C4 통과 현행 2 / M-rho 10 (M-rho만 8, 현행만 0)" in text
    assert "통과율 이득 +0.0310 (기준 >= 0.03)" in text and "0.003906" in text  # 8 / 258 and 1 / 256
    assert f"M-rho 문턱 = R0 문턱 x 0.7071 = {m_rho_bar(N, DAYS, 0.5):.6f}" in text
    assert "귀무 neutral: 배치 888, 거짓 후보 현행 0 / M-rho 0" in text
    assert "귀무 bootstrap: 배치 888, 거짓 후보 현행 1 / M-rho 3" in text and "(c) <= 5" in text
    assert "통과 현행 0 / M-rho 1" in text
    assert "관문 (a) 충족, (b) 충족, (c) 충족" in text
    # the sensitivity readings are beside the verdict: at 0.4 the "m" batches fall under the bar, at 0.6 nothing moves
    assert "- 민감도(보고용, 판정 아님) rho =0.4: 이 값이었다면 구분 불가" in text
    assert "- 민감도(보고용, 판정 아님) rho =0.6: 이 값이었다면 예" in text
    assert "M-rho 문턱 = R0 문턱 x 0.7746" in text and "M-rho 문턱 = R0 문턱 x 0.6325" in text
    assert text.count("판정: **") == 1 and chr(13) not in text
