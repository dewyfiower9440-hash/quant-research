"""ADR-085 A2 (powerplan P4a): pre-fixed bundles (`search/prefixed.py`) and their campaign cell `a2.<id>`: one
bundle is one test, one cell in its one window. Its one spec runs as the own S3 and, when that is positive and
exposed, as the cross S3 of one batch (N grows by at most 2, counted like a funnel batch), then the cell retires
and nothing is queued. No eligibility step, no correlation gate, no choice among combiners, no reward run.
Nothing is registered."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import cast, get_args

import numpy as np
import pytest
from search_fixtures import NAMES, T0, D, funded_pair, funding_frame, premium_frame, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements, slice_panel
from quant_research.backtest.run import unblob
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.search import precheck, prefixed
from quant_research.search.bandit import BanditPrior, FamilyBandit
from quant_research.search.campaign import (
    BatchSummary,
    CampaignState,
    CauseCode,
    Cell,
    candidate_trials,
    classify,
    is_prefixed,
    prefixed_candidate_trials,
    summary_from_json,
    transitions,
)
from quant_research.search.campaign_runner import (
    CampaignConfig,
    CrossSpan,
    SelectionSR,
    area_of,
    pooled_n,
    raw_cause,
    run_batch,
    run_campaign,
)
from quant_research.search.multiplicity import expected_max_sr
from quant_research.search.prefixed import (
    MAX_BUNDLES,
    REGISTERED_BUNDLES,
    PrefixedBundle,
    bundle_cells,
    bundle_id_of,
    bundle_problems,
    bundle_spec,
    bundles_of,
    check_registry,
    family_of,
    registered,
    source_problem,
)
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.s0 import check
from quant_research.strategy.space import Point, build_point, signal_grid, space_of
from quant_research.strategy.spec import Combiner, StrategySpec

STRUCT: dict[str, str | int] = {
    "band": 500,
    "rebalance": 72,
    "side": "long_short",
    "sizing": "vol_target:96",
    "smooth": 6,
    "time_stop": 0,
    "universe_n": 10,
}
FIXED = Combiner(kind="fixed", weights=(0.6, 0.4))
PRIOR = {"w1": 220, "w2": 219}


def _point(space: str, params: dict[str, float]) -> StrategySpec:
    s = space_of(space)
    return build_point(s, Point.of(s.family, params, STRUCT))


def _price() -> StrategySpec:
    return _point("momentum@1h", {"lookback": 72.0, "quantile": 0.7})


def _derivatives() -> StrategySpec:
    return _point("premium_basis@1h", {"quantile": 0.7, "window": 16.0})


DOC = "docs/plans/2026-12-04-autonomous-quant-research-v3.1.md:1 (a test's stand-in line)"


def _bundle(
    bundle_id: str = "pm",
    *,
    components: tuple[StrategySpec, ...] | None = None,
    sources: tuple[str, ...] = ("price", "derivatives"),
    combiner: Combiner = FIXED,
    timeframe: str = "1h",
    top_m: int = 30,
    window: str = "w2",
    source_doc: str = DOC,
) -> PrefixedBundle:
    return PrefixedBundle(
        id=bundle_id,
        components=(_price(), _derivatives()) if components is None else components,
        sources=cast(tuple[prefixed.Source, ...], sources),  # a wrong name must reach the check
        combiner=combiner,
        timeframe=timeframe,
        top_m=top_m,
        window=window,
        source_doc=source_doc,
    )


# ---- the bundle and the registry


def test_a_bundle_needs_different_sources_and_a_source_line() -> None:
    ok = _bundle()
    assert bundle_problems(ok) == []
    assert check(bundle_spec(ok)) == [] and bundle_spec(ok).family == "t5"
    assert bundle_spec(ok).components == ok.components and bundle_spec(ok).combiner == FIXED
    assert any("another information source" in p for p in bundle_problems(_bundle(sources=("price", "price"))))
    assert any("source_doc" in p for p in bundle_problems(_bundle(source_doc="  ")))
    assert any("two or more" in p for p in bundle_problems(_bundle(components=(_price(),), sources=("price",))))
    assert any("one per ingredient" in p for p in bundle_problems(_bundle(sources=("price",))))
    assert any("unknown" in p for p in bundle_problems(_bundle(sources=("price", "sentiment"))))
    # the stated source must be one the spec can show (the pre-check's rules)
    assert any("source price, but" in p for p in bundle_problems(_bundle(sources=("derivatives", "price"))))
    assert any("reads prices only" in p for p in bundle_problems(_bundle(sources=("derivatives", "flow"))))
    assert any("no flow column" in p for p in bundle_problems(_bundle(sources=("flow", "derivatives"))))
    # the weights are fixed before any result: no fitted rule, and S0's weight rules hold
    ruled = Combiner(kind="inv_vol", lookback_days=30)
    assert any("fixed before any result" in p for p in bundle_problems(_bundle(combiner=ruled)))
    assert bundle_problems(_bundle(combiner=Combiner(kind="equal"))) == []
    assert any("sum to 1" in p for p in bundle_problems(_bundle(combiner=Combiner(kind="fixed", weights=(0.6, 0.3)))))
    three = Combiner(kind="fixed", weights=(0.5, 0.3, 0.2))
    assert any("one weight per" in p for p in bundle_problems(_bundle(combiner=three)))
    # the cell the bundle runs in
    assert any("timeframe" in p for p in bundle_problems(_bundle(timeframe="4h")))  # the ingredients are 1h
    assert any("timeframe must be" in p for p in bundle_problems(_bundle(timeframe="5m")))
    assert any("top_m" in p for p in bundle_problems(_bundle(top_m=50)))
    assert any("window must be" in p for p in bundle_problems(_bundle(window="w3")))
    assert any("window must be" in p for p in bundle_problems(_bundle(window="")))
    assert bundle_problems(_bundle(window="w1")) == []
    assert any("id" in p for p in bundle_problems(_bundle("Bad.Id")))


def test_the_source_rules_and_names_are_the_pre_check_s() -> None:
    """`search/prefixed.py` cannot import the pre-check (an import cycle through `campaign_runner`): its copies of
    the ADR-073 sources, the column sets and the three source rules are held to the originals here."""
    assert get_args(precheck.Source) == get_args(prefixed.Source) == prefixed.SOURCES
    assert prefixed.BASE_DATASETS == precheck.BASE_DATASETS
    assert prefixed.PRICE_COLUMNS == precheck.PRICE_COLUMNS
    assert prefixed.FLOW_COLUMNS == precheck.FLOW_COLUMNS
    assert prefixed.BUNDLE_ID.pattern == r"^[a-z0-9][a-z0-9_-]{0,31}$"
    flow = build_point(space_of("taker_share@1d/v5"), signal_grid(space_of("taker_share@1d/v5"))[0])
    for spec in (_price(), _derivatives(), flow):
        assert prefixed.data_columns(spec) == precheck.data_columns(spec)
    # the rule itself, against the pre-check's private original: every source on a spec of every kind
    original = cast(Callable[[precheck.Ingredient, StrategySpec], str | None], vars(precheck)["_source_problem"])
    funding = _point("funding_carry@1h", {"quantile": 0.7, "window": 32.0})
    answers: set[str | None] = set()
    for spec in (_price(), _derivatives(), funding, flow):
        for source in prefixed.SOURCES:
            entry = precheck.Ingredient(id="x", source=source, space="momentum@1h", params={})
            assert source_problem(source, spec) == original(entry, spec), (source, spec.family)
            answers.add(source_problem(source, spec))
    assert None in answers and len(answers) >= 4  # precondition: acceptances and each of the three refusals occurred
    refused = [s for s in prefixed.SOURCES if source_problem(s, _price()) is not None]
    assert refused == ["derivatives", "flow"]  # the other sources are what the bundle states


def test_more_than_two_registered_bundles_are_refused() -> None:
    assert MAX_BUNDLES == 2
    check_registry(())
    check_registry((_bundle("a"), _bundle("b")))
    with pytest.raises(ValueError, match="at most 2"):
        check_registry((_bundle("a"), _bundle("b"), _bundle("c")))
    with pytest.raises(ValueError, match="ids must differ"):
        check_registry((_bundle("a"), _bundle("a")))
    with pytest.raises(ValueError, match=r"pre-fixed bundle 'a'.*source_doc"):
        check_registry((_bundle("a", source_doc=""),))


def test_no_bundle_is_registered() -> None:
    """Powerplan P4a registers nothing: the bundles of v6 are the user's registration."""
    assert REGISTERED_BUNDLES == ()
    with pytest.raises(ValueError, match="not registered"):
        registered("pm")
    assert registered("pm", [_bundle("pm")]) == _bundle("pm")  # a registry handed over (tests, a dry run)
    assert bundles_of((), None) == {}


