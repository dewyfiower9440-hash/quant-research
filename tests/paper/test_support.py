"""tradepath1: what the paper path can reproduce of a validated strategy (`paper.support`). A strategy it cannot
reproduce is refused with its reasons, never traded as something else."""

from __future__ import annotations

import pytest

from quant_research.paper.support import FEED_COLUMNS, unsupported_reasons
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


@pytest.mark.parametrize("timeframe", ["4h", "1d"])
def test_a_timeframe_other_than_one_hour_is_refused(timeframe: str) -> None:
    reasons = unsupported_reasons(_hourly(timeframe=timeframe), lookback_days=45)
    assert any(r.startswith(f"timeframe {timeframe}") for r in reasons)


@pytest.mark.parametrize(
    "op", ["funding_rate", "premium_close", "stable_usd", "mark_close", "oi_value", "spot_close", "quote_volume"]
)
def test_a_column_the_feed_does_not_carry_is_refused_by_name(op: str) -> None:
    assert op not in FEED_COLUMNS
    reasons = unsupported_reasons(_hourly(signal={"op": op}), lookback_days=45)
    assert any(r.startswith("columns") and op in r for r in reasons)


def test_a_rebalance_schedule_and_a_no_trade_band_are_refused() -> None:
    assert any(
        r.startswith("rebalance_bars")
        for r in unsupported_reasons(_hourly(execution__rebalance_bars=24), lookback_days=45)
    )
    assert any(
        r.startswith("min_trade_weight")
        for r in unsupported_reasons(_hourly(execution__min_trade_weight=0.02), lookback_days=45)
    )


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
    spec = _hourly(timeframe="1d", signal={"op": "funding_rate"}, execution__rebalance_bars=7)
    reasons = unsupported_reasons(spec, lookback_days=45)
    assert [r.split(" ")[0].rstrip(":") for r in reasons] == ["timeframe", "columns", "rebalance_bars", "vol_window"]
