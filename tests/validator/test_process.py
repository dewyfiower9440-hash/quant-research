"""v2.2 B8: the validator process on a small synthetic market (temporary databases; no real holdout)."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Generator
from dataclasses import replace
from pathlib import Path

import polars as pl
import pytest

from quant_research.backtest.cost_calibration import CostCalibration, to_json
from quant_research.backtest.panel import Panel
from quant_research.backtest.run import RunConfig, run_backtest
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import build
from quant_research.validator.process import (
    EPOCH,
    VALIDATOR_CALIBRATION,
    ApprovalMismatch,
    HoldoutProvider,
    HoldoutRole,
    RequestKind,
    approved_pairs,
    final_bit,
    finite_detail,
    gate_requests,
    has_request_kind,
    load_validator_calibration,
    pending_requests,
    process_pending,
    submit_candidate,
)
from quant_research.validator.store import ValidatorError, ValidatorStore, open_readonly
from quant_research.validator.verdict import DecisionRule

LENIENT = DecisionRule(min_active_days=1, min_entries=1, min_mean_exposure=0.0, min_holdout_days=5)


class Env:
    def __init__(self, tmp: Path) -> None:
        self.catalog = Catalog.open(tmp / "c.db")
        bootstrap(self.catalog)
        self.research = ResearchStore.open(tmp / "r.db")
        self.ledger = TrialLedger(self.research, env_id="ENV-T", code_sha="abc")
        self.vstore = ValidatorStore.open(tmp / "v.db")
        self.vresearch = ResearchStore.open(tmp / "v-trials.db")
        self.vledger = TrialLedger(self.vresearch, env_id="ENV-T", code_sha="abc")
        self.research_path = tmp / "r.db"

    def run(
        self,
        holdout: HoldoutProvider,
        rule: DecisionRule,
        *,
        calibration: CostCalibration | None = None,
        approved: list[tuple[int, str]] | None = None,
    ) -> list[tuple[int, str, bool | None]]:
        """`approved` None: the query gate's answer for exactly what is pending now (P1a: `process_pending` judges
        only what was approved; the tests of the judging itself approve everything)."""
        ro = open_readonly(self.research_path)
        try:
            if approved is None:
                approved = approved_pairs(gate_requests(ro, self.vstore.conn))
            out = process_pending(
                ro,
                store=self.vstore,
                ledger=self.vledger,
                catalog=self.catalog,
                holdout=holdout,
                rule=rule,
                approved=approved,
                calibration=calibration,
                universe=None,  # these tests judge on their own panels; the comparison: test_request_universe.py
            )
        finally:
            ro.close()
        return [(o.request_id, o.status, o.passed) for o in out]

    def status(self, request_id: int) -> str:
        row = self.vstore.conn.execute("select status from submission where request_id = ?", (request_id,)).fetchone()
        return "unregistered" if row is None else str(row[0])

    def close(self) -> None:
        for db in (self.vresearch, self.research):
            db.close()
        self.vstore.close()
        self.catalog.close()


@pytest.fixture
def venv(tmp_path: Path) -> Generator[Env]:
    e = Env(tmp_path)
    yield e
    e.close()


def _spec(lookback: int = 24) -> StrategySpec:
    body = build("momentum", {"lookback": lookback, "quantile": 0.6}, n=2).model_dump(mode="json")
    body["sizing"] = {**body["sizing"], "method": "equal"}
    return StrategySpec.model_validate(body)


def _s3_trial(venv: Env, panel: Panel, lookback: int = 24) -> int:
    out = run_backtest(
        _spec(lookback),
        panel,
        venv.catalog,
        venv.ledger,
        RunConfig(engine="event"),
        stage="S3",
        fold=f"t:momentum@1h|top100|w2:{lookback}",
    )
    assert out.status == "done"
    return out.trial_id


def _holdout(panel: Panel) -> HoldoutProvider:
    def provider(_spec: StrategySpec, _role: HoldoutRole, _latency: int, _top_m: int | None) -> Panel:
        return panel  # the synthetic market stands in for H_hist and H_fwd

    return provider


def test_only_a_finished_s3_trial_can_be_submitted_once_and_a_spec_only_once(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    sel, _conf = panels
    trial = _s3_trial(venv, sel)
    assert submit_candidate(venv.research, trial, rule=LENIENT, kind="cell", now_ns=1) > 0
    with pytest.raises(ValidatorError, match="already submitted"):
        submit_candidate(venv.research, trial, rule=LENIENT, kind="cell", now_ns=2)
    again = run_backtest(_spec(), sel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="S3", fold="other")
    with pytest.raises(ValidatorError, match="spec"):  # B8 review 6: the same spec from another cell, another query
        submit_candidate(venv.research, again.trial_id, rule=LENIENT, kind="cell", now_ns=3)
    s2 = run_backtest(_spec(), sel, venv.catalog, venv.ledger, RunConfig(engine="vector"), stage="S2", fold="g")
    with pytest.raises(ValidatorError, match="S3"):
        submit_candidate(venv.research, s2.trial_id, rule=LENIENT, kind="cell", now_ns=4)


def test_a_campaign_tick_submits_each_new_candidate_once_and_reports_the_rest(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """v2.3 step 9: the campaign submits its candidates at the end of every tick; a later tick skips them."""
    from quant_research.search.campaign import BatchSummary, CampaignState, Cell, candidate_trials
    from quant_research.validator.process import submit_campaign_candidates

    sel, _conf = panels
    trial = _s3_trial(venv, sel)
    cell = Cell("momentum", "1h", 30, "w2")
    state = CampaignState.new("t", [cell], max_pulls=5)
    won = BatchSummary(10, 10, 3, 3, 0.1, 0.1, 0.0, 0.5, 0.05, (), s3_trial_id=trial)
    state.record(cell, "unstable", BatchSummary(10, 10, 3, 3, 0.1, 0.1, 0.0, 0.5, -0.01, (), s3_trial_id=999), reward=0)
    state.record(cell, "candidate", won, reward=0.0)
    assert candidate_trials(state.history) == [trial]  # only candidate batches, by their own S3 trial
    first = submit_campaign_candidates(venv.research, state.history, rule=LENIENT, now_ns=1)
    assert [s["trial_id"] for s in first.submitted] == [trial] and first.skipped == {}
    again = submit_campaign_candidates(venv.research, state.history, rule=LENIENT, now_ns=2)
    assert again.submitted == [] and "already submitted" in again.skipped[str(trial)]


def test_a_holdout_too_short_for_the_rule_is_refused_without_spending_a_query(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """ADR-042 under the real rule: a 30-day holdout fails min_holdout_days = 600 -> refused, k unchanged."""
    sel, conf = panels
    rule = DecisionRule()
    rid = submit_candidate(venv.research, _s3_trial(venv, sel), rule=rule, kind="cell", now_ns=1)
    assert venv.run(_holdout(conf), rule) == [(rid, "refused", None)]
    assert venv.vstore.budget(EPOCH) == (20, 0)  # (k, used): nothing spent
    assert venv.vstore.ack(rid) is None  # research learns nothing
    ro = open_readonly(venv.research_path)
    try:
        assert pending_requests(ro, venv.vstore) == []  # processed once
    finally:
        ro.close()
    purposes = {r.purpose for r in venv.vstore.access_log()}
    assert purposes == {"holdout_hist"} and venv.vstore.verify_chain()[0]  # H_fwd is not read for a refusal


def test_a_judged_request_leaves_one_bit_and_no_holdout_trial_in_research(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    sel, conf = panels
    rid = submit_candidate(venv.research, _s3_trial(venv, sel), rule=LENIENT, kind="cell", now_ns=1)
    research_trials = int(venv.research.conn.execute("select count(*) from trial").fetchone()[0])
    ((_rid, status, passed),) = venv.run(_holdout(conf), LENIENT)
    assert status == "judged" and isinstance(passed, bool)
    assert venv.vstore.ack(rid) is passed and venv.vstore.budget(EPOCH) == (LENIENT.k, 1)
    assert int(venv.research.conn.execute("select count(*) from trial").fetchone()[0]) == research_trials
    holdout_trials = int(venv.vresearch.conn.execute("select count(*) from trial").fetchone()[0])
    assert holdout_trials >= 5  # base + 2 cost + 2 lag stresses (+ forward) live in the validator's own ledger
    log = venv.vstore.access_log()
    assert {r.purpose for r in log} >= {"holdout_hist"} and venv.vstore.verify_chain()[0]
    assert "binance.um.bulk.funding" in {r.dataset_id for r in log}  # B8 review 7: every dataset the panel reads


def test_the_access_log_names_every_dataset_the_holdout_panel_of_the_family_reads(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """v2.3 step 9 review 2: the holdout panel reads the family's datasets (panel_datasets), the log only the spec's
    ops: a spot_basis spec whose ops never read spot left the spot holdout read out of the chained log."""
    from quant_research.strategy.ops import SPOT

    sel, conf = panels
    body = _spec().model_dump(mode="json")
    body["family"] = "spot_basis"  # ops of the momentum template: no spot_close
    out = run_backtest(
        StrategySpec.model_validate(body),
        sel,
        venv.catalog,
        venv.ledger,
        RunConfig(engine="event"),
        stage="S3",
        fold="x",
    )
    submit_candidate(venv.research, out.trial_id, rule=LENIENT, kind="precheck", now_ns=1)
    venv.run(_holdout(conf), LENIENT)
    assert SPOT in {r.dataset_id for r in venv.vstore.access_log()}


def test_a_bad_request_is_refused_and_does_not_block_the_queue(venv: Env, panels: tuple[Panel, Panel]) -> None:
    """B8 review 1a: a request under another rule raised before registration, so every later request was stuck."""
    sel, conf = panels
    bad = submit_candidate(
        venv.research, _s3_trial(venv, sel, 24), rule=DecisionRule(alpha=0.10), kind="cell", now_ns=1
    )
    good = submit_candidate(venv.research, _s3_trial(venv, sel, 48), rule=LENIENT, kind="cell", now_ns=2)
    out = dict((r, s) for r, s, _p in venv.run(_holdout(conf), LENIENT))
    assert out == {bad: "refused", good: "judged"}
    assert venv.status(bad) == "refused" and venv.vstore.budget(EPOCH) == (LENIENT.k, 1)
    assert venv.run(_holdout(conf), LENIENT) == []  # nothing left


def test_a_request_that_crashed_after_registration_is_retried_on_the_next_run(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """B8 review 1b: a crash between registration and verdict left the submission 'registered' forever."""
    sel, conf = panels
    rid = submit_candidate(venv.research, _s3_trial(venv, sel), rule=LENIENT, kind="cell", now_ns=1)

    def broken(spec: StrategySpec, role: HoldoutRole, latency: int, _top_m: int | None) -> Panel:
        if latency > 0:  # the lag-stress panel, after registration and the base run
            raise FileNotFoundError("no lake files for the stressed latency yet")
        return conf

    assert venv.run(broken, LENIENT) == [(rid, "error", None)]
    assert venv.status(rid) == "registered" and venv.vstore.budget(EPOCH) == (LENIENT.k, 0)
    ((again, status, _p),) = venv.run(_holdout(conf), LENIENT)
    assert (again, status) == (rid, "judged") and venv.vstore.budget(EPOCH) == (LENIENT.k, 1)


def test_a_used_up_budget_refuses_before_any_holdout_read(venv: Env, panels: tuple[Panel, Panel]) -> None:
    """B8 review 4: with k used up, H_hist and H_fwd were read and evaluated before judge() refused."""
    sel, conf = panels
    rule = replace(LENIENT, k=1)
    first = submit_candidate(venv.research, _s3_trial(venv, sel, 24), rule=rule, kind="cell", now_ns=1)
    second = submit_candidate(venv.research, _s3_trial(venv, sel, 48), rule=rule, kind="cell", now_ns=2)
    out = venv.run(_holdout(conf), rule)
    assert [(r, s) for r, s, _p in out] == [(first, "judged"), (second, "refused")]
    second_sid = venv.vstore.conn.execute("select submission_id from submission where request_id = ?", (second,))
    sid = int(second_sid.fetchone()[0])
    assert all(r.submission_id != sid for r in venv.vstore.access_log())  # nothing of the holdout was read for it


def test_non_finite_numbers_in_a_verdict_detail_become_null() -> None:
    """B8 review 2: a flat forward pnl gave SR NaN; json_valid rejects NaN, judge() failed and the request stuck."""
    detail = finite_detail({"fwd_sr": math.nan, "stressed": {"cost x2": math.inf, "lag+1": 0.1}, "ok": 1.0, "s": "x"})
    assert detail == {"fwd_sr": None, "stressed": {"cost x2": None, "lag+1": 0.1}, "ok": 1.0, "s": "x"}


def test_a_flat_forward_holdout_is_judged_not_stuck(venv: Env, panels: tuple[Panel, Panel]) -> None:
    sel, conf = panels
    flat = replace(conf, frame=conf.frame.with_columns(pl.lit(False).alias("complete")))  # never trades: SR NaN

    def provider(_spec: StrategySpec, role: HoldoutRole, _latency: int, _top_m: int | None) -> Panel:
        return flat if role == "fwd" else conf

    rid = submit_candidate(venv.research, _s3_trial(venv, sel), rule=LENIENT, kind="cell", now_ns=1)
    ((_r, status, _p),) = venv.run(provider, LENIENT)
    assert status == "judged" and venv.status(rid) == "judged"


@pytest.mark.parametrize(
    ("hist", "fwd", "llm", "bit"),
    [
        (True, 0.1, True, True),
        (True, -0.1, True, False),  # ADR-041: an LLM-origin candidate must be positive on H_fwd too
        (True, None, True, False),
        (True, -0.1, False, True),  # Random / TPE: H_fwd is reported, not required
        (False, 0.5, False, False),
    ],
)
def test_the_final_bit_follows_the_origin_rule(hist: bool, fwd: float | None, llm: bool, bit: bool) -> None:
    assert final_bit(hist, fwd, llm_origin=llm) is bit


def test_a_retried_request_checks_the_budget_before_reading_again(venv: Env, panels: tuple[Panel, Panel]) -> None:
    """Re-review 2: a request left registered by a crash skipped the budget check on retry; with k used up it read
    and evaluated the holdout again and failed in judge(), forever."""
    sel, conf = panels
    rule = replace(LENIENT, k=1)
    first = submit_candidate(venv.research, _s3_trial(venv, sel, 24), rule=rule, kind="cell", now_ns=1)
    second = submit_candidate(venv.research, _s3_trial(venv, sel, 48), rule=rule, kind="cell", now_ns=2)

    def crash_first(spec: StrategySpec, role: HoldoutRole, latency: int, _top_m: int | None) -> Panel:
        if spec == _spec(24) and latency > 0:
            raise FileNotFoundError("stressed panel missing")
        return conf

    out = dict((r, s) for r, s, _p in venv.run(crash_first, rule))
    assert out == {first: "error", second: "judged"}  # the second used the only query
    reads = len(venv.vstore.access_log())
    assert venv.run(_holdout(conf), rule) == [(first, "refused", None)]
    assert len(venv.vstore.access_log()) == reads  # refused before any new holdout read
    assert venv.status(first) == "refused" and venv.run(_holdout(conf), rule) == []


def test_the_rule_hash_identifies_the_stress_definition() -> None:
    """Re-review 3: lagx2 changed meaning but the rule hash did not; the hash must name the stress definition."""
    from dataclasses import asdict

    assert DecisionRule().stress_version == 4 and "stress_version" in asdict(DecisionRule())  # part of the hash
    # ADR-076 addendum 3 (C4(0.25)): the lag stress's level and retention are hashed too
    assert {"lag_stress_alpha", "lag_retention"} <= set(asdict(DecisionRule()))
    for old in (1, 2, 3):  # a version the code does not implement
        with pytest.raises(ValueError, match="stress_version"):
            DecisionRule(stress_version=old)


def test_the_validator_judges_a_portfolio_sized_spec_with_the_portfolio_weights(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """ADR-059: a candidate of space v4 reaches the validator as its stored spec; the holdout run must size it with
    the portfolio-level volatility target (the same weights a direct run of that spec gives), not the per-name one."""
    sel, conf = panels

    def sized(method: str) -> StrategySpec:
        body = _spec().model_dump(mode="json")
        body["sizing"] = {**body["sizing"], "method": method, "vol_window": 24}
        return StrategySpec.model_validate(body)

    spec = sized("portfolio_vol_target")
    s3 = run_backtest(spec, sel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="S3", fold="v4")
    assert s3.status == "done"
    submit_candidate(venv.research, s3.trial_id, rule=LENIENT, kind="precheck", now_ns=1)
    ((_rid, status, _passed),) = venv.run(_holdout(conf), LENIENT)
    assert status == "judged"
    held = venv.vresearch.conn.execute(
        "select t.spec_hash, t.metrics_json from trial t where t.fold = 'holdout' order by t.trial_id limit 1"
    ).fetchone()
    assert held is not None  # precondition: the base holdout run is in the validator's own ledger
    exposure = json.loads(str(held[1]))["gross_exposure"]
    direct = {
        method: run_backtest(
            sized(method), conf, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="reference", fold=method
        )
        for method in ("portfolio_vol_target", "vol_target")
    }
    assert str(held[0]) == s3_hash(venv, s3.trial_id)  # the spec the validator ran is the candidate's
    assert exposure > 0  # precondition: the spec trades on the holdout stand-in
    assert exposure == pytest.approx(direct["portfolio_vol_target"].metrics["gross_exposure"], rel=1e-12)
    assert exposure != pytest.approx(direct["vol_target"].metrics["gross_exposure"], rel=1e-3)


def s3_hash(venv: Env, trial_id: int) -> str:
    return str(venv.research.conn.execute("select spec_hash from trial where trial_id = ?", (trial_id,)).fetchone()[0])


def _table_file(root: Path, table: CostCalibration) -> Path:
    folder = root / "run" / "cost-calibration"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{table.version_id.replace(':', '-')}.json"
    path.write_bytes(to_json(table).encode("utf-8"))
    return path


def _small_table(level: float = 0.0001) -> CostCalibration:
    return CostCalibration({"AAAUSDT": level}, {}, {}, (), (), impact_k={"AAAUSDT": 2.0})


def test_the_pinned_calibration_table_loads_by_its_id(tmp_path: Path) -> None:
    """ADR-077 decision 6 (task valcal): the validator reads exactly the table its pinned id names."""
    table = _small_table()
    _table_file(tmp_path, table)
    loaded = load_validator_calibration(tmp_path, table.version_id)
    assert loaded.version_id == table.version_id and loaded.symbol_level == table.symbol_level


def test_a_missing_calibration_table_is_refused_by_name(tmp_path: Path) -> None:
    with pytest.raises(ValidatorError, match=r"cost-cal-v1-000000000000\.json"):
        load_validator_calibration(tmp_path, "cost-cal-v1:000000000000")


def test_a_damaged_calibration_table_is_refused(tmp_path: Path) -> None:
    table = _small_table()
    path = _table_file(tmp_path, table)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["content"]["symbol_level"]["AAAUSDT"] = 0.5  # hand-edited: the sha no longer matches
    path.write_bytes(json.dumps(raw).encode("utf-8"))
    with pytest.raises(ValidatorError, match="sha"):
        load_validator_calibration(tmp_path, table.version_id)


def _undecodable(p: Path) -> None:  # bit rot: UnicodeDecodeError while reading
    p.write_bytes(b"\xff\xfe{not utf-8")


def _short_vol_edges(p: Path) -> None:  # IndexError while parsing
    p.write_bytes(p.read_bytes().replace(b'"vol_edges": {}', b'"vol_edges": {"A": [1.0]}'))


def _overflow(p: Path) -> None:  # OverflowError: an integer too large for a float
    p.write_bytes(p.read_bytes().replace(b'"adv_edges": []', b'"adv_edges": [' + b"9" * 400 + b"]"))


def _directory(p: Path) -> None:  # a folder where the file should be: an OSError, not a missing file
    p.unlink()
    p.mkdir()


@pytest.mark.parametrize(
    "damage", [_undecodable, _short_vol_edges, _overflow, _directory], ids=lambda f: f.__name__.strip("_")
)
def test_every_unreadable_calibration_table_is_refused_not_crashed(
    tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    """Review finding 1 (task valcal): the tool's one-line refusal (exit 3) must cover every bad file."""
    table = _small_table()
    path = _table_file(tmp_path, table)
    damage(path)
    with pytest.raises(ValidatorError, match="cost calibration"):
        load_validator_calibration(tmp_path, table.version_id)