def test_a_bundle_is_one_cell_of_its_own_family() -> None:
    """The cell key format is unchanged: `a2.<id>` is a family name like any other, parsed back as it was written.
    One bundle = one test: one cell, in the bundle's window, and no cause moves it anywhere."""
    cells = bundle_cells(_bundle("pm"))
    assert [c.key for c in cells] == ["a2.pm@1h|top30|w2"]
    assert [c.key for c in bundle_cells(_bundle("pm", window="w1"))] == [OTHER.key]
    assert [Cell.parse(c.key) for c in cells] == cells
    assert family_of("pm") == "a2.pm" and bundle_id_of("a2.pm") == "pm"
    assert is_prefixed("a2.pm") and not is_prefixed("momentum") and not is_prefixed("combo")
    with pytest.raises(ValueError, match="not the cell family"):
        bundle_id_of("momentum")
    assert area_of(cells[0]) == "a2.pm"  # its own closing area
    # timeframe, top-M and window are the bundle's definition: there is no transition target at all
    for cause in get_args(CauseCode):
        assert transitions(cells[0], cause) == [], cause
    plain = Cell("momentum", "1h", 30, "w2")
    assert transitions(plain, "sparse") == [Cell("momentum", "1h", 100, "w2")]  # every other cell as before
    assert transitions(plain, "cost_dominated") == [Cell("momentum", "4h", 30, "w2")]
    assert transitions(plain, "below_bar") == [Cell("momentum", "1h", 30, "w1")]
    state = CampaignState.new("t", cells)
    assert state.all_cells() == cells


