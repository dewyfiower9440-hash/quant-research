"""Powerplan P3c: the shared harness of the paired experiments (`validator/paired_harness.py`) gives the row the
registered tool `tools/measure_f1b_confirm.py` gives, runs a prior-cost and a residual-selection arm, and keeps a
record hook away from the arm's trials. The boundary cases are those of the registered tool's own tests."""

from __future__ import annotations

import json
import math
import runpy
import types
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.costs import CostModel
from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.backtest.run import RunConfig
from quant_research.validator import paired_harness as ph
from quant_research.validator.paired_harness import (
    SMALL_HOLDOUT,
    SMALL_SHAPES,
    ArmRead,
    ArmSpec,
    Harness,
    Inputs,
    Session,
    append_row,
    arm_row,
    joined_confirmation,
    judge,
    judge_at,
    memory_problem,
    provenance,
    read_rows,
    run_arm,
    seed_of,
    setup_problems,
    sha256_file,
    start_problems,
)

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "measure_f1b_confirm.py"))
NAMES = [f"G{k}USDT" for k in range(4)]
DOC = "docs/measurements/some-registration.md"
ARM_A = ArmSpec("a", "funnel", "raw", "calibrated")
ARM_C = ArmSpec("c", "funnel", "residual", "calibrated")
ARM_P = ArmSpec("p", "funnel", "residual", "prior")
DECISION_FIELDS = ("cause", "r0", "r1", "r2", "pooled_sr", "pooled_threshold", "s3_sr", "spec_family", "components")


def _fn(name: str) -> types.FunctionType:
    fn = TOOL[name]
    assert isinstance(fn, types.FunctionType)
    return fn


MAIN = _fn("main")


def _parts() -> tuple[Panel, dict[str, Any]]:
    days = 60
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/f1b-tool.parquet", 1)], cfg)
    setup: dict[str, Any] = {
        "symbols": NAMES,
        "quote_volume": {s: 2.0e7 * (k + 1) for k, s in enumerate(NAMES)},
        "start_n": {"w1": 220, "w2": 219},
        "strengths": {"cross:4": 0.02, "slow_reversion:4": 0.2},
    }
    return base, setup


def _inputs(table: CostCalibration | None = None) -> Inputs:
    base, setup = _parts()
    return Inputs(base, setup, table)


def _table() -> CostCalibration:
    return CostCalibration(dict.fromkeys(NAMES, 0.0005), {}, {}, (), ())


def _harness(work: Path, table: CostCalibration | None = None) -> Harness:
    return Harness(_inputs(table), work, shapes=SMALL_SHAPES, holdout_days=SMALL_HOLDOUT)


# ---- the same row as the registered tool


