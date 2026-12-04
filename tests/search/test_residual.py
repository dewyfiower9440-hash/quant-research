"""ADR-057 (T1-3): residual SR. b_t = equal-weight daily return of that day's universe members, beta = cov(r, b) /
var(b) over the whole span, e = r - beta b, residual SR = mean(e) / std(e); var(b) = 0 gives the raw SR."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from typing import Literal, cast

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.panel import Panel
from quant_research.backtest.run import unblob
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.search.bandit import BanditPrior, FamilyBandit
from quant_research.search.campaign import BatchSummary, CampaignState, Cell
from quant_research.search.campaign_runner import CampaignConfig, raw_cause, residual_cause, summarize, with_cross
from quant_research.search.optimizers import RandomSearcher
from quant_research.search.pipeline import SearchBudget, SearchResult, run_family_search
from quant_research.search.residual import benchmark_daily, residual_series, sr_of
from quant_research.search.s1 import S1Config
from quant_research.strategy.space import space_of

DAY = 86_400 * 10**9
H = 3_600 * 10**9


def test_beta_is_estimated_over_the_span_and_the_residual_sr_is_that_of_what_is_left() -> None:
    rng = np.random.default_rng(1)
    b = rng.normal(0.0, 0.02, 400)
    own = rng.normal(0.001, 0.01, 400)
    r = 2.0 * b + own
    e, beta = residual_series(r, b)
    assert beta == pytest.approx(np.cov(r, b, ddof=1)[0, 1] / np.var(b, ddof=1))
    assert beta == pytest.approx(2.0, abs=0.1)
    assert np.allclose(e, r - beta * b)
    assert sr_of(e) == pytest.approx(float(np.mean(e)) / float(np.std(e, ddof=1)))


def test_a_flat_benchmark_leaves_the_raw_sr() -> None:
    r = np.array([0.01, -0.02, 0.015, 0.003])
    e, beta = residual_series(r, np.zeros(4))
    assert beta == 0.0 and np.array_equal(e, r)
    assert sr_of(e) == sr_of(r)


def test_a_strategy_that_is_the_market_has_no_residual_edge() -> None:
    rng = np.random.default_rng(2)
    b = rng.normal(0.002, 0.02, 300)  # a rising market: the raw SR of holding it is positive
    e, beta = residual_series(1.5 * b, b)
    assert sr_of(1.5 * b) is not None and (sr_of(1.5 * b) or 0) > 0
    assert beta == pytest.approx(1.5) and np.allclose(e, 0.0)
    assert sr_of(e) is None  # no variance left: undefined, not an edge


def test_sr_of_is_none_for_too_short_or_flat_series() -> None:
    assert sr_of(np.array([0.01])) is None and sr_of(np.zeros(5)) is None


def _frame() -> pl.DataFrame:
    # two days of hourly decisions (the last two of each day), three symbols, Z never a member
    rows: list[dict[str, object]] = []
    closes = {"A": [100.0, 100.0, 110.0, 110.0, 99.0, 99.0], "B": [50.0, 50.0, 50.0, 55.0, 55.0, 44.0]}
    closes["Z"] = [10.0, 10.0, 20.0, 20.0, 40.0, 40.0]
    times = [DAY - 2 * H, DAY - H, 2 * DAY - 2 * H, 2 * DAY - H, 3 * DAY - 2 * H, 3 * DAY - H]
    for sym, cs in closes.items():
        for t, c in zip(times, cs, strict=True):
            rows.append({"symbol": sym, "decision_ns": t, "close": c, "member": sym != "Z"})
    return pl.DataFrame(rows)


def test_the_benchmark_is_the_equal_weight_day_to_day_return_of_the_members() -> None:
    frame = _frame()
    decisions = np.array([2 * DAY - 2 * H, 2 * DAY - H, 3 * DAY - 2 * H, 3 * DAY - H], dtype=np.int64)
    b = benchmark_daily(frame, decisions, "member")
    # day 1: A 100 -> 110 (+10 %), B 50 -> 55 (+10 %); day 2: A 110 -> 99 (-10 %), B 55 -> 44 (-20 %); Z ignored
    assert b.shape == (2,)
    assert b[0] == pytest.approx(0.10) and b[1] == pytest.approx(-0.15)


def test_a_day_without_any_member_return_is_zero_and_later_rows_are_not_read() -> None:
    frame = _frame().filter(pl.col("symbol") == "Z")  # no member at all
    decisions = np.array([2 * DAY - H, 3 * DAY - H], dtype=np.int64)
    assert np.array_equal(benchmark_daily(frame, decisions, "member"), np.zeros(2))
    cut = np.array([2 * DAY - H], dtype=np.int64)  # evaluation ends on the first day: the second is not read
    assert benchmark_daily(_frame(), cut, "member").shape == (1,)
    assert math.isclose(float(benchmark_daily(_frame(), cut, "member")[0]), 0.10)


def _search(env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel], metric: str) -> SearchResult:
    catalog, ledger = env
    selection, confirmation = panels
    return run_family_search(
        ledger,
        "momentum@1h",
        RandomSearcher(space_of("momentum@1h"), 5),
        selection=selection,
        confirmation=confirmation,
        catalog=catalog,
        config={"t": 1},
        s1=S1Config(horizon_bars=24),
        budget=SearchBudget(s1_count=12, top_k=3, promote_rate=0.0, s3_top=1, sr_metric=metric),
        seed=5,
        fold="t:c:0",
        bandit=FamilyBandit(("momentum@1h",), BanditPrior(min_pulls=0.0)),  # the reward run too
    )


def test_the_residual_selection_picks_and_reports_by_the_residual_sr_and_keeps_the_raw_beside_it(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    selection, confirmation = panels
    result = _search(env, panels, "sr_residual_daily")
    done = [s.outcome for s in result.s2 if s.outcome.status == "done"]
    assert done  # precondition
    summary = summarize(result, min_exposure=0.0, sr_metric="sr_residual_daily")
    best = max(done, key=lambda o: (float(cast(float, o.metrics["sr_residual_daily"])), -o.trial_id))
    assert summary.best_sr_net == best.metrics["sr_residual_daily"]
    assert summary.best_sr_net_raw == best.metrics["sr_daily"]
    assert summary.s3_trial_id is not None
    s3 = next(o for o in result.s3 if o.trial_id == summary.s3_trial_id)
    assert s3.metrics["s2_trial_id"] == best.trial_id  # the S3 slot went to the residual best

    def finite(v: object) -> float | None:  # the summary keeps a finite SR or None (this fixture's S3 has none)
        return float(v) if isinstance(v, float) and math.isfinite(v) else None

    assert (summary.s3_sr, summary.s3_sr_raw) == (
        finite(s3.metrics["sr_residual_daily"]),
        finite(s3.metrics["sr_daily"]),
    )
    cell = Cell("momentum", "1h", 30, "w2")
    state = CampaignState.new("t", [cell])
    out = with_cross(
        summary,
        result,
        state,
        cell,
        ledger=ledger,
        catalog=catalog,
        panels=lambda _c: (confirmation, selection),
        seed=5,
        fold="t:c:0",
        prior_s3={"w1": 220, "w2": 219},
        selection_sr="residual",
    )
    assert out.cross_trial_id is not None  # precondition: the cross run was judged

    sql = {
        "resid_daily": "select resid_daily from backtest_run where trial_id = ?",
        "pnl_daily": "select pnl_daily from backtest_run where trial_id = ?",
    }

    def series(trial: int, column: str) -> np.ndarray:
        row = ledger.store.conn.execute(sql[column], (trial,)).fetchone()
        return unblob(bytes(row[0]))

    own, cross = summary.s3_trial_id, out.cross_trial_id
    assert out.pooled_sr == pytest.approx(
        sr_of(np.concatenate([series(own, "resid_daily"), series(cross, "resid_daily")]))
    )
    assert out.pooled_sr_raw == pytest.approx(
        sr_of(np.concatenate([series(own, "pnl_daily"), series(cross, "pnl_daily")]))
    )
    raw_cross = next(
        float(cast(float, json.loads(str(m))["sr_daily"]))
        for (m,) in ledger.store.conn.execute("select metrics_json from trial where trial_id = ?", (cross,))
    )
    assert out.cross_sr_raw == pytest.approx(raw_cross)


def test_raw_selection_leaves_the_summary_as_it_was(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    result = _search(env, panels, "sr_daily")
    summary = summarize(result, min_exposure=0.0)
    assert (summary.best_sr_net_raw, summary.s3_sr_raw, summary.cause_raw) == (None, None, None)


def test_the_selection_is_part_of_the_identity_only_when_residual() -> None:
    assert "selection_sr" not in CampaignConfig().identity()
    assert CampaignConfig(space_version=5, selection_sr="residual").identity()["selection_sr"] == "residual"
    with pytest.raises(ValueError, match="selection_sr"):
        CampaignConfig(selection_sr=cast(Literal["raw", "residual"], "excess"))


def _judged(**changes: float | int | None) -> BatchSummary:
    base = BatchSummary(10, 10, 5, 5, 0.05, 0.02, 0.01, 0.5, 0.04, (), s3_trial_id=7)
    return replace(base, **changes)


def test_the_raw_cause_of_a_batch_whose_cross_step_never_ran_is_not_measured() -> None:
    """Review of T1-3, finding 1: the cross step runs on the residual SRs; when they fail but the raw ones would
    have passed, the raw judgement was never measured, not below the bar."""
    skipped = _judged(best_sr_net=-0.02, s3_sr=0.01, best_sr_net_raw=0.05, s3_sr_raw=0.04)
    assert raw_cause(skipped, min_exposure=0.0) == "not_measured"
    # the raw SRs fail before the cross step: an ordinary cause
    weak = _judged(best_sr_net=-0.02, s3_sr=0.01, best_sr_net_raw=0.05, s3_sr_raw=-0.01)
    assert raw_cause(weak, min_exposure=0.0) == "unstable"
    judged = _judged(
        cross_trial_id=9,
        cross_sr_raw=0.03,
        pooled_sr_raw=0.5,
        pooled_threshold=0.1,
        best_sr_net_raw=0.05,
        s3_sr_raw=0.04,
    )
    assert raw_cause(judged, min_exposure=0.0) == "candidate"


def test_a_residual_loss_with_a_raw_gain_is_no_signal_not_cost_dominated() -> None:
    """Review of T1-3, finding 2: a long book in a rising market has a residual SR <= 0 and a positive raw total
    return; that is market exposure, not costs, so it is no_signal (cost_dominated would move it to a slower bar)."""
    exposure = _judged(best_sr_net=-0.01, best_total_return=0.10, best_cost_fraction=0.01, best_sr_net_raw=0.08)
    assert residual_cause(exposure, min_exposure=0.0) == "no_signal"
    costly = _judged(best_sr_net=-0.01, best_total_return=-0.02, best_cost_fraction=0.05, best_sr_net_raw=-0.01)
    assert residual_cause(costly, min_exposure=0.0) == "cost_dominated"  # raw also loses to costs


def test_the_bandit_reward_run_follows_the_selection_metric(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    """Review of T1-3, finding 3: under the residual selection the reward run is the residual best S2 and its
    reward is the residual SR, the same scale for model and search cells."""
    result = _search(env, panels, "sr_residual_daily")
    done = [s.outcome for s in result.s2 if s.outcome.status == "done"]
    best = max(done, key=lambda o: (float(cast(float, o.metrics["sr_residual_daily"])), -o.trial_id))
    assert result.validation is not None
    assert result.validation.metrics["s2_trial_id"] == best.trial_id
