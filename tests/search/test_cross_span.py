"""ADR-085 C1 (powerplan P4a): `CampaignConfig.cross_span`. With "evaluation" the cross S3 runs on the OTHER window's
whole evaluation span (selection start to window end) instead of its confirmation split. Selection, the own S3, the
pooling by concatenation, the N (+2 per batch), the classification and what goes to the validator stay what they
were; the bar follows the pooled days. The default ("confirmation") is every campaign before."""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import replace
from pathlib import Path
from typing import cast

import numpy as np
import polars as pl
import pytest
from search_fixtures import DAYS, NAMES, T0, D, H, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements, slice_panel
from quant_research.backtest.panel_store import Window
from quant_research.backtest.run import unblob
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.search.bandit import BanditPrior, FamilyBandit
from quant_research.search.campaign import BatchSummary, CampaignState, Cell, candidate_trials, summary_from_json
from quant_research.search.campaign_runner import (
    CampaignConfig,
    CrossSpan,
    evaluation_span,
    missing_data,
    pooled_n,
    run_batch,
    run_campaign,
    split_window,
    summarize,
    with_cross,
)
from quant_research.search.multiplicity import expected_max_sr
from quant_research.search.optimizers import RandomSearcher
from quant_research.search.pipeline import SearchBudget, run_family_search
from quant_research.search.s1 import S1Config
from quant_research.strategy.space import space_of

CELL = Cell("momentum", "1h", 30, "w2")
OTHER = Cell("momentum", "1h", 30, "w1")
PRIOR = {"w1": 220, "w2": 219}
OWN_FIELDS = (
    "s1_scored",
    "s1_finite",
    "s2_done",
    "s2_exposed",
    "best_sr_net",
    "best_total_return",
    "best_cost_fraction",
    "best_gross_exposure",
    "s3_sr",
    "s3_threshold",
    "s3_trial_id",
)


def _config(span: CrossSpan = "confirmation") -> CampaignConfig:
    """Seed 4 on the walk: the momentum cell's best S2 and its own S3 are positive, so the cross step runs."""
    return CampaignConfig(
        seed=4, s1_count=8, top_k=2, promote_rate=0.0, s3_top=1, s3_random_rate=0.0, max_batches=1, cross_span=span
    )


@pytest.fixture(scope="module")
def walk() -> tuple[Panel, Panel, Panel]:
    """(selection, confirmation, evaluation span) of the 30-day 1h walk of the search fixtures: selection days
    7..20, confirmation 20..29, the span both together (days 7..29), each with 7 warm-up days."""
    cfg = PanelConfig(H)
    frame = assemble(decision_grid(T0, T0 + (DAYS * 24 - 2) * H, cfg), NAMES, walk_klines(NAMES, DAYS), cfg)
    full = Panel(frame, settlements(None, None), [("lake/rw.parquet", 1)], cfg)
    selection = slice_panel(full, T0 + 7 * D, T0 + 20 * D, warmup_ns=7 * D)
    confirmation = slice_panel(full, T0 + 20 * D + H, T0 + 29 * D, warmup_ns=7 * D)
    span = slice_panel(full, T0 + 7 * D, T0 + 29 * D, warmup_ns=7 * D)
    return selection, confirmation, span


@pytest.fixture
def second_env(tmp_path: Path) -> Generator[tuple[Catalog, TrialLedger]]:
    """Another catalog and ledger: the evaluation-span campaign beside the confirmation one, sharing no trial."""
    catalog = Catalog.open(tmp_path / "c2.db")
    bootstrap(catalog)
    store = ResearchStore.open(tmp_path / "r2.db")
    yield catalog, TrialLedger(store, env_id="ENV-T", code_sha="abc")
    store.close()
    catalog.close()


def _evaluations(ledger: TrialLedger) -> int:
    return int(ledger.store.conn.execute("select count(*) from trial where stage <> 'S0'").fetchone()[0])


def _pnl(ledger: TrialLedger, trial_id: int) -> np.ndarray:
    row = ledger.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (trial_id,)).fetchone()
    return unblob(bytes(row[0]))


