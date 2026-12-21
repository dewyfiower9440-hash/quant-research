"""Powerplan P3c: tools/measure_e3.py (E3 = the cost-prior pairs with the keep record; ADR-083 decision 3, ADR-084
decision 2). Not registered: every non-trial call is refused. The trials run on small synthetic inputs under a
temporary data root, never on the real one."""

from __future__ import annotations

import hashlib
import json
import math
import runpy
import types
from collections.abc import Iterator, Mapping
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator.e3_decompose import (
    ALPHAS,
    CELL_FAMILY,
    KEEP_FIELDS,
    NULL_MARKETS,
    PAIRS_PER_ALPHA,
    REGISTRATION_DOC,
    digest_e3,
    null_key,
    report_problems,
    signal_key,
)
from quant_research.validator.funnel_power import STAGES
from quant_research.validator.paired_harness import Inputs, seed_of

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_e3.py"))
NAMES = [f"G{k}USDT" for k in range(4)]
DECISION_FIELDS = ("cause", "r0", "r1", "r2", "pooled_sr", "pooled_threshold", "pooled_days", "s3_sr", "verdict")
SIGNAL = ["signal", "--alpha", "cross", "--trial", "--small", "--limit", "1"]


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def _inputs() -> Inputs:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/e3-tool.parquet", 1)], cfg)
    setup = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": 0.02, "slow_reversion:4": 0.2},
    }
    # a calibration table: without one the two arms would be the same batch
    return Inputs(base, setup, CostCalibration(dict.fromkeys(NAMES, 0.0005), {}, {}, (), ()))


def _load(_root: Path) -> Inputs:
    return _inputs()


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
    """One small signal trial pair (seed 9, cross, k 0) with the keep record, shared by the tests that read it."""
    root = tmp_path_factory.mktemp("e3-trial")
    with pytest.MonkeyPatch.context() as mp:
        _patch(mp)
        assert MAIN([*SIGNAL, "--root", str(root)]) == 0
        yield root


# ---- refusals