def test_a_bundle_runs_in_its_one_window_only(
    env: tuple[Catalog, TrialLedger],
    panels: tuple[Panel, Panel],
    funded: tuple[Panel, Panel],
) -> None:
    """A below_bar (or unstable) batch of a bundle queues no other cell, and the bundle's family in the other
    window is no cell of the campaign: refused before any trial."""
    catalog, ledger = env
    bundle = _bundle("pm")
    cell = _own(bundle)

    def campaign(cells: list[Cell]) -> CampaignState:
        state = CampaignState.new("t", cells)
        run_campaign(
            state,
            FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
            ledger=ledger,
            catalog=catalog,
            # the other window has no premium bars: no cross run, so the batch is below_bar
            panels=lambda c: funded if c.window == cell.window else panels,
            config=_config("pm"),
            gate=lambda: (True, ""),
            stop=lambda: False,
            persist=lambda _s, _b: None,
            prior_s3=PRIOR,
            bundles=[bundle],
        )
        return state

    state = campaign([cell])
    assert [(h["cell"], h["cause"]) for h in state.history] == [(cell.key, "below_bar")]
    assert state.queue == [] and state.eligible() == [] and state.retired == [cell.key]
    for cause in ("below_bar", "unstable"):
        fresh = CampaignState.new("t", [cell])
        fresh.record(cell, cause, BatchSummary(0, 0, 0, 0, None, None, None, 0.2, -0.01, (), prefixed=True), reward=0.0)
        assert fresh.queue == [] and fresh.all_cells() == [cell], cause
    before = len(_trials(ledger))
    with pytest.raises(ValueError, match="bundle pm is registered on 1h top30 w2"):
        campaign([OTHER])
    with pytest.raises(ValueError, match="bundle pm is registered on 1h top30 w2"):
        campaign([cell, OTHER])
    with pytest.raises(ValueError, match="bundle pm is registered on 1h top30 w2"):
        run_batch(
            CampaignState.new("t", [OTHER]),
            OTHER,
            ledger=ledger,
            catalog=catalog,
            panels=lambda _c: funded,
            config=_config("pm"),
            bundles=[bundle],
        )
    assert len(_trials(ledger)) == before


# ---- the config


def test_prefixed_is_in_the_identity_only_when_set() -> None:
    assert CampaignConfig().prefixed == ()
    assert "prefixed" not in CampaignConfig().identity()
    on = CampaignConfig(prefixed=("pm", "ab")).identity()
    assert on["prefixed"] == ["ab", "pm"]  # a JSON list, the set of bundles (their order is not a setting)
    assert CampaignConfig(prefixed=("ab", "pm")).identity() == on
    assert json.loads(json.dumps(on)) == on
    assert {k: v for k, v in on.items() if k != "prefixed"} == CampaignConfig().identity()
    assert CampaignConfig(prefixed=("pm",)).identity() != on
    for bad in (("Bad.Id",), ("pm", "pm"), ("a", "b", "c")):
        with pytest.raises(ValueError, match="prefixed"):
            CampaignConfig(prefixed=bad)


# ---- the campaign


@pytest.fixture(scope="module")
def funded() -> tuple[Panel, Panel]:
    return funded_pair()


def _config(
    *ids: str,
    min_exposure: float = 0.05,
    selection_sr: SelectionSR = "raw",
    cross_span: CrossSpan = "confirmation",
) -> CampaignConfig:
    return CampaignConfig(
        seed=4,
        s1_count=8,
        top_k=2,
        promote_rate=0.0,
        s3_top=1,
        s3_random_rate=0.0,
        min_exposure=min_exposure,
        selection_sr=selection_sr,
        cross_span=cross_span,
        prefixed=ids,
    )


