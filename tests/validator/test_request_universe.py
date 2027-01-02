"""univ3b (ADR-096): the validator builds its holdout panels on ONE universe and a request does not name its own,
so the universe a request's trial was searched on is read from its experiment's config and a request searched on
another one stops the whole run before the budget row, any registration and any holdout read."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from pathlib import Path

import pytest

from quant_research.backtest.panel import Panel
from quant_research.backtest.run import RunConfig, run_backtest
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import build
from quant_research.validator.process import (
    EPOCH,
    VALIDATOR_UNIVERSE,
    HoldoutProvider,
    HoldoutRole,
    Request,
    UniverseMoved,
    approved_pairs,
    gate_requests,
    pending_requests,
    process_pending,
    request_universe_problem,
    searched_universe,
    submit_candidate,
    submit_problem,
)
from quant_research.validator.store import ValidatorError, open_readonly

from .test_process import LENIENT, Env


@pytest.fixture
def env(tmp_path: Path) -> Generator[Env]:
    e = Env(tmp_path)
    yield e
    e.close()


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ("{}", "v1"),  # `backtest/run.py` names no universe for v1: its keys must not move
        ('{"engine": "event"}', "v1"),
        ('{"universe": "v1"}', "v1"),
        ('{"universe": "v2"}', "v2"),
        ('{"engine": "event", "universe": "v3"}', "v3"),
        (None, None),  # no experiment row
        ("", None),
        ("{not json", None),
        ('["universe", "v3"]', None),
        ('"v3"', None),
        ('{"universe": 3}', None),
        ('{"universe": null}', None),
        ('{"universe": ["v3"]}', None),
        ("[" * 200_000, None),  # security audit: nested too deep is unreadable, not a RecursionError
        ('{"universe": "' + "v" * 5_000 + '"}', None),  # no rule has a long name: never echoed into a message
    ],
)
def test_searched_universe_reads_the_experiment_config_and_never_guesses(
    config: str | None, expected: str | None
) -> None:
    assert searched_universe(config) == expected


def _request(universe: str | None) -> Request:
    return Request(4, 7, "h", "k", 0.5, "r", False, "cell", "c3:momentum@1h|top100|w2:0", universe)


def test_a_request_searched_on_the_validator_s_universe_has_no_problem() -> None:
    assert request_universe_problem(_request("v3"), "v3") is None
    assert request_universe_problem(_request("v2"), "v2") is None


@pytest.mark.parametrize(
    ("universe", "found"),
    [("v1", "universe v1"), ("v2", "universe v2"), (None, "an unreadable experiment config")],
)
def test_a_request_searched_elsewhere_is_named_with_both_universes(universe: str | None, found: str) -> None:
    why = request_universe_problem(_request(universe), "v3")
    assert why == f"request 4 (trial 7) was searched on {found}, the validator judges on v3"


def test_a_request_built_without_a_universe_is_unknown_not_v1() -> None:
    """The field's default is None (unknown), so a Request built by older code is refused, never taken for v1."""
    req = Request(1, 7, "h", "k", 0.5, "r", False, "cell", "f")
    assert req.universe is None and request_universe_problem(req, "v1") is not None


def test_only_a_search_on_the_validator_s_universe_is_submitted() -> None:
    assert VALIDATOR_UNIVERSE == "v3" and submit_problem("v3") is None
    for other in ("v1", "v2"):
        why = submit_problem(other)
        assert why is not None and f"universe {other}" in why and "judges on v3" in why


# ---- the outbox: requests of real S3 trials on the synthetic market (its panels name no universe: v1)


def _spec(lookback: int) -> StrategySpec:
    body = build("momentum", {"lookback": lookback, "quantile": 0.6}, n=2).model_dump(mode="json")
    body["sizing"] = {**body["sizing"], "method": "equal"}
    return StrategySpec.model_validate(body)