def test_the_shared_harness_row_equals_the_registered_tool_s_arm_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seed 9, the small markets: arm A of the row the registered tool's trial writes and the shared harness's
    funnel + raw + calibrated arm on the same market have the same decision fields and the same verdict."""
    alpha, family = "cross", "low_vol"  # this market's arm A is an R1 candidate: the verdict is compared too
    base, setup = _parts()

    def load(_root: Path) -> Any:
        return TOOL["Inputs"](base, setup, None)

    monkeypatch.setitem(MAIN.__globals__, "load_inputs", load)
    monkeypatch.setitem(MAIN.__globals__, "free_mb", lambda: 10_000.0)
    monkeypatch.setitem(MAIN.__globals__, "peak_mb", lambda: 500.0)
    root = tmp_path / "root"
    assert MAIN(["signal", "--alpha", alpha, "--trial", "--small", "--limit", "1", "--root", str(root)]) == 0
    state = root / "run" / "f1b-confirm-trial" / "signal.jsonl"
    registered = cast(dict[str, Any], json.loads(state.read_text(encoding="utf-8").splitlines()[0]))
    assert registered["key"] == f"signal|{alpha}|0"

    h = _harness(tmp_path / "w")
    seed = seed_of(9, "signal", alpha, 0)
    assert seed == registered["seed"] == _fn("seed_of")(9, "signal", alpha, 0)
    strength = h.strengths[f"{alpha}:4"]
    read = run_arm(h, h.markets(alpha, strength, seed), family, ARM_A, seed + 3)
    mine = arm_row(h, read, alpha, strength, seed)
    theirs = cast(dict[str, Any], registered["a"])
    assert {f: mine[f] for f in DECISION_FIELDS} == {f: theirs[f] for f in DECISION_FIELDS}
    assert theirs["r1"] is True and "verdict" in mine and "verdict" in theirs
    assert mine.get("verdict") == theirs.get("verdict")
    assert set(theirs) <= set(mine)  # the shared row only adds fields (pooled_days)
    assert not (tmp_path / "w").exists() or not list((tmp_path / "w").iterdir())  # the sessions removed themselves


def test_the_shared_arm_equals_the_registered_tool_s_without_a_candidate(tmp_path: Path) -> None:
    """The other alpha's first trial market, where arm A is no candidate: the registered tool's `run_arm` and
    `arm_row` (called directly, without its ruler) and the shared harness give the same row, without a verdict."""
    alpha, family = "slow_reversion", "mean_reversion"
    base, setup = _parts()
    seed = seed_of(9, "signal", alpha, 0)
    reg = TOOL["Harness"](
        TOOL["Inputs"](base, setup, None), tmp_path / "reg", shapes=SMALL_SHAPES, holdout_days=SMALL_HOLDOUT
    )
    strength = float(reg.strengths[f"{alpha}:4"])
    batch = TOOL["run_arm"](reg, family, reg.markets(alpha, strength, seed), seed=seed + 3, run_id="a", rule="funnel")
    theirs = cast(dict[str, Any], TOOL["arm_row"](reg, batch, alpha, strength, seed))
    h = _harness(tmp_path / "w")
    read = run_arm(h, h.markets(alpha, strength, seed), family, ARM_A, seed + 3)
    mine = arm_row(h, read, alpha, strength, seed)
    assert {f: mine[f] for f in DECISION_FIELDS} == {f: theirs[f] for f in DECISION_FIELDS}
    assert theirs["r1"] is False and "verdict" not in mine and "verdict" not in theirs
    assert read.summary == batch.summary and read.spec == batch.spec and read.recorded == {}


def test_the_seed_rule_and_the_shapes_are_the_registered_tool_s() -> None:
    assert seed_of(69, "signal", "cross", 3) == _fn("seed_of")(69, "signal", "cross", 3)
    assert seed_of(9, "null", "neutral", 0) == _fn("seed_of")(9, "null", "neutral", 0)
    for name in (
        "REGISTERED_SHAPES",
        "SMALL_SHAPES",
        "SMALL_HOLDOUT",
        "WARMUP_DAYS",
        "HOLDOUT_DAYS",
        "BLOCK_DAYS",
        "S1_COUNT",
        "TOP_K",
        "PROMOTE_RATE",
        "PRECHECK_UNITS",
        "BASE_FROM",
        "BASE_TO",
        "SETUP_NAME",
        "COST_ID",
        "ENV_ID",
        "EXIT_REFUSED",
        "MIN_FREE_MB",
    ):
        assert getattr(ph, name) == TOOL[name], name


# ---- arms


def _costs_of(ses: Session) -> list[dict[str, Any]]:
    rows = ses.store.conn.execute(
        "select b.cost_json from backtest_run b join trial t on t.trial_id = b.trial_id where t.stage in ('S2', 'S3')"
    ).fetchall()
    return [cast(dict[str, Any], json.loads(str(r[0]))) for r in rows]


def test_a_prior_cost_arm_runs_without_the_calibration_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Arm P: the campaign gets no table and S1 its prior round trip; the validator's judgment of the same batch
    costs with the table (ADR-077: max(calibrated, prior)). The calibrated arm beside it does get the table."""
    table = _table()
    h = _harness(tmp_path / "w", table)
    campaigns: list[tuple[object, object]] = []
    judged: list[object] = []
    run_campaign = ph.run_campaign
    holdout_evaluation = ph.holdout_evaluation

    def spy_campaign(*args: Any, **kwargs: Any) -> Any:
        campaigns.append((kwargs["calibration"], kwargs["s1_calibrated"]))
        return run_campaign(*args, **kwargs)

    def spy_holdout(*args: Any, **kwargs: Any) -> Any:
        judged.append(kwargs["calibration"])
        return holdout_evaluation(*args, **kwargs)

    monkeypatch.setattr(ph, "run_campaign", spy_campaign)
    monkeypatch.setattr(ph, "holdout_evaluation", spy_holdout)
    seed = seed_of(9, "signal", "cross", 0)
    strength = h.strengths["cross:4"]
    m = h.markets("cross", strength, seed)

    def costs(ses: Session, _read: ArmRead) -> Mapping[str, object]:
        return {"costs": _costs_of(ses)}

    p = run_arm(h, m, "low_vol", ARM_P, seed + 3, costs)
    c = run_arm(h, m, "low_vol", ARM_C, seed + 3, costs)
    assert campaigns == [(None, False), (table, True)]
    p_costs = cast(list[dict[str, Any]], p.recorded["costs"])
    c_costs = cast(list[dict[str, Any]], c.recorded["costs"])
    assert p_costs and all(not x.get("calibration") for x in p_costs)  # S2 and S3 ran, on the priors
    assert c_costs and all(x.get("calibration") == table.version_id for x in c_costs)
    assert p.summary["s3_trial_id"] is not None and p.summary["s3_sr"] != c.summary["s3_sr"]  # the cost is felt
    assert p.flags["r1"] is True  # this market's arm P is judged
    row = arm_row(h, p, "cross", strength, seed)
    assert judged == [table] and isinstance(row["verdict"], dict)
    # the prior arm of a harness WITH a table is the batch of a harness without one
    bare = run_arm(_harness(tmp_path / "bare"), m, "low_vol", ARM_P, seed + 3)
    assert (bare.cause, bare.summary["pooled_sr"], bare.summary["s3_sr"]) == (
        p.cause,
        p.summary["pooled_sr"],
        p.summary["s3_sr"],
    )


