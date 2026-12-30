"""srcloop2 step 6: `tools/measure_source.py` runs a card's trial (seed 9) on the card's family, column and frame, and
refuses every call that is not a trial: no card is registered."""

from __future__ import annotations

import json
import re
import runpy
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.search.source_cards import load
from quant_research.validator import source5_recovery as s5
from quant_research.validator import source_recovery as sr
from quant_research.validator.paired_harness import Inputs, seed_of

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_source.py"))
NAMES = [f"G{k}USDT" for k in range(4)]
CARDS = load(REPO / "docs" / "source-cards" / "2026-12-30-cards-r1.json")
SETUP = ["setup", "--draws", "2", "--iters", "4", "--zero-draws", "2"]
QUIET = re.compile(
    r"^((signal|null)\|\S+ [0-9.]+ s|note: dropped .*|\{\"written\": \d+, \"state\": .*\}|setup written: .*)$"
)


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def _inputs(_root: Path) -> Inputs:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/src-tool.parquet", 1)], cfg)
    setup = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": 0.02, "slow_reversion:4": 0.2},
    }
    return Inputs(base, setup, None)


def _no_problems(*_a: object, **_k: object) -> list[str]:
    return []


def _patch(mp: pytest.MonkeyPatch, root: Path) -> None:
    """Synthetic inputs, plenty of memory, an empty data root (a tool's main never sees the real one)."""
    mp.setitem(MAIN.__globals__, "DATA_ROOT", root)
    mp.setitem(MAIN.__globals__, "load_inputs", _inputs)
    mp.setitem(MAIN.__globals__, "setup_problems", _no_problems)
    mp.setitem(MAIN.__globals__, "free_mb", lambda: 10_000.0)
    mp.setitem(MAIN.__globals__, "peak_mb", lambda: 500.0)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "data"
    folder.mkdir()
    _patch(monkeypatch, folder)
    return folder


def _rows(path: Path) -> list[dict[str, Any]]:
    return [cast(dict[str, Any], json.loads(line)) for line in path.read_bytes().decode("utf-8").splitlines()]


