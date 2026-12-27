"""dataval (2026-12-27): the value counts of the research-window audit. Hand-made frames only."""

from __future__ import annotations

import polars as pl
import pytest

from quant_research.backtest.panel import PanelConfig, assemble, decision_grid
from quant_research.data import value_audit as va

M = va.MINUTE_NS
D = va.DAY_NS
T0 = 1_577_836_800_000_000_000  # 2020-01-01 00:00 UTC


def klines(times: list[int], closes: list[float] | None = None, **columns: list[float | None]) -> pl.DataFrame:
    close = closes if closes is not None else [100.0] * len(times)
    data: dict[str, list[float | None] | list[int] | list[float]] = {
        "event_ns": times,
        "open": list(close),
        "high": [c * 1.01 for c in close],
        "low": [c * 0.99 for c in close],
        "close": list(close),
        "volume": [1.0] * len(times),
    }
    data.update(columns)
    return pl.DataFrame(data, schema_overrides={"event_ns": pl.Int64})


def full_day(day: int = 0) -> list[int]:
    return [T0 + day * D + k * M for k in range(1440)]


def test_kline_counts_clean_day_counts_nothing() -> None:
    c = va.kline_counts(klines(full_day()), first_ns=T0, end_ns=T0 + D, spans=[(T0, None)])
    assert c.rows == 1440
    assert (c.duplicates, c.reversed, c.off_grid, c.outside, c.bad_price, c.ohlc, c.negative_volume, c.jumps) == (
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    assert (c.member_days, c.low_coverage_days) == (1, 0)
    assert c.days == ((T0, 1440, 100.0),)


def test_kline_counts_time_defects_are_counted_separately() -> None:
    times = [T0, T0 + M, T0 + M, T0 + 3 * M, T0 + 2 * M, T0 + 4 * M + 1, T0 - M, T0 + D]
    c = va.kline_counts(klines(times), first_ns=T0, end_ns=T0 + D)
    assert c.rows == 8
    assert c.duplicates == 1  # T0 + M twice
    assert c.reversed == 2  # 3M -> 2M and 4M+1 -> T0-M
    assert c.off_grid == 1
    assert c.outside == 2  # one before the month, one at its end (exclusive)


def test_kline_counts_value_defects() -> None:
    times = [T0 + k * M for k in range(6)]
    frame = klines(
        times,
        [100.0, 100.0, 160.0, 100.0, 100.0, 100.0],
        open=[100.0, 0.0, 160.0, 100.0, None, 100.0],
        high=[101.0, 101.0, 161.0, 99.0, 101.0, 101.0],  # row 3: high below open and close
        volume=[1.0, 1.0, -1.0, 1.0, 1.0, 1.0],
    )
    c = va.kline_counts(frame, first_ns=T0, end_ns=T0 + D)
    assert c.bad_price == 2  # a zero open and a null open
    assert c.ohlc == 2  # row 1: low 99 above open 0; row 3: high below close
    assert c.negative_volume == 1
    assert c.jumps == 1  # +60 %; the way back is -37.5 %


def test_kline_counts_jump_boundary_is_exclusive() -> None:
    c = va.kline_counts(klines([T0, T0 + M, T0 + 2 * M], [100.0, 150.0, 75.0]), first_ns=T0, end_ns=T0 + D)
    assert c.jumps == 0  # exactly +0.5 and -0.5


def test_kline_counts_ratio_series_skips_price_rules() -> None:
    frame = klines([T0, T0 + M], [-0.001, 0.002], low=[-0.002, 0.001], high=[0.0, 0.003])
    c = va.kline_counts(frame, first_ns=T0, end_ns=T0 + D, positive=False)
    assert (c.bad_price, c.jumps, c.ohlc) == (0, 0, 0)
    assert va.kline_counts(klines([T0], open=[None]), first_ns=T0, end_ns=T0 + D, positive=False).bad_price == 1


def test_kline_counts_coverage_counts_member_days_only() -> None:
    times = full_day(0)[:1425] + full_day(1)[:1426] + full_day(2)[:10]  # 0.9896, 0.9903, almost empty
    frame = klines(times)
    c = va.kline_counts(frame, first_ns=T0, end_ns=T0 + 4 * D, spans=[(T0, T0 + 2 * D), (T0 + 3 * D, None)])
    assert c.member_days == 3  # days 0, 1 and 3; day 2 is outside the membership
    assert c.low_coverage_days == 2  # day 0 (below 0.99) and day 3 (no row at all)
    assert [d[1] for d in c.days] == [1425, 1426, 10]


def test_kline_counts_duplicates_do_not_raise_coverage() -> None:
    times = full_day()[:1400] + full_day()[:40]
    c = va.kline_counts(klines(times), first_ns=T0, end_ns=T0 + D, spans=[(T0, None)])
    assert (c.duplicates, c.low_coverage_days) == (40, 1)


def test_kline_counts_step_of_five_minutes() -> None:
    times = [T0 + k * 5 * M for k in range(288)]
    c = va.kline_counts(klines(times), first_ns=T0, end_ns=T0 + D, step_ns=5 * M, spans=[(T0, None)])
    assert (c.off_grid, c.low_coverage_days) == (0, 0)


def test_kline_counts_frame_without_price_columns_counts_times_and_coverage() -> None:
    times = [T0 + k * 5 * M for k in range(288)] + [T0]  # the 5m metrics: no OHLC, no volume
    frame = pl.DataFrame({"event_ns": times, "sum_open_interest": [1.0] * 289})
    c = va.kline_counts(frame, first_ns=T0, end_ns=T0 + D, step_ns=5 * M, spans=[(T0, None)])
    assert (c.rows, c.duplicates, c.bad_price, c.ohlc, c.jumps, c.negative_volume) == (289, 1, 0, 0, 0, 0)
    assert (c.member_days, c.low_coverage_days, c.days) == (1, 0, ((T0, 288, None),))


def test_kline_counts_empty_frame() -> None:
    c = va.kline_counts(klines([]), first_ns=T0, end_ns=T0 + D, spans=[(T0, None)])
    assert (c.rows, c.member_days, c.low_coverage_days, c.days) == (0, 1, 1, ())


def test_value_counts_null_and_negative() -> None:
    frame = pl.DataFrame({"event_ns": [T0, T0 + M, T0 + 2 * M], "x": [1.0, None, -2.0]})
    assert va.value_counts(frame, "x") == (1, 1)


def test_divergence_counts_minutes_past_the_limit() -> None:
    a = klines([T0, T0 + M, T0 + 2 * M, T0 + 3 * M], [100.0, 100.0, 100.0, 100.0])
    b = klines([T0, T0 + M, T0 + 2 * M, T0 + 9 * M], [100.0, 105.0, 94.0, 1.0])
    assert va.divergence(a, b) == (3, 1)  # 5 % exactly is inside; -6 % is past; the fourth minute has no pair


def funding(times: list[int], rates: list[float | None]) -> pl.DataFrame:
    return pl.DataFrame(
        {"event_ns": times, "last_funding_rate": rates},
        schema={"event_ns": pl.Int64, "last_funding_rate": pl.Float64},
    )


H = 60 * M


def test_funding_counts_clean_series() -> None:
    f = funding([T0 + k * 8 * H + 3_000_000 for k in range(9)], [0.0001] * 9)
    c = va.funding_counts(f, [(T0, None)])
    assert (c.rows, c.duplicates, c.null_rates, c.big_rates, c.wide_gaps) == (9, 0, 0, 0, ())


def test_funding_counts_duplicates_sizes_and_gaps() -> None:
    times = [T0, T0 + 8 * H, T0 + 8 * H + 5_000_000, T0 + 16 * H, T0 + 40 * H, T0 + 48 * H]
    c = va.funding_counts(funding(times, [0.0001, 0.031, 0.031, None, -0.04, 0.03]), [(T0, None)])
    assert c.duplicates == 1  # two rows in the minute of T0 + 8h
    assert c.null_rates == 1
    assert c.big_rates == 3  # 0.031 twice and -0.04; 0.03 exactly is inside
    assert c.wide_gaps == ((T0 + 16 * H, T0 + 40 * H),)  # 24 h after an 8 h step


def test_funding_counts_interval_change_is_not_a_gap() -> None:
    times = [T0, T0 + 8 * H, T0 + 16 * H, T0 + 20 * H, T0 + 24 * H]  # 8h -> 4h
    assert va.funding_counts(funding(times, [0.0] * 5), [(T0, None)]).wide_gaps == ()


def test_funding_counts_change_to_a_longer_interval_is_not_a_gap_when_the_file_says_so() -> None:
    times = [T0, T0 + 4 * H, T0 + 8 * H, T0 + 16 * H, T0 + 24 * H, T0 + 48 * H]  # 4h -> 8h, then a 24 h hole
    plain = funding(times, [0.0] * 6)
    assert va.funding_counts(plain, [(T0, None)]).wide_gaps == ((T0 + 8 * H, T0 + 16 * H), (T0 + 24 * H, T0 + 48 * H))
    told = plain.with_columns(pl.Series("funding_interval_hours", [4, 4, 4, 8, 8, 8]))
    assert va.funding_counts(told, [(T0, None)]).wide_gaps == ((T0 + 24 * H, T0 + 48 * H),)


def test_funding_counts_gap_outside_membership_is_not_counted() -> None:
    times = [T0, T0 + 8 * H, T0 + 80 * H, T0 + 88 * H]
    spans = [(T0, T0 + 16 * H), (T0 + 72 * H, None)]
    assert va.funding_counts(funding(times, [0.0] * 4), spans).wide_gaps == ()
    assert va.funding_counts(funding(times, [0.0] * 4), [(T0, None)]).wide_gaps == ((T0 + 8 * H, T0 + 80 * H),)


def panel_of(minutes: pl.DataFrame, first_day: int, last_day: int) -> pl.DataFrame:
    config = PanelConfig(D)
    decisions = decision_grid(T0 + first_day * D, T0 + last_day * D, config)
    with_available = minutes.with_columns(
        pl.lit("AUSDT").alias("symbol"), (pl.col("event_ns") + 2 * M).alias("available_ns")
    )
    return assemble(decisions, ["AUSDT"], with_available, config)


def test_close_mismatches_agree_with_the_panel_of_the_same_minutes() -> None:
    times = full_day(0) + full_day(1) + full_day(2)
    closes = [100.0 + k * 0.001 for k in range(len(times))]
    minutes = klines(times, closes)
    frame = panel_of(minutes, 0, 1)
    counts = va.kline_counts(minutes, first_ns=T0, end_ns=T0 + 3 * D)
    days = {"AUSDT": {d: (n, c) for d, n, c in counts.days}}
    assert va.close_mismatches(frame, days, PanelConfig(D)) == (2, 0, 0)
    wrong: dict[str, dict[int, tuple[int, float | None]]] = {
        "AUSDT": {d: (n - 1, 1.0) for d, (n, _c) in days["AUSDT"].items()}
    }
    assert va.close_mismatches(frame, wrong, PanelConfig(D)) == (2, 2, 2)


def test_close_mismatches_counts_a_panel_bar_without_minutes() -> None:
    minutes = klines(full_day(0) + full_day(1) + full_day(2))
    frame = panel_of(minutes, 0, 1)
    assert va.close_mismatches(frame, {"AUSDT": {}}, PanelConfig(D)) == (2, 2, 2)


def test_close_mismatches_survive_the_panel_stores_float32_round_trip() -> None:
    times = full_day(0) + full_day(1) + full_day(2)
    minutes = klines(times, [7195.37 + k * 0.013 for k in range(len(times))])
    frame = panel_of(minutes, 0, 1)
    stored = frame.with_columns(pl.col("close").cast(pl.Float32).cast(pl.Float64))
    assert stored["close"].to_list() != frame["close"].to_list()  # the round trip moved the values
    counts = va.kline_counts(minutes, first_ns=T0, end_ns=T0 + 3 * D)
    days = {"AUSDT": {d: (n, c) for d, n, c in counts.days}}
    assert va.close_mismatches(stored, days, PanelConfig(D)) == (2, 0, 0)
    shifted = {"AUSDT": {d: (n, None if c is None else c * 1.0001) for d, (n, c) in days["AUSDT"].items()}}
    assert va.close_mismatches(stored, shifted, PanelConfig(D)) == (2, 2, 0)


def test_close_mismatches_compare_member_rows_only() -> None:
    minutes = klines(full_day(0) + full_day(1) + full_day(2))
    frame = panel_of(minutes, 0, 1).with_columns(pl.Series("member", [True, False]))
    assert va.close_mismatches(frame, {"AUSDT": {}}, PanelConfig(D)) == (1, 1, 1)


def test_funding_counts_reports_the_steps_it_exempts() -> None:
    times = [T0, T0 + 4 * H, T0 + 8 * H, T0 + 16 * H, T0 + 24 * H]
    told = funding(times, [0.0] * 5).with_columns(pl.Series("funding_interval_hours", [4, 4, 4, 8, 8]))
    assert va.funding_counts(told, [(T0, None)]).exempt_steps == 1
    assert va.funding_counts(funding(times, [0.0] * 5), [(T0, None)]).exempt_steps == 0


def test_panel_counts_nulls_returns_and_thin_days() -> None:
    rows: list[dict[str, object]] = []
    for k in range(3):
        for i in range(21):
            close: float | None = 100.0
            if i == 0 and k == 1:
                close = 250.0  # +150 %, then -60 %
            if i == 1 and k == 2:
                close = None
            rows.append(
                {"decision_ns": T0 + k * D, "symbol": f"S{i:02d}", "close": close, "member": not (k == 2 and i > 18)}
            )
    c = va.panel_counts(pl.DataFrame(rows))
    assert c["rows"] == 63
    assert c["nulls"] == {"close": 1}
    assert c["big_returns"] == 1
    assert c["thin_days"] == 1  # the third day has 19 members
    assert c["days"] == 3


def test_panel_counts_refuses_a_frame_without_its_columns() -> None:
    with pytest.raises(ValueError, match="member"):
        va.panel_counts(pl.DataFrame({"decision_ns": [T0], "symbol": ["A"], "close": [1.0]}))


# --- datafill: dead bars counted straight from the 1m rows -----------------------------------------------------------

HOUR = 60 * va.MINUTE_NS


def _minutes(start: int, volumes: list[float]) -> pl.DataFrame:
    n = len(volumes)
    return pl.DataFrame(
        {
            "event_ns": [start + i * va.MINUTE_NS for i in range(n)],
            "close": [100.0] * n,
            "quote_volume": volumes,
        }
    )


def test_dead_bar_counts_names_the_bars_whose_quote_volume_sums_to_zero() -> None:
    # three hours: traded, not traded at all, traded in one minute only
    frame = _minutes(0, [5.0] * 60 + [0.0] * 60 + [0.0] * 59 + [1.0])
    got = va.dead_bar_counts(frame, [(0, None)], HOUR)
    assert got.member_bars == 3
    assert got.dead_starts == (HOUR,)
    assert got.last_live_ns == 2 * HOUR


def test_dead_bar_counts_does_not_count_a_bar_without_any_row() -> None:
    frame = pl.concat([_minutes(0, [0.0] * 60), _minutes(3 * HOUR, [0.0] * 60)])  # hours 1 and 2 have no rows
    got = va.dead_bar_counts(frame, [(0, None)], HOUR)
    assert got.member_bars == 2
    assert got.dead_starts == (0, 3 * HOUR)
    assert got.last_live_ns is None


def test_dead_bar_counts_leaves_out_bars_that_start_outside_the_membership() -> None:
    frame = _minutes(0, [0.0] * 240)
    got = va.dead_bar_counts(frame, [(HOUR, 3 * HOUR)], HOUR)
    assert got.member_bars == 2
    assert got.dead_starts == (HOUR, 2 * HOUR)


def test_dead_bar_counts_groups_by_the_timeframe() -> None:
    # 8 hours: only hour 5 trades. 1h: 7 dead; 4h: the first block dead, the second alive; 1d: alive
    volumes = [0.0] * 300 + [2.0] * 60 + [0.0] * 120
    frame = _minutes(0, volumes)
    spans = [(0, None)]
    assert len(va.dead_bar_counts(frame, spans, HOUR).dead_starts) == 7
    assert va.dead_bar_counts(frame, spans, 4 * HOUR).dead_starts == (0,)
    day = va.dead_bar_counts(frame, spans, va.DAY_NS)
    assert day.member_bars == 1 and day.dead_starts == ()


def test_dead_bar_counts_reports_the_last_live_bar_even_outside_the_membership() -> None:
    """The caller tells a live symbol's empty bar from a delisted tail by the symbol's last traded bar."""
    frame = _minutes(0, [0.0] * 60 + [3.0] * 60)
    got = va.dead_bar_counts(frame, [(0, HOUR)], HOUR)
    assert got.dead_starts == (0,) and got.last_live_ns == HOUR


def test_dead_bar_counts_of_an_empty_frame_or_null_volume() -> None:
    empty = va.dead_bar_counts(_minutes(0, []), [(0, None)], HOUR)
    assert empty.member_bars == 0 and empty.dead_starts == () and empty.last_live_ns is None
    nulls = _minutes(0, [1.0] * 60).with_columns(pl.lit(None, dtype=pl.Float64).alias("quote_volume"))
    got = va.dead_bar_counts(nulls, [(0, None)], HOUR)
    assert got.member_bars == 1 and got.dead_starts == () and got.unknown_bars == 1  # no volume is not "zero"
