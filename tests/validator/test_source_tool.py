"""srcloop2 step 6: `tools/measure_source.py` runs a card's trial (seed 9) on the card's family, column and frame, and
holds every registered call to the registration (srcloop2b): the document, the card's own setup file, the fixed spec."""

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
    monkeypatch.setitem(MAIN.__globals__, "setup_problems", TOOL["setup_problems"])  # not the module fixture's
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
    assert len(r["registration_sha256"]) in (0, 64)  # "" before the registration document exists, its sha after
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


# ---- the registered paths (srcloop2b)

REGISTERED_SETUP = ["setup", "--draws", "2", "--iters", "4", "--zero-draws", "4000", "--registered-setup"]
FAKE_DOC_SHA = "d" * 64
HOLDOUT = cast(int, MAIN.__globals__["HOLDOUT_DAYS"])
GOOD_FIT: dict[str, object] = {
    "strengths": {"z4": 0.0051, "z6": 0.0078},
    "zero": {"mean": 0.0133, "se": 0.0157, "draws": 4000},
    "fit": {"days": HOLDOUT, "draws": 256, "iters": 20, "zero_draws": 4000},
}
BAD_FIT: dict[str, object] = {**GOOD_FIT, "zero": {"mean": 0.25, "se": 0.0157, "draws": 4000}}


def _fit(body: dict[str, object]) -> Any:
    def fake(_inputs: Inputs, _spec: sr.CardSpec, **_k: object) -> dict[str, object]:
        return dict(body)

    return fake


def _unregister(mp: pytest.MonkeyPatch) -> None:
    mp.setitem(MAIN.__globals__, "REGISTRATION_SHA256", None)
    mp.setitem(MAIN.__globals__, "SETUP_SHA256", {"fng": None, "dfund": None, "onchain": None})


def _register(mp: pytest.MonkeyPatch, card: str = "fng") -> None:
    """The registration as a test sees it: the document's checks pass and the card's setup file is pinned."""
    mp.setitem(MAIN.__globals__, "REGISTRATION_SHA256", FAKE_DOC_SHA)
    mp.setitem(MAIN.__globals__, "SETUP_SHA256", {"fng": None, "dfund": None, "onchain": None, card: "e" * 64})
    mp.setitem(MAIN.__globals__, "start_problems", _no_problems)


def _fitted(root: Path, mp: pytest.MonkeyPatch, card: str = "fng", body: dict[str, object] | None = None) -> Path:
    mp.setitem(MAIN.__globals__, "fit_setup", _fit(GOOD_FIT if body is None else body))
    code = MAIN([*REGISTERED_SETUP, "--card", card, "--root", str(root)])
    assert code == (0 if body is None else 3)
    return root / "run" / f"source-{card}.setup.json"


