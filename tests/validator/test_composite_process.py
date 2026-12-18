"""ADR-073 (t5impl): a combination goes to the validator through the one existing path (S3 trial -> outbox ->
process), and the validator's re-run of the stored spec gives the same daily returns as research's run of it."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import numpy as np
import pytest

from quant_research.backtest.panel import Panel
from quant_research.backtest.run import RunConfig, run_backtest, unblob
from quant_research.research.store import ResearchStore
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.ops import METRICS
from quant_research.strategy.spec import Combiner, StrategySpec, combination
from quant_research.strategy.templates import build
from quant_research.validator.null_pipeline import validator_run_config
from quant_research.validator.process import EPOCH, HoldoutProvider, HoldoutRole, submit_candidate
from quant_research.validator.store import ValidatorError
from quant_research.validator.verdict import DecisionRule

from .test_process import Env

LENIENT = DecisionRule(min_active_days=1, min_entries=1, min_mean_exposure=0.0, min_holdout_days=5)
INV_VOL = Combiner(kind="inv_vol", lookback_days=3)


@pytest.fixture
def venv(tmp_path: Path) -> Generator[Env]:
    e = Env(tmp_path)
    yield e
    e.close()


def ingredient(lookback: int, **changes: object) -> StrategySpec:
    body = build("momentum", {"lookback": lookback, "quantile": 0.6}, n=2).model_dump(mode="json")
    body["sizing"] = {**body["sizing"], "method": "equal"}
    return StrategySpec.model_validate(body | changes)


def combo() -> StrategySpec:
    return combination((ingredient(24), ingredient(48)), INV_VOL)


def fold_pnl(store: ResearchStore, fold: str) -> np.ndarray:
    row = store.conn.execute(
        "select r.pnl_daily from backtest_run r join trial t on t.trial_id = r.trial_id where t.fold = ?", (fold,)
    ).fetchone()
    assert row is not None
    return unblob(bytes(row[0]))


def provider(panel: Panel, seen: list[StrategySpec]) -> HoldoutProvider:
    def give(spec: StrategySpec, _role: HoldoutRole, _latency: int, _top_m: int | None) -> Panel:
        seen.append(spec)
        return panel

    return give


def test_the_validator_re_runs_the_stored_combination_and_gets_the_same_daily_returns(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    sel, conf = panels
    own = run_backtest(combo(), sel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="S3", fold="t5")
    assert own.status == "done"
    rid = submit_candidate(venv.research, own.trial_id, rule=LENIENT, kind="precheck", now_ns=1)
    # what research would get for this spec on the holdout panel, with the validator's configuration
    expected = run_backtest(
        combo(), conf, venv.catalog, venv.ledger, validator_run_config(0, None), stage="reference", fold="expected"
    )
    seen: list[StrategySpec] = []
    ((got_rid, status, passed),) = venv.run(provider(conf, seen), LENIENT)
    assert (got_rid, status) == (rid, "judged") and isinstance(passed, bool)
    assert {spec_hash(s) for s in seen} == {spec_hash(combo())}  # the spec the validator ran is the combination
    assert np.array_equal(fold_pnl(venv.vresearch, "holdout"), fold_pnl(venv.research, "expected"))
    assert expected.status == "done"
    assert venv.vstore.budget(EPOCH) == (LENIENT.k, 1)  # one combination, one query


def test_the_validator_re_runs_a_fixed_weight_combination_with_its_weights(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """Powerplan P4a (ADR-085 A2): a combination under `Combiner(kind="fixed")` goes through the same outbox path
    (ADR-073 decision 5), and the validator's holdout run of the stored spec uses the registered weights: it equals
    research's run of that spec on the holdout panel and differs from the equal-weight combination's."""
    sel, conf = panels
    fixed = combination((ingredient(24), ingredient(48)), Combiner(kind="fixed", weights=(0.8, 0.2)))
    own = run_backtest(fixed, sel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="S3", fold="a2")
    assert own.status == "done"
    rid = submit_candidate(venv.research, own.trial_id, rule=LENIENT, kind="precheck", now_ns=1)
    cfg = validator_run_config(0, None)
    expected = run_backtest(fixed, conf, venv.catalog, venv.ledger, cfg, stage="reference", fold="expected")
    equal = run_backtest(
        combination((ingredient(24), ingredient(48)), Combiner(kind="equal")),
        conf,
        venv.catalog,
        venv.ledger,
        cfg,
        stage="reference",
        fold="equal",
    )
    assert expected.status == "done" and equal.status == "done"
    seen: list[StrategySpec] = []
    ((got_rid, status, passed),) = venv.run(provider(conf, seen), LENIENT)
    assert (got_rid, status) == (rid, "judged") and isinstance(passed, bool)
    assert {spec_hash(s) for s in seen} == {spec_hash(fixed)}
    assert all(s.combiner is not None and s.combiner.weights == (0.8, 0.2) for s in seen)
    holdout = fold_pnl(venv.vresearch, "holdout")
    assert np.array_equal(holdout, fold_pnl(venv.research, "expected"))
    assert not np.allclose(holdout, fold_pnl(venv.research, "equal"))  # precondition: the weights are felt
    assert venv.vstore.budget(EPOCH) == (LENIENT.k, 1)  # one bundle, one query
    # the other weights are another spec for the one-query-per-spec rule; the same pairs listed the other way are not
    cfg3 = RunConfig(engine="event")
    same = run_backtest(
        combination((ingredient(48), ingredient(24)), Combiner(kind="fixed", weights=(0.2, 0.8))),
        sel,
        venv.catalog,
        venv.ledger,
        cfg3,
        stage="S3",
        fold="b",
    )
    with pytest.raises(ValidatorError, match="spec"):
        submit_candidate(venv.research, same.trial_id, rule=LENIENT, kind="precheck", now_ns=2)
    other = run_backtest(
        combination((ingredient(24), ingredient(48)), Combiner(kind="fixed", weights=(0.6, 0.4))),
        sel,
        venv.catalog,
        venv.ledger,
        cfg3,
        stage="S3",
        fold="c",
    )
    assert submit_candidate(venv.research, other.trial_id, rule=LENIENT, kind="precheck", now_ns=3) > 0


def test_every_validator_run_of_a_combination_is_one_trial_in_the_validators_ledger(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    sel, conf = panels
    own = run_backtest(combo(), sel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="S3", fold="t5")
    submit_candidate(venv.research, own.trial_id, rule=LENIENT, kind="precheck", now_ns=1)
    venv.run(provider(conf, []), LENIENT)
    folds = [str(r[0]) for r in venv.vresearch.conn.execute("select fold from trial order by trial_id")]
    assert folds.count("holdout") == 1
    assert len(folds) == len(set(folds))  # base, cost and lag stresses (and forward): one trial each
    hashes = {str(r[0]) for r in venv.vresearch.conn.execute("select spec_hash from trial")}
    assert hashes == {spec_hash(combo())}  # no ingredient is evaluated as a trial of its own


def test_an_ingredient_evaluation_cannot_be_submitted(venv: Env, panels: tuple[Panel, Panel]) -> None:
    """ADR-073 decision 2(e): an ingredient is never queried on its own. The pre-check stores ingredient runs as
    `reference` trials, and the outbox takes S3 trials only."""
    sel, _ = panels
    out = run_backtest(
        ingredient(24), sel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="reference", fold="i"
    )
    assert out.status == "done"
    with pytest.raises(ValidatorError, match="S3"):
        submit_candidate(venv.research, out.trial_id, rule=LENIENT, kind="precheck", now_ns=1)


def test_a_changed_ingredient_or_combiner_is_another_spec_for_the_one_query_per_spec_rule(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    sel, _ = panels
    cfg = RunConfig(engine="event")
    first = run_backtest(combo(), sel, venv.catalog, venv.ledger, cfg, stage="S3", fold="a")
    submit_candidate(venv.research, first.trial_id, rule=LENIENT, kind="precheck", now_ns=1)
    same = run_backtest(
        combination((ingredient(48), ingredient(24)), INV_VOL),
        sel,
        venv.catalog,
        venv.ledger,
        cfg,
        stage="S3",
        fold="b",
    )
    with pytest.raises(ValidatorError, match="spec"):  # the same ingredients in another order: the same spec
        submit_candidate(venv.research, same.trial_id, rule=LENIENT, kind="precheck", now_ns=2)
    other = run_backtest(
        combination((ingredient(24), ingredient(72)), INV_VOL),
        sel,
        venv.catalog,
        venv.ledger,
        cfg,
        stage="S3",
        fold="c",
    )
    assert submit_candidate(venv.research, other.trial_id, rule=LENIENT, kind="precheck", now_ns=3) > 0


def test_the_access_log_names_the_datasets_of_every_ingredients_panel(venv: Env, panels: tuple[Panel, Panel]) -> None:
    sel, conf = panels
    positioning = ingredient(48, family="oi_positioning")  # its family's panel reads metrics_5m
    spec = combination((ingredient(24), positioning), Combiner(kind="equal"))
    own = run_backtest(spec, sel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="S3", fold="t5")
    assert own.status == "done"
    submit_candidate(venv.research, own.trial_id, rule=LENIENT, kind="precheck", now_ns=1)
    venv.run(provider(conf, []), LENIENT)
    logged = {r.dataset_id for r in venv.vstore.access_log()}
    assert METRICS in logged and "binance.um.bulk.funding" in logged
    assert venv.vstore.verify_chain()[0]


def test_the_approved_hash_of_a_combination_is_the_canonical_hash_of_its_stored_spec(
    venv: Env, panels: tuple[Panel, Panel]
) -> None:
    """N-1 (P1a): the gate binds trial.spec_hash and the judging compares it with the canonical hash of the body it
    loads; for a combination (family t5, a precheck request) the two are the same value after the JSON round trip."""
    from quant_research.validator.process import approved_pairs, gate_requests
    from quant_research.validator.store import open_readonly

    sel, conf = panels
    own = run_backtest(combo(), sel, venv.catalog, venv.ledger, RunConfig(engine="event"), stage="S3", fold="t5")
    rid = submit_candidate(venv.research, own.trial_id, rule=LENIENT, kind="precheck", now_ns=1)
    ro = open_readonly(venv.research_path)
    try:
        approved = approved_pairs(gate_requests(ro, venv.vstore.conn))
    finally:
        ro.close()
    body = venv.research.conn.execute(
        "select e.spec_json from validation_request v join experiment e on e.experiment_key = v.experiment_key "
        "where v.request_id = ?",
        (rid,),
    ).fetchone()
    stored = StrategySpec.model_validate_json(str(body[0]))
    assert stored.family == "t5" and approved == [(rid, spec_hash(stored))] and spec_hash(stored) == spec_hash(combo())
    ((got, status, _passed),) = venv.run(provider(conf, []), LENIENT, approved=approved)
    assert (got, status) == (rid, "judged")