def test_an_unregistered_e3_run_is_refused(
    tool: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No registration document sha256 and no 후보_v1: every non-trial call exits 3 before anything is read. E3 is
    registered since ADR-083 addendum 7, so the unregistered state is put back by hand."""
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", "")
    monkeypatch.setitem(MAIN.__globals__, "SETUP_SHA256", "")
    monkeypatch.setitem(MAIN.__globals__, "CANDIDATES_V1", None)
    assert MAIN(["--check-only", "--root", str(tool)]) == 3
    assert MAIN(["signal", "--alpha", "cross", "--limit", "1", "--root", str(tool)]) == 3
    assert MAIN(["null", "--limit", "1", "--root", str(tool)]) == 3
    out = capsys.readouterr().out
    assert "not registered yet" in out and "후보_v1" in out and "SETUP_SHA256" in out
    assert not (tool / "run").exists()


def test_e3_is_registered_on_its_document_and_the_harness_setup() -> None:
    """ADR-083 addendum 7: the tool pins the registration document as it is in the repository, the harness v2.1
    setup file E1 ran on, and the reference count 50."""
    doc = Path(__file__).resolve().parents[2] / REGISTRATION_DOC
    assert hashlib.sha256(doc.read_bytes()).hexdigest() == MAIN.__globals__["REGISTRATION_SHA256"]
    assert (
        str(MAIN.__globals__["SETUP_SHA256"]).startswith("70a0df42c08a6175")
        and len(MAIN.__globals__["SETUP_SHA256"]) == 64
    )
    assert MAIN.__globals__["CANDIDATES_V1"] == Fraction(50)


def _no_problems(*_a: object, **_k: object) -> list[str]:
    return []


def test_a_pinned_document_alone_does_not_register_e3(
    tool: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With every start check of the document passing, the missing 후보_v1 still refuses the call; with all three
    set, the start checks pass."""
    monkeypatch.setitem(MAIN.__globals__, "start_problems", _no_problems)
    monkeypatch.setitem(MAIN.__globals__, "setup_problems", _no_problems)
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", "0" * 64)
    monkeypatch.setitem(MAIN.__globals__, "SETUP_SHA256", "1" * 64)
    monkeypatch.setitem(MAIN.__globals__, "CANDIDATES_V1", None)
    assert MAIN(["--check-only", "--root", str(tool)]) == 3
    out = capsys.readouterr().out
    assert "후보_v1" in out and "SETUP_SHA256" not in out
    monkeypatch.setitem(MAIN.__globals__, "CANDIDATES_V1", Fraction(50))
    assert MAIN(["--check-only", "--root", str(tool)]) == 0
    assert "start checks passed" in capsys.readouterr().out
    assert not (tool / "run").exists()


@pytest.mark.parametrize("seed", ["56", "75", "76", "90"])
def test_a_trial_may_not_use_a_registered_seed(seed: str, tool: Path) -> None:
    for argv in (["signal", "--alpha", "cross"], ["null"], ["--check-only"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--trial", "--seed", seed, "--small", "--limit", "1", "--root", str(tool)])
        assert stop.value.code == 2
    assert not (tool / "run").exists()


def test_seed_and_small_are_for_trials_only(tool: Path) -> None:
    for argv in (["signal", "--alpha", "cross", "--seed", "11"], ["signal", "--alpha", "cross", "--small"], ["signal"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--root", str(tool)])
        assert stop.value.code == 2
    with pytest.raises(SystemExit) as stop:  # E3 has the neutral null only: there is no kind to name
        MAIN(["null", "--kind", "bootstrap", "--trial", "--root", str(tool)])
    assert stop.value.code == 2


def test_the_memory_stop_exits_3_before_any_market(tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 2_999.0)
    for argv in (SIGNAL, ["null", "--trial", "--small", "--limit", "1"]):
        with pytest.raises(SystemExit) as stop:
            MAIN([*argv, "--root", str(tool)])
        assert stop.value.code == 3
    assert not (tool / "run" / "e3-cost-prior-trial" / "signal.jsonl").exists()
    assert not (tool / "run" / "e3-cost-prior-trial" / "null-neutral.jsonl").exists()


# ---- one trial pair, end to end


def test_one_trial_pair_runs_end_to_end(trial: Path) -> None:
    sd = trial / "run" / "e3-cost-prior-trial"
    row = _rows(sd / "signal.jsonl")[0]
    assert row["key"] == "signal|cross|0" and row["kind"] == "signal" and row["trial"] is True
    assert row["seed"] == seed_of(9, "signal", "cross", 0)
    assert row["settings_digest"] == digest_e3() and len(str(row["code_sha"]).removesuffix("+dirty")) == 40
    assert row["registration_sha256"] == MAIN.__globals__["REGISTRATION_SHA256"]  # the row names the document
    for arm in ("c", "p"):
        side = row[arm]
        assert {"cause", "r0", "r1", "r2", "pooled_sr", "pooled_threshold", "pooled_days"} <= set(side)
        assert ("verdict" in side) == bool(side["r1"])  # only R1 candidates are judged
        assert not side["r0"] or side["r1"]  # an R0 candidate is an R1 candidate
        assert tuple(side["stages"]) == STAGES and side["stages"]["s1"] is True
        assert side["stages"]["candidate"] == side["r0"]
    assert row["c"]["r1"] is True and row["c"]["pooled_days"] == 120  # this market's arm C is judged
    keep = row["c"]["keep"]
    assert tuple(keep) == KEEP_FIELDS and "keep" not in row["p"]
    # the oracle's days: the 2 x 60 confirmation days less the dead last bars `oracle_tail` leaves out
    assert keep["days"] == 116 and keep["oracle_stage"] in ("pass", "bar", "holdout_h0", "holdout_psr")
    ts = [keep[f] for f in ("t_o", "t_g_star", "t_n_pstar", "t_s_raw", "t_s")]
    assert all(isinstance(t, float) and math.isfinite(t) for t in ts)
    assert keep["t_g_star"] >= keep["t_n_pstar"]  # the same point with and without costs
    points = keep["s2_points"]
    assert len(points) >= 2 and sum("star" in p["roles"] for p in points) == 1
    star = next(p for p in points if "star" in p["roles"])
    assert star["t_gross"] == keep["t_g_star"] == max(p["t_gross"] for p in points if p["t_gross"] is not None)
    picked = next(p for p in points if "residual" in p["roles"])
    assert picked["t_net"] == keep["t_s"] and picked["exposed"] is True
    # t_S is the t of the very series the runner pooled (own + cross S3): SR x sqrt(days)
    assert keep["t_s"] == pytest.approx(row["c"]["pooled_sr_raw"] * math.sqrt(120), rel=1e-9)
    assert isinstance(row["p"]["t_s"], float) and row["p"]["t_s"] != keep["t_s"]  # arm P's own pick at its own cost
    assert not (sd / "tmp" / "signal-cross").exists()  # temporary databases removed
    assert sorted(p.name for p in (trial / "run").iterdir()) == ["e3-cost-prior-trial"]
    assert any("trial" in p for p in report_problems(_rows(sd / "signal.jsonl"), digest_e3()))  # never read as E3


def test_the_keep_record_leaves_the_decision_fields_unchanged(
    trial: Path, tool: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-084 decision 2: the same seed with the record off (a switch only tests reach) gives both arms the same
    decision fields; only the record itself is gone."""
    with_keep = _rows(trial / "run" / "e3-cost-prior-trial" / "signal.jsonl")[0]
    monkeypatch.setitem(MAIN.__globals__, "RECORD_KEEP", False)
    assert MAIN([*SIGNAL, "--root", str(tool)]) == 0
    without = _rows(tool / "run" / "e3-cost-prior-trial" / "signal.jsonl")[0]
    assert without["key"] == with_keep["key"] and without["seed"] == with_keep["seed"]
    assert "keep" not in without["c"] and "t_s" not in without["p"]
    assert "keep" in with_keep["c"] and "t_s" in with_keep["p"]
    for arm in ("c", "p"):
        on = {k: v for k, v in with_keep[arm].items() if k not in ("keep", "t_s")}
        assert on == without[arm]  # every other field of the arm: the decision fields, the stages, the verdict
        assert {f: on.get(f) for f in DECISION_FIELDS} == {f: without[arm].get(f) for f in DECISION_FIELDS}
        assert "verdict" in on  # the comparison covers a real verdict


def test_a_trial_resumes_and_the_null_runs_both_arms(trial: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch)
    sd = trial / "run" / "e3-cost-prior-trial"
    assert MAIN([*SIGNAL, "--root", str(trial)]) == 0  # the finished key is skipped, the next one is written
    assert [r["key"] for r in _rows(sd / "signal.jsonl")] == ["signal|cross|0", "signal|cross|1"]
    assert MAIN(["null", "--trial", "--small", "--limit", "1", "--root", str(trial)]) == 0
    null = _rows(sd / "null-neutral.jsonl")
    assert [r["key"] for r in null] == [null_key("mean_reversion", 0), null_key("low_vol", 0)]  # one market, two cells
    for r in null:
        assert r["kind"] == "null_neutral" and r["seed"] == seed_of(9, "null", "neutral", 0) and r["trial"] is True
        for arm in ("c", "p"):
            assert {"cause", "r0", "r1", "r2", "stages"} <= set(r[arm])
            assert "keep" not in r[arm] and "t_s" not in r[arm]  # the keep record is the signal pairs'
            assert ("verdict" in r[arm]) == bool(r[arm]["r1"])
    assert not (sd / "tmp").exists() or not list((sd / "tmp").iterdir())


# ---- the report


def _arm(r0: bool, r1: bool, passed: bool | None = None, *, reach: int = 3) -> dict[str, object]:
    arm: dict[str, object] = {
        "cause": "candidate" if r0 else "below_bar",
        "r0": r0,
        "r1": r1,
        "r2": r1,
        "stages": {name: i < reach for i, name in enumerate(STAGES)},
    }
    if passed is not None:
        arm["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return arm


def _whole(settings_digest: str) -> dict[str, list[dict[str, object]]]:
    """The whole registered key set as the tool's two state files: arm C 6 R0 candidates (4 pass), arm P 16 (12
    pass); on the null arm C 1 false candidate, arm P 3."""
    prov: dict[str, object] = {
        "code_sha": "c" * 40,
        "settings_digest": settings_digest,
        "registration_sha256": "r" * 64,
        "trial": False,
    }
    files: dict[str, list[dict[str, object]]] = {"signal": [], "null-neutral": []}
    for alpha in ALPHAS:
        for k in range(PAIRS_PER_ALPHA):
            c = _arm(True, True, k < 2, reach=8 if k < 2 else 7) if k < 3 else _arm(False, False)
            p = _arm(True, True, k < 5 or k == 7, reach=7) if k < 8 else _arm(False, False)
            c["keep"] = {
                "t_o": 4.0,
                "t_g_star": 3.0,
                "t_n_pstar": 2.5,
                "t_s_raw": 2.0,
                "t_s": 1.0 if k else None,  # the first pair of each alpha picked nothing
                "days": 454,
                "s2_points": [],
                "oracle_stage": "pass" if k < 60 else "bar",
            }
            p["t_s"] = 1.5
            files["signal"].append({"key": signal_key(alpha, k), "c": c, "p": p} | prov)
    for family in CELL_FAMILY.values():
        for k in range(NULL_MARKETS):
            c = _arm(True, True, False) if (family, k) == ("low_vol", 0) else _arm(False, False)
            p = _arm(True, True, k == 1) if family == "low_vol" and k < 3 else _arm(False, False)
            files["null-neutral"].append({"key": null_key(family, k), "c": c, "p": p} | prov)
    return files


def _write(folder: Path, files: Mapping[str, list[dict[str, object]]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in files.items():
        (folder / f"{name}.jsonl").write_bytes("".join(json.dumps(r) + chr(10) for r in rows).encode("utf-8"))


def test_report_refuses_rows_that_are_not_the_whole_design(tool: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sd = tool / "run" / "e3-cost-prior"
    files = _whole(digest_e3())
    _write(sd, files | {"signal": files["signal"][:-1]})
    assert MAIN(["--report", "--root", str(tool)]) == 3
    assert "1 registered keys have no row yet" in capsys.readouterr().out
    _write(sd, _whole("0" * 64))  # rows of other settings are not E3's
    assert MAIN(["--report", "--root", str(tool)]) == 3
    _write(tool / "run" / "e3-cost-prior-trial", files)  # the report never reads the trial folder
    (sd / "signal.jsonl").unlink()
    (sd / "null-neutral.jsonl").unlink()
    assert MAIN(["--report", "--root", str(tool)]) == 3
    assert not (sd / "report.md").exists()


def test_the_report_is_a_decomposition_not_a_verdict(tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole design, read under a registered reference count of 50: S = (16 - 6) / (50 - 6), the keep shares of
    the 256 pairs with all five t values, the oracle's stages, the null and the stage survival."""
    monkeypatch.setitem(MAIN.__globals__, "CANDIDATES_V1", Fraction(50))
    sd = tool / "run" / "e3-cost-prior"
    _write(sd, _whole(digest_e3(Fraction(50))))
    assert MAIN(["--report", "--root", str(tool)]) == 0
    text = (sd / "report.md").read_bytes().decode("utf-8")
    assert text.startswith("# E3 (비용 사전값 짝 + keep 분해) 보고")
    assert "채택 판정이 아니다" in text and "max(보정, 사전)" in text
    assert "R0 후보 팔 C 6 / 팔 P 16 (258짝), 후보_v1 50" in text and "S = 0.2273" in text and "혼합" in text
    assert "C4 통과 팔 C 4 / 팔 P 12" in text
    assert "배치 256 (제외 2" in text
    assert "표현(+S1 거르기) 0.2500" in text and "비용 0.1250" in text  # 1 / 4 and 0.5 / 4 of the oracle's t
    assert "S3 잡음 선택 0.1250" in text and "잔차 선택 0.2500" in text
    assert "L의 0.3333" in text and "L의 0.1667" in text  # the same parts over L = 3 per batch
    assert "pass 120" in text and "bar 138" in text and "holdout_h0 0" in text
    assert "귀무 neutral: 배치 888, R0 거짓 후보 팔 C 1 / 팔 P 3 (증가 +2)" in text
    assert "candidate 6" in text and "candidate 16" in text and "validated 4" in text
    assert chr(13) not in text


def test_the_report_without_a_reference_count_says_so(tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rows under the unregistered settings (no 후보_v1): S is not computed, the keep reading stands."""
    monkeypatch.setitem(MAIN.__globals__, "CANDIDATES_V1", None)
    sd = tool / "run" / "e3-cost-prior"
    _write(sd, _whole(digest_e3(None)))
    assert MAIN(["--report", "--root", str(tool)]) == 0
    text = (sd / "report.md").read_bytes().decode("utf-8")
    assert "비용 몫 판정 불가" in text and "S = " not in text and "후보_v1 미정" in text
    assert "표현(+S1 거르기) 0.2500" in text
