"""What the paper path can reproduce of a validated strategy (tradepath1). Pure.

The paper feed is hourly mid bars built from bookTicker quotes (`paper.feed`): open / high / low / close and what is
derived from them. A strategy that needs anything else is refused with its reasons: it is not decided, gets no
orders and is not promoted to Paper. Saying so is the point: before this a combination was compiled as a plain
spec (its placeholder has no entry, so it gave no weight: promoted to Paper and never traded, without a word), a 1d
strategy was skipped in silence. Each reason goes away when the paper path learns to do it (plans tradepath2..4)."""

from __future__ import annotations

from quant_research.backtest.market import portfolio_warmup_bars
from quant_research.strategy.ops import OPS
from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec

HOUR_NS = 3_600 * 10**9
DAY_NS = 24 * HOUR_NS
# the bar columns the feed carries with the backtest's meaning. Its `volume` / `quote_volume` are quote-sample
# counts and displayed notional, not traded volume, so a spec that reads them is refused too
FEED_COLUMNS = frozenset({"open", "high", "low", "close", "atr"})


def data_columns(spec: StrategySpec) -> frozenset[str]:
    """The panel columns the spec's data operators read, ingredients included (the same reading as
    `search.precheck.data_columns`, kept here so the paper process does not import the search package)."""
    text = spec.model_dump_json()
    return frozenset(
        op.column for name, op in OPS.items() if op.kind == "data" and op.column and f'"op":"{name}"' in text
    )


def unsupported_reasons(spec: StrategySpec, *, lookback_days: int) -> tuple[str, ...]:
    """Every reason the paper path cannot reproduce `spec`; empty when it can. `lookback_days` is the feed's
    history (`PaperConfig.lookback_days`)."""
    reasons: list[str] = []
    if spec.components:
        reasons.append(
            "combination: the paper path runs one signal; the placeholder has no entry, so it would hold nothing"
        )
    if TIMEFRAME_NS[spec.timeframe] != HOUR_NS:
        reasons.append(f"timeframe {spec.timeframe}: the paper feed decides hourly")
    if missing := sorted(data_columns(spec) - FEED_COLUMNS):
        reasons.append(f"columns the paper feed does not carry: {', '.join(missing)}")
    if spec.execution.rebalance_bars != 1:
        reasons.append(f"rebalance_bars {spec.execution.rebalance_bars}: paper orders at every tick")
    if spec.execution.min_trade_weight != 0.0:
        reasons.append(f"min_trade_weight {spec.execution.min_trade_weight}: paper has no no-trade band")
    window = spec.sizing.vol_window
    warm_up = portfolio_warmup_bars(window) if spec.sizing.method == "portfolio_vol_target" else window
    # the tick's panel holds (lookback_days - 1) days of decisions plus one (`paper.run.tick`). Measured on a 4-day
    # feed, each window on a fresh ledger: 72 bars still order (the estimate appears at the last decision only),
    # 73 never do. The check is on the safe side by that bar: no allowed window is without orders (windows 50..99
    # tried), one orderable edge window is refused. The exact edge of `portfolio_vol_target` is not measured
    # (one review run saw a bar or two of slack, another fixture showed no edge at all).
    if warm_up * TIMEFRAME_NS[spec.timeframe] >= (lookback_days - 1) * DAY_NS:
        reasons.append(
            f"vol_window {window}: its warm-up ({warm_up} bars) does not fit the {lookback_days - 1} days of "
            "decisions the feed gives, no weight would ever be given"
        )
    return tuple(reasons)
