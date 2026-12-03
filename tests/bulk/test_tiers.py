"""v2.3 step 5 (ADR-049 decision 5): the data queue's pure planning: request -> tier, pilot -> projection -> cap
check -> full run, and how each tool exit moves a tier."""

from __future__ import annotations

from dataclasses import replace

import pytest

from quant_research.bulk.tiers import (
    GB,
    MAX_ATTEMPTS,
    MAX_STALLS,
    OPTIONAL_TIERS,
    Action,
    TierState,
    after_exit,
    dataset_of,
    decide,
    next_action,
    parse_state,
    project,
    tier_for,
    total_units,
    unready_datasets,
    usable_datasets,
    visible_coverage,
    with_tick,
)


def test_every_queued_request_maps_to_its_preregistered_tier() -> None:
    assert tier_for("binance.um.bulk.metrics_5m").bulk_kind == "metrics"
    assert tier_for("binance.um.bulk.metrics_5m").top is None  # the whole universe (ADR-049 addendum 2)
    depth = tier_for("binance.um.bulk.book_depth")
    assert (depth.bulk_kind, depth.top, depth.since) == ("bookDepth", 30, "2023-01")
    assert tier_for("binance.um.bulk.agg_flow_1m").top == 10
    assert tier_for("external (alternative.fng_1d, coinmetrics.asset_1d, deribit.dvol_1h)").source == "external"
    with pytest.raises(ValueError, match="no tier"):
        tier_for("binance.um.bulk.unknown")


def test_a_saved_tier_state_is_parsed_and_a_bad_one_refused() -> None:
    saved = {"status": "piloted", "projected_bytes": 5, "attempts": 1, "note": "n", "stalls": 2}
    assert parse_state("x", saved) == TierState("piloted", 5, 1, "n", 2)
    assert parse_state("x", {}) == TierState()
    with pytest.raises(ValueError, match="unknown status"):
        parse_state("x", {"status": "half"})
    with pytest.raises(ValueError, match="bad number"):
        parse_state("x", {"status": "running", "attempts": "2"})


def test_the_projection_scales_the_pilot_per_symbol_month_with_a_margin() -> None:
    assert project(pilot_bytes=10 * 2**20, pilot_units=2, total_units=200) == int(5 * 2**20 * 200 * 1.25)
    with pytest.raises(ValueError):
        project(pilot_bytes=1, pilot_units=0, total_units=10)


def test_a_tier_whose_projection_crosses_the_lake_cap_or_the_disk_reserve_is_skipped() -> None:
    assert decide(projected=10 * GB, lake_bytes=63 * GB, free_disk=246 * GB)[0]
    ok, why = decide(projected=150 * GB, lake_bytes=63 * GB, free_disk=246 * GB)
    assert not ok and "cap" in why
    ok, why = decide(projected=10 * GB, lake_bytes=63 * GB, free_disk=55 * GB)
    assert not ok and "disk" in why


def test_the_next_action_is_the_first_unfinished_tier_in_queue_order() -> None:
    queue = ["binance.um.bulk.funding", "binance.um.bulk.metrics_5m", "binance.um.bulk.book_depth"]
    states = {"binance.um.bulk.funding": TierState("done")}
    assert next_action(queue, states) == ("binance.um.bulk.metrics_5m", "pilot")
    states["binance.um.bulk.metrics_5m"] = TierState("piloted", projected_bytes=GB)
    assert next_action(queue, states) == ("binance.um.bulk.metrics_5m", "full")
    states["binance.um.bulk.metrics_5m"] = TierState("skipped_cap")
    assert next_action(queue, states) == ("binance.um.bulk.book_depth", "pilot")
    states["binance.um.bulk.book_depth"] = TierState("failed")
    assert next_action(queue, states) is None
    assert next_action(["external (x)"], {}) == ("external (x)", "full")  # key-less sources are small: no pilot


@pytest.mark.parametrize(
    ("before", "action", "code", "status", "attempts"),
    [
        (TierState("pending"), "pilot", 0, "piloted", 0),
        (TierState("pending"), "pilot", 3, "pending", 0),  # paused by a gate: the same step next tick
        (TierState("pending"), "pilot", 2, "pending", 0),  # another bulk job holds the lock
        (TierState("piloted"), "full", 0, "done", 0),
        (TierState("piloted"), "full", 3, "running", 0),
        (TierState("running"), "full", 4, "running", 1),  # failed months are retried
        (TierState("running", attempts=2), "full", 1, "deferred", 0),  # not ended: retried after the others
        (TierState("piloted"), "full", -9, "running", 0),  # killed at the tick's time budget: resumes, no failure
    ],
)
def test_a_tool_exit_moves_the_tier(before: TierState, action: Action, code: int, status: str, attempts: int) -> None:
    after = after_exit(before, action, code, progressed=False)
    assert (after.status, after.attempts) == (status, attempts)