def _number(metrics: Mapping[str, object], key: str) -> float:
    v = metrics.get(key)
    return float(v) if isinstance(v, int | float) and math.isfinite(float(v)) else -math.inf


def _picks(ses: Session, read: ArmRead) -> Mapping[str, object]:
    """The S2 point each SR would pick (the runner's rule: exposed points, the largest SR, the earlier trial on a
    tie) and the S2 trial the batch's S3 really came from."""
    exposed = [
        t for t in ses.s2_trials(read.fold) if t.status == "done" and _number(t.metrics, "gross_exposure") >= 0.05
    ]
    by = {
        key: max(exposed, key=lambda t, k=key: (_number(t.metrics, k), -t.trial_id)).trial_id
        for key in ("sr_daily", "sr_residual_daily")
    }
    s3 = read.summary["s3_trial_id"]
    return {**by, "picked": ses.tags_of(int(cast(int, s3)))["s2_trial_id"], "trials": ses.trial_count()}


def test_a_residual_selection_arm_selects_by_residual_sr(tmp_path: Path) -> None:
    """On this market the raw SR and the residual SR pick different S2 points: the residual arm's S3 is the residual
    pick, the raw arm's the raw pick, and the residual arm keeps the raw numbers beside its own."""
    h = _harness(tmp_path / "w")
    seed = seed_of(9, "signal", "slow_reversion", 1)
    m = h.markets("slow_reversion", h.strengths["slow_reversion:4"], seed)
    resid = run_arm(h, m, "mean_reversion", ARM_C, seed + 3, _picks)
    raw = run_arm(h, m, "mean_reversion", ARM_A, seed + 3, _picks)
    assert resid.recorded["sr_daily"] != resid.recorded["sr_residual_daily"]  # the precondition of this test
    assert resid.recorded["picked"] == resid.recorded["sr_residual_daily"]
    assert raw.recorded["picked"] == raw.recorded["sr_daily"] == resid.recorded["sr_daily"]
    assert resid.summary["best_sr_net_raw"] is not None and resid.summary["cause_raw"] is not None
    assert raw.summary.get("best_sr_net_raw") is None
    assert resid.spec is not None and raw.spec is not None and resid.spec != raw.spec