def _one_batch(
    env: tuple[Catalog, TrialLedger],
    walk: tuple[Panel, Panel, Panel],
    span: CrossSpan,
    asked: list[tuple[str, str]],
    *,
    cross: bool = True,
) -> CampaignState:
    """One batch of the momentum cell through `run_campaign`; `asked` records which provider gave which window."""
    catalog, ledger = env
    selection, confirmation, whole = walk
    state = CampaignState.new("t", [CELL], max_pulls=1)

    def pair(cell: Cell) -> tuple[Panel, Panel]:
        asked.append(("pair", cell.window))
        return selection, confirmation

    def other_span(cell: Cell) -> Panel:
        asked.append(("span", cell.window))
        return whole

    run_campaign(
        state,
        FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
        ledger=ledger,
        catalog=catalog,
        panels=pair,
        cross_panels=other_span if cross else None,
        config=_config(span),
        gate=lambda: (True, ""),
        stop=lambda: False,
        persist=lambda _s, _b: None,
        prior_s3=PRIOR,
    )
    return state


def _summary(state: CampaignState) -> BatchSummary:
    assert len(state.history) == 1  # precondition: the one batch ran
    return summary_from_json(cast(dict[str, object], state.history[0]["summary"]))


# ---- the identity


def test_the_default_identity_is_what_it_was_before_the_cross_span() -> None:
    """Pinned (plan P4a, verification): a default config's identity on main `5f3e923`. c1 / c2 / c3 state files hold
    this shape, so a field that entered it would refuse their resume."""
    assert CampaignConfig().identity() == {
        "seed": 0,
        "s1_count": 60,
        "top_k": 5,
        "promote_rate": 0.05,
        "s3_top": 1,
        "s3_random_rate": 0.05,
        "min_exposure": 0.05,
    }


def test_cross_span_is_in_the_identity_only_when_set() -> None:
    assert CampaignConfig().cross_span == "confirmation"
    assert "cross_span" not in CampaignConfig().identity()
    assert "cross_span" not in CampaignConfig(cross_span="confirmation").identity()
    on = CampaignConfig(cross_span="evaluation").identity()
    assert on["cross_span"] == "evaluation"
    assert {k: v for k, v in on.items() if k != "cross_span"} == CampaignConfig().identity()
    with pytest.raises(ValueError, match="cross_span"):
        CampaignConfig(cross_span=cast(CrossSpan, "selection"))


# ---- the span


def _ns(value: object) -> int:
    if not isinstance(value, int):
        raise TypeError(f"expected an integer, got {value!r}")
    return value


def test_evaluation_span_runs_from_the_selection_start_to_the_window_end() -> None:
    """The span starts where the selection split starts being evaluated and ends where the confirmation split ends;
    its warm-up is the window's own first month(s), capped like every split's."""
    day = 86_400 * 10**9
    jan = 1_767_225_600 * 10**9  # 2026-01-01
    window = Window(jan, jan + (31 + 28 + 31 + 30 + 31) * day)  # Jan..May 2026
    decisions = jan + np.arange(0, (31 + 28 + 31 + 30 + 31) * 24) * 3_600 * 10**9 + 60 * 10**9
    frame = pl.DataFrame(
        {"decision_ns": decisions, "symbol": ["A"] * len(decisions), "complete": [True] * len(decisions)}
    )
    panel = Panel(frame, settlements(None, None), [], PanelConfig(3_600 * 10**9), evaluate_from_ns=jan + 31 * day)
    sel, conf = split_window(panel, window)
    span = evaluation_span(panel, window)
    feb = jan + 31 * day
    assert span.evaluate_from_ns == sel.evaluate_from_ns == feb  # the selection start (after the warm-up month)
    assert _ns(span.frame["decision_ns"].min()) == int(decisions[0])  # the whole first month is its warm-up
    assert _ns(span.frame["decision_ns"].max()) == _ns(conf.frame["decision_ns"].max())  # the window's last decision
    assert _ns(span.frame["decision_ns"].max()) < window.end_ns
    traded = set(span.frame.filter(pl.col("complete"))["decision_ns"].to_list())
    sel_traded = set(sel.frame.filter(pl.col("complete"))["decision_ns"].to_list())
    conf_traded = set(conf.frame.filter(pl.col("complete"))["decision_ns"].to_list())
    assert sel_traded and conf_traded and sel_traded | conf_traded <= traded
    assert min(traded) == min(sel_traded) >= feb and max(traded) == max(conf_traded)  # no order in the warm-up
    # what the span adds to the two splits is only the bar(s) between them (the selection ends one bar early)
    between = traded - sel_traded - conf_traded
    assert all(max(sel_traded) < t < min(conf_traded) for t in between)
    assert len(traded) == (window.end_ns - feb) // (3_600 * 10**9) - 1  # every hourly decision of Feb..May but the last
    # the warm-up is capped in bars, and its rows place no order
    short = evaluation_span(panel, window, max_warmup_bars=24)
    assert short.evaluate_from_ns == feb
    assert _ns(short.frame["decision_ns"].min()) >= feb - 24 * 3_600 * 10**9
    warm = short.frame.filter(pl.col("decision_ns") < feb)
    assert 0 < warm.height <= 24 and not warm["complete"].any()
    assert set(short.frame.filter(pl.col("complete"))["decision_ns"].to_list()) == traded