def test_a_tier_killed_without_progress_is_deferred_behind_the_others_not_failed() -> None:
    """Review (step 5) 1, re-review 2: a month longer than the tick kept the first tier 'running' forever and the
    later tiers never ran; making it 'failed' instead lost a good tier for good. It is deferred and retried last."""
    state = TierState("running", projected_bytes=GB)
    for _ in range(MAX_STALLS - 1):
        state = after_exit(state, "full", -9, progressed=False)
        assert state.status == "running"
    assert after_exit(state, "full", -9, progressed=True).stalls == 0  # progress resets the count
    deferred = after_exit(state, "full", -9, progressed=False)
    assert deferred.status == "deferred" and deferred.stalls == 0
    queue = ["binance.um.bulk.agg_flow_1m", "external (x)"]
    states = {"binance.um.bulk.agg_flow_1m": deferred}
    assert next_action(queue, states) == ("external (x)", "full")  # the others first
    states["external (x)"] = TierState("done")
    assert next_action(queue, states) == ("binance.um.bulk.agg_flow_1m", "full")  # then the deferred one again
    assert next_action(["binance.um.bulk.metrics_5m"], {"binance.um.bulk.metrics_5m": TierState("deferred")}) == (
        "binance.um.bulk.metrics_5m",
        "pilot",  # deferred before its pilot finished
    )


def test_gate_pauses_and_lock_waits_are_not_stalls_and_progress_clears_attempts() -> None:
    """Re-review 1, 2: a heat / RAM pause for half a day, or three transient S3 errors over a week of progress,
    must not end a tier."""
    heat = TierState("running")
    for _ in range(MAX_STALLS * 2):
        heat = after_exit(heat, "full", 3, progressed=False, gate_reason="SSD at 71 C")
    assert (heat.status, heat.stalls) == ("running", 0)
    assert after_exit(TierState("running"), "full", 2, progressed=False).stalls == 0  # another job holds the lock
    state = TierState("running")
    for _ in range(MAX_ATTEMPTS + 2):
        state = after_exit(state, "full", 1, progressed=True)
    assert state.status == "running" and state.attempts == 1  # only the error since the last progress counts


def test_a_pause_at_the_lake_cap_or_the_disk_reserve_is_a_user_decision() -> None:
    cap = after_exit(TierState("running"), "full", 3, progressed=False, gate_reason="bulk lake 200 GB reached the cap")
    disk = after_exit(TierState("running"), "full", 3, progressed=True, gate_reason="free disk 49 GB < 50 GB")
    heat = after_exit(TierState("running"), "full", 3, progressed=True, gate_reason="SSD 72 C")
    assert (cap.status, disk.status, heat.status) == ("skipped_cap", "skipped_cap", "running")


FUNDING, METRICS, SPOT_DS = "binance.um.bulk.funding", "binance.um.bulk.metrics_5m", "binance.spot.bulk.klines_1m"
AGG_FLOW = "binance.um.bulk.agg_flow_1m"


def test_a_tier_is_unready_only_while_its_download_is_known_to_be_incomplete() -> None:
    """v2.3 step 11 (real c1 tick): taker_flow ran on metrics of 20 of 100 symbols and spent a pull as no_signal.
    Review: a tier without a state entry is not judged (no state file must not close the funding cells)."""
    states = {
        FUNDING: TierState("done"),
        METRICS: TierState("running"),
        "binance.um.bulk.book_depth": TierState("skipped_cap"),
    }
    assert unready_datasets(states) == frozenset({METRICS, "binance.um.bulk.book_depth"})
    assert unready_datasets({}) == frozenset()  # nothing known: nothing hidden
    assert "binance.um.bulk.klines_1m" not in unready_datasets({"binance.um.bulk.klines_1m": TierState("running")})


def test_panels_drop_only_optional_unready_datasets_and_coverage_hides_them() -> None:
    """Review 3: funding is a default panel dataset (settlement cash flows of every family) and is never dropped."""
    default = ("k", "m", "p", FUNDING)
    unready = frozenset({FUNDING, METRICS})
    assert usable_datasets((*default, METRICS), unready, keep=default) == default
    assert usable_datasets((*default, SPOT_DS), unready, keep=default) == (*default, SPOT_DS)
    found = {"w1": {FUNDING: "1", METRICS: "2"}, "w2": {SPOT_DS: "3"}}
    assert visible_coverage(found, unready) == {"w1": {}, "w2": {SPOT_DS: "3"}}


