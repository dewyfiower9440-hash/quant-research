"""tradepath1: what the paper path can reproduce of a validated strategy (`paper.support`). A strategy it cannot
reproduce is refused with its reasons, never traded as something else."""

from __future__ import annotations

import pytest

from quant_research.paper.support import (
    CELL_TIMEFRAMES,
    CELL_WINDOWS,
    FEED_COLUMNS,
    TOP_MS,
    request_top_m,
    unsupported_reasons,
)
from quant_research.strategy.spec import Combiner, StrategySpec, combination
from quant_research.strategy.templates import templates


def _hourly(**changes: object) -> StrategySpec:
    body = templates()["trend"].model_dump(mode="json")
    for path, value in changes.items():
        head, _, leaf = path.partition("__")
        body[head] = {**body[head], leaf: value} if leaf else value
    return StrategySpec.model_validate(body)


def test_a_plain_hourly_price_strategy_is_supported() -> None:
    spec = _hourly()
    assert spec.timeframe == "1h"
    assert unsupported_reasons(spec, lookback_days=45) == ()


def test_a_combination_is_refused_because_paper_cannot_run_its_ingredients() -> None:
    one = _hourly()
    combo = combination((one, _hourly(sizing__vol_window=48)), Combiner(kind="equal"))
    reasons = unsupported_reasons(combo, lookback_days=45)
    assert any(r.startswith("combination") for r in reasons)


@pytest.mark.parametrize("timeframe", ["5m", "15m"])
def test_a_timeframe_the_hourly_kline_bars_cannot_give_is_refused(timeframe: str) -> None:
    """tradepath2b: 4h and 1d are built from D0's klines now; anything under an hour still is not."""
    reasons = unsupported_reasons(_hourly(timeframe=timeframe), lookback_days=45)
    assert any(r.startswith(f"timeframe {timeframe}") for r in reasons)


@pytest.mark.parametrize("timeframe", ["4h", "1d"])
def test_four_hour_and_daily_strategies_are_supported_when_their_windows_fit(timeframe: str) -> None:
    spec = _hourly(timeframe=timeframe, sizing__vol_window=60)  # a v5 daily volatility window
    assert unsupported_reasons(spec, lookback_days=140) == ()


@pytest.mark.parametrize("op", ["volume", "quote_volume", "taker_buy_quote_volume"])
def test_the_traded_volume_columns_are_supported_since_the_feed_reads_klines(op: str) -> None:
    assert op in FEED_COLUMNS
    assert unsupported_reasons(_hourly(signal={"op": op}), lookback_days=45) == ()


def test_a_time_stop_and_an_atr_stop_are_supported_since_the_tick_applies_them() -> None:
    """tradepath2d: the tick applies the stops (`stop_step`), so they are no reason any more (F-035 refused
    them while the tick did not look at `exit`). A time stop longer than the window is fine: the entry is in
    the ledger."""
    assert unsupported_reasons(_hourly(exit={"time_stop_bars": 24}), lookback_days=45) == ()
    assert unsupported_reasons(_hourly(exit={"stop_loss_atr": 2.5}), lookback_days=45) == ()
    assert unsupported_reasons(_hourly(exit={"time_stop_bars": 9000, "stop_loss_atr": 1.0}), lookback_days=45) == ()


def test_a_signal_window_longer_than_the_feed_is_refused_and_one_that_fits_is_not() -> None:
    from quant_research.strategy.s0 import warmup_bars

    def spec(window: int) -> StrategySpec:
        signal = {"op": "zscore", "window": window, "args": [{"op": "close"}]}
        return _hourly(signal=signal, sizing__vol_window=24)

    long = spec(44 * 24)
    assert warmup_bars(long) == 44 * 24
    reasons = unsupported_reasons(long, lookback_days=45)
    assert len(reasons) == 1 and reasons[0].startswith("signal windows")
    assert unsupported_reasons(spec(44 * 24 - 1), lookback_days=45) == ()


def test_an_unknown_judging_universe_is_a_reason() -> None:
    reasons = unsupported_reasons(_hourly(), lookback_days=45, universe_problem="no request")
    assert reasons == ("universe: no request",)