def test_a_table_filed_under_another_id_is_refused(tmp_path: Path) -> None:
    table, other = _small_table(), _small_table(0.0002)
    path = _table_file(tmp_path, table)
    pinned = other.version_id
    path.rename(path.with_name(f"{pinned.replace(':', '-')}.json"))  # the right name, the wrong content
    with pytest.raises(ValidatorError, match="holds"):
        load_validator_calibration(tmp_path, pinned)


def test_the_pinned_id_has_the_calibration_tool_s_form() -> None:
    assert re.fullmatch(r"cost-cal-v1:[0-9a-f]{12}", VALIDATOR_CALIBRATION)


def _recording(panel: Panel, seen: list[int | None]) -> HoldoutProvider:
    def provider(_spec: StrategySpec, _role: HoldoutRole, _latency: int, top_m: int | None) -> Panel:
        seen.append(top_m)
        return panel

    return provider


def _cell_trial(venv: Env, panel: Panel, fold: str, lookback: int = 24) -> int:
    out = run_backtest(
        _spec(lookback), panel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="S3", fold=fold
    )
    assert out.status == "done"
    return out.trial_id


@pytest.mark.parametrize(
    ("kind", "fold", "expected"),
    [
        ("cell", "c3:momentum@1h|top30|w2:0", 30),
        ("cell", "c3:momentum@1h|top100|w2:0", None),
        ("precheck", "t5-r2:combo", None),
    ],
)
def test_the_holdout_provider_gets_the_cell_s_top_m(
    venv: Env, panels: tuple[Panel, Panel], kind: RequestKind, fold: str, expected: int | None
) -> None:
    """P14 = B: a top-30 cell is judged on the holdout top 30, a top-100 cell and a non-cell request on all members."""
    sel, conf = panels
    submit_candidate(venv.research, _cell_trial(venv, sel, fold), rule=LENIENT, kind=kind, now_ns=1)
    seen: list[int | None] = []
    ((_rid, status, _p),) = venv.run(_recording(conf, seen), LENIENT)
    assert status == "judged" and seen and set(seen) == {expected}  # every panel of the request (base, lags, fwd)


