"""What the paper path can reproduce of a validated strategy (tradepath1, tradepath2b). Pure.

The paper decisions read D0's traded 1m klines (`paper.klines`, since tradepath2b): 1h / 4h / 1d bars of open /
high / low / close, volume, quote volume and taker buy quote volume, and what is derived from them. A strategy
that needs anything else is refused with its reasons: it is not decided, gets no orders and is not promoted to
Paper. Saying so is the point: before tradepath1 a combination was compiled as a plain spec (its placeholder has
no entry, so it gave no weight: promoted to Paper and never traded, without a word) and a 1d strategy was skipped
in silence; before tradepath2b a strategy with a time stop or an ATR stop was traded WITHOUT its stop. Each reason
goes away when the paper path learns to do it (plans tradepath3..4; the rebalance schedule and the no-trade
band are reproduced since tradepath2c, the time stop, the ATR stop and the re-entry block since tradepath2d:
`paper.rules`, ADR-092; the liquidation rule of the event engine is NOT reproduced)."""

from __future__ import annotations

import json
from typing import cast

from quant_research.backtest.market import portfolio_warmup_bars
from quant_research.strategy.ops import OPS
from quant_research.strategy.s0 import warmup_bars
from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec

HOUR_NS = 3_600 * 10**9
DAY_NS = 24 * HOUR_NS
# the bar columns the kline feed carries with the backtest's meaning (traded values since tradepath2b)
FEED_COLUMNS = frozenset({"open", "high", "low", "close", "atr", "volume", "quote_volume", "taker_buy_quote_volume"})
PAPER_TIMEFRAMES = ("1h", "4h", "1d")  # whole hours: the kline reader gives hourly bars
# `search.campaign` TOP_MS / TIMEFRAMES / WINDOWS: what a cell key can name (a test holds them together)
TOP_MS = (30, 100)
CELL_TIMEFRAMES = ("1h", "4h", "1d")
CELL_WINDOWS = ("w2", "w1")


def request_top_m(kind: str | None, fold: str | None) -> int | None:
    """The universe a passed request was judged on, by the validator's rule (`validator.process.holdout_top_m`,
    ADR-081 addendum 1; kept here so the paper process does not import the validator's judging code, and held to
    it by a test): a precheck request on all members (None), a cell request on its cell's top-M, read from the
    fold `<run id>:<cell key>:<pull>` (top 100 = all members = None). Raises ValueError for a request that names
    no universe: the strategy is then refused, never traded on a guessed one. Never looser than the validator's
    reading (`search.campaign.Cell.parse`: the timeframe and the window must be a cell's); stricter only in the
    number's spelling (digits alone)."""
    if kind == "precheck":
        return None
    if kind != "cell":
        raise ValueError(f"request kind {kind!r} names no universe")
    run_id, _, rest = (fold or "").partition(":")
    key, _, pull = rest.rpartition(":")
    parts = key.split("|")
    space = parts[0].split("@")
    if not run_id or not pull.isdigit() or len(parts) != 3 or len(space) != 2:
        raise ValueError(f"fold {fold!r} is not <run id>:<cell key>:<pull>")
    if space[1] not in CELL_TIMEFRAMES or parts[2] not in CELL_WINDOWS:
        raise ValueError(f"fold {fold!r}: {key!r} is no cell (timeframe {CELL_TIMEFRAMES}, window {CELL_WINDOWS})")
    top = parts[1].removeprefix("top")
    if not top.isdigit() or int(top) not in TOP_MS:
        raise ValueError(f"fold {fold!r}: {parts[1]!r} is no cell's top-M {TOP_MS}")
    return None if int(top) == max(TOP_MS) else int(top)


PAPER_UNIVERSE = "v3"  # the members the tick decides on (`validator.process.VALIDATOR_UNIVERSE`; a test holds them)


def request_universe(config_json: str | None) -> str | None:
    """The universe a request's trial searched on, by the validator's reading (`validator.process.
    searched_universe`, kept here like `request_top_m` and held to it by a test): the experiment config's
    `universe`, "v1" when the key is absent, None when the config is missing, unreadable or names no string."""
    if config_json is None:
        return None
    try:
        config = json.loads(config_json)
    except (ValueError, RecursionError):  # nested too deep is unreadable too (security audit, univ3b)
        return None
    if not isinstance(config, dict):
        return None
    named = cast(dict[str, object], config).get("universe", "v1")
    # a rule's name is a few letters: anything longer is not a name, and is never echoed into a message
    return named if isinstance(named, str) and len(named) <= 16 else None


def request_universe_problem(config_json: str | None) -> str | None:
    """Why a passed request is not traded on the paper members, or None (univ3b, ADR-096 decision 7): a strategy
    found and judged on other members than v3's is reported, never traded on members it did not pass on."""
    found = request_universe(config_json)
    if found == PAPER_UNIVERSE:
        return None
    what = "an unreadable experiment config" if found is None else f"universe {found}"
    return f"the request was searched on {what}, the paper members are {PAPER_UNIVERSE}"


def data_columns(spec: StrategySpec) -> frozenset[str]:
    """The panel columns the spec's data operators read, ingredients included (the same reading as
    `search.precheck.data_columns`, kept here so the paper process does not import the search package)."""
    text = spec.model_dump_json()
    return frozenset(
        op.column for name, op in OPS.items() if op.kind == "data" and op.column and f'"op":"{name}"' in text
    )


def unsupported_reasons(
    spec: StrategySpec, *, lookback_days: int, universe_problem: str | None = None
) -> tuple[str, ...]:
    """Every reason the paper path cannot reproduce `spec`; empty when it can. `lookback_days` is the feed's
    history (`PaperConfig.lookback_days`); `universe_problem` says why the universe the strategy was judged on is
    not known (`request_top_m`)."""
    reasons: list[str] = []
    if universe_problem is not None:
        reasons.append(f"universe: {universe_problem}")
    if spec.components:
        reasons.append(
            "combination: the paper path runs one signal; the placeholder has no entry, so it would hold nothing"
        )
    if spec.timeframe not in PAPER_TIMEFRAMES:
        reasons.append(f"timeframe {spec.timeframe}: the paper feed gives bars of {', '.join(PAPER_TIMEFRAMES)}")
    if missing := sorted(data_columns(spec) - FEED_COLUMNS):
        reasons.append(f"columns the paper feed does not carry: {', '.join(missing)}")
    # tradepath2c: the rebalance schedule and the no-trade band are reproduced (`paper.rules`), no longer refused
    # tradepath2d: the time stop and the ATR stop are applied by the tick (`paper.run.stop_step`), no longer
    # refused (tradepath2b refused them: before it such a strategy was traded without its stop, F-035)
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
    # tradepath2b: the signal's own windows (nested ones add up) were not looked at; a signal still warming up at
    # the newest decision gives no view there, and the strategy would hold nothing without a word
    need = warmup_bars(spec)
    if need > warm_up and need * TIMEFRAME_NS[spec.timeframe] >= (lookback_days - 1) * DAY_NS:
        reasons.append(
            f"signal windows: they need {need} bars, more than the {lookback_days - 1} days of decisions the feed gives"
        )
    return tuple(reasons)