@pytest.mark.parametrize(
    ("argv", "word"),
    [
        (["signal", "--condition", "z4"], "SETUP_SHA256['fng'] is None"),
        (["null", "--kind", "neutral"], "not registered yet"),
        (["--check-only"], "not registered yet"),
        (SETUP, "--registered-setup"),
        (["--report"], "not judged"),
    ],
)
def test_before_the_registration_every_call_that_is_no_trial_is_refused_and_writes_nothing(
    argv: list[str], word: str, root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _unregister(monkeypatch)
    assert MAIN([*argv, "--card", "fng", "--root", str(root)]) == 3
    assert word in capsys.readouterr().out and not list(root.iterdir())


def test_a_registered_call_runs_only_the_spec_fixed_for_the_card(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _register(monkeypatch)
    monkeypatch.setitem(sr.SPECS, "fng", sr.SPECS["dfund"])  # the fixed spec is not what the card list gives
    assert MAIN(["--check-only", "--card", "fng", "--root", str(root)]) == 3
    assert "not the card list's" in capsys.readouterr().out
    monkeypatch.setitem(sr.SPECS, "fng", None)
    assert MAIN(["--check-only", "--card", "fng", "--root", str(root)]) == 3
    assert "is not set" in capsys.readouterr().out and not list(root.iterdir())


@pytest.mark.parametrize(("card", "seed"), [("fng", 101), ("dfund", 103), ("onchain", 105)])
def test_the_registered_setup_fits_once_on_the_cards_seed_beside_the_state_folder(
    card: str, seed: int, root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _fitted(root, monkeypatch, card)
    body = json.loads(path.read_bytes())
    assert (body["trial"], body["seed"], body["card"], body["problems"]) == (False, seed, card, [])
    assert body["spec_digest"] == sr.digest(cast(sr.CardSpec, sr.SPECS[card]))
    assert [p.name for p in (root / "run").iterdir()] == [path.name]  # no state folder, no trial folder
    assert MAIN([*REGISTERED_SETUP, "--card", card, "--root", str(root)]) == 3  # never overwritten
    assert "exists" in capsys.readouterr().out


def test_the_registered_setup_needs_its_flag_the_registered_draws_and_is_not_for_trials(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(MAIN.__globals__, "fit_setup", _fit(GOOD_FIT))
    assert MAIN([*SETUP, "--registered-setup", "--card", "fng", "--root", str(root)]) == 3  # 2 draws, not 4,000
    assert "--zero-draws 4000" in capsys.readouterr().out
    with pytest.raises(SystemExit) as stop:
        MAIN([*REGISTERED_SETUP, "--trial", "--small", "--card", "fng", "--root", str(root)])
    assert stop.value.code == 2 and not list(root.iterdir())


def test_a_registered_setup_outside_its_fit_check_is_kept_as_a_record_and_starts_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _fitted(root, monkeypatch, body=BAD_FIT)
    assert "outside its fit check" in capsys.readouterr().out
    assert "strength-0" in json.loads(path.read_bytes())["problems"][0]
    _register(monkeypatch)
    for argv in (["--check-only"], ["signal", "--condition", "z4"], ["null", "--kind", "bootstrap"]):
        assert MAIN([*argv, "--card", "fng", "--root", str(root)]) == 3, argv
        assert "records problems" in capsys.readouterr().out
    assert MAIN([*REGISTERED_SETUP, "--card", "fng", "--root", str(root)]) == 3  # and it is not refitted
    assert [p.name for p in (root / "run").iterdir()] == [path.name]


@pytest.mark.parametrize(
    ("changes", "word"),
    [
        ({"spec_digest": "f" * 64}, "another spec"),
        ({"trial": True}, "trial"),
        ({"seed": 9}, "registered seed 101"),
        ({"problems": ["x"]}, "records problems"),
        ({"zero": {"mean": 0.25, "se": 0.0157, "draws": 4000}}, "strength-0"),
    ],
)
def test_a_pinned_setup_that_is_not_the_cards_registered_fit_is_named(
    changes: dict[str, object], word: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _fitted(root, monkeypatch)
    spec = cast(sr.CardSpec, sr.SPECS["fng"])
    assert _fn("pinned_setup_problems")(root, spec) == []
    path.write_bytes(json.dumps(json.loads(path.read_bytes()) | changes).encode("utf-8"))
    assert any(word in p for p in _fn("pinned_setup_problems")(root, spec))


def test_the_real_start_checks_name_the_document_and_both_setup_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing patched but the pins: the document does not hash to the fake pin (or is missing) and the folder holds
    no setup. The commit and work-tree checks are `start_problems`' own (tests/validator/test_paired_harness.py):
    in the registration commit itself they name nothing, so this test does not lean on them."""
    monkeypatch.setitem(MAIN.__globals__, "setup_problems", TOOL["setup_problems"])  # not the module fixture's
    monkeypatch.setitem(MAIN.__globals__, "REGISTRATION_SHA256", FAKE_DOC_SHA)
    monkeypatch.setitem(MAIN.__globals__, "SETUP_SHA256", {"fng": "e" * 64, "dfund": None, "onchain": None})
    found = _fn("registered_call_problems")(tmp_path, "fng")
    assert any("source-fng.setup.json is missing" in p for p in found)
    assert "is missing under" in found[-1] and "source-fng" not in found[-1]  # the harness setup file
    assert any("does not hash to the registered sha256" in p or "is missing" in p for p in found[:3])
    assert any("SETUP_SHA256['dfund'] is None" in p for p in _fn("registered_call_problems")(tmp_path, "dfund"))


def test_a_registered_run_reads_the_registered_setup_plants_the_cards_seed_and_marks_its_rows(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One market of the registered path, on short markets: the holdout constants are the small ones here."""
    monkeypatch.setitem(MAIN.__globals__, "HOLDOUT_DAYS", MAIN.__globals__["SMALL_HOLDOUT"])
    monkeypatch.setitem(MAIN.__globals__, "REGISTERED_SHAPES", MAIN.__globals__["SMALL_SHAPES"])
    small = {**GOOD_FIT, "strengths": {"z4": 0.02, "z6": 0.03}, "fit": {**cast(dict[str, int], GOOD_FIT["fit"])}}
    cast(dict[str, int], small["fit"])["days"] = cast(int, MAIN.__globals__["SMALL_HOLDOUT"])
    monkeypatch.setitem(MAIN.__globals__, "fit_setup", _fit(small))
    assert MAIN([*REGISTERED_SETUP, "--card", "dfund", "--root", str(root)]) == 0
    _register(monkeypatch, "dfund")
    assert MAIN(["--check-only", "--card", "dfund", "--root", str(root)]) == 0
    capsys.readouterr()
    assert MAIN(["signal", "--condition", "z4", "--limit", "1", "--card", "dfund", "--root", str(root)]) == 0
    assert MAIN(["null", "--kind", "bootstrap", "--limit", "1", "--card", "dfund", "--root", str(root)]) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln]
    assert lines and all(QUIET.match(ln) for ln in lines), lines  # keys and seconds only
    sd = root / "run" / "source-dfund"
    sig, nul = _rows(sd / "signal-z4.jsonl")[0], _rows(sd / "null-bootstrap.jsonl")[0]
    assert sig["trial"] is False and nul["trial"] is False and not (root / "run" / "source-trial-dfund").exists()
    assert sig["seed"] == seed_of(103, "signal", "z4", 0) and nul["seed"] == seed_of(104, "null", "bootstrap", 0)
    assert sig["strength"] == 0.02 and sig["family"] == "dfund_beta"
    assert sig["settings_digest"] == sr.digest(cast(sr.CardSpec, sr.SPECS["dfund"]))
    # the rows are far from the registered design, and they carry no registered document: nothing is judged
    assert MAIN(["--report", "--card", "dfund", "--root", str(root)]) == 3
    assert "not judged" in capsys.readouterr().out and not (sd / "report.md").exists()


def _design(card: str, *, recovered: int, oracle: int, cands: int) -> list[dict[str, object]]:
    d = sr.digest(cast(sr.CardSpec, sr.SPECS[card]))

    def row(key: str, hit: bool, **extra: object) -> dict[str, object]:
        arm: dict[str, object] = {"cause": "candidate" if hit else "below_bar", "r0": hit}
        if hit:
            arm["verdict"] = {"passed": hit, "reasons": [], "insufficient": False}
        base = {"key": key, "arm": arm, "code_sha": "c" * 40, "settings_digest": d, "trial": False}
        return {**base, "registration_sha256": FAKE_DOC_SHA, **extra}

    rows = [
        row(s5.signal_key(c, k), k < recovered, oracle_pass=k < oracle)
        for c in s5.CONDITIONS
        for k in range(s5.SIGNAL_BATCHES[c])
    ]
    return rows + [row(s5.null_key(n, k), k < cands) for n in s5.NULLS for k in range(s5.NULL_BATCHES)]


def _write_design(root: Path, card: str, rows: list[dict[str, object]]) -> Path:
    sd = root / "run" / f"source-{card}"
    sd.mkdir(parents=True)
    for name in [f"signal-{c}" for c in s5.CONDITIONS] + [f"null-{k}" for k in s5.NULLS]:
        kind, _, label = name.partition("-")
        mine = [r for r in rows if str(r["key"]).startswith(f"{kind}|{label}|")]
        (sd / f"{name}.jsonl").write_bytes("".join(json.dumps(r) + chr(10) for r in mine).encode("utf-8"))
    return sd


@pytest.mark.parametrize(("recovered", "oracle", "cands", "verdict"), [(10, 60, 0, "yes"), (2, 60, 0, "no")])
def test_the_report_judges_a_whole_registered_design_by_source_fives_floors(
    recovered: int,
    oracle: int,
    cands: int,
    verdict: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _register(monkeypatch)
    sd = _write_design(root, "fng", _design("fng", recovered=recovered, oracle=oracle, cands=cands))
    assert MAIN(["--report", "--card", "fng", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert f"testable source: {verdict}" in out and "Source card fng (fng_beta, column fng)" in out
    assert f"z4: {recovered} / 129 recovered, oracle {oracle} / 129" in out
    assert out == (sd / "report.md").read_bytes().decode("utf-8") + chr(10)  # what was printed is what was kept
    spec = cast(sr.CardSpec, sr.SPECS["fng"])
    rows = _design("fng", recovered=recovered, oracle=oracle, cands=cands)
    assert sr.judgment(rows, spec, sr.digest(spec)).testable is (verdict == "yes")


@pytest.mark.parametrize("damage", ["missing_key", "other_document", "other_card", "unregistered_card"])
def test_the_report_judges_nothing_short_of_the_cards_own_whole_registered_rows(
    damage: str, root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _register(monkeypatch)
    rows = _design("dfund" if damage == "other_card" else "fng", recovered=10, oracle=60, cands=0)
    if damage == "missing_key":
        rows = rows[:-1]
    if damage == "other_document":
        rows[5] = {**rows[5], "registration_sha256": "0" * 64}
    if damage == "unregistered_card":
        _register(monkeypatch, "dfund")  # fng's setup is not pinned
    sd = _write_design(root, "fng", rows)
    assert MAIN(["--report", "--card", "fng", "--root", str(root)]) == 3
    assert "not judged" in capsys.readouterr().out and not (sd / "report.md").exists()


def test_the_tool_pins_the_registration_document_as_it_is_and_a_setup_for_every_fixed_spec() -> None:
    """The registration (srcloop2b step 5): an edit of the document after the pin, or a card without a pin, fails."""
    import hashlib

    doc = REPO / cast(str, TOOL["REGISTRATION_DOC"])
    assert hashlib.sha256(doc.read_bytes()).hexdigest() == TOOL["REGISTRATION_SHA256"]
    pins = cast(dict[str, str | None], TOOL["SETUP_SHA256"])
    assert list(pins) == list(sr.SPECS) and all(isinstance(v, str) and len(v) == 64 for v in pins.values())
    text = doc.read_bytes().decode("utf-8")
    for card, spec in sr.SPECS.items():
        assert spec is not None and sr.digest(spec) in text and cast(str, pins[card]) in text
