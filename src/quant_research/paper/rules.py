"""The execution rules the paper process shares with the backtest engines (tradepath2c, ADR-091). Pure: no I/O.

The rebalance schedule IS the engines' function; the band and the equity are the expressions of
`backtest.engines.run_event` (a same-side change smaller than the band is not traded; weights are fractions of the
strategy's own compounding equity). `tests/paper/test_rules.py` holds them to the engines.

tradepath2d (ADR-092): the stop rules of `run_event` as expressions over one position's state: the re-entry block
(`unblock`), the time stop (`time_stop_due`), the ATR stop (`atr_stop_hit`, `stop_price`), and where a position was
entered, read from the fills (`entries`). `tests/paper/test_stop_rules.py` replays them beside `run_event`.

tradepath3a (ADR-093): the engine's liquidation (`liq_price`, `liquidated`, `liquidation_fee`) and its funding
cash flow (`funding_cash`), by the functions of `backtest.costs` themselves. `tests/paper/
test_liq_funding_rules.py` replays them beside `run_event`."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from quant_research.backtest.costs import CostModel, funding_payment, liquidation_price
from quant_research.backtest.engines import rebalance_schedule

FLAT = 1e-12  # a quantity below this is no position (the ledger's own threshold)


def on_schedule(decisions: npt.NDArray[np.int64], rebalance_bars: int) -> bool:
    """True when the newest decision is a bar on which orders may go out: `(decision // bar) % k == 0`, anchored
    to absolute time, so it does not depend on where the panel starts. No decision = False."""
    if len(decisions) == 0:
        return False
    return bool(rebalance_schedule(decisions, rebalance_bars)[-1])


def strategy_equity(
    capital: float,
    fills: Sequence[tuple[int, str, float, float, float]],
    marks: Mapping[str, float],
    *,
    funding: float = 0.0,
) -> float | None:
    """One strategy's equity: its starting capital, the cash flow of its fills ((at_ns, symbol, signed qty, price,
    fee), as `PaperLedger.strategy_fills` gives them) and its open positions at `marks`. None when a held symbol
    has no mark: an equity with a hole in it sizes nothing. `funding` is the sum of its booked funding cash
    flows (tradepath3a; the engine adds each settlement's payment to its cash)."""
    cash = capital + funding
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


@dataclass(frozen=True, slots=True)
class Entry:
    """Where an open position began: its side, the decision of the order whose fill took the strategy's quantity
    in that symbol from flat (or from the other side) to this side, and that order's average fill price."""

    side: int
    decision_ns: int
    price: float


def _side(qty: float) -> int:
    return 0 if abs(qty) <= FLAT else (1 if qty > 0 else -1)


def entries(fills: Iterable[tuple[str, float, float, int, str]]) -> dict[str, Entry]:
    """The entry of every position one strategy holds now, from its fills in time order ((symbol, signed qty,
    price, the order's decision_ns, client_id), as `PaperLedger.entry_fills` gives them). An order that was
    canceled without a fill is no entry; a same-side fill later (a rebalance) moves neither the decision nor the
    price, as in the engines; the price is the entry ORDER's quantity-weighted fill price (the engines use the
    decision's price: ADR-092)."""
    qty: dict[str, float] = {}
    began: dict[str, tuple[int, int, str]] = {}  # symbol -> side, decision_ns, client_id
    paid: dict[str, tuple[float, float]] = {}  # client_id -> (sum of qty, sum of qty * price)
    for symbol, signed, price, decision_ns, cid in fills:
        q0, n0 = paid.get(cid, (0.0, 0.0))
        paid[cid] = (q0 + abs(signed), n0 + abs(signed) * price)
        before = qty.get(symbol, 0.0)
        qty[symbol] = before + signed
        now = _side(qty[symbol])
        if now == 0:
            began.pop(symbol, None)
        elif now != _side(before):
            began[symbol] = (now, decision_ns, cid)
    out: dict[str, Entry] = {}
    for symbol, (side, decision_ns, cid) in began.items():
        q, n = paid[cid]
        out[symbol] = Entry(side, decision_ns, n / q)
    return out


def unblock(blocked: int, desires: Iterable[int]) -> int:
    """The side that may not be entered again after a stop, carried over the given decisions' desires in order
    (`run_event`: while the desire equals the blocked side it stays blocked and reads as no desire; the first
    desire that differs lifts it). Only decisions the engine would act on are passed: not a dead bar, not a gap."""
    for desire in desires:
        if blocked == 0:
            break
        if desire != blocked:
            blocked = 0
    return blocked


def time_stop_due(
    decision_ns: int,
    entry_decision_ns: int,
    bar_ns: int,
    time_stop_bars: int | None,
    *,
    desire: int,
    side: int,
    on_schedule: bool,
) -> bool:
    """True when a position held for `time_stop_bars` decisions or more is closed by the time stop: on every
    bar, unless this is a rebalance bar whose (unblocked) desire has already left the side (then the ordinary
    exit or flip acts, and nothing is blocked)."""
    if time_stop_bars is None or side == 0:
        return False
    return (decision_ns - entry_decision_ns) // bar_ns >= time_stop_bars and (desire == side or not on_schedule)


def stop_price(entry_price: float, side: int, stop_loss_atr: float | None, atr: float | None) -> float | None:
    """`entry - side * k * ATR` (`run_event`); None without a stop rule, a side or an ATR estimate."""
    if stop_loss_atr is None or atr is None or math.isnan(atr) or side == 0:
        return None
    return entry_price - side * stop_loss_atr * atr


def atr_stop_hit(side: int, stop: float | None, lows: Iterable[float], highs: Iterable[float]) -> bool:
    """True when a bar's range touched the stop: a long's low at or under it, a short's high at or over it
    (`run_event`'s interval check). No stop price (or NaN) is never hit."""
    if side == 0 or stop is None or math.isnan(stop):
        return False
    if side > 0:
        return any(low <= stop for low in lows)
    return any(high >= stop for high in highs)


# --- tradepath3a (ADR-093): the engine's liquidation and funding cash flow -------------------------------
_COST = CostModel()  # the maintenance margin and the liquidation fee are the cost model's priors, as in research


def liq_price(entry_price: float, side: int, weight: float, n_universe: int) -> float:
    """The engine's liquidation price of a position entered at `entry_price` with target weight `weight`:
    isolated margin of equity / n per position, so the leverage is |weight| * n (`engines._liquidation_price`).
    Set at an entry or a flip only; a same-side rebalance leaves it."""
    return liquidation_price(entry_price, side, max(abs(weight) * n_universe, 1e-12), _COST.maintenance_margin)


def liquidated(side: int, liq: float | None, lows: Iterable[float], highs: Iterable[float]) -> bool:
    """True when a MARK range reached the liquidation price: a long's low at or under it, a short's high at or
    over it (the engine's comparison). A missing mark (NaN) or a missing price never liquidates."""
    if liq is None or math.isnan(liq) or side == 0:
        return False
    if side > 0:
        return any(low <= liq for low in lows)
    return any(high >= liq for high in highs)


def liquidation_fee(qty: float, liq: float) -> float:
    """The fee of a liquidation: the cost model's share of the notional at the liquidation price."""
    return _COST.liquidation_fee * abs(qty) * liq


def funding_cash(
    fills: Iterable[tuple[int, str, float, float, float]], symbol: str, event_ns: int, *, price: float, rate: float
) -> tuple[float, float]:
    """(quantity held, cash flow) of one strategy at one settlement: the quantity its fills ((at_ns, symbol,
    signed qty, price, fee), as `PaperLedger.strategy_fills` gives them) had built up to and including
    `event_ns`, and the engine's payment on it (`costs.funding_payment`: a long pays a positive rate). Flat =
    (0, 0)."""
    qty = math.fsum(signed for at_ns, sym, signed, _price, _fee in fills if sym == symbol and at_ns <= event_ns)
    if abs(qty) <= FLAT:
        return 0.0, 0.0
    return qty, funding_payment(qty, price, rate)