OTHER = Cell("a2.pm", "1h", 30, "w1")  # the other window's cell of the test bundle: where its cross S3 runs


def _own(bundle: PrefixedBundle) -> Cell:
    return bundle_cells(bundle)[0]


def _trials(ledger: TrialLedger) -> list[tuple[int, str, str, dict[str, object]]]:
    """(trial id, fold, status, metrics / tags) of every trial, in order."""
    rows = ledger.store.conn.execute(
        "select trial_id, fold, status, metrics_json from trial order by trial_id"
    ).fetchall()
    return [
        (int(r[0]), str(r[1]), str(r[2]), cast(dict[str, object], json.loads(str(r[3])) if r[3] is not None else {}))
        for r in rows
    ]


def _stages(ledger: TrialLedger) -> dict[str, int]:
    rows = ledger.store.conn.execute("select stage, count(*) from trial group by stage").fetchall()
    return {str(stage): int(n) for stage, n in rows}


def _pnl(ledger: TrialLedger, trial_id: int) -> np.ndarray:
    row = ledger.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (trial_id,)).fetchone()
    return unblob(bytes(row[0]))


def test_a_prefixed_cell_runs_one_spec_as_own_and_cross_s3_and_retires(
    env: tuple[Catalog, TrialLedger],
    funded: tuple[Panel, Panel],
) -> None:
    catalog, ledger = env
    selection, confirmation = funded
    bundle = _bundle("pm")
    own_cell, other_cell = _own(bundle), OTHER
    state = CampaignState.new("t", [own_cell])
    asked: list[str] = []

    def pair(cell: Cell) -> tuple[Panel, Panel]:
        asked.append(cell.key)
        # the other window's "confirmation split" is another period of the walk than the own one
        return (selection, confirmation) if cell.window == "w2" else (confirmation, selection)

    n0 = pooled_n(state.history, PRIOR)
    cause, summary, reward = run_batch(
        state,
        own_cell,
        ledger=ledger,
        catalog=catalog,
        panels=pair,
        config=_config("pm"),
        prior_s3=PRIOR,
        bundles=[bundle],
    )
    assert asked == [own_cell.key, other_cell.key]
    assert summary.prefixed and summary.error == "" and summary.data_missing == ()
    assert summary.s3_trial_id is not None and summary.cross_trial_id is not None  # precondition: both S3 ran
    assert summary.s3_sr is not None and summary.s3_sr > 0 and summary.cross_sr is not None
    # ONE spec, twice: the own S3 on the own confirmation split, the cross S3 on the other window's; nothing else
    assert _stages(ledger) == {"S3": 2}
    rows = ledger.store.conn.execute(
        "select t.trial_id, t.fold, t.spec_hash, t.metrics_json from trial t order by t.trial_id"
    ).fetchall()
    assert [int(r[0]) for r in rows] == [summary.s3_trial_id, summary.cross_trial_id]
    assert [str(r[1]) for r in rows] == [f"t:{own_cell.key}:0", f"t:{own_cell.key}:0:x"]
    assert {str(r[2]) for r in rows} == {spec_hash(bundle_spec(bundle))}
    for r in rows:
        tags = cast(Mapping[str, object], json.loads(str(r[3])))
        assert (tags["selection_rule"], tags["bundle"]) == ("prefixed", "pm")
    assert cast(Mapping[str, object], json.loads(str(rows[1][3])))["cross_of"] == summary.s3_trial_id
    # no selection happened: no S1 / S2 counts, no best-S2 numbers, no reward
    assert (summary.s1_scored, summary.s1_finite, summary.s2_done, summary.s2_exposed) == (0, 0, 0, 0)
    assert summary.best_sr_net is None and summary.f1b_members is None and reward == 0.0
    assert summary.best_gross_exposure is not None and summary.best_gross_exposure >= 0.05  # the own S3's exposure
    # the pooled judgment is the campaign's: concatenation, the R0 bar on the pooled days; both S3 were judged: N + 2
    joined = np.concatenate([_pnl(ledger, summary.s3_trial_id), _pnl(ledger, summary.cross_trial_id)])
    assert summary.pooled_days == len(joined)
    assert summary.pooled_sr == float(np.mean(joined) / np.std(joined, ddof=1))
    assert summary.pooled_threshold == expected_max_sr(n0, 1.0 / len(joined))
    assert cause == classify(summary, min_exposure=0.05) and cause in ("candidate", "below_bar")
    state.record(own_cell, cause, summary, reward=reward)
    assert pooled_n(state.history, PRIOR) - n0 == 2
    assert own_cell.key in state.retired and state.pulls[own_cell.key] == 1  # one batch, whatever max_pulls says
    stored = cast(Mapping[str, object], state.history[0]["summary"])
    assert stored["prefixed"] is True and summary_from_json(stored) == summary
    # a candidate bundle is not sent as a cell request (its query is a combination's, ADR-073 decision 5)
    as_candidate = [{"cell": own_cell.key, "cause": "candidate", "summary": dict(stored)}]
    assert candidate_trials(as_candidate) == []
    assert prefixed_candidate_trials(as_candidate) == [summary.s3_trial_id]
    # a replay of the batch (the state was not saved) evaluates nothing again
    again = run_batch(
        CampaignState.new("t", [own_cell]),
        own_cell,
        ledger=ledger,
        catalog=catalog,
        panels=pair,
        config=_config("pm"),
        prior_s3=PRIOR,
        bundles=[bundle],
    )
    assert again == (cause, summary, reward) and _stages(ledger) == {"S3": 2}


