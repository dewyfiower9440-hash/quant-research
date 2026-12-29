"""The execution rules the paper process shares with the backtest engines (tradepath2c, ADR-091). Pure: no I/O.

The rebalance schedule IS the engines' function; the band and the equity are the expressions of
`backtest.engines.run_event` (a same-side change smaller than the band is not traded; weights are fractions of the
strategy's own compounding equity). `tests/paper/test_rules.py` holds them to the engines."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
import numpy.typing as npt

from quant_research.backtest.engines import rebalance_schedule

FLAT = 1e-12  # a quantity below this is no position (the ledger's own threshold)


def on_schedule(decisions: npt.NDArray[np.int64], rebalance_bars: int) -> bool:
    """True when the newest decision is a bar on which orders may go out: `(decision // bar) % k == 0`, anchored
    to absolute time, so it does not depend on where the panel starts. No decision = False."""
    if len(decisions) == 0:
        return False
    return bool(rebalance_schedule(decisions, rebalance_bars)[-1])


def strategy_equity(
    capital: float, fills: Sequence[tuple[int, str, float, float, float]], marks: Mapping[str, float]
) -> float | None:
    """One strategy's equity: its starting capital, the cash flow of its fills ((at_ns, symbol, signed qty, price,
    fee), as `PaperLedger.strategy_fills` gives them) and its open positions at `marks`. None when a held symbol
    has no mark: an equity with a hole in it sizes nothing."""
    cash = capital
    qty: dict[str, float] = {}
    for _at, symbol, signed, price, fee in fills:
        cash -= signed * price + fee
        qty[symbol] = qty.get(symbol, 0.0) + signed
    for symbol, q in qty.items():
        if abs(q) <= FLAT:
            continue
        mark = marks.get(symbol)
        if mark is None:
            return None
        cash += q * mark
    return cash


def band_holds(weight: float, held_qty: float, price: float, equity: float, band: float) -> bool:
    """True when the no-trade band keeps the position as it is: the target and the position are on the same side
    and the weight would move by less than `band` (the engines trade at `>=`). An entry, an exit and a flip are
    never held; neither is anything on an equity that is gone."""
    if band <= 0 or equity <= 0 or weight == 0 or abs(held_qty) <= FLAT or (weight > 0) != (held_qty > 0):
        return False
    return not abs(weight - held_qty * price / equity) >= band