def test_one_cell_request_without_a_cell_fold_stops_the_whole_run(venv: Env, panels: tuple[Panel, Panel]) -> None:
    """P14 = B: no request is registered, read or judged while one cell request's fold names no cell (no silent run
    on the whole universe); the run is refused as a whole and nothing is spent."""
    sel, conf = panels
    submit_candidate(
        venv.research, _cell_trial(venv, sel, "c3:momentum@1h|top30|w2:0"), rule=LENIENT, kind="cell", now_ns=1
    )
    bad = submit_candidate(venv.research, _cell_trial(venv, sel, "f48", 48), rule=LENIENT, kind="cell", now_ns=2)
    seen: list[int | None] = []
    with pytest.raises(ValidatorError, match=f"request {bad}.*fold"):
        venv.run(_recording(conf, seen), LENIENT)
    assert seen == [] and venv.vstore.access_log() == []
    assert int(venv.vstore.conn.execute("select count(*) from submission").fetchone()[0]) == 0


def test_a_campaign_submits_its_candidates_as_cell_requests(venv: Env, panels: tuple[Panel, Panel]) -> None:
    from quant_research.search.campaign import BatchSummary, CampaignState, Cell
    from quant_research.validator.process import submit_campaign_candidates

    sel, _conf = panels
    trial = _cell_trial(venv, sel, "t:momentum@1h|top30|w2:0")
    cell = Cell("momentum", "1h", 30, "w2")
    state = CampaignState.new("t", [cell], max_pulls=5)
    won = BatchSummary(10, 10, 3, 3, 0.1, 0.1, 0.0, 0.5, 0.05, (), s3_trial_id=trial)
    state.record(cell, "candidate", won, reward=0.0)
    submit_campaign_candidates(venv.research, state.history, rule=LENIENT, now_ns=1)
    ro = open_readonly(venv.research_path)
    try:
        (req,) = pending_requests(ro, venv.vstore)
    finally:
        ro.close()
    assert (req.kind, req.fold) == ("cell", "t:momentum@1h|top30|w2:0")