def test_the_record_hook_does_not_change_the_arm_s_trials_or_n(tmp_path: Path) -> None:
    """A hook that evaluates in a session of its own leaves the arm's trial count, summary (pooled N's bar among
    it) and flags what they are without it; a hook that evaluates in the arm's session is refused."""
    h = _harness(tmp_path / "w")
    seed = seed_of(9, "signal", "cross", 0)
    m = h.markets("cross", h.strengths["cross:4"], seed)
    evaluated: list[int] = []

    def count(ses: Session, _read: ArmRead) -> Mapping[str, object]:
        return {"trials": ses.trial_count()}

    def record(ses: Session, read: ArmRead) -> Mapping[str, object]:
        assert read.spec is not None
        free = RunConfig(engine="event", seed=read.batch_seed, cost=CostModel(stress=0.0))
        with h.session() as side:
            pnl = joined_confirmation(side, m, read.spec, free, tag="g")
            evaluated.append(side.trial_count())
        assert pnl is not None
        return {"trials": ses.trial_count(), "days": int(pnl.shape[0])}

    def careless(ses: Session, read: ArmRead) -> Mapping[str, object]:
        assert read.spec is not None
        ses.evaluate(read.spec, m.panels["w2"][1], seed=1, fold="careless")
        return {}

    counted = run_arm(h, m, "low_vol", ARM_C, seed + 3, count)
    recorded = run_arm(h, m, "low_vol", ARM_C, seed + 3, record)
    assert evaluated == [2]  # the hook did evaluate: one backtest per confirmation split, in its own session
    assert recorded.recorded["trials"] == counted.recorded["trials"]
    assert recorded.recorded["days"] == sum(conf for _sel, conf in SMALL_SHAPES.values())
    assert counted.summary == recorded.summary
    assert (counted.cause, counted.flags, counted.spec) == (recorded.cause, recorded.flags, recorded.spec)
    assert counted.summary["pooled_threshold"] is not None
    with pytest.raises(RuntimeError, match="arm's own session"):
        run_arm(h, m, "low_vol", ARM_C, seed + 3, careless)


def test_an_arm_is_one_of_the_named_choices() -> None:
    assert ARM_P.settings() == {"selection_rule": "funnel", "selection_sr": "residual", "cost": "prior"}
    for bad in (
        lambda: ArmSpec("", "funnel", "raw", "calibrated"),
        lambda: ArmSpec("x", cast(Any, "best"), "raw", "calibrated"),
        lambda: ArmSpec("x", "funnel", cast(Any, "resid"), "calibrated"),
        lambda: ArmSpec("x", "funnel", "raw", cast(Any, "free")),
        lambda: ArmSpec("x", "f1b", "residual", "calibrated"),  # ADR-079: F1b ranks by the raw SR
    ):
        with pytest.raises(ValueError):
            bad()


def test_the_default_cross_span_leaves_an_arm_s_settings_and_campaign_as_they_were() -> None:
    """Powerplan P4a (ADR-085 C1): `ArmSpec.cross_span` defaults to the confirmation split and is named in an arm's
    settings (what the E3 / E2 settings digests hash) and in its campaign identity only when it is not."""
    assert ARM_C.cross_span == "confirmation"
    assert ARM_C.settings() == {"selection_rule": "funnel", "selection_sr": "residual", "cost": "calibrated"}
    assert "cross_span" not in ph.campaign_config(ARM_C, 7).identity()
    wide = ArmSpec("w", "funnel", "residual", "calibrated", cross_span="evaluation")
    assert wide.settings() == ARM_C.settings() | {"cross_span": "evaluation"}
    assert ph.campaign_config(wide, 7).identity() == ph.campaign_config(ARM_C, 7).identity() | {
        "cross_span": "evaluation"
    }
    with pytest.raises(ValueError, match="cross_span"):
        ArmSpec("x", "funnel", "raw", "calibrated", cross_span=cast(Any, "selection"))


