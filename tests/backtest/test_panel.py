"""Phase 2 step 3: point-in-time decision panel (synthetic 1m data, real lake layout for the loader)."""

import math
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from quant_research.backtest.panel import (
    SELECTION_CACHE_SIZE,
    Panel,
    PanelConfig,
    assemble,
    bars,
    compute_top_liquidity,
    decision_grid,
    funding_feature,
    load_panel,
    select_top_liquidity,
    selection_cache_info,
    settlement_prices,
    settlements,
)
from quant_research.catalog.bootstrap import bootstrap
from quant_research.catalog.store import Catalog
from quant_research.data.access import PointInTime, SealViolationError
from quant_research.data.lake import write_frame

M = 60 * 10**9
T0 = 1_767_225_600 * 10**9  # 2026-01-01T00:00Z (research split, before the 2026-07-01 seal)


def minutes(symbol: str, n: int, *, start: int = T0, lag: int = 2 * M, skip: tuple[int, ...] = ()) -> pl.DataFrame:
    """n 1m bars: open = 100 + i, high = open + 0.5, low = open - 0.5, close = open + 0.25; available = start + lag."""
    rows = [i for i in range(n) if i not in skip]
    return pl.DataFrame(
        {
            "symbol": [symbol] * len(rows),
            "event_ns": [start + i * M for i in rows],
            "open": [100.0 + i for i in rows],
            "high": [100.5 + i for i in rows],
            "low": [99.5 + i for i in rows],
            "close": [100.25 + i for i in rows],
            "volume": [1.0] * len(rows),
            "quote_volume": [100.0 + i for i in rows],
            "available_ns": [start + i * M + lag for i in rows],
        }
    )


def test_bars_aggregate_ohlcv_and_take_the_last_minutes_availability() -> None:
    b = bars(minutes("A", 10), 5 * M)
    first = b.row(0, named=True)
    assert (first["start_ns"], first["open"], first["high"], first["low"], first["close"]) == (
        T0,
        100.0,
        104.5,
        99.5,
        104.25,
    )
    assert (first["minutes"], first["volume"], first["available_ns"]) == (5, 5.0, T0 + 4 * M + 2 * M)
    assert b.height == 2


def test_decision_grid_is_bar_end_plus_delay() -> None:
    grid = decision_grid(T0, T0 + 5 * M, PanelConfig(5 * M))
    assert grid.to_list() == [T0 + 6 * M, T0 + 11 * M]


def test_a_bar_is_only_seen_once_available_and_a_larger_lag_makes_it_stale_not_leaky() -> None:
    cfg = PanelConfig(5 * M)
    decisions = decision_grid(T0, T0 + 5 * M, cfg)
    on_time = assemble(decisions, ["A"], minutes("A", 15), cfg)
    assert on_time["close"].to_list() == [104.25, 109.25]  # bar [0,5) at 6m, bar [5,10) at 11m
    late = assemble(decisions, ["A"], minutes("A", 15, lag=3 * M), cfg)  # one more minute of lag
    assert late["close"].to_list() == [None, 104.25]  # nothing yet at 6m; at 11m the older bar


def test_execution_interval_starts_at_the_decision_and_flags_missing_minutes() -> None:
    cfg = PanelConfig(5 * M)
    decisions = decision_grid(T0, T0 + 5 * M, cfg)
    full = assemble(decisions, ["A"], minutes("A", 20), cfg)
    row = full.row(0, named=True)
    assert (row["exec_open"], row["exec_high"], row["exec_low"], row["exec_close"]) == (106.0, 110.5, 105.5, 110.25)
    assert row["complete"] and row["exec_minutes"] == 5
    holed = assemble(decisions, ["A"], minutes("A", 20, skip=(8,)), cfg)
    assert holed["complete"].to_list() == [False, True]
    delayed = assemble(decisions, ["A"], minutes("A", 20), PanelConfig(5 * M, latency_ns=M))
    assert delayed.row(0, named=True)["exec_open"] == 107.0  # one minute of latency


def test_membership_spans_are_point_in_time_with_exclusive_end() -> None:
    cfg = PanelConfig(5 * M)
    decisions = decision_grid(T0, T0 + 10 * M, cfg)
    members = pl.DataFrame({"symbol": ["A"], "from_ns": [T0 + 11 * M], "to_ns": [T0 + 16 * M]})
    out = assemble(decisions, ["A"], minutes("A", 25), cfg, members=members)
    assert out["member"].to_list() == [False, True, False]


def test_top_liquidity_selection_uses_only_previous_days_volume() -> None:
    day = 86_400 * 10**9
    cfg = PanelConfig(day)
    frames: list[pl.DataFrame] = []
    for sym, base in (("A", 1.0), ("B", 5.0), ("C", 3.0)):
        f = minutes(sym, 3 * 1_440).with_columns((pl.col("quote_volume") * 0 + base).alias("quote_volume"))
        frames.append(f)
    one = pl.concat(frames)
    decisions = decision_grid(T0, T0 + day, cfg)
    panel = select_top_liquidity(assemble(decisions, ["A", "B", "C"], one, cfg), 1)
    chosen = panel.filter(pl.col("selected")).select("decision_ns", "symbol").rows()
    # decision 1 (day 1) sees day-0 bar volume: B is largest; no earlier day for the first UTC day's ranking
    assert all(sym == "B" for _d, sym in chosen) and len(chosen) >= 1


def test_settlements_carry_the_mark_open_at_the_funding_minute() -> None:
    funding = pl.DataFrame({"symbol": ["A"], "event_ns": [T0 + 2 * M], "last_funding_rate": [0.0001]})
    events = settlements(funding, minutes("A", 5))
    assert events.rows() == [("A", T0 + 2 * M, 0.0001, 102.0)]