def _submit(env: Env, panel: Panel, lookback: int, universe: str | None) -> int:
    """A pending request whose experiment config names `universe` (None: the config as the run wrote it)."""
    out = run_backtest(
        _spec(lookback),
        panel,
        env.catalog,
        env.ledger,
        RunConfig(engine="event"),
        stage="S3",
        fold=f"t:momentum@1h|top100|w2:{lookback}",
    )
    assert out.status == "done"
    request_id = submit_candidate(env.research, out.trial_id, rule=LENIENT, kind="cell", now_ns=lookback)
    if universe is not None:
        _name_universe(env, request_id, universe)
    return request_id


def _config(env: Env, request_id: int) -> dict[str, object]:
    row = env.research.conn.execute(
        "select e.config_json from validation_request v join experiment e on e.experiment_key = v.experiment_key "
        "where v.request_id = ?",
        (request_id,),
    ).fetchone()
    loaded: dict[str, object] = json.loads(str(row[0]))
    return loaded


def _write_config(env: Env, request_id: int, text: str) -> None:
    with env.research.conn:
        changed = env.research.conn.execute(
            "update experiment set config_json = ? where experiment_key = "
            "(select experiment_key from validation_request where request_id = ?)",
            (text, request_id),
        ).rowcount
    assert changed == 1


def _name_universe(env: Env, request_id: int, universe: object) -> None:
    """The run's own config with `universe` added, as `backtest/run.py` writes it for a registered rule."""
    _write_config(env, request_id, json.dumps(_config(env, request_id) | {"universe": universe}, sort_keys=True))


def _recording(panel: Panel, calls: list[HoldoutRole]) -> HoldoutProvider:
    def provider(_spec: StrategySpec, role: HoldoutRole, _latency: int, _top_m: int | None) -> Panel:
        calls.append(role)
        return panel

    return provider


def _pending(env: Env) -> list[Request]:
    ro = open_readonly(env.research_path)
    try:
        return pending_requests(ro, env.vstore)
    finally:
        ro.close()


def _run(env: Env, holdout: HoldoutProvider, *, universe: str | None) -> list[tuple[int, str]]:
    ro = open_readonly(env.research_path)
    try:
        out = process_pending(
            ro,
            store=env.vstore,
            ledger=env.vledger,
            catalog=env.catalog,
            holdout=holdout,
            rule=LENIENT,
            approved=approved_pairs(gate_requests(ro, env.vstore.conn)),
            universe=universe,
        )
    finally:
        ro.close()
    return [(o.request_id, o.status) for o in out]


def _counts(env: Env) -> dict[str, int]:
    row = env.vstore.conn.execute(
        "select (select count(*) from submission), (select count(*) from holdout_access_log), "
        "(select count(*) from query_budget), (select count(*) from verdict), (select count(*) from ack), "
        "(select count(*) from strategy_state), (select count(*) from strategy_transition)"
    ).fetchone()
    tables = ("submission", "holdout_access_log", "query_budget", "verdict", "ack", "state", "transition")
    return {t: int(n) for t, n in zip(tables, row, strict=True)}


def test_a_trial_on_the_synthetic_market_names_no_universe(env: Env, panels: tuple[Panel, Panel]) -> None:
    """The premise of this file's requests: a panel without a registered rule writes no `universe` key, which the
    validator reads as v1."""
    sel, _conf = panels
    request_id = _submit(env, sel, 24, None)
    assert "universe" not in _config(env, request_id)
    assert [r.universe for r in _pending(env)] == ["v1"]


def test_pending_requests_carry_the_universe_of_their_experiment(env: Env, panels: tuple[Panel, Panel]) -> None:
    sel, _conf = panels
    plain = _submit(env, sel, 24, None)
    second = _submit(env, sel, 48, "v2")
    third = _submit(env, sel, 72, "v3")
    broken = _submit(env, sel, 96, None)
    _write_config(env, broken, "{not json")
    numbered = _submit(env, sel, 120, None)
    _name_universe(env, numbered, 3)
    assert [(r.request_id, r.universe) for r in _pending(env)] == [
        (plain, "v1"),
        (second, "v2"),
        (third, "v3"),
        (broken, None),
        (numbered, None),
    ]