def test_an_evaluation_span_arm_crosses_on_the_other_window_s_whole_span(tmp_path: Path) -> None:
    """The same market, the same batch seed: the arm on the evaluation span keeps the default arm's selection and
    own S3 and pools the other window's selection + confirmation days in place of its confirmation days."""
    h = _harness(tmp_path / "w")
    seed = seed_of(9, "signal", "cross", 0)
    m = h.markets("cross", h.strengths["cross:4"], seed)
    assert set(m.spans) == set(SMALL_SHAPES)
    for w, (_sel, conf) in m.panels.items():  # a span ends where its window's confirmation split ends
        assert m.spans[w].frame["decision_ns"].max() == conf.frame["decision_ns"].max()
        assert m.spans[w].evaluate_from_ns == m.panels[w][0].evaluate_from_ns
    wide = ArmSpec("w", "funnel", "raw", "calibrated", cross_span="evaluation")
    narrow_read = run_arm(h, m, "low_vol", ARM_A, seed + 3)
    wide_read = run_arm(h, m, "low_vol", wide, seed + 3)
    assert narrow_read.summary["cross_trial_id"] is not None  # precondition: this market's batch reaches the cross
    for own in ("s3_sr", "s3_trial_id", "best_sr_net", "s2_done", "s3_threshold"):
        assert wide_read.summary[own] == narrow_read.summary[own], own
    assert wide_read.spec == narrow_read.spec
    sel_w1, conf_w1 = SMALL_SHAPES["w1"]
    conf_w2 = SMALL_SHAPES["w2"][1]
    assert narrow_read.summary["pooled_days"] == conf_w2 + conf_w1
    assert wide_read.summary["pooled_days"] == conf_w2 + sel_w1 + conf_w1
    assert cast(float, wide_read.summary["pooled_threshold"]) < cast(float, narrow_read.summary["pooled_threshold"])
    assert arm_row(h, wide_read, "cross", h.strengths["cross:4"], seed)["pooled_days"] == conf_w2 + sel_w1 + conf_w1
    # markets without a span (made before the field existed) run a default arm and refuse an evaluation one
    bare = ph.Markets(m.panels, m.closes, m.seed, m.alpha, m.strength)
    assert run_arm(h, bare, "low_vol", ARM_A, seed + 3).summary == narrow_read.summary
    with pytest.raises(ValueError, match="evaluation span"):
        run_arm(h, bare, "low_vol", wide, seed + 3)


def test_judge_at_reads_the_named_flags_only() -> None:
    flags = {"r0": False, "r1": True, "r2": True}
    assert judge_at(flags, ("r1",)) is True
    assert judge_at(flags, ("r0",)) is False
    assert judge_at(flags, ("r0", "r2")) is True
    assert judge_at(flags, ()) is False
    assert judge_at(flags, ("m_rho",)) is False  # a flag the batch does not carry is not set
    assert judge_at({**flags, "m_rho": True}, ("m_rho",)) is True


def test_a_batch_without_an_s3_spec_cannot_be_judged(tmp_path: Path) -> None:
    h = _harness(tmp_path / "w")
    read = ArmRead("no_signal", {}, {"r0": False, "r1": False, "r2": False}, None, (), fold="f", batch_seed=1)
    with pytest.raises(ValueError, match="without an S3 spec"):
        judge(h, read, "cross", 0.02, 1)
    assert "verdict" not in arm_row(h, read, "cross", 0.02, 1)


# ---- the boundary cases of the registered tool's tests


def _fake_git(outputs: Mapping[str, str]) -> Callable[..., str]:
    def git(_repo: Path, *args: str) -> str:
        return outputs[args[0]]

    return git


def test_start_checks_pass_only_on_a_clean_registration_commit(tmp_path: Path) -> None:
    doc = tmp_path / DOC
    doc.parent.mkdir(parents=True)
    doc.write_bytes(b"registered" + bytes([10]))
    sha = sha256_file(doc)
    ok = {"status": "", "rev-parse": "c" * 40, "log": "c" * 40}
    assert start_problems(tmp_path, DOC, sha, _fake_git(ok)) == []
    assert any(
        "uncommitted" in p for p in start_problems(tmp_path, DOC, sha, _fake_git(ok | {"status": " M src/x.py"}))
    )
    assert any(
        "not the registration commit" in p
        for p in start_problems(tmp_path, DOC, sha, _fake_git(ok | {"log": "d" * 40}))
    )
    assert any("does not hash" in p for p in start_problems(tmp_path, DOC, "0" * 64, _fake_git(ok)))
    assert any("not registered yet" in p for p in start_problems(tmp_path, DOC, "", _fake_git(ok)))
    doc.unlink()
    assert any("missing" in p for p in start_problems(tmp_path, DOC, sha, _fake_git(ok)))
    # the registered tool says the same on the same inputs
    theirs = _fn("start_problems")
    for sha_, git in ((sha, ok), ("", ok | {"status": " M x"}), ("0" * 64, ok | {"log": ""})):
        assert start_problems(tmp_path, DOC, sha_, _fake_git(git)) == theirs(tmp_path, DOC, sha_, _fake_git(git))