def test_a_prefixed_cell_runs_through_the_campaign_beside_a_searched_cell(
    env: tuple[Catalog, TrialLedger],
    funded: tuple[Panel, Panel],
) -> None:
    """`run_campaign` hands the bundles on; a searched cell beside the bundle keeps its funnel, and a summary
    without the flag is classified as before."""
    catalog, ledger = env
    bundle = _bundle("pm")
    plain = Cell("momentum", "1h", 30, "w2")
    state = CampaignState.new("t", [*bundle_cells(bundle), plain], max_pulls=1)
    out = run_campaign(
        state,
        FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
        ledger=ledger,
        catalog=catalog,
        panels=lambda _c: funded,
        config=_config("pm"),
        gate=lambda: (True, ""),
        stop=lambda: False,
        persist=lambda _s, _b: None,
        prior_s3=PRIOR,
        bundles=[bundle],
    )
    assert out.status == "exhausted"
    by_cell = {str(h["cell"]): h for h in state.history}
    assert set(by_cell) >= {c.key for c in bundle_cells(bundle)} | {plain.key}
    for cell in bundle_cells(bundle):
        entry = by_cell[cell.key]
        s = summary_from_json(cast(Mapping[str, object], entry["summary"]))
        assert s.prefixed and entry["cause"] != "error", entry
        assert sum(1 for h in state.history if h["cell"] == cell.key) == 1  # one batch per bundle cell
    searched = summary_from_json(cast(Mapping[str, object], by_cell[plain.key]["summary"]))
    assert not searched.prefixed and searched.s1_scored > 0
    assert "prefixed" not in cast(Mapping[str, object], by_cell[plain.key]["summary"])


def test_an_unregistered_bundle_id_is_refused(
    env: tuple[Catalog, TrialLedger],
    funded: tuple[Panel, Panel],
) -> None:
    """Refused before any batch: by the registry (empty in this plan), by an injected registry without the id, and
    for a bundle cell the config does not name."""
    catalog, ledger = env
    bundle = _bundle("pm")
    cells = bundle_cells(bundle)

    def campaign(config: CampaignConfig, registry: list[PrefixedBundle] | None) -> CampaignState:
        state = CampaignState.new("t", cells)
        run_campaign(
            state,
            FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
            ledger=ledger,
            catalog=catalog,
            panels=lambda _c: funded,
            config=config,
            gate=lambda: (True, ""),
            stop=lambda: False,
            persist=lambda _s, _b: None,
            bundles=registry,
        )
        return state

    with pytest.raises(ValueError, match="'pm' is not registered"):
        campaign(_config("pm"), None)  # REGISTERED_BUNDLES is empty
    with pytest.raises(ValueError, match="'pm' is not registered"):
        campaign(_config("pm"), [_bundle("other")])
    with pytest.raises(ValueError, match="source_doc"):
        campaign(_config("pm"), [_bundle("pm", source_doc="")])  # an injected registry is checked like the real one
    assert _stages(ledger) == {}
    state = CampaignState.new("t", cells)
    with pytest.raises(ValueError, match=r"CampaignConfig\.prefixed"):  # the cell's bundle is not one the config names
        run_batch(
            state,
            cells[0],
            ledger=ledger,
            catalog=catalog,
            panels=lambda _c: funded,
            config=_config(),
            bundles=[bundle],
        )
    wrong = Cell("a2.pm", "4h", 30, "w2")
    with pytest.raises(ValueError, match="bundle pm is registered on 1h"):
        run_batch(
            state,
            wrong,
            ledger=ledger,
            catalog=catalog,
            panels=lambda _c: funded,
            config=_config("pm"),
            bundles=[bundle],
        )
    assert _stages(ledger) == {}