def test_a_request_whose_experiment_row_is_gone_has_no_universe(env: Env, panels: tuple[Panel, Panel]) -> None:
    """The experiment is left-joined: a request without its experiment row stays in the list (the run refuses it
    by name) instead of dropping out of the pending list."""
    sel, _conf = panels
    kept = _submit(env, sel, 24, "v3")
    orphan = _submit(env, sel, 48, "v3")
    conn = sqlite3.connect(env.research_path)  # a plain connection: no foreign keys enforced
    try:
        with conn:
            gone = conn.execute(
                "delete from experiment where experiment_key = "
                "(select experiment_key from validation_request where request_id = ?)",
                (orphan,),
            ).rowcount
    finally:
        conn.close()
    assert gone == 1
    assert [(r.request_id, r.universe) for r in _pending(env)] == [(kept, "v3"), (orphan, None)]


@pytest.mark.parametrize(
    ("other", "found"),
    [(None, "universe v1"), ("v2", "universe v2"), ("V3", "universe V3")],
    ids=["v1", "v2", "another spelling"],
)
def test_one_request_searched_on_another_universe_stops_the_whole_run_before_anything_is_written(
    env: Env, panels: tuple[Panel, Panel], other: str | None, found: str
) -> None:
    """Also the v3 requests before it in the queue are not judged: nothing is registered, budgeted or read."""
    sel, conf = panels
    _submit(env, sel, 24, "v3")
    odd = _submit(env, sel, 48, other)
    _submit(env, sel, 72, "v3")
    calls: list[HoldoutRole] = []
    with pytest.raises(ValidatorError) as refused:
        _run(env, _recording(conf, calls), universe="v3")
    assert f"request {odd} " in str(refused.value)
    assert f"was searched on {found}, the validator judges on v3" in str(refused.value)
    assert calls == []
    assert env.vstore.conn.execute("select count(*) from query_budget where epoch = ?", (EPOCH,)).fetchone()[0] == 0
    assert set(_counts(env).values()) == {0} and env.vstore.access_log() == []


def test_a_request_with_an_unreadable_config_stops_the_run(env: Env, panels: tuple[Panel, Panel]) -> None:
    sel, conf = panels
    _submit(env, sel, 24, "v3")
    broken = _submit(env, sel, 48, "v3")
    _write_config(env, broken, "[]")
    calls: list[HoldoutRole] = []
    with pytest.raises(ValidatorError, match=f"request {broken} .*an unreadable experiment config.*judges on v3"):
        _run(env, _recording(conf, calls), universe="v3")
    assert calls == [] and set(_counts(env).values()) == {0}


def test_the_refusal_leaves_an_existing_budget_and_its_submissions_as_they_were(
    env: Env, panels: tuple[Panel, Panel]
) -> None:
    """With a validator.db of an earlier run (one request judged, one query spent) the refusal changes no row."""
    sel, conf = panels
    first = _submit(env, sel, 24, "v3")
    calls: list[HoldoutRole] = []
    assert _run(env, _recording(conf, calls), universe="v3") == [(first, "judged")]
    budget = env.vstore.conn.execute("select * from query_budget order by epoch").fetchall()
    before, read = _counts(env), len(calls)
    assert budget and before["submission"] == 1 and read > 0
    odd = _submit(env, sel, 48, "v2")
    _submit(env, sel, 72, "v3")
    with pytest.raises(ValidatorError, match=f"request {odd} .*universe v2.*judges on v3"):
        _run(env, _recording(conf, calls), universe="v3")
    assert env.vstore.conn.execute("select * from query_budget order by epoch").fetchall() == budget
    assert _counts(env) == before and len(calls) == read