def test_has_request_kind_tells_an_outbox_before_migration_0005(venv: Env) -> None:
    ro = open_readonly(venv.research_path)
    try:
        assert has_request_kind(ro)
    finally:
        ro.close()
    venv.research.conn.execute("alter table validation_request drop column kind")
    ro = open_readonly(venv.research_path)
    try:
        assert not has_request_kind(ro)
    finally:
        ro.close()


def test_process_pending_runs_every_holdout_evaluation_on_the_calibrated_floored_cost(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """The table given to process_pending reaches every validator run (base, stresses, forward)."""
    sel, conf = panels
    syms = sorted(set(conf.frame["symbol"].to_list()))
    table = CostCalibration(dict.fromkeys(syms, 0.0001), {}, {}, (), ())
    submit_candidate(venv.research, _s3_trial(venv, sel), rule=LENIENT, kind="cell", now_ns=1)
    ((_rid, status, _passed),) = venv.run(_holdout(conf), LENIENT, calibration=table)
    assert status == "judged"
    rows = venv.vresearch.conn.execute("select config_json from experiment").fetchall()
    costs = [json.loads(str(r[0]))["cost"] for r in rows]
    assert len(costs) >= 3  # precondition: the base run and the cost stresses
    assert all(c["calibration"] == table.version_id and c["prior_floor"] is True for c in costs)


# ---- ADR-084 code bundle A (P1a): `process_pending` judges only what the query gate approved


def _untouched(venv: Env) -> bool:
    """No submission, no holdout access, no budget row, no verdict."""
    row = venv.vstore.conn.execute(
        "select (select count(*) from submission), (select count(*) from holdout_access_log), "
        "(select count(*) from query_budget), (select count(*) from verdict)"
    ).fetchone()
    return [int(n) for n in row] == [0, 0, 0, 0]


def test_process_pending_refuses_a_pending_list_that_is_not_the_approved_one(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """H-1: the outbox is read again when the judging starts. A request that was not approved (submitted after the
    gate), one that is missing, or another spec raises before anything is registered, budgeted or read."""
    sel, conf = panels
    first = submit_candidate(venv.research, _s3_trial(venv, sel, 24), rule=LENIENT, kind="cell", now_ns=1)
    second = submit_candidate(venv.research, _s3_trial(venv, sel, 48), rule=LENIENT, kind="cell", now_ns=2)
    ro = open_readonly(venv.research_path)
    try:
        both = approved_pairs(gate_requests(ro, venv.vstore.conn))
    finally:
        ro.close()
    assert [rid for rid, _ in both] == [first, second]
    seen: list[int | None] = []
    cases: list[tuple[list[tuple[int, str]], str]] = [
        ([], f"pending request {first} is not named"),  # an empty outbox at the gate, two arrivals after it
        (both[:1], f"pending request {second} is not named"),  # one arrival after the gate
        ([*both, (99, "spec")], "request 99 is not pending"),
        (both[::-1], f"position 1 names request {second}"),
        ([both[0], (second, "another-spec")], f"request {second} is approved with spec another-spec"),
    ]
    for approved, why in cases:
        with pytest.raises(ValidatorError, match="changed after the query gate") as refused:
            venv.run(_recording(conf, seen), LENIENT, approved=approved)
        assert why in str(refused.value)
        assert _untouched(venv) and seen == []
    out = venv.run(_recording(conf, seen), LENIENT, approved=both)
    assert [(rid, status) for rid, status, _p in out] == [(first, "judged"), (second, "judged")] and seen


def test_the_gate_reads_what_is_pending_and_what_was_left_registered(venv: Env, panels: tuple[Panel, Panel]) -> None:
    """M-1 / M-3: the gate's view of the outbox: the submitted trial's spec hash, the submission time, and whether
    an earlier run left the request registered (a judged or refused request is not pending)."""
    sel, conf = panels
    crashed = _s3_trial(venv, sel, 24)
    rid = submit_candidate(venv.research, crashed, rule=LENIENT, kind="cell", now_ns=7)
    other = submit_candidate(
        venv.research, _s3_trial(venv, sel, 48), rule=DecisionRule(alpha=0.10), kind="cell", now_ns=9
    )

    def view() -> list[tuple[int, str, int, bool]]:
        ro = open_readonly(venv.research_path)
        try:
            return [
                (p.request_id, p.spec_hash, p.created_ns, p.registered) for p in gate_requests(ro, venv.vstore.conn)
            ]
        finally:
            ro.close()

    spec_of = {
        int(r[0]): str(r[1]) for r in venv.research.conn.execute("select trial_id, spec_hash from trial").fetchall()
    }
    other_trial = int(
        venv.research.conn.execute("select trial_id from validation_request where request_id = ?", (other,)).fetchone()[
            0
        ]
    )
    assert view() == [(rid, spec_of[crashed], 7, False), (other, spec_of[other_trial], 9, False)]

    def broken(_spec: StrategySpec, _role: HoldoutRole, latency: int, _top_m: int | None) -> Panel:
        if latency > 0:
            raise FileNotFoundError("no lake files for the stressed latency yet")
        return conf

    out = dict((r, s) for r, s, _p in venv.run(broken, LENIENT))
    assert out == {rid: "error", other: "refused"}  # the other request's rule is not the epoch's
    assert view() == [(rid, spec_of[crashed], 7, True)]
    ro = open_readonly(venv.research_path)
    try:
        assert [p.request_id for p in gate_requests(ro, None)] == [rid, other]  # no validator.db yet: all pending
    finally:
        ro.close()


# ---- N-1: the spec that is judged is the spec that was approved (its canonical hash, at the moment it is loaded)


def _two_approved(venv: Env, sel: Panel) -> tuple[int, int, list[tuple[int, str]]]:
    first = submit_candidate(venv.research, _s3_trial(venv, sel, 24), rule=LENIENT, kind="cell", now_ns=1)
    second = submit_candidate(venv.research, _s3_trial(venv, sel, 48), rule=LENIENT, kind="cell", now_ns=2)
    ro = open_readonly(venv.research_path)
    try:
        return first, second, approved_pairs(gate_requests(ro, venv.vstore.conn))
    finally:
        ro.close()


def _experiment_of(venv: Env, request_id: int) -> str:
    row = venv.research.conn.execute(
        "select experiment_key from validation_request where request_id = ?", (request_id,)
    ).fetchone()
    return str(row[0])


def test_the_approved_spec_hash_is_the_canonical_hash_of_the_stored_spec(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """What the gate binds (trial.spec_hash) is what the judging can check: the canonical hash of the spec body the
    validator loads from the experiment row."""
    from quant_research.strategy.canonical import spec_hash

    sel, _conf = panels
    first, second, approved = _two_approved(venv, sel)
    for rid, approved_hash in approved:
        body = venv.research.conn.execute(
            "select spec_json from experiment where experiment_key = ?", (_experiment_of(venv, rid),)
        ).fetchone()
        assert spec_hash(StrategySpec.model_validate_json(str(body[0]))) == approved_hash
    assert approved == [(first, spec_hash(_spec(24))), (second, spec_hash(_spec(48)))]


def test_a_spec_body_changed_after_the_approval_is_not_judged(venv: Env, panels: tuple[Panel, Panel]) -> None:
    """`experiment` has no immutability trigger: an edit (or a restore) after the approval would get another
    strategy judged under the approved hash. The run stops with nothing registered, budgeted or read."""
    sel, conf = panels
    _first, second, approved = _two_approved(venv, sel)
    venv.research.conn.execute(
        "update experiment set spec_json = ? where experiment_key = ?",
        (_spec(72).model_dump_json(), _experiment_of(venv, second)),
    )
    seen: list[int | None] = []
    with pytest.raises(ValidatorError, match="is not the approved spec") as refused:
        venv.run(_recording(conf, seen), LENIENT, approved=approved)
    assert f"request {second}" in str(refused.value)
    assert _untouched(venv) and seen == []


def test_a_request_repointed_to_another_experiment_after_the_approval_is_not_judged(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """`validation_request` has no immutability trigger either: its experiment_key decides which body is loaded."""
    sel, conf = panels
    first, second, approved = _two_approved(venv, sel)
    venv.research.conn.execute(
        "update validation_request set experiment_key = ? where request_id = ?", (_experiment_of(venv, first), second)
    )
    seen: list[int | None] = []
    with pytest.raises(ValidatorError, match="is not the approved spec") as refused:
        venv.run(_recording(conf, seen), LENIENT, approved=approved)
    assert f"request {second}" in str(refused.value)
    assert _untouched(venv) and seen == []


def test_a_spec_body_changed_while_the_run_judges_stops_before_that_request(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """The window stays open for hours: the body is loaded just before each request is judged, and it is THAT body
    whose hash is compared. Request 1 is judged; request 2, changed meanwhile, leaves no row and no holdout read."""
    sel, conf = panels
    first, second, approved = _two_approved(venv, sel)
    reads: list[int] = []

    def tampering(_s: StrategySpec, _role: HoldoutRole, _latency: int, _top_m: int | None) -> Panel:
        if not reads:  # during the first request's first holdout read
            venv.research.conn.execute(
                "update experiment set spec_json = ? where experiment_key = ?",
                (_spec(72).model_dump_json(), _experiment_of(venv, second)),
            )
        reads.append(len(reads))
        return conf

    with pytest.raises(ValidatorError, match="is not the approved spec") as refused:
        venv.run(tampering, LENIENT, approved=approved)
    assert f"request {second}" in str(refused.value)
    assert venv.status(first) == "judged" and venv.status(second) == "unregistered"
    rows = venv.vstore.conn.execute(
        "select count(*) from holdout_access_log l join submission s on s.submission_id = l.submission_id "
        "where s.request_id = ?",
        (second,),
    ).fetchone()
    assert int(rows[0]) == 0 and venv.vstore.budget(EPOCH) == (LENIENT.k, 1)


def test_unchanged_approved_requests_are_judged(venv: Env, panels: tuple[Panel, Panel]) -> None:
    sel, conf = panels
    first, second, approved = _two_approved(venv, sel)
    out = venv.run(_holdout(conf), LENIENT, approved=approved)
    assert [(rid, status) for rid, status, _p in out] == [(first, "judged"), (second, "judged")]


def test_a_mismatch_midway_carries_the_outcomes_of_the_requests_already_judged(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """P1a leftover: the run that stops at request 2 has judged request 1; the error names that outcome so the tool
    can still print its ack. A mismatch found before any judgment carries none."""
    sel, conf = panels
    first, second, approved = _two_approved(venv, sel)
    reads: list[int] = []

    def tampering(_s: StrategySpec, _role: HoldoutRole, _latency: int, _top_m: int | None) -> Panel:
        if not reads:
            venv.research.conn.execute(
                "update experiment set spec_json = ? where experiment_key = ?",
                (_spec(72).model_dump_json(), _experiment_of(venv, second)),
            )
        reads.append(len(reads))
        return conf

    with pytest.raises(ApprovalMismatch) as refused:
        venv.run(tampering, LENIENT, approved=approved)
    assert [(o.request_id, o.status) for o in refused.value.outcomes] == [(first, "judged")]
    with pytest.raises(ApprovalMismatch) as again:  # request 2 is still changed: now refused before any judgment
        venv.run(_holdout(conf), LENIENT)
    assert again.value.outcomes == ()


# ------------------------------------------------------------------ tradepath1: a passed verdict reaches the lifecycle
def test_a_judged_request_is_validated_in_the_lifecycle_only_when_it_passed(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    from quant_research.validator.lifecycle import LifecycleLedger

    sel, conf = panels
    rid = submit_candidate(venv.research, _s3_trial(venv, sel), rule=LENIENT, kind="cell", now_ns=1)
    ((_rid, status, passed),) = venv.run(_holdout(conf), LENIENT)
    assert status == "judged"
    spec_hash = str(
        venv.vstore.conn.execute("select spec_hash from submission where request_id = ?", (rid,)).fetchone()[0]
    )
    state = LifecycleLedger(venv.vstore.conn).state(spec_hash)
    assert state == ("Validated" if passed else None)  # a failed verdict leaves no lifecycle row (one bit)


def test_a_passed_verdict_survives_a_lifecycle_write_that_fails_and_the_next_run_fills_it(
    venv: Env, panels: tuple[Panel, Panel], monkeypatch: pytest.MonkeyPatch
) -> None:
    import quant_research.validator.process as process
    from quant_research.validator.lifecycle import LifecycleLedger, reconcile_passes
    from quant_research.validator.store import Submission

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("disk full")

    rh = LENIENT.hash()
    venv.vstore.ensure_budget(EPOCH, LENIENT.k, rule_hash=rh)
    sid = venv.vstore.register(Submission(77, "hp", rh, "k77", 0.1, ("d",), EPOCH))
    monkeypatch.setattr(process, "record_pass", broken)
    process.judge_and_record(venv.vstore, sid, True, {"rule_hash": rh}, request_id=77, spec_hash="hp")
    assert venv.vstore.ack(77) is True  # the verdict stands
    led = LifecycleLedger(venv.vstore.conn)
    assert led.state("hp") is None
    assert reconcile_passes(led) == ["hp"] and led.state("hp") == "Validated"


def test_process_pending_fills_a_passed_verdict_an_earlier_run_left_without_a_state(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    from quant_research.validator.lifecycle import LifecycleLedger
    from quant_research.validator.store import Submission

    sel, conf = panels
    rh = LENIENT.hash()
    venv.vstore.ensure_budget(EPOCH, LENIENT.k, rule_hash=rh)
    sid = venv.vstore.register(Submission(900, "old", rh, "k900", 0.1, ("d",), EPOCH))
    venv.vstore.judge(sid, True, {"rule_hash": rh})
    submit_candidate(venv.research, _s3_trial(venv, sel), rule=LENIENT, kind="cell", now_ns=1)
    venv.run(_holdout(conf), LENIENT)
    assert LifecycleLedger(venv.vstore.conn).state("old") == "Validated"