def test_a_bundle_whose_data_is_missing_waits_and_one_that_is_too_rarely_in_the_market_is_sparse(
    env: tuple[Catalog, TrialLedger],
    panels: tuple[Panel, Panel],
    funded: tuple[Panel, Panel],
) -> None:
    catalog, ledger = env
    bundle = _bundle("pm")
    cell = bundle_cells(bundle)[0]
    state = CampaignState.new("t", bundle_cells(bundle))
    # the plain walk has no premium bars: the derivatives ingredient's data is missing, nothing is evaluated
    cause, summary, _reward = run_batch(
        state, cell, ledger=ledger, catalog=catalog, panels=lambda _c: panels, config=_config("pm"), bundles=[bundle]
    )
    assert cause == "data_missing" and summary.data_missing == ("binance.um.bulk.premium_klines_1m",)
    assert _stages(ledger) == {}
    # an exposure floor above the bundle's: the own S3 is judged (N + 1), no cross run, cause sparse, no transition
    cause, summary, _reward = run_batch(
        state,
        cell,
        ledger=ledger,
        catalog=catalog,
        panels=lambda _c: funded,
        config=_config("pm", min_exposure=0.9),
        bundles=[bundle],
    )
    assert cause == "sparse" and summary.s3_sr is not None and summary.cross_trial_id is None
    assert _stages(ledger) == {"S3": 1}
    state.record(cell, cause, summary, reward=0.0)
    assert pooled_n(state.history, {}) == 2 + 1 and state.queue == [] and cell.key in state.retired


def _daily_pair() -> tuple[Panel, Panel]:
    """A funded walk with premium bars on DAILY decisions: the 1h bundle's data is there, its bars are not."""
    days = 60
    klines = walk_klines(NAMES, days, seed=11)
    funding = funding_frame(NAMES, days)
    cfg = PanelConfig(D)
    frame = assemble(
        decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, klines, cfg, premium=premium_frame(klines), funding=funding
    )
    full = Panel(frame, settlements(funding, None), [("lake/a2-daily.parquet", 1)], cfg)
    return (
        slice_panel(full, T0 + 20 * D, T0 + 39 * D, warmup_ns=20 * D),
        slice_panel(full, T0 + 40 * D, T0 + 55 * D, warmup_ns=20 * D),
    )


def test_a_prefixed_batch_whose_own_s3_is_refused_is_an_error_and_adds_nothing_to_n(
    env: tuple[Catalog, TrialLedger],
) -> None:
    """N is counted exactly like a funnel batch: an own S3 without an SR (here refused: the panel's bars are not the
    bundle's) is not a judged S3, and no cross run follows it."""
    catalog, ledger = env
    bundle = _bundle("pm")
    cell = _own(bundle)
    state = CampaignState.new("t", [cell])
    daily = _daily_pair()
    n0 = pooled_n(state.history, PRIOR)
    cause, summary, reward = run_batch(
        state,
        cell,
        ledger=ledger,
        catalog=catalog,
        panels=lambda _c: daily,
        config=_config("pm"),
        prior_s3=PRIOR,
        bundles=[bundle],
    )
    recorded = _trials(ledger)
    assert [(fold, status) for _id, fold, status, _m in recorded] == [(f"t:{cell.key}:0", "rejected")]  # precondition
    assert cause == "error" and "timeframe" in summary.error and reward == 0.0
    assert summary.prefixed and summary.s3_sr is None and summary.s3_trial_id is None
    assert summary.cross_trial_id is None and summary.cross_sr is None
    state.record(cell, cause, summary, reward=reward)
    assert pooled_n(state.history, PRIOR) == n0  # nothing judged: N + 0
    assert cell.key in state.retired and state.queue == []


def test_a_prefixed_batch_without_the_other_windows_data_records_cross_missing(
    env: tuple[Catalog, TrialLedger],
    panels: tuple[Panel, Panel],
    funded: tuple[Panel, Panel],
) -> None:
    """The other window lacks an ingredient's data (no premium bars there): no cross run, the summary names the
    data, the batch is below_bar and N grew by the own S3 alone."""
    catalog, ledger = env
    bundle = _bundle("pm")
    cell = _own(bundle)
    state = CampaignState.new("t", [cell])
    n0 = pooled_n(state.history, PRIOR)
    cause, summary, reward = run_batch(
        state,
        cell,
        ledger=ledger,
        catalog=catalog,
        panels=lambda c: funded if c.window == cell.window else panels,
        config=_config("pm"),
        prior_s3=PRIOR,
        bundles=[bundle],
    )
    assert summary.s3_sr is not None and summary.s3_sr > 0  # precondition: the cross step was reached
    assert cause == "below_bar" and summary.error == ""
    assert summary.cross_missing == ("binance.um.bulk.premium_klines_1m",)
    assert summary.cross_trial_id is None and summary.cross_sr is None and summary.pooled_sr is None
    assert [(fold, status) for _id, fold, status, _m in _trials(ledger)] == [(f"t:{cell.key}:0", "done")]
    state.record(cell, cause, summary, reward=reward)
    assert pooled_n(state.history, PRIOR) - n0 == 1
    stored = cast(Mapping[str, object], state.history[0]["summary"])
    assert summary_from_json(stored) == summary