@pytest.mark.parametrize(
    ("kind", "fold"),
    [
        ("precheck", None),
        ("precheck", "anything"),
        ("cell", "c3:momentum@1d|top30|w1:4"),
        ("cell", "c3:momentum@1d|top100|w2:0"),
        ("cell", "run:with:colons:xs_momentum@4h|top30|w2:12"),
        ("cell", "c3:momentum@1d|top50|w1:4"),
        ("cell", "c3:momentum@1d|top30|w1"),
        ("cell", "c3"),
        ("cell", None),
        (None, "c3:momentum@1d|top30|w1:4"),
        ("cell", "c3:m@1d|top30|w9:4"),  # the review's cases: no cell's window, timeframe, or family@timeframe
        ("cell", "c3:m@1d|top30|:4"),
        ("cell", "c3:m@7m|top30|w1:4"),
        ("cell", "c3:m@1d|top100|:0"),
        ("cell", "c3:m@1d@x|top30|w1:4"),
        ("cell", "c3:m|top30|w1:4"),
        ("cell", "c3:m@1d|top0|w1:4"),
    ],
)
def test_the_judging_universe_is_read_exactly_as_the_validator_reads_it(kind: str | None, fold: str | None) -> None:
    from quant_research.search.campaign import TIMEFRAMES, WINDOWS
    from quant_research.search.campaign import TOP_MS as CAMPAIGN_TOP_MS
    from quant_research.validator.process import REQUEST_KINDS, Request, holdout_top_m
    from quant_research.validator.store import ValidatorError

    assert (TOP_MS, CELL_TIMEFRAMES, CELL_WINDOWS) == (CAMPAIGN_TOP_MS, TIMEFRAMES, WINDOWS)
    req = Request(1, 1, "h", "k", 0.0, "r", False, next((k for k in REQUEST_KINDS if k == kind), None), fold)
    try:
        expected: int | str | None = holdout_top_m(req)
    except ValidatorError:
        expected = "refused"
    try:
        got: int | str | None = request_top_m(kind, fold)
    except ValueError:
        got = "refused"
    assert got == expected


@pytest.mark.parametrize(
    "op", ["funding_rate", "premium_close", "stable_usd", "mark_close", "oi_value", "spot_close", "taker_ls"]
)
def test_a_column_the_feed_does_not_carry_is_refused_by_name(op: str) -> None:
    assert op not in FEED_COLUMNS
    reasons = unsupported_reasons(_hourly(signal={"op": op}), lookback_days=45)
    assert any(r.startswith("columns") and op in r for r in reasons)


def test_a_rebalance_schedule_and_a_no_trade_band_are_reproduced_not_refused() -> None:
    """tradepath2c: the tick follows the engines' schedule and band (`tests/paper/test_tick_rules.py`)."""
    assert unsupported_reasons(_hourly(execution__rebalance_bars=24), lookback_days=45) == ()
    assert unsupported_reasons(_hourly(execution__min_trade_weight=0.02), lookback_days=45) == ()


def test_a_vol_window_that_fills_the_decision_window_is_refused_and_one_bar_shorter_is_not() -> None:
    """The tick's panel holds (lookback_days - 1) days of hourly decisions plus one; a window of that many bars
    never gets its estimate (review finding; `tests/paper/test_feed_run.py` pins the same edge against a real tick)."""
    bars = 44 * 24
    assert any(
        r.startswith("vol_window") for r in unsupported_reasons(_hourly(sizing__vol_window=bars), lookback_days=45)
    )
    assert unsupported_reasons(_hourly(sizing__vol_window=bars - 1), lookback_days=45) == ()


def test_the_portfolio_sizing_needs_its_correlation_warm_up_inside_the_feed_too() -> None:
    from quant_research.backtest.market import portfolio_warmup_bars

    window = 900
    assert window < 44 * 24 <= portfolio_warmup_bars(window)
    spec = _hourly(sizing__method="portfolio_vol_target", sizing__vol_window=window)
    assert any(r.startswith("vol_window") for r in unsupported_reasons(spec, lookback_days=45))
    assert unsupported_reasons(_hourly(sizing__vol_window=window), lookback_days=45) == ()


def test_every_reason_of_a_strategy_is_reported_not_only_the_first() -> None:
    spec = _hourly(
        timeframe="15m", signal={"op": "funding_rate"}, execution__rebalance_bars=7, exit={"time_stop_bars": 5}
    )
    reasons = unsupported_reasons(spec, lookback_days=45)
    assert [r.split(" ")[0].rstrip(":") for r in reasons] == ["timeframe", "columns"]
    daily = unsupported_reasons(_hourly(timeframe="1d"), lookback_days=45)  # 96 daily bars do not fit 44 days
    assert len(daily) == 1 and daily[0].startswith("vol_window")


@pytest.mark.parametrize("fold", ["c3:m@1d|top 30|w1:4", "c3:m@1d|top+30|w1:4", "c3:m@1d|top3_0|w1:4"])
def test_a_number_the_validator_would_read_loosely_is_refused_by_paper(fold: str) -> None:
    """`int()` reads these as 30; paper takes digits alone: stricter, never looser."""
    with pytest.raises(ValueError, match="top-M"):
        request_top_m("cell", fold)