# ---- the cross step


def test_the_cross_s3_covers_the_other_windows_evaluation_span(
    env: tuple[Catalog, TrialLedger],
    second_env: tuple[Catalog, TrialLedger],
    walk: tuple[Panel, Panel, Panel],
) -> None:
    """The cross trial runs on the span the cross provider gives for the OTHER window, the pooled days grow by the
    span's extra days, and the bar is the same formula on those days."""
    _selection, confirmation, whole = walk
    asked_c: list[tuple[str, str]] = []
    asked_e: list[tuple[str, str]] = []
    conf = _summary(_one_batch(env, walk, "confirmation", asked_c))
    wide = _summary(_one_batch(second_env, walk, "evaluation", asked_e))
    assert conf.cross_trial_id is not None and wide.cross_trial_id is not None  # precondition: both crossed
    # the default never asks the cross provider; the evaluation span asks it for the other window, and the pair
    # provider only for the cell's own window
    assert asked_c == [("pair", "w2"), ("pair", "w1")]
    assert asked_e == [("pair", "w2"), ("span", "w1")]
    ledger = second_env[1]
    lo, hi = ledger.store.conn.execute(
        "select window_from_ns, window_to_ns from backtest_run where trial_id = ?", (wide.cross_trial_id,)
    ).fetchone()
    evaluated = whole.frame.filter(pl.col("decision_ns") >= (whole.evaluate_from_ns or 0))["decision_ns"]
    assert (lo, hi) == (_ns(evaluated.min()), _ns(evaluated.max()))  # the whole span, not its confirmation tail
    assert lo < _ns(confirmation.evaluate_from_ns)
    fold = ledger.store.conn.execute("select fold from trial where trial_id = ?", (wide.cross_trial_id,)).fetchone()[0]
    assert fold == f"t:{CELL.key}:0:x"  # still the one cross trial of the batch
    # pooling by concatenation, own first (the formula of `cross_confirm`, unchanged)
    assert wide.s3_trial_id is not None
    joined = np.concatenate([_pnl(ledger, wide.s3_trial_id), _pnl(ledger, wide.cross_trial_id)])
    assert wide.pooled_days is not None
    assert wide.pooled_days == len(joined)
    assert wide.pooled_sr == float(np.mean(joined) / np.std(joined, ddof=1))
    assert conf.pooled_days is not None and wide.pooled_days > conf.pooled_days
    span_days = len(_pnl(ledger, wide.cross_trial_id))
    conf_days = len(_pnl(env[1], conf.cross_trial_id))
    assert wide.pooled_days - conf.pooled_days == span_days - conf_days > 0
    # the bar: the same N, the variance of the days that were pooled
    n = pooled_n([], PRIOR)
    assert wide.pooled_threshold == expected_max_sr(n, 1.0 / wide.pooled_days)
    assert conf.pooled_threshold == expected_max_sr(n, 1.0 / conf.pooled_days)
    assert wide.pooled_threshold < conf.pooled_threshold  # more days: a lower best-of-N null SR