def test_a_queue_searched_on_the_validator_s_universe_is_judged(env: Env, panels: tuple[Panel, Panel]) -> None:
    sel, conf = panels
    first = _submit(env, sel, 24, "v3")
    second = _submit(env, sel, 48, "v3")
    calls: list[HoldoutRole] = []
    assert _run(env, _recording(conf, calls), universe="v3") == [(first, "judged"), (second, "judged")]
    assert "hist" in calls and _counts(env)["submission"] == 2 and _counts(env)["query_budget"] == 1


def test_the_check_compares_with_the_universe_the_caller_names(env: Env, panels: tuple[Panel, Panel]) -> None:
    """Not a constant: a caller that judges on v1 panels lets a v1 search through and refuses a v3 one."""
    sel, conf = panels
    plain = _submit(env, sel, 24, None)
    calls: list[HoldoutRole] = []
    assert _run(env, _recording(conf, calls), universe="v1") == [(plain, "judged")]
    newer = _submit(env, sel, 48, "v3")
    with pytest.raises(ValidatorError, match=f"request {newer} .*universe v3.*judges on v1"):
        _run(env, _recording(conf, calls), universe="v1")


def test_without_a_named_universe_nothing_is_compared(env: Env, panels: tuple[Panel, Panel]) -> None:
    """`universe=None` (said by a caller with its own panels; there is no default) judges a mixed queue
    as before univ3b, the request with an unreadable config included."""
    sel, conf = panels
    first = _submit(env, sel, 24, None)
    second = _submit(env, sel, 48, "v2")
    third = _submit(env, sel, 72, "v3")
    broken = _submit(env, sel, 96, None)
    _write_config(env, broken, "{not json")
    calls: list[HoldoutRole] = []
    expected = [(first, "judged"), (second, "judged"), (third, "judged"), (broken, "judged")]
    assert _run(env, _recording(conf, calls), universe=None) == expected and calls
    ro = open_readonly(env.research_path)
    try:
        assert pending_requests(ro, env.vstore) == []
    finally:
        ro.close()


def test_the_universe_must_be_named_by_every_caller() -> None:
    """Review of univ3b: a safety check must not default to "not checked". A caller that judges on its own panels
    says `universe=None` in so many words."""
    import inspect

    parameter = inspect.signature(process_pending).parameters["universe"]
    assert parameter.default is inspect.Parameter.empty and parameter.kind is inspect.Parameter.KEYWORD_ONLY


def test_rows_that_moved_during_the_run_stop_it_and_are_not_one_request_s_error(
    env: Env, panels: tuple[Panel, Panel]
) -> None:
    """Re-review of univ3b (M2), through the REAL `process_pending`: the holdout provider finds the v3 rows changed
    and raises `UniverseMoved`. That is no request's failure: the run stops there (the tool prints it, exit 3), the
    request it stopped at is registered without a verdict, no query is spent on it and the later one is untouched."""
    sel, conf = panels
    first = _submit(env, sel, 24, "v3")
    calls: list[HoldoutRole] = []
    assert _run(env, _recording(conf, calls), universe="v3") == [(first, "judged")]
    used = env.vstore.budget(EPOCH)
    second = _submit(env, sel, 48, "v3")
    third = _submit(env, sel, 72, "v3")

    def moved(_spec: StrategySpec, _role: HoldoutRole, _latency: int, _top_m: int | None) -> Panel:
        raise UniverseMoved("the v3 rows changed during the run: why")

    with pytest.raises(UniverseMoved, match="changed during the run") as stop:
        _run(env, moved, universe="v3")
    assert isinstance(stop.value, ValidatorError) and stop.value.outcomes == ()
    assert env.vstore.budget(EPOCH) == used
    rows = env.vstore.conn.execute("select request_id, status from submission order by request_id").fetchall()
    assert [(int(r), str(s)) for r, s in rows] == [(first, "judged"), (second, "registered")]  # `third`: not reached
    assert int(env.vstore.conn.execute("select count(*) from verdict").fetchone()[0]) == 1
    assert third not in [int(r) for r, _ in rows]
