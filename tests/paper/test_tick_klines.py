"""The paper tick on D0's klines (tradepath2b): waiting for the hourly job, a symbol whose bar never came, a bar
that traded nothing, a 4h strategy's own decision time, and the universe a passed request was judged on."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import polars as pl
import pytest

from quant_research.paper.feed import FeedWindow
from quant_research.paper.run import Strategy, approved_strategies, tick
from quant_research.strategy.spec import StrategySpec

from .test_feed_run import NOW, SYMBOLS, T0, H, M, _FrameFeed, _paper_setup  # pyright: ignore[reportPrivateUsage]

LATE = "CCCUSDT"


class _ShapedFeed(_FrameFeed):
    """`late`: that symbol's hour bars from this hour on have not arrived; `dead_from`: every symbol's bars from
    this hour on traded nothing."""

    late_from: int | None = None
    dead_from: int | None = None

    def klines(self, symbols: list[str], window: FeedWindow) -> pl.DataFrame:
        out = super().klines(symbols, window)
        if self.late_from is not None:
            out = out.filter(~((pl.col("symbol") == LATE) & (pl.col("event_ns") >= self.late_from)))
        if self.dead_from is not None:
            dead = pl.col("event_ns") >= self.dead_from
            out = out.with_columns(
                *[
                    pl.when(dead).then(0.0).otherwise(pl.col(c)).alias(c)
                    for c in ("volume", "quote_volume", "taker_buy_quote_volume")
                ]
            )
        return out


def _open_by_symbol(ledger: object) -> dict[str, float]:
    from quant_research.paper.ledger import PaperLedger

    assert isinstance(ledger, PaperLedger)
    out: dict[str, float] = {}
    for o in ledger.open_orders():
        out[o.symbol] = out.get(o.symbol, 0.0) + (o.qty if o.side == "buy" else -o.qty)
    return out


def test_the_tick_waits_for_the_hourly_job_then_treats_a_missing_bar_as_a_gap(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    body = strat.spec.model_dump(mode="json")
    body["universe"] = {"selector": "pit_top_liquidity", "n": 3, "rebalance": "1d"}
    body["entry"]["long"]["args"][1], body["entry"]["short"]["args"][1] = -0.01, 0.01  # nearly every row has a view
    strat = Strategy("h-all", StrategySpec.model_validate(body), "Paper")
    decision = T0 + 99 * H + M  # the bar 98h..99h, decided one minute after its end
    feed = _ShapedFeed(q)
    feed.late_from = T0 + 98 * H
    early = decision + 2 * M
    clock["t"], feed.visible_until = early, early
    out = tick(settings, cfg, ledger, policy, now_ns=early, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert out["waiting_bars"] == 1 and out["stale"] == [LATE]
    assert out["submitted"] == 0 and ledger.open_orders() == [] and "decisions" not in out
    late = decision + cfg.settle_ns
    clock["t"], feed.visible_until = late, late
    out = tick(settings, cfg, ledger, policy, now_ns=late, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert "waiting_bars" not in out and out["stale"] == [LATE]
    assert out["decisions"] == {"h-all": decision}
    orders = _open_by_symbol(ledger)
    assert orders and LATE not in orders  # the others are decided; the symbol without its bar gets no order
    ledger.close()


def test_without_the_gap_the_same_symbol_is_ordered(tmp_path: Path) -> None:
    """The control of the test above: `LATE not in orders` there is the gap's doing."""
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    body = strat.spec.model_dump(mode="json")
    body["universe"] = {"selector": "pit_top_liquidity", "n": 3, "rebalance": "1d"}
    body["entry"]["long"]["args"][1], body["entry"]["short"]["args"][1] = -0.01, 0.01
    strat = Strategy("h-all", StrategySpec.model_validate(body), "Paper")
    now = T0 + 99 * H + 3 * M
    clock["t"] = now
    feed = _ShapedFeed(q, visible_until=now)
    out = tick(settings, cfg, ledger, policy, now_ns=now, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert "waiting_bars" not in out and "stale" not in out  # every bar is in: decided 2 minutes after the decision
    assert LATE in _open_by_symbol(ledger)
    ledger.close()


def test_a_bar_that_traded_nothing_closes_the_position(tmp_path: Path) -> None:
    """ADR-087 in paper: a dead bar carries no target, so a held position gets its closing order."""
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    feed = _ShapedFeed(q, visible_until=NOW)
    tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert ledger.open_orders()
    clock["t"], feed.visible_until = NOW + 20 * M, NOW + 20 * M
    tick(settings, cfg, ledger, policy, now_ns=NOW + 20 * M, symbols=SYMBOLS, strategies=[strat], feed=feed)
    held = ledger.strategy_positions()
    assert held and ledger.open_orders() == []  # the precondition: filled positions, nothing open
    feed.dead_from = T0 + 99 * H  # the next hour's bars trade nothing
    nxt = T0 + 100 * H - 10 * S_NS  # the quotes end at 100h; the bar 99h..100h is not closed yet at this time
    clock["t"], feed.visible_until = nxt, nxt
    same = tick(settings, cfg, ledger, policy, now_ns=nxt, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert same["submitted"] == 0  # still the decision of the bar 98h..99h
    after = T0 + 100 * H + 3 * M
    clock["t"], feed.visible_until = after, after
    out = tick(settings, cfg, ledger, policy, now_ns=after, symbols=SYMBOLS, strategies=[strat], feed=feed)
    assert out["decisions"] == {strat.spec_hash: T0 + 100 * H + M}
    closing = _open_by_symbol(ledger)
    assert closing == pytest.approx({symbol: -qty for (_h, symbol), qty in held.items()})
    ledger.close()


S_NS = 10**9


def test_a_four_hour_strategy_is_decided_at_its_own_bar_end_and_once_per_bar(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    body = strat.spec.model_dump(mode="json")
    body["timeframe"] = "4h"
    body["features"]["z"]["window"] = 6
    body["entry"]["long"]["args"][1], body["entry"]["short"]["args"][1] = -0.01, 0.01
    body["sizing"]["vol_window"] = 6
    four = Strategy("h-4h", StrategySpec.model_validate(body), "Paper")
    feed = _ShapedFeed(q, visible_until=NOW)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[four], feed=feed)
    assert "unsupported" not in out
    assert out["decisions"] == {"h-4h": T0 + 96 * H + M}  # NOW = 99h30m: the newest closed 4h bar is 92h..96h
    assert int(str(out["submitted"])) >= 1
    first = {o.client_id for o in ledger.open_orders()}
    clock["t"], feed.visible_until = NOW + 20 * M, NOW + 20 * M
    tick(settings, cfg, ledger, policy, now_ns=NOW + 20 * M, symbols=SYMBOLS, strategies=[four], feed=feed)
    assert ledger.open_orders() == []
    # five minutes later, inside the same 4h bar: the same decision, the same client ids, nothing new
    clock["t"], feed.visible_until = NOW + 25 * M, NOW + 25 * M
    again = tick(settings, cfg, ledger, policy, now_ns=NOW + 25 * M, symbols=SYMBOLS, strategies=[four], feed=feed)
    assert again["decisions"] == {"h-4h": T0 + 96 * H + M}
    assert {o.client_id for o in ledger.open_orders()} <= first
    ledger.close()


def _approved(
    tmp_path: Path, *, kind: str | None, fold: str | None, request: bool = True, universe: str | None = "v3"
) -> Strategy:
    from quant_research.research.ledger import TrialLedger
    from quant_research.research.store import ResearchStore
    from quant_research.strategy.templates import templates
    from quant_research.validator.process import judge_and_record
    from quant_research.validator.store import Submission, ValidatorStore, rule_hash

    research = ResearchStore.open(tmp_path / "research.db")
    trials = TrialLedger(research, env_id="E", code_sha="x")
    spec = StrategySpec.model_validate(templates()["trend"].model_dump(mode="json"))
    # the universe the trial searched on, as `backtest/run.py` writes it (no key = v1)
    key = trials.register_experiment(
        "h1", spec.model_dump_json(), {"k": 1} | ({"universe": universe} if universe else {})
    )
    with trials.evaluate(key, "h1", "S3", fold=fold) as trial:
        trial.metrics = {"sr_daily": 0.1}
    if request:
        research.conn.execute(
            "insert into validation_request(request_id, trial_id, spec_hash, experiment_key, in_sample_sr, "
            "rule_hash, created_ns, kind) values (1, ?, 'h1', ?, 0.1, 'r', 1, ?)",
            (trial.trial_id, key, kind),
        )
        research.conn.commit()
    research.close()
    vstore = ValidatorStore.open(tmp_path / "validator.db")
    rh = rule_hash({"r": 1})
    vstore.ensure_budget(1, 5, rule_hash=rh)
    sid = vstore.register(Submission(1, "h1", rh, key, 0.1, ("d",), 1))
    judge_and_record(vstore, sid, True, {"rule_hash": rh}, request_id=1, spec_hash="h1")
    vstore.close()
    (out,) = approved_strategies(tmp_path / "validator.db", tmp_path / "research.db")
    return out


def test_a_top_30_cells_strategy_carries_its_universe(tmp_path: Path) -> None:
    st = _approved(tmp_path, kind="cell", fold="c9:trend@1h|top30|w1:3")
    assert (st.top_m, st.universe_problem) == (30, None)


def test_a_top_100_cell_and_a_precheck_trade_all_members(tmp_path: Path) -> None:
    a = _approved(tmp_path / "a", kind="cell", fold="c9:trend@1h|top100|w2:0")
    b = _approved(tmp_path / "b", kind="precheck", fold=None)
    assert (a.top_m, a.universe_problem) == (None, None) and (b.top_m, b.universe_problem) == (None, None)


@pytest.mark.parametrize(
    ("kind", "fold", "has_request"),
    [(None, "c9:trend@1h|top30|w1:3", True), ("cell", "not-a-fold", True), ("cell", None, True), (None, None, False)],
)
def test_a_pass_whose_judging_universe_is_unknown_is_refused_not_guessed(
    tmp_path: Path, kind: str | None, fold: str | None, has_request: bool
) -> None:
    from quant_research.paper.run import tradable

    st = _approved(tmp_path, kind=kind, fold=fold, request=has_request)
    assert st.top_m is None and st.universe_problem
    kept, refused = tradable([st], lookback_days=140)
    assert kept == [] and refused["h1"][0].startswith("universe:")


@pytest.mark.parametrize(("universe", "named"), [(None, "universe v1"), ("v2", "universe v2")])
def test_a_pass_searched_on_other_members_than_v3_is_refused_not_traded(
    tmp_path: Path, universe: str | None, named: str
) -> None:
    """univ3b (ADR-096 decision 7): the validator of before judged v1 / v2 candidates on v2 members; paper decides
    on v3's, so such a pass is reported in `unsupported` with its reason."""
    from quant_research.paper.run import tradable

    st = _approved(tmp_path, kind="cell", fold="c9:trend@1h|top30|w1:3", universe=universe)
    assert st.top_m is None and st.universe_problem is not None and named in st.universe_problem
    kept, refused = tradable([st], lookback_days=140)
    assert kept == [] and refused["h1"][0].startswith("universe:") and "v3" in refused["h1"][0]


@pytest.mark.parametrize(
    "config",
    [
        None,
        "",
        "{not json",
        "[1]",
        '{"k": 1}',
        '{"universe": "v3"}',
        '{"universe": "v2"}',
        '{"universe": 3}',
        "[" * 200_000,
        '{"universe": "' + "v" * 5_000 + '"}',
    ],
)
def test_the_request_universe_is_read_exactly_as_the_validator_reads_it(config: str | None) -> None:
    from quant_research.paper.support import PAPER_UNIVERSE, request_universe
    from quant_research.validator.process import VALIDATOR_UNIVERSE, searched_universe

    assert PAPER_UNIVERSE == VALIDATOR_UNIVERSE
    assert request_universe(config) == searched_universe(config)


def test_a_later_request_of_the_same_spec_does_not_stand_in_for_the_judged_one(tmp_path: Path) -> None:
    """Security audit of univ3b (L1): the universe is read from the request of the experiment the validator judged
    (`submission.experiment_key`), not from the newest request that happens to carry the spec hash."""
    st = _approved(tmp_path, kind="cell", fold="c9:trend@1h|top30|w1:3", universe="v2")
    assert st.universe_problem is not None and "universe v2" in st.universe_problem
    with sqlite3.connect(tmp_path / "research.db") as conn:
        trial, key = conn.execute("select trial_id, experiment_key from validation_request").fetchone()
        conn.execute(
            "insert into experiment(experiment_key, spec_hash, spec_json, config_json, created_ns) "
            "select 'later', spec_hash, spec_json, ?, 2 from experiment where experiment_key = ?",
            ('{"universe": "v3"}', key),
        )
        conn.execute(
            "insert into validation_request(request_id, trial_id, spec_hash, experiment_key, in_sample_sr, "
            "rule_hash, created_ns, kind) values (2, ?, 'h1', 'later', 0.1, 'r', 2, 'precheck')",
            (trial,),
        )
    (again,) = approved_strategies(tmp_path / "validator.db", tmp_path / "research.db")
    assert again.universe_problem is not None and "universe v2" in again.universe_problem


def test_approved_strategies_reads_a_research_db_without_the_kind_column(tmp_path: Path) -> None:
    """A research.db from before migration 0005 cannot say what a request was judged on: refused, not a crash."""
    st = _approved(tmp_path, kind="precheck", fold=None)
    assert st.universe_problem is None
    with sqlite3.connect(tmp_path / "research.db") as conn:
        conn.execute("alter table validation_request drop column kind")
    (again,) = approved_strategies(tmp_path / "validator.db", tmp_path / "research.db")
    assert again.universe_problem is not None and "kind" in again.universe_problem