def test_expansion_tiers_map_to_their_bulk_kinds_and_none_is_queued_by_default() -> None:
    """Data expansion 1: every new tier names a kind of tools/bulk_extras.py; the listed-folder kinds carry a
    registered bound of (symbol, month) files, and the campaign's default tiers do not include any of them."""
    from quant_research.bulk.extras import MARKET_KINDS
    from quant_research.search.campaign import DEFAULT_DATA_TIERS

    ticker = tier_for("binance.um.bulk.book_ticker")
    assert (ticker.bulk_kind, ticker.top, ticker.since) == ("bookTicker", 30, "2023-05")
    for kind, mk in MARKET_KINDS.items():
        tier = tier_for(mk.dataset_id)
        assert tier.bulk_kind == kind and tier.top is None and tier.units is not None and tier.units > 0
    new = {"binance.um.bulk.book_ticker", *(mk.dataset_id for mk in MARKET_KINDS.values()), *OPTIONAL_TIERS}
    assert not new & set(DEFAULT_DATA_TIERS)
    with pytest.raises(ValueError, match="no tier"):
        tier_for("binance.um.bulk.liquidation_snapshot")  # no USDT-M liquidation files exist


def test_the_top_30_flow_is_an_optional_tier_writing_the_top_10_dataset() -> None:
    wide = f"{AGG_FLOW}@top30"
    assert tier_for(wide).top == 30 and tier_for(wide).bulk_kind == "aggTrades"
    assert tier_for(AGG_FLOW).top == 10  # the default stays the top 10
    assert dataset_of(wide) == AGG_FLOW and dataset_of(AGG_FLOW) == AGG_FLOW
    # while the wider download runs, the dataset is incomplete; once done it is not
    assert unready_datasets({AGG_FLOW: TierState("done"), wide: TierState("running")}) == frozenset({AGG_FLOW})
    assert unready_datasets({AGG_FLOW: TierState("done"), wide: TierState("done")}) == frozenset()


def test_the_pilot_projects_over_top_n_months_a_registered_bound_or_the_universe() -> None:
    assert total_units(tier_for("binance.um.bulk.book_ticker"), months=11, universe_units=9_999) == 330
    cm_liq = tier_for("binance.cm.bulk.liquidation_snapshot")
    assert total_units(cm_liq, months=11, universe_units=9_999) == 118 * 17
    assert total_units(tier_for(METRICS), months=11, universe_units=9_999) == 9_999
    # a small listed-folder tier fits after a pilot of one month of three symbols
    projected = project(
        pilot_bytes=3 * 2**20, pilot_units=3, total_units=total_units(cm_liq, months=0, universe_units=0)
    )
    assert decide(projected=projected, lake_bytes=93 * GB, free_disk=205 * GB)[0]


def test_feature_tiers_cover_every_universe_symbol_not_the_longest_lived_ones() -> None:
    """Final review 1 (ADR-049 addendum 2): `--top N` keeps the symbols with the most member months up to today, a
    look-ahead choice that covered 41 % of a 2025 month's universe. Tiers a family reads take the whole universe."""
    assert tier_for(METRICS).top is None and tier_for(SPOT_DS).top is None


def test_errors_without_progress_defer_a_tier_instead_of_ending_it() -> None:
    """Final review 2: three offline ticks made a tier `failed` for good and hid its dataset from the campaign
    forever. It is deferred (retried after the others), like a tier killed without progress."""
    state = TierState("running")
    for _ in range(MAX_ATTEMPTS):
        state = after_exit(state, "full", 1, progressed=False)
    assert state.status == "deferred" and state.attempts == 0
    assert next_action([METRICS], {METRICS: state}) == (METRICS, "pilot")  # not terminal: tried again


def test_ticks_killed_at_the_budget_keep_their_new_month_counts_and_flag_a_slowing_download() -> None:
    """v2.5 N02: 'a tick brought at least one file' was the only question, so a download that fell from 806 new
    months a tick to 77 ran for a day without a word."""
    state = TierState("running")
    for n in (806, 720, 610, 77):
        state = with_tick(state, n)
    assert state.recent_new == (806, 720, 610, 77) and "slowing" not in state.note
    state = with_tick(replace(state, note="exit -9"), 89)
    assert state.recent_new == (806, 720, 610, 77, 89)
    assert state.note == "exit -9; slowing: 77, 89 new months in the last two ticks (720 before)"
    fresh = replace(state, note="exit -9")  # after_exit writes a new note every tick
    steady = with_tick(with_tick(fresh, 700), 650)
    assert steady.recent_new == (610, 77, 89, 700, 650) and "slowing" not in steady.note  # only five are kept


def test_a_saved_state_keeps_its_recent_counts_and_an_old_one_without_them_still_loads() -> None:
    saved = {"status": "running", "recent_new": [5, 4, 3]}
    assert parse_state("x", saved).recent_new == (5, 4, 3)
    assert parse_state("x", {"status": "running"}).recent_new == ()
    with pytest.raises(ValueError, match="bad number"):
        parse_state("x", {"status": "running", "recent_new": [1, "two"]})
    with pytest.raises(ValueError, match="bad number"):
        parse_state("x", {"status": "running", "recent_new": "many"})