MS = 10**6


def test_a_settlement_with_milliseconds_gets_the_mark_open_of_its_minute() -> None:
    """F-027: Binance calc_time carries milliseconds past the settlement; an exact-time join left it unmarked."""
    funding = pl.DataFrame({"symbol": ["A"], "event_ns": [T0 + 2 * M + 7 * MS], "last_funding_rate": [0.0001]})
    events = settlements(funding, minutes("A", 5))
    assert events.rows() == [("A", T0 + 2 * M + 7 * MS, 0.0001, 102.0)]


def test_a_settlement_on_the_minute_keeps_its_mark() -> None:
    funding = pl.DataFrame({"symbol": ["A", "A"], "event_ns": [T0, T0 + 3 * M], "last_funding_rate": [0.1, 0.2]})
    assert settlements(funding, minutes("A", 5))["mark"].to_list() == [100.0, 103.0]


def test_a_settlement_without_a_mark_in_its_minute_stays_unmarked() -> None:
    funding = pl.DataFrame({"symbol": ["A"], "event_ns": [T0 + 2 * M + 1 * MS], "last_funding_rate": [0.0001]})
    events = settlements(funding, minutes("A", 5, skip=(2,)))
    assert events.rows() == [("A", T0 + 2 * M + 1 * MS, 0.0001, None)]


def test_a_settlement_never_takes_a_mark_from_a_later_minute() -> None:
    """The settlement's own minute is missing and the next minute exists: no look-ahead to that later open."""
    funding = pl.DataFrame({"symbol": ["A"], "event_ns": [T0 + 2 * M + 999 * MS], "last_funding_rate": [0.0001]})
    events = settlements(funding, minutes("A", 5, skip=(2,)))
    assert events["mark"].to_list() == [None]
    late = settlements(funding, minutes("A", 5))  # with its minute present: that minute's open, not minute 3's
    assert late["mark"].to_list() == [102.0]


def test_two_rows_in_one_minute_are_both_settled_on_that_minutes_mark() -> None:
    """ADR-080: two funding rows inside one minute (the 2026 equity perps) are two settlements in the Binance
    monthly file and in REST /fapi/v1/fundingRate; both are paid, each at the mark of that minute."""
    funding = pl.DataFrame(
        {
            "symbol": ["A", "A"],
            "event_ns": [T0 + 2 * M + 1 * MS, T0 + 2 * M + 1001 * MS],
            "last_funding_rate": [0.0002, -0.0009],
        }
    )
    events = settlements(funding, minutes("A", 5))
    assert events.rows() == [("A", T0 + 2 * M + 1 * MS, 0.0002, 102.0), ("A", T0 + 2 * M + 1001 * MS, -0.0009, 102.0)]


def test_rows_in_different_minutes_are_all_settled() -> None:
    funding = pl.DataFrame(
        {
            "symbol": ["A", "A", "B"],
            "event_ns": [T0 + 1 * M + 5 * MS, T0 + 2 * M + 5 * MS, T0 + 2 * M + 5 * MS],
            "last_funding_rate": [0.1, 0.2, 0.3],
        }
    )
    mark = pl.concat([minutes("A", 5), minutes("B", 5)])
    events = settlements(funding, mark)
    assert events.select("symbol", "rate", "mark").rows() == [("A", 0.1, 101.0), ("A", 0.2, 102.0), ("B", 0.3, 102.0)]


def test_a_duplicated_mark_minute_does_not_duplicate_the_settlement() -> None:
    funding = pl.DataFrame({"symbol": ["A"], "event_ns": [T0 + 2 * M + 3 * MS], "last_funding_rate": [0.0001]})
    mark = pl.concat([minutes("A", 5), minutes("A", 5)])
    assert settlements(funding, mark).height == 1


# --- ADR-080 addendum (user decision 2026-12-11): a settlement without a mark is priced by the same minute's index
# open, then the same minute's futures (last) open; never by another minute; every settlement names its source ----

D = 86_400 * 10**9
BTC_0725 = 1_627_200_000 * 10**9  # 2021-07-25T08:00Z: audit A-M1, the BTC mark files miss 2021-07-24..27
DAY_0629 = 1_782_748_800 * 10**9  # 2026-06-29T16:00Z: A-M1 mark gap day
DAY_1028 = 1_793_145_600 * 10**9  # 2026-10-28T00:00Z: A-M1 mark gap day (2026-10-28..29)


def _one(symbol: str, at_ns: int, rate: float = 0.0001) -> pl.DataFrame:
    return pl.DataFrame({"symbol": [symbol], "event_ns": [at_ns], "last_funding_rate": [rate]})


def test_a_settlement_with_a_mark_keeps_the_mark_and_names_it() -> None:
    at = T0 + 2 * M + 7 * MS
    out = settlement_prices(_one("A", at), minutes("A", 5), minutes("A", 5, start=T0 + 10), minutes("A", 5))
    assert out.rows() == [("A", at, 0.0001, 102.0, "mark")]


def test_a_mark_gap_day_takes_the_same_minutes_index_open() -> None:
    """A-M1, BTC 2021-07-25: no mark bar all day; the index bar of the settlement's minute prices it."""
    at = BTC_0725 + 3 * MS
    index = minutes("BTCUSDT", 3, start=BTC_0725 - M).with_columns(pl.col("open") + 1000.0)
    out = settlement_prices(_one("BTCUSDT", at), None, index, minutes("BTCUSDT", 3, start=BTC_0725 - M))
    assert out.rows() == [("BTCUSDT", at, 0.0001, 1101.0, "index")]  # minute 1 of the frames: open 101 + 1000