@pytest.fixture(scope="module")
def trial(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The trial setup and one z4 market of the card `dfund` (the level transform, direction -1)."""
    data = tmp_path_factory.mktemp("src-trial")
    with pytest.MonkeyPatch.context() as mp:
        _patch(mp, data)
        common = ["--card", "dfund", "--trial", "--small", "--root", str(data)]
        assert MAIN([*SETUP, *common]) == 0
        assert MAIN(["signal", "--condition", "z4", "--limit", "1", *common]) == 0
        yield data


# ---- refusals


@pytest.mark.parametrize("argv", [["signal", "--condition", "z4"], ["null", "--kind", "neutral"], SETUP, ["--report"]])
def test_every_call_that_is_no_trial_is_refused_because_no_card_is_registered(
    argv: list[str], root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert MAIN([*argv, "--card", "fng", "--root", str(root)]) == 3
    assert "the spec of card 'fng' is not set" in capsys.readouterr().out
    assert not list(root.iterdir())  # nothing was written


@pytest.mark.parametrize(("card", "why"), [("dvol", "is blocked"), ("cm_basis", "is blocked"), ("nope", "no card")])
def test_a_trial_of_a_card_that_cannot_be_measured_is_refused(
    card: str, why: str, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert MAIN([*SETUP, "--card", card, "--trial", "--small", "--root", str(root)]) == 3
    assert why in capsys.readouterr().out and not list(root.iterdir())


@pytest.mark.parametrize("seed", ["56", "79", "92", "101", "112"])
def test_a_trial_may_not_use_a_registered_seed(seed: str, root: Path) -> None:
    with pytest.raises(SystemExit) as e:
        MAIN([*SETUP, "--card", "fng", "--trial", "--seed", seed, "--small", "--root", str(root)])
    assert e.value.code == 2


@pytest.mark.parametrize(
    "argv",
    [
        ["signal", "--trial"],  # no condition
        ["null", "--trial"],  # no kind
        ["setup", "--trial"],  # the fit's numbers have no default
        ["--trial"],  # nothing named
        ["--report", "--trial"],  # a trial is never judged
        ["signal", "--condition", "z4", "--small"],  # --small without --trial
    ],
)
def test_calls_that_name_too_little_or_mix_run_kinds_are_usage_errors(argv: list[str], root: Path) -> None:
    with pytest.raises(SystemExit) as e:
        MAIN([*argv, "--card", "fng", "--root", str(root)])
    assert e.value.code == 2


def test_the_memory_stop_exits_3_before_any_market(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 100.0)
    with pytest.raises(SystemExit) as e:
        MAIN([*SETUP, "--card", "fng", "--trial", "--small", "--root", str(root)])
    assert e.value.code == 3


def test_the_harness_setup_file_is_pinned_before_a_trial_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(MAIN.__globals__, "load_inputs", _inputs)  # the real `setup_problems`: the file is missing
    assert MAIN([*SETUP, "--card", "fng", "--trial", "--small", "--root", str(tmp_path)]) == 3
    assert "refused" in capsys.readouterr().out
    assert MAIN.__globals__["HARNESS_SETUP_SHA256"].startswith("70a0df42")


# ---- the trial


def test_the_trial_setup_is_the_cards_own_and_is_never_overwritten(trial: Path) -> None:
    spec = sr.draft_spec(CARDS, "dfund")
    sd = trial / "run" / "source-trial-dfund"
    body = cast(dict[str, Any], json.loads((sd / "setup.json").read_text(encoding="utf-8")))
    assert body["spec_digest"] == sr.digest(spec) and body["trial"] is True and body["seed"] == 9
    assert body["card"] == "dfund" and set(body["strengths"]) == {"z4", "z6"}
    assert all(v > 0 for v in body["strengths"].values()) and isinstance(body["problems"], list)
    assert MAIN([*SETUP, "--card", "dfund", "--trial", "--small", "--root", str(trial)]) == 3
    assert not (trial / "run" / "source-dfund").exists()  # no registered state


def test_a_trial_z4_row_runs_the_cards_family_on_the_cards_frame(trial: Path) -> None:
    spec = sr.draft_spec(CARDS, "dfund")
    rows = _rows(trial / "run" / "source-trial-dfund" / "signal-z4.jsonl")
    assert [r["key"] for r in rows] == [s5.signal_key("z4", 0)]
    r = rows[0]
    assert r["seed"] == seed_of(9, "signal", "z4", 0) and r["trial"] is True and r["card"] == "dfund"
    assert r["family"] == "dfund_beta" and r["settings_digest"] == sr.digest(spec)
    assert r["registration_sha256"] == ""  # no registration document exists
    assert r["plants"] == {"stable_beta": r["strength"]} and r["strength"] > 0
    assert isinstance(r["oracle_pass"], bool) and r["oracle_days"] > 0 and r["oracle_bar"] > 0
    arm = r[s5.ARM_KEY]
    assert {"cause", "r0", "pooled_sr"} <= set(arm) and ("verdict" in arm) == (arm["r0"] is True)
    # the family ran: its column was in the synthetic panel (a missing column would be data_missing)
    assert arm["cause"] not in ("data_missing", "error") and arm["arm_settings"] == spec.arm.settings()
    assert any("trial" in p for p in sr.report_problems(rows, spec, sr.digest(spec)))


def test_a_trial_prints_keys_and_seconds_only_resumes_and_runs_a_null(
    trial: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sd = trial / "run" / "source-trial-dfund"
    assert len(_rows(sd / "signal-z4.jsonl")) == 1  # precondition: the fixture's market only
    common = ["--card", "dfund", "--trial", "--small", "--root", str(trial)]
    capsys.readouterr()
    with pytest.MonkeyPatch.context() as mp:
        _patch(mp, trial)
        assert MAIN(["signal", "--condition", "z4", "--limit", "1", *common]) == 0
        assert [r["key"] for r in _rows(sd / "signal-z4.jsonl")] == ["signal|z4|0", "signal|z4|1"]
        assert MAIN(["null", "--kind", "bootstrap", "--limit", "1", *common]) == 0
    null = _rows(sd / "null-bootstrap.jsonl")
    assert [r["key"] for r in null] == ["null|bootstrap|0"] and "oracle_pass" not in null[0]
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert lines and all(QUIET.match(line) for line in lines), lines


def test_a_trial_of_a_card_without_a_fixed_sign_runs_too(root: Path) -> None:
    common = ["--card", "fng", "--trial", "--small", "--root", str(root)]
    assert MAIN([*SETUP, *common]) == 0
    assert MAIN(["null", "--kind", "neutral", "--limit", "1", *common]) == 0
    rows = _rows(root / "run" / "source-trial-fng" / "null-neutral.jsonl")
    assert rows[0]["family"] == "fng_beta" and rows[0][s5.ARM_KEY]["cause"] not in ("data_missing", "error")


def test_a_setup_fitted_on_other_holdout_days_is_refused(trial: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review: the fixture's setup is a --small fit; a run on the full holdout would use the wrong strengths."""
    with pytest.MonkeyPatch.context() as mp:
        _patch(mp, trial)
        with pytest.raises(SystemExit) as e:
            MAIN(["signal", "--condition", "z4", "--limit", "1", "--card", "dfund", "--trial", "--root", str(trial)])
    assert e.value.code == 3 and "holdout days" in capsys.readouterr().out