def test_a_prefixed_batch_under_residual_selection_records_raw_and_residual_srs(
    env: tuple[Catalog, TrialLedger],
    funded: tuple[Panel, Panel],
) -> None:
    """`selection_sr="residual"` (ADR-057): the batch is judged by the residual SR of its own and cross S3, the raw
    numbers and the raw cause are kept beside."""
    catalog, ledger = env
    selection, confirmation = funded
    bundle = _bundle("pm")
    cell = _own(bundle)
    state = CampaignState.new("t", [cell])
    n0 = pooled_n(state.history, PRIOR)
    cause, summary, _reward = run_batch(
        state,
        cell,
        ledger=ledger,
        catalog=catalog,
        panels=lambda c: (selection, confirmation) if c.window == cell.window else (confirmation, selection),
        config=_config("pm", selection_sr="residual"),
        prior_s3=PRIOR,
        bundles=[bundle],
    )
    own, cross = _trials(ledger)
    assert summary.s3_trial_id == own[0] and summary.cross_trial_id == cross[0]  # precondition: both S3 ran
    assert summary.s3_sr == own[3]["sr_residual_daily"] and summary.s3_sr_raw == own[3]["sr_daily"]
    assert summary.s3_sr != summary.s3_sr_raw  # precondition: the two SRs are different numbers on this walk
    assert summary.cross_sr == cross[3]["sr_residual_daily"] and summary.cross_sr_raw == cross[3]["sr_daily"]
    joined = np.concatenate([_pnl(ledger, own[0]), _pnl(ledger, cross[0])])
    assert summary.pooled_sr_raw == float(np.mean(joined) / np.std(joined, ddof=1))
    assert summary.pooled_sr is not None and summary.pooled_sr != summary.pooled_sr_raw
    assert summary.pooled_threshold == expected_max_sr(n0, 1.0 / len(joined))
    assert cause == classify(summary, min_exposure=0.05)
    raw = replace(summary, s3_sr=summary.s3_sr_raw, cross_sr=summary.cross_sr_raw, pooled_sr=summary.pooled_sr_raw)
    assert summary.cause_raw == classify(raw, min_exposure=0.05)
    state.record(cell, cause, summary, reward=0.0)
    assert summary_from_json(cast(Mapping[str, object], state.history[-1]["summary"])) == summary
    assert pooled_n(state.history, PRIOR) - n0 == 2


def test_a_prefixed_batch_uses_the_evaluation_span_for_its_cross_run(
    env: tuple[Catalog, TrialLedger],
    funded: tuple[Panel, Panel],
) -> None:
    """ADR-085 C1 with A2: under `cross_span="evaluation"` the cross S3 runs on the panel the cross provider gives
    for the other window's cell; the pair provider is asked for the own window only."""
    catalog, ledger = env
    selection, confirmation = funded
    bundle = _bundle("pm")
    cell = _own(bundle)
    state = CampaignState.new("t", [cell])
    asked: list[tuple[str, str]] = []

    def pair(c: Cell) -> tuple[Panel, Panel]:
        asked.append(("pair", c.key))
        return selection, confirmation

    def span(c: Cell) -> Panel:
        asked.append(("span", c.key))
        return selection  # another period and another length than the own confirmation split

    _cause, summary, _reward = run_batch(
        state,
        cell,
        ledger=ledger,
        catalog=catalog,
        panels=pair,
        cross_panels=span,
        config=_config("pm", cross_span="evaluation"),
        prior_s3=PRIOR,
        bundles=[bundle],
    )
    assert asked == [("pair", cell.key), ("span", OTHER.key)]
    own, cross = _trials(ledger)
    assert summary.s3_trial_id == own[0] and summary.cross_trial_id == cross[0]  # precondition: the cross S3 ran
    assert selection.frame.height != confirmation.frame.height  # precondition: the rows tell the panels apart
    assert (own[3]["rows"], cross[3]["rows"]) == (confirmation.frame.height, selection.frame.height)
    own_days, cross_days = len(_pnl(ledger, own[0])), len(_pnl(ledger, cross[0]))
    assert cross_days > own_days and summary.pooled_days == own_days + cross_days
    with pytest.raises(ValueError, match="cross_panels"):  # the span without its provider is refused, nothing runs
        run_batch(
            state,
            cell,
            ledger=ledger,
            catalog=catalog,
            panels=pair,
            config=_config("pm", cross_span="evaluation"),
            bundles=[bundle],
        )
    assert len(_trials(ledger)) == 2