def test_without_mark_and_index_the_same_minutes_futures_open_prices_it() -> None:
    """A-M1, 2026-06-29: neither mark nor index in the settlement's minute; the futures (last) open is used."""
    at = DAY_0629 + 2 * MS
    holed_index = minutes("A", 3, start=DAY_0629 - M, skip=(1,))  # the index lacks exactly that minute
    out = settlement_prices(_one("A", at), pl.DataFrame(), holed_index, minutes("A", 3, start=DAY_0629 - M))
    assert out.rows() == [("A", at, 0.0001, 101.0, "last")]


def test_no_price_in_the_settlements_minute_leaves_it_unpaid_and_never_borrows_another_minute() -> None:
    """A-M1, 2026-10-28: all three prices miss the minute while the minutes before and after exist: no fill."""
    at = DAY_1028 + 5 * MS
    around = minutes("A", 3, start=DAY_1028 - M, skip=(1,))
    out = settlement_prices(_one("A", at), around, around, around)
    assert out.rows() == [("A", at, 0.0001, None, "none")]


def test_the_sources_are_judged_per_settlement() -> None:
    rows = _one("A", T0 + 1 * M).vstack(_one("A", T0 + 2 * M)).vstack(_one("A", T0 + 3 * M))
    mark = minutes("A", 5, skip=(2, 3))
    index = minutes("A", 5, skip=(3,))
    out = settlement_prices(rows, mark, index, minutes("A", 5))
    assert out["price_source"].to_list() == ["mark", "index", "last"]
    assert out["mark"].to_list() == [101.0, 102.0, 103.0]


def test_the_synthetic_settlements_carry_no_price_source() -> None:
    """The harness markets keep their frame (and so their key and flags): no source column there."""
    assert "price_source" not in settlements(_one("A", T0), None).columns


def _write(root: Path, dataset: str, frame: pl.DataFrame, symbol: str) -> None:
    write_frame(
        frame.drop("available_ns", "symbol"),
        root / "lake" / dataset / "2026-01" / f"{symbol}-2026-01-v1.parquet",
        symbol=symbol,
    )


def test_load_panel_reads_only_the_requested_symbols_and_refuses_the_sealed_holdout(tmp_path: Path) -> None:
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    try:
        for sym in ("A", "B"):
            _write(tmp_path, "binance.um.bulk.klines_1m", minutes(sym, 30), sym)
        pit = PointInTime(catalog)
        panel = load_panel(
            pit, tmp_path, ["A"], first_bar_ns=T0, last_bar_ns=T0 + 10 * M, config=PanelConfig(5 * M), rule=None
        )
        assert set(panel.frame["symbol"].to_list()) == {"A"}
        assert panel.universe is None  # no rule: a rule-less panel (c3reg review: load_panel names its rule)
        assert [p for p, _s in panel.files] == ["lake/binance.um.bulk.klines_1m/2026-01/A-2026-01-v1.parquet"]
        # the bulk rows are modelled: available = open + 1m interval + 1m lag (bootstrap prior) -> as in `minutes`
        assert panel.frame["close"].to_list()[:2] == [104.25, 109.25]
        sealed = 1_782_864_000 * 10**9  # 2026-07-01: research_until of the bulk datasets (ADR-013)
        with pytest.raises(SealViolationError):
            load_panel(
                pit, tmp_path, ["A"], first_bar_ns=T0, last_bar_ns=sealed, config=PanelConfig(86_400 * 10**9), rule=None
            )
    finally:
        catalog.close()


def test_load_panel_prices_a_markless_settlement_by_the_index_and_lists_the_index_files(tmp_path: Path) -> None:
    """ADR-080 addendum: a settlement without a mark in its minute is priced by the index. A funded symbol's index
    files are part of its data version whether or not they were needed (the panel store keys shards by the same
    files: review finding, a shard build was refused when only the loader listed them)."""
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    index_ds = "binance.um.bulk.index_klines_1m"
    try:
        for sym, mark_skip in (("A", (2,)), ("B", ())):
            _write(tmp_path, "binance.um.bulk.klines_1m", minutes(sym, 30), sym)
            _write(tmp_path, "binance.um.bulk.mark_klines_1m", minutes(sym, 30, skip=mark_skip), sym)
            _write(tmp_path, index_ds, minutes(sym, 30).with_columns(pl.col("open") + 0.5), sym)
            funding = pl.DataFrame({"event_ns": [T0 + 2 * M + 5 * MS], "last_funding_rate": [0.0001]})
            write_frame(
                funding,
                tmp_path / "lake" / "binance.um.bulk.funding" / "2026-01" / f"{sym}-2026-01-v1.parquet",
                symbol=sym,
            )
        pit = PointInTime(catalog)

        def load(symbol: str) -> Panel:
            return load_panel(
                pit, tmp_path, [symbol], first_bar_ns=T0, last_bar_ns=T0 + 10 * M, config=PanelConfig(5 * M), rule=None
            )

        a = load("A")
        assert a.funding.select("mark", "price_source").rows() == [(102.5, "index")]
        assert any(index_ds in p for p, _s in a.files)
        b = load("B")
        assert b.funding.select("mark", "price_source").rows() == [(102.0, "mark")]
        assert any(index_ds in p for p, _s in b.files)  # listed (data version), not needed for pricing
    finally:
        catalog.close()