def test_a_registered_call_needs_the_registered_setup_file(tmp_path: Path) -> None:
    assert setup_problems(tmp_path, None) == []  # no setup hash registered: nothing to check
    assert any("missing" in p for p in setup_problems(tmp_path, "0" * 64))
    (tmp_path / "run").mkdir()
    path = tmp_path / "run" / ph.SETUP_NAME
    path.write_bytes(b'{"start_n": {}}' + bytes([10]))
    assert any("does not hash" in p for p in setup_problems(tmp_path, "0" * 64))
    assert setup_problems(tmp_path, sha256_file(path)) == []


def test_the_memory_stop_is_below_the_minimum() -> None:
    assert memory_problem(2_999.0) is not None and "2999 MB < 3000 MB" in str(memory_problem(2_999.0))
    assert memory_problem(3_000.0) is None  # at the minimum the next market starts
    assert memory_problem(10_000.0) is None
    assert memory_problem(3_500.0, 4_000.0) is not None


def test_a_closed_session_cannot_be_read(tmp_path: Path) -> None:
    """The 2-1 bug (2026-12-09): a trial looked up after its batch session closed. The session refuses it loudly."""
    h = _harness(tmp_path / "w")
    with h.session() as ses:
        assert ses.trial_count() == 0 and ses.s2_trials("f") == []
        with pytest.raises(LookupError):
            ses.spec_of(1)
    assert not ses.folder.exists()
    for read in (lambda: ses.spec_of(1), lambda: ses.tags_of(1), lambda: ses.trial_count(), lambda: ses.s2_trials("f")):
        with pytest.raises(RuntimeError, match="closed"):
            read()


def test_a_cut_last_line_is_dropped_so_the_key_runs_again(tmp_path: Path) -> None:
    """A process killed while appending leaves a last line without its newline: it is not a finished row."""
    state = tmp_path / "deep" / "signal.jsonl"
    assert read_rows(state) == []
    assert append_row(state, {"key": "signal|cross|0"}) == 0  # the folder is made, nothing was cut
    whole = json.dumps({"key": "signal|cross|0"}) + chr(10)
    cut = '{"key": "signal|cross|1", "c": {'
    state.write_bytes((whole + cut).encode("utf-8"))
    assert [r["key"] for r in read_rows(state)] == ["signal|cross|0"]
    assert append_row(state, {"key": "signal|cross|1"}) == len(cut)  # the cut line goes before the next row
    assert state.read_bytes().decode("utf-8") == whole + json.dumps({"key": "signal|cross|1"}) + chr(10)
    state.write_bytes((whole + "{broken}" + chr(10)).encode("utf-8"))  # a damaged FINISHED line is refused
    with pytest.raises(ValueError):
        read_rows(state)
    state.write_bytes(cut.encode("utf-8"))  # nothing but a cut line: no rows, and the append starts the file again
    assert read_rows(state) == []
    assert append_row(state, {"key": "k"}) == len(cut)
    assert state.read_bytes() == (json.dumps({"key": "k"}) + chr(10)).encode("utf-8")
    # the registered tool reads the same rows from the same bytes
    state.write_bytes((whole + cut).encode("utf-8"))
    assert read_rows(state) == _fn("read_rows")(state)


def test_provenance_names_the_commit_the_digest_and_the_document(tmp_path: Path) -> None:
    asked: list[tuple[str, ...]] = []

    def git(_repo: Path, *args: str) -> str:
        asked.append(args)
        return {"rev-parse": "c" * 40, "status": ""}[args[0]]

    prov = provenance(tmp_path, DOC, "d" * 64, trial=True, git=git)
    assert (prov.code_sha, prov.settings_digest, prov.registration_sha256, prov.trial) == ("c" * 40, "d" * 64, "", True)
    assert ("status", "--porcelain", "--", "src", "tools") in asked
    doc = tmp_path / DOC
    doc.parent.mkdir(parents=True)
    doc.write_bytes(b"registered" + bytes([10]))

    def dirty(_repo: Path, *args: str) -> str:
        return {"rev-parse": "c" * 40, "status": " M tools/x.py"}[args[0]]

    prov = provenance(tmp_path, DOC, "d" * 64, trial=False, git=dirty)
    assert prov.code_sha == "c" * 40 + "+dirty" and prov.registration_sha256 == sha256_file(doc) and not prov.trial