def test_n_is_still_two_per_batch_under_the_evaluation_span(
    env: tuple[Catalog, TrialLedger],
    second_env: tuple[Catalog, TrialLedger],
    walk: tuple[Panel, Panel, Panel],
) -> None:
    """The batch adds its own S3 and its one cross S3 to the pooled N under either span; the selection, the own S3
    and the trial a candidate sends to the validator are the same; a replay evaluates nothing again."""
    states = {
        "confirmation": _one_batch(env, walk, "confirmation", []),
        "evaluation": _one_batch(second_env, walk, "evaluation", []),
    }
    conf, wide = _summary(states["confirmation"]), _summary(states["evaluation"])
    assert wide.cross_sr is not None and conf.cross_sr is not None  # precondition: the cross S3 was judged
    for state in states.values():
        assert pooled_n(state.history, PRIOR) - pooled_n([], PRIOR) == 2
    assert [getattr(wide, f) for f in OWN_FIELDS] == [getattr(conf, f) for f in OWN_FIELDS]
    assert wide.s3_sr is not None and wide.best_sr_net is not None  # the own fields compared are real numbers
    ledger = second_env[1]
    stages = ledger.store.conn.execute("select stage, count(*) from trial where stage <> 'S0' group by stage")
    stages_c = env[1].store.conn.execute("select stage, count(*) from trial where stage <> 'S0' group by stage")
    assert dict(stages.fetchall()) == dict(stages_c.fetchall())  # one cross S3 either way, no extra evaluation
    for name, state in states.items():
        entry, summary = state.history[0], _summary(state)
        if entry["cause"] == "candidate":  # what `submit_campaign_candidates` sends: the own S3, never the cross
            assert candidate_trials(state.history) == [summary.s3_trial_id], name
        else:
            assert candidate_trials(state.history) == [], name
    assert states["evaluation"].history[0]["cause"] == "candidate"  # precondition of the branch above
    before = _evaluations(ledger)
    again = _summary(_one_batch(second_env, walk, "evaluation", []))  # the replay of the same batch
    assert _evaluations(ledger) == before and again == wide


def test_the_evaluation_span_without_a_cross_provider_is_refused(
    env: tuple[Catalog, TrialLedger],
    walk: tuple[Panel, Panel, Panel],
) -> None:
    """Refused at the start, before any batch: inside a batch the error would be recorded as the cell's and retire
    it. The default needs no cross provider."""
    catalog, ledger = env
    with pytest.raises(ValueError, match="cross_panels"):
        _one_batch(env, walk, "evaluation", [], cross=False)
    assert _evaluations(ledger) == 0
    state = CampaignState.new("t", [CELL])
    with pytest.raises(ValueError, match="cross_panels"):
        run_batch(
            state,
            CELL,
            ledger=ledger,
            catalog=catalog,
            panels=lambda _c: (walk[0], walk[1]),
            config=_config("evaluation"),
        )
    assert _evaluations(ledger) == 0 and state.history == []
    assert len(_one_batch(env, walk, "confirmation", [], cross=False).history) == 1


def test_a_cross_blocked_on_the_evaluation_span_is_recorded_as_cross_missing(
    env: tuple[Catalog, TrialLedger],
    panels: tuple[Panel, Panel],
    funded_panels: tuple[Panel, Panel],
    walk: tuple[Panel, Panel, Panel],
) -> None:
    """The missing-data check of the cross step reads the panel the cross runs on: the other window's confirmation
    split has the funding here, its evaluation span does not, and the batch records the structural no_cross."""
    catalog, ledger = env
    selection, confirmation = panels
    result = run_family_search(
        ledger,
        "momentum@1h",
        RandomSearcher(space_of("momentum@1h"), 5),
        selection=selection,
        confirmation=confirmation,
        catalog=catalog,
        config={"t": 1},
        s1=S1Config(horizon_bars=24),
        budget=SearchBudget(s1_count=12, top_k=3, promote_rate=0.0, s3_top=1),
        seed=5,
        fold="t:c:0",
    )
    summary = summarize(result, min_exposure=0.0)
    assert summary.s3_trial_id is not None  # precondition: an S3 ran
    carry = Cell("funding_carry", "1h", 30, "w2")
    other = Cell("funding_carry", "1h", 30, "w1")
    whole = walk[2]  # no funding on the span
    lacking = missing_data(other, whole)
    assert lacking and not missing_data(other, funded_panels[1])  # precondition: only the span lacks the data
    state = CampaignState.new("t", [carry])
    before = _evaluations(ledger)

    def cross(cross_panels: Callable[[Cell], Panel] | None) -> BatchSummary:
        return with_cross(
            summary,
            result,
            state,
            carry,
            ledger=ledger,
            catalog=catalog,
            panels=lambda _c: funded_panels,
            cross_panels=cross_panels,
            seed=5,
            fold="t:c:0",
            prior_s3={},
        )

    out = cross(lambda _c: whole)
    assert out == replace(summary, cross_missing=lacking)  # nothing else moved, no cross trial
    assert _evaluations(ledger) == before
    assert cross(None).cross_missing == ()  # the confirmation split of the same window has the data