def test_a_prefixed_batch_has_no_choice_count_under_the_candidates_rule(
    env: tuple[Catalog, TrialLedger],
    funded: tuple[Panel, Panel],
) -> None:
    """ADR-085 A3: `model_choice_n="candidates"` counts a ridge cell's compared points. A bundle is one spec:
    nothing was chosen, N grows by its judged S3 runs only."""
    catalog, ledger = env
    selection, confirmation = funded
    bundle = _bundle("pm")
    cell = _own(bundle)
    state = CampaignState.new("t", [cell])
    cause, summary, reward = run_batch(
        state,
        cell,
        ledger=ledger,
        catalog=catalog,
        panels=lambda c: (selection, confirmation) if c.window == cell.window else (confirmation, selection),
        config=replace(_config("pm"), model_choice_n="candidates"),
        prior_s3=PRIOR,
        bundles=[bundle],
    )
    assert summary.prefixed and summary.cross_trial_id is not None  # precondition: both S3 ran
    assert summary.choice_n == 0
    n0 = pooled_n(state.history, PRIOR)
    assert summary.pooled_threshold == expected_max_sr(n0, 1.0 / cast(int, summary.pooled_days))
    state.record(cell, cause, summary, reward=reward)
    assert "choice_n" not in cast(Mapping[str, object], state.history[0]["summary"])
    assert pooled_n(state.history, PRIOR) - n0 == 2


def test_the_raw_cause_of_an_under_exposed_bundle_is_sparse_not_unmeasured() -> None:
    """`raw_cause` (ADR-057): "not_measured" means the raw SRs would have reached the cross step. A bundle below the
    exposure floor reaches it under neither SR."""
    base = BatchSummary(0, 0, 0, 0, None, None, None, 0.2, -0.01, (), s3_trial_id=7, s3_sr_raw=0.05, prefixed=True)
    assert raw_cause(base, min_exposure=0.05) == "not_measured"  # exposed, raw SR > 0, the cross did not run
    thin = replace(base, best_gross_exposure=0.01)
    assert classify(thin, min_exposure=0.05) == "sparse"
    assert raw_cause(thin, min_exposure=0.05) == "sparse"
    assert raw_cause(replace(base, best_gross_exposure=None), min_exposure=0.05) == "sparse"
    assert raw_cause(replace(base, s3_sr_raw=-0.02), min_exposure=0.05) == "unstable"
    # a funnel batch is judged as before: its best S2 and S3 decide, whatever its exposure field says
    funnel = BatchSummary(
        8, 8, 2, 2, -0.01, 0.0, 0.0, 0.01, -0.01, (), s3_trial_id=7, best_sr_net_raw=0.04, s3_sr_raw=0.05
    )
    assert raw_cause(funnel, min_exposure=0.05) == "not_measured"


def test_a_prefixed_summary_is_classified_from_its_own_s3() -> None:
    base = BatchSummary(0, 0, 0, 0, None, None, None, 0.2, 0.05, (), s3_trial_id=7, prefixed=True)
    assert classify(base, min_exposure=0.05) == "below_bar"  # no cross run yet
    assert classify(replace(base, s3_sr=None), min_exposure=0.05) == "sparse"
    assert classify(replace(base, best_gross_exposure=0.01), min_exposure=0.05) == "sparse"
    assert classify(replace(base, s3_sr=-0.01), min_exposure=0.05) == "unstable"
    crossed = replace(base, cross_sr=0.03, pooled_sr=0.2, pooled_threshold=0.1, cross_trial_id=8)
    assert classify(crossed, min_exposure=0.05) == "candidate"
    assert classify(replace(crossed, pooled_sr=0.05), min_exposure=0.05) == "below_bar"
    assert classify(replace(crossed, cross_sr=-0.03), min_exposure=0.05) == "below_bar"
    assert classify(replace(crossed, error="boom"), min_exposure=0.05) == "error"
    # the same numbers without the flag are a funnel batch with no S1: as before
    assert classify(replace(crossed, prefixed=False), min_exposure=0.05) == "no_signal"