def test_a_direct_load_names_its_universe_rule(tmp_path: Path) -> None:
    """c3reg review: `load_panel(rule=...)` puts its rule on the panel, so a direct v2 load gets the v2 experiment key
    like `load_universe_panel` (v1 adds nothing to the key)."""
    from quant_research.catalog.universe_load import PIT_RULE_V1, PIT_RULE_V2, load_universe, load_universe_v2
    from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions

    frozen = load_exclusions(
        (Path(__file__).resolve().parents[2] / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256
    )
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    try:
        load_universe(catalog, [], {"A": [["2026-01", None]]}, [], [])
        load_universe_v2(catalog, frozen)
        _write(tmp_path, "binance.um.bulk.klines_1m", minutes("A", 30), "A")
        pit = PointInTime(catalog)
        for rule in (PIT_RULE_V1, PIT_RULE_V2):
            panel = load_panel(
                pit, tmp_path, ["A"], first_bar_ns=T0, last_bar_ns=T0 + 10 * M, config=PanelConfig(5 * M), rule=rule
            )
            assert panel.universe == rule and panel.frame.height > 0
    finally:
        catalog.close()


def test_under_seal_epoch_2_a_panel_may_not_read_the_historical_holdout(tmp_path: Path) -> None:
    """B2 (ADR-040) at the panel level: months of the historical holdout are refused (warm-up included), a
    research-window month still loads."""
    from quant_research.catalog.epochs import register_epoch2

    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    try:
        assert catalog.seal("binance.um.bulk.klines_1m").epoch == 2  # bootstrap registers epoch 2 (B4)
        assert register_epoch2(catalog, apply=True) == []  # nothing left to move
        june_2024 = 1_717_200_000 * 10**9  # 2024-06-01: inside the historical holdout
        frame = minutes("A", 30, start=june_2024)
        write_frame(
            frame.drop("available_ns", "symbol"),
            tmp_path / "lake" / "binance.um.bulk.klines_1m" / "2024-06" / "A-2024-06-v1.parquet",
            symbol="A",
        )
        _write(tmp_path, "binance.um.bulk.klines_1m", minutes("A", 30), "A")
        pit = PointInTime(catalog)
        with pytest.raises(SealViolationError, match="research window"):
            load_panel(
                pit,
                tmp_path,
                ["A"],
                first_bar_ns=june_2024,
                last_bar_ns=june_2024 + 10 * M,
                config=PanelConfig(5 * M),
                rule=None,
            )
        ok = load_panel(
            pit, tmp_path, ["A"], first_bar_ns=T0, last_bar_ns=T0 + 10 * M, config=PanelConfig(5 * M), rule=None
        )
        assert ok.frame.height > 0  # 2026-01 lies in the second research window
    finally:
        catalog.close()


def test_the_funding_feature_is_an_8h_equivalent_rate_while_settlements_keep_the_paid_rate() -> None:
    """B6 review 2: symbols settle every 4 h or 8 h; ranking raw rates across them mis-orders the carry. The
    feature column is rate * 8 / interval_hours; the cash flow (settlements) stays the rate actually paid."""
    cfg = PanelConfig(60 * M)
    kl = pl.concat([minutes("A", 6 * 60), minutes("B", 6 * 60)])
    funding = pl.DataFrame(
        {
            "symbol": ["A", "B"],
            "event_ns": [T0 + 60 * M, T0 + 60 * M],
            "funding_interval_hours": [4, 8],
            "last_funding_rate": [0.0001, 0.0001],
            "available_ns": [T0 + 61 * M, T0 + 61 * M],
        }
    )
    frame = assemble(decision_grid(T0, T0 + 4 * 60 * M, cfg), ["A", "B"], kl, cfg, funding=funding)
    last = frame.filter(pl.col("decision_ns") == frame["decision_ns"].max()).sort("symbol")
    assert last["funding_rate"].to_list() == pytest.approx([0.0002, 0.0001])  # A pays every 4 h: twice per 8 h
    assert settlements(funding, None)["rate"].to_list() == pytest.approx([0.0001, 0.0001])


H = 60 * M


def _feature(rows: list[tuple[int, int, float]]) -> list[float]:
    """funding_feature of one symbol's (event_ns, interval_hours, rate) rows, in row order."""
    funding = pl.DataFrame(
        {
            "symbol": ["A"] * len(rows),
            "event_ns": [r[0] for r in rows],
            "funding_interval_hours": [r[1] for r in rows],
            "last_funding_rate": [r[2] for r in rows],
            "available_ns": [r[0] + M for r in rows],
        }
    )
    return funding_feature(funding)["funding_rate"].to_list()


def test_a_one_to_four_hour_boundary_row_is_converted_by_its_observed_interval() -> None:
    """c3prep H3-b option 2 (user decision 2026-12-10): the first 4 h row after 1 h rows accrued over the 2 h since
    the last settlement, not 4 h; its 8h-equivalent is rate * 8 / 2."""
    got = _feature([(T0, 1, 0.0001), (T0 + H, 1, 0.0001), (T0 + 3 * H, 4, 0.0001), (T0 + 7 * H, 4, 0.0001)])
    assert got == pytest.approx([0.0008, 0.0008, 0.0004, 0.0002])


def test_a_four_to_eight_hour_boundary_row_is_converted_by_its_observed_interval() -> None:
    got = _feature([(T0, 4, 0.0001), (T0 + 4 * H, 4, 0.0001), (T0 + 8 * H, 8, 0.0001), (T0 + 16 * H, 8, 0.0001)])
    assert got == pytest.approx([0.0002, 0.0002, 0.0002, 0.0001])


def test_the_first_row_and_a_gap_after_a_missing_settlement_use_the_stated_interval() -> None:
    """No previous settlement, or more time than the interval (a missing settlement): the interval is the cap."""
    got = _feature([(T0, 4, 0.0001), (T0 + 12 * H, 4, 0.0001)])
    assert got == pytest.approx([0.0002, 0.0002])


def test_the_observed_interval_is_measured_in_minutes_and_skips_a_same_minute_row() -> None:
    """calc_time milliseconds do not shorten the interval; the second row of a same-minute pair is measured from
    the previous minute that had a settlement (both rows are settlements of the same hour, ADR-080)."""
    got = _feature([(T0 + 1 * MS, 1, 0.0001), (T0 + H + 2 * MS, 1, 0.0), (T0 + H + 1001 * MS, 1, -0.0009)])
    assert got == pytest.approx([0.0008, 0.0, -0.0072])


def test_a_constant_eight_hour_series_is_unchanged() -> None:
    """The synthetic markets (8 h every 8 h) keep their feature values."""
    got = _feature([(T0 + k * 8 * H, 8, 0.0001 * (k + 1)) for k in range(4)])
    assert got == pytest.approx([0.0001, 0.0002, 0.0003, 0.0004])


def _metrics(symbol: str, rows: list[tuple[int, float, float, float, int]]) -> pl.DataFrame:
    """(event_ns, oi value, top-trader L/S, taker L/S, available_ns) rows of the bulk metrics dataset."""
    return pl.DataFrame(
        {
            "symbol": [symbol] * len(rows),
            "event_ns": [r[0] for r in rows],
            "sum_open_interest": [1.0] * len(rows),
            "sum_open_interest_value": [r[1] for r in rows],
            "count_toptrader_long_short_ratio": [1.0] * len(rows),
            "sum_toptrader_long_short_ratio": [r[2] for r in rows],
            "count_long_short_ratio": [1.0] * len(rows),
            "sum_taker_long_short_vol_ratio": [r[3] for r in rows],
            "available_ns": [r[4] for r in rows],
        }
    )


def test_metrics_columns_are_the_newest_row_available_at_the_decision_never_a_later_one() -> None:
    """v2.3 step 7 leakage check: a metrics row recorded before the decision but available after it is not seen."""
    cfg = PanelConfig(60 * M)
    kl = minutes("A", 3 * 60)
    d1 = T0 + 60 * M + cfg.decision_delay_ns  # the first decision
    rows = [
        (T0 + 30 * M, 1_000.0, 1.1, 0.9, T0 + 31 * M),  # visible at d1
        (T0 + 59 * M, 2_000.0, 1.3, 1.2, d1 + M),  # event before d1, available after: not at d1 (future)
    ]
    frame = assemble(decision_grid(T0, T0 + 2 * 60 * M, cfg), ["A"], kl, cfg, metrics=_metrics("A", rows))
    first = frame.filter(pl.col("decision_ns") == d1).row(0, named=True)
    assert (first["oi_value"], first["toptrader_ls"], first["taker_ls"]) == (1_000.0, 1.1, 0.9)
    second = frame.filter(pl.col("decision_ns") == d1 + 60 * M).row(0, named=True)
    assert second["oi_value"] == 2_000.0  # seen one decision later


def test_spot_close_is_scaled_by_the_contract_multiplier_and_missing_inputs_are_null_columns() -> None:
    cfg = PanelConfig(60 * M)
    kl = minutes("1000SHIBUSDT", 2 * 60)
    spot = minutes("1000SHIBUSDT", 2 * 60).with_columns(pl.col("close") / 1_000.0)  # the SHIBUSDT price
    grid = decision_grid(T0, T0 + 60 * M, cfg)
    frame = assemble(grid, ["1000SHIBUSDT"], kl, cfg, spot=spot, spot_multiplier=1_000.0)
    joined = frame.drop_nulls("close").row(0, named=True)
    assert joined["spot_close"] == pytest.approx(joined["close"])  # same price level as the contract
    empty = assemble(grid, ["1000SHIBUSDT"], kl, cfg, metrics=pl.DataFrame(), spot=pl.DataFrame())
    assert empty["oi_value"].null_count() == empty.height and empty["spot_close"].null_count() == empty.height
    plain = assemble(grid, ["1000SHIBUSDT"], kl, cfg)
    assert "oi_value" not in plain.columns and "spot_close" not in plain.columns  # not asked for: no columns


def _reference_select_top_liquidity(frame: pl.DataFrame, n: int, window_days: int = 30) -> pl.DataFrame:
    """The pre-fix implementation (quadratic in days per symbol), kept as the reference semantics."""
    day = 86_400 * 10**9
    with_day = frame.sort(["symbol", "decision_ns"]).with_columns(
        (pl.col("decision_ns") // day).alias("_day"), pl.col("quote_volume").fill_null(0.0).alias("_qv")
    )
    per_bar = with_day.unique(subset=["symbol", "bar_start_ns"], keep="first", maintain_order=True)
    daily = per_bar.group_by("symbol", (pl.col("bar_start_ns") // day).alias("_bar_day")).agg(pl.col("_qv").sum())
    days = with_day.select("symbol", "_day").unique()
    trailing = (
        days.join(daily, on="symbol", how="left")
        .filter((pl.col("_bar_day") < pl.col("_day")) & (pl.col("_bar_day") >= pl.col("_day") - window_days))
        .group_by("symbol", "_day")
        .agg(pl.col("_qv").sum().alias("_trailing"))
    )
    first = with_day.filter(pl.col("decision_ns") == pl.col("decision_ns").min().over("_day"))
    ranked = (
        first.join(trailing, on=["symbol", "_day"], how="left")
        .filter(pl.col("member") & pl.col("_trailing").is_not_null())
        .with_columns(pl.col("_trailing").rank("ordinal", descending=True).over("_day").alias("_rank"))
        .filter(pl.col("_rank") <= n)
        .select("symbol", "_day", pl.lit(True).alias("selected"))
    )
    return (
        with_day.join(ranked, on=["symbol", "_day"], how="left")
        .with_columns((pl.col("selected").fill_null(False) & pl.col("member")).alias("selected"))
        .drop("_day", "_qv")
        .sort(["decision_ns", "symbol"])
    )


@pytest.mark.parametrize("seed", range(6))
def test_liquidity_selection_matches_the_reference_without_its_quadratic_join(seed: int) -> None:
    """Campaign c1 hit the 2 GB research gate: the trailing volume joined every (symbol, day) with all of that
    symbol's days (155 symbols x 1,100 days^2 = 190 M rows, 4.4 GB on a 36-month 1d panel). The rewrite uses
    cumulative sums with as-of joins; the selection must be identical (integer volumes keep the sums exact)."""
    rng = np.random.default_rng(seed)
    day, hour = 86_400 * 10**9, 3_600 * 10**9
    rows: list[tuple[str, int, int | None, float, bool]] = []
    for k in range(7):
        for d in range(60):
            if rng.random() < 0.15:  # missing days and late listings
                continue
            for h in (0, 8, 16):
                t = T0 + d * day + h * hour
                bar = None if rng.random() < 0.05 else t - hour
                rows.append((f"S{k}", t, bar, float(rng.integers(0, 50)), bool(rng.random() < 0.9)))
    frame = pl.DataFrame(
        rows,
        schema={
            "symbol": pl.String,
            "decision_ns": pl.Int64,
            "bar_start_ns": pl.Int64,
            "quote_volume": pl.Float64,
            "member": pl.Boolean,
        },
        orient="row",
    )
    for n, window in ((2, 30), (3, 7), (5, 1)):
        got = select_top_liquidity(frame, n, window_days=window)
        want = _reference_select_top_liquidity(frame, n, window_days=window)
        assert got.select("symbol", "decision_ns", "selected").equals(want.select("symbol", "decision_ns", "selected"))
        assert got["selected"].sum() > 0  # not a pass by both selecting nothing


def test_a_non_finite_volume_counts_as_zero_and_does_not_poison_later_days() -> None:
    """Review of F-020: with cumulative sums a NaN / inf bar volume made every later trailing sum NaN, ranked first,
    so the symbol was selected nearly every day. It counts as zero volume."""
    day, hour = 86_400 * 10**9, 3_600 * 10**9
    rows: list[tuple[str, int, int, float, bool]] = []
    for d in range(20):
        for sym, vol in (("A", 10.0), ("B", 20.0)):
            bad = sym == "A" and d == 2
            rows.append((sym, T0 + d * day, T0 + d * day - hour, math.nan if bad else vol, True))
    frame = pl.DataFrame(
        rows,
        schema={
            "symbol": pl.String,
            "decision_ns": pl.Int64,
            "bar_start_ns": pl.Int64,
            "quote_volume": pl.Float64,
            "member": pl.Boolean,
        },
        orient="row",
    )
    chosen = select_top_liquidity(frame, 1, window_days=3).filter(pl.col("selected"))
    assert set(chosen["symbol"].to_list()) == {"B"}  # B always trades more; A's NaN day never makes A "largest"


def _liquidity_frame() -> pl.DataFrame:
    day = 86_400 * 10**9
    cfg = PanelConfig(day)
    frames = [
        minutes(sym, 3 * 1_440).with_columns((pl.col("quote_volume") * 0 + base).alias("quote_volume"))
        for sym, base in (("A", 1.0), ("B", 5.0), ("C", 3.0))
    ]
    return assemble(decision_grid(T0, T0 + day, cfg), ["A", "B", "C"], pl.concat(frames), cfg)


def test_top_liquidity_selection_of_the_same_frame_is_computed_once() -> None:
    """perf1: one batch asked for the same selection of the same panel frame 170 times."""
    frame = _liquidity_frame()
    fresh = compute_top_liquidity(frame, 2)
    before = selection_cache_info()
    first = select_top_liquidity(frame, 2)
    again = select_top_liquidity(frame, 2)
    after = selection_cache_info()
    assert first.equals(fresh) and first.columns == fresh.columns and first.schema == fresh.schema
    assert again is first  # the very frame, not a second computation
    assert (after.misses - before.misses, after.hits - before.hits) == (1, 1)


def test_top_liquidity_selection_is_computed_again_for_another_frame_n_or_window() -> None:
    frame = _liquidity_frame()
    twin = frame.clone()  # equal content, another object: identity is the key, never content
    before = selection_cache_info()
    one = select_top_liquidity(frame, 1)
    two = select_top_liquidity(frame, 2)
    short = select_top_liquidity(frame, 2, window_days=1)
    other = select_top_liquidity(twin, 1)
    after = selection_cache_info()
    assert after.misses - before.misses == 4 and after.hits == before.hits
    assert one.equals(compute_top_liquidity(frame, 1)) and two.equals(compute_top_liquidity(frame, 2))
    assert short.equals(compute_top_liquidity(frame, 2, window_days=1)) and other.equals(one)
    assert one["selected"].sum() < two["selected"].sum()  # precondition: n changes the selection here


def test_top_liquidity_selection_cache_is_bounded_and_drops_the_oldest() -> None:
    frames = [_liquidity_frame() for _ in range(SELECTION_CACHE_SIZE + 1)]
    for f in frames:
        select_top_liquidity(f, 1)
    assert selection_cache_info().size == SELECTION_CACHE_SIZE
    before = selection_cache_info()
    select_top_liquidity(frames[-1], 1)  # still held
    select_top_liquidity(frames[0], 1)  # the oldest was dropped: computed again
    after = selection_cache_info()
    assert (after.hits - before.hits, after.misses - before.misses) == (1, 1)
    assert after.size == SELECTION_CACHE_SIZE


def test_top_liquidity_selection_cache_lets_go_of_a_frame_nobody_holds() -> None:
    """Review of perf1: a campaign keeps one panel in memory at a time; the cache must not keep the others alive."""
    import gc
    import weakref

    gc.collect()  # entries of frames that earlier tests left in reference cycles go now, not between the two counts
    frame = _liquidity_frame()
    alive = weakref.ref(frame)
    select_top_liquidity(frame, 1)
    select_top_liquidity(frame, 2)
    held = selection_cache_info().size
    assert held >= 2
    del frame
    gc.collect()
    assert alive() is None  # nothing in the cache kept the frame
    assert selection_cache_info().size == held - 2  # both entries of the dropped frame are gone, results included


# --- ADR-087 addendum 2 (btfix): a carried bar is marked, not erased ------------------------------------------------


def test_a_row_that_carries_an_older_bar_is_marked_stale_and_keeps_the_carried_values() -> None:
    """A bar without any minute (a day the lake has no rows for) leaves its decision with the bar before it. The
    values stay (erasing them would empty every rolling window that crosses the gap); `bar_stale` says so."""
    cfg = PanelConfig(5 * M)
    decisions = decision_grid(T0, T0 + 10 * M, cfg)  # bars [0,5), [5,10), [10,15)
    gap = assemble(decisions, ["A"], minutes("A", 20, skip=(5, 6, 7, 8, 9)), cfg, mark_stale=True)
    assert gap["bar_start_ns"].to_list() == [T0, T0, T0 + 10 * M]
    assert gap["bar_stale"].to_list() == [False, True, False]
    assert gap["close"].to_list() == [104.25, 104.25, 114.25]
    whole = assemble(decisions, ["A"], minutes("A", 20), cfg, mark_stale=True)
    assert whole["bar_stale"].to_list() == [False, False, False]
    # only the real-panel loader asks for the mark: every other frame keeps the columns it had (synthetic markets)
    assert "bar_stale" not in assemble(decisions, ["A"], minutes("A", 20), cfg).columns


def test_a_row_without_any_bar_is_not_stale_and_a_late_bar_is() -> None:
    cfg = PanelConfig(5 * M)
    decisions = decision_grid(T0, T0 + 5 * M, cfg)
    late = assemble(decisions, ["A"], minutes("A", 15, lag=3 * M), cfg, mark_stale=True)  # at 11m the older bar
    assert late["close"].to_list() == [None, 104.25]
    assert late["bar_stale"].to_list() == [False, True]


# --- datafix (value audit F2): a research panel opens no month outside its research windows -------------------------

JUL_2026 = 1_782_864_000 * 10**9  # 2026-07-01: the end of the second research window (the forward holdout starts)


def _write_month(root: Path, month: str, frame: pl.DataFrame) -> None:
    write_frame(
        frame.drop("available_ns", "symbol"),
        root / "lake" / "binance.um.bulk.klines_1m" / month / f"A-{month}-v1.parquet",
        symbol="A",
    )


def _end_of_window(pit: PointInTime, root: Path) -> Panel:
    return load_panel(
        pit,
        root,
        ["A"],
        first_bar_ns=JUL_2026 - 40 * M,
        last_bar_ns=JUL_2026 - 15 * M,
        config=PanelConfig(5 * M),
        rule=None,
    )


def test_a_research_panel_never_opens_a_month_outside_its_research_windows(tmp_path: Path) -> None:
    """The month list runs a day past the last bar (the execution interval), which at a window's end is a holdout
    month. Its rows were always dropped; now its files are not opened or listed, and the panel is the same."""
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    try:
        _write_month(tmp_path, "2026-06", minutes("A", 40, start=JUL_2026 - 40 * M))
        pit = PointInTime(catalog)
        alone = _end_of_window(pit, tmp_path)
        assert alone.frame.height > 0
        _write_month(tmp_path, "2026-07", minutes("A", 40, start=JUL_2026))  # a holdout month's file appears
        both = _end_of_window(pit, tmp_path)
        assert [p for p, _s in both.files] == ["lake/binance.um.bulk.klines_1m/2026-06/A-2026-06-v1.parquet"]
        assert both.frame.equals(alone.frame)
        # the validator's role reads what it is asked for
        judged = _end_of_window(PointInTime(catalog, role="validator"), tmp_path)
        assert any("/2026-07/" in p for p, _s in judged.files)
    finally:
        catalog.close()


MARK_DS = "binance.um.bulk.mark_klines_1m"


def _write_ds(root: Path, dataset: str, month: str, frame: pl.DataFrame) -> None:
    write_frame(
        frame.drop("available_ns", "symbol", strict=False),
        root / "lake" / dataset / month / f"A-{month}-v1.parquet",
        symbol="A",
    )


def _priced_end_of_window(pit: PointInTime, root: Path, datasets: tuple[str, ...], tf: int) -> Panel:
    return load_panel(
        pit,
        root,
        ["A"],
        first_bar_ns=JUL_2026 - 240 * M,
        last_bar_ns=JUL_2026 - 3 * tf,
        config=PanelConfig(tf),
        rule=None,
        datasets=datasets,
    )


def test_a_dataset_whose_windows_do_not_cover_the_span_is_still_refused_not_read_as_missing(tmp_path: Path) -> None:
    """datafix review: the per-dataset seal check ran only after a file was read. With the months filtered first, a
    dataset whose research windows miss the span would have had no file left and its columns silently null
    (ADR-040: refused, never trimmed)."""
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    try:
        start = JUL_2026 - 240 * M
        _write_ds(tmp_path, "binance.um.bulk.klines_1m", "2026-06", minutes("A", 240, start=start))
        _write_ds(tmp_path, MARK_DS, "2026-06", minutes("A", 240, start=start))
        pit = PointInTime(catalog)
        both = ("binance.um.bulk.klines_1m", MARK_DS)
        ok = _priced_end_of_window(pit, tmp_path, both, 5 * M)
        assert ok.frame["mark_close"].null_count() < ok.frame.height  # precondition: the mark is read
        # a later epoch of the mark dataset keeps only the first research window: the span is outside every one
        from quant_research.catalog.store import SealEpoch, SealWindow

        seal = catalog.seal(MARK_DS)
        first = catalog.research_windows(MARK_DS)[0]
        catalog.add_seal_windows(
            SealEpoch(MARK_DS, seal.epoch + 1, seal.research_until_ns, seal.holdout_until_ns, "test: one window"),
            [SealWindow("research", first[0], first[1])],
        )
        assert catalog.research_windows(MARK_DS) == [first]
        with pytest.raises(SealViolationError, match=MARK_DS):
            _priced_end_of_window(pit, tmp_path, both, 5 * M)
    finally:
        catalog.close()


class _Unfiltered(PointInTime):
    """The loader before datafix: every month asked for is opened."""

    def readable_months(self, dataset_id: str, months: Sequence[str]) -> list[str]:
        return list(months)


@pytest.mark.parametrize("tf", [5 * M, 60 * M])
def test_filtering_the_months_changes_no_value_of_the_panel(tmp_path: Path, tf: int) -> None:
    """Klines, mark, premium, funding and the index price path at a window's end, with files in the month after it:
    the filtered load equals the unfiltered one in every row of the frame and of the settlements."""
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    try:
        start = JUL_2026 - 240 * M
        for month, first in (("2026-06", start), ("2026-07", JUL_2026)):
            base = minutes("A", 240, start=first)
            _write_ds(tmp_path, "binance.um.bulk.klines_1m", month, base)
            _write_ds(tmp_path, MARK_DS, month, minutes("A", 240, start=first, skip=(30, 31)))  # a mark gap
            _write_ds(tmp_path, "binance.um.bulk.premium_klines_1m", month, base.with_columns(pl.col("close") / 1e4))
            _write_ds(tmp_path, "binance.um.bulk.index_klines_1m", month, base.with_columns(pl.col("open") + 0.5))
            funding = pl.DataFrame(
                {"event_ns": [first + 30 * M + 5 * MS, first + 120 * M], "last_funding_rate": [0.0001, -0.0002]}
            )
            _write_ds(tmp_path, "binance.um.bulk.funding", month, funding)
        default = (
            "binance.um.bulk.klines_1m",
            MARK_DS,
            "binance.um.bulk.premium_klines_1m",
            "binance.um.bulk.funding",
        )
        new = _priced_end_of_window(PointInTime(catalog), tmp_path, default, tf)
        old = _priced_end_of_window(_Unfiltered(catalog), tmp_path, default, tf)
        assert any("/2026-07/" in p for p, _s in old.files)  # precondition: the old loader opened the holdout month
        assert not any("/2026-07/" in p for p, _s in new.files)
        assert new.frame.height > 0 and new.frame.equals(old.frame)
        assert new.funding.height > 0 and new.funding.equals(old.funding)
        assert "index" in new.funding["price_source"].to_list()  # the index price path was taken
    finally:
        catalog.close()


def test_an_index_whose_windows_miss_the_span_is_refused_when_a_settlement_needs_it(tmp_path: Path) -> None:
    """datafix re-review: the index file listing is filtered too, so with no index month left the read that checks
    the span was never reached and the settlement was priced by the futures open instead of being refused."""
    from quant_research.catalog.store import SealEpoch, SealWindow

    index_ds = "binance.um.bulk.index_klines_1m"
    default = ("binance.um.bulk.klines_1m", MARK_DS, "binance.um.bulk.funding")
    catalog = Catalog.open(tmp_path / "c.db")
    bootstrap(catalog)
    try:
        start = JUL_2026 - 240 * M
        base = minutes("A", 240, start=start)
        _write_ds(tmp_path, "binance.um.bulk.klines_1m", "2026-06", base)
        _write_ds(tmp_path, MARK_DS, "2026-06", minutes("A", 240, start=start, skip=(30, 31)))
        _write_ds(tmp_path, index_ds, "2026-06", base.with_columns(pl.col("open") + 0.5))
        funding = pl.DataFrame({"event_ns": [start + 30 * M + 5 * MS], "last_funding_rate": [0.0001]})
        _write_ds(tmp_path, "binance.um.bulk.funding", "2026-06", funding)
        pit = PointInTime(catalog)
        ok = _priced_end_of_window(pit, tmp_path, default, 5 * M)
        assert ok.funding["price_source"].to_list() == ["index"]  # precondition: the index prices the settlement
        seal = catalog.seal(index_ds)
        first = catalog.research_windows(index_ds)[0]
        catalog.add_seal_windows(
            SealEpoch(index_ds, seal.epoch + 1, seal.research_until_ns, seal.holdout_until_ns, "test: one window"),
            [SealWindow("research", first[0], first[1])],
        )
        with pytest.raises(SealViolationError, match=index_ds):
            _priced_end_of_window(pit, tmp_path, default, 5 * M)
    finally:
        catalog.close()
