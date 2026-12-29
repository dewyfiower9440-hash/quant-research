"""ledger.db: hash-chained journal of every order event, with order / fill / position projections
(Phase 6 step 13; design v2.1 §4 K, §11 "주문 멱등", "상태가 불확실하면 조회만 하고 재전송 금지").

- Every state change is appended to the journal first (SHA-256 chain), then projected.
- `client_id` is the primary key: submitting the same id twice is a no-op that returns the existing order.
- An order whose venue state is unknown (timeout, lost ack) moves to UNCERTAIN: it may be QUERIED and later
  acked / filled / canceled, but never re-submitted and never replaced by a new order for the same intent.
- `verify_chain` recomputes the chain; `reconcile` compares the position projection with the fills."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal, cast

from quant_research.adapters.sqlite import connect, migrate
from quant_research.errors import AppError

GENESIS = "0" * 64
OrderState = Literal["PENDING_SUBMIT", "ACKED", "PARTIALLY_FILLED", "FILLED", "CANCELED", "REJECTED", "UNCERTAIN"]
Side = Literal["buy", "sell"]
TRANSITIONS: dict[OrderState, frozenset[OrderState]] = {
    "PENDING_SUBMIT": frozenset({"ACKED", "REJECTED", "UNCERTAIN", "CANCELED"}),
    "ACKED": frozenset({"PARTIALLY_FILLED", "FILLED", "CANCELED", "UNCERTAIN"}),
    "PARTIALLY_FILLED": frozenset({"PARTIALLY_FILLED", "FILLED", "CANCELED", "UNCERTAIN"}),
    "UNCERTAIN": frozenset({"ACKED", "PARTIALLY_FILLED", "FILLED", "CANCELED", "REJECTED"}),  # resolved by a query
    "FILLED": frozenset(),
    "CANCELED": frozenset(),
    "REJECTED": frozenset(),
}


class LedgerError(AppError):
    """An order event that the ledger rules refuse."""


@dataclass(frozen=True, slots=True)
class OrderIntent:
    client_id: str
    run_id: str
    spec_hash: str
    venue: str
    symbol: str
    side: Side
    qty: float
    limit_price: float | None
    reduce_only: bool
    decision_ns: int


@dataclass(frozen=True, slots=True)
class OrderRow:
    client_id: str
    symbol: str
    side: Side
    qty: float
    filled_qty: float
    state: OrderState
    limit_price: float | None
    venue_order_id: str | None


@dataclass(frozen=True, slots=True)
class Position:
    symbol: str
    qty: float
    avg_price: float
    realized_pnl: float
    fees: float


def chain_hash(prev_hash: str, kind: str, ref: str, payload: str, at_ns: int) -> str:
    return hashlib.sha256(f"{prev_hash}|{kind}|{ref}|{payload}|{at_ns}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class LastOrder:
    state: OrderState
    filled_qty: float
    reduce_only: bool
    qty: float
    decision_ns: int


@dataclass(frozen=True, slots=True)
class StopState:
    """One strategy's stop state in one symbol (tradepath2d, ADR-092; table `stop_state`). `side` 0 = no position
    (the row stays while a side is blocked); `stop_hit` = a stop fired and the position is still to be closed.
    Since tradepath3a (ADR-093) every strategy's position has one: `liq_price` = the engine's liquidation price,
    `liq_evaluated_ns` = the last mark minute read against it."""

    side: int
    entry_decision_ns: int | None
    entry_price: float | None
    stop_price: float | None
    stop_hit: bool
    blocked: int
    evaluated_ns: int
    # tradepath3a (ADR-093): the position's liquidation price (None = not placed) and the open time of the
    # newest mark minute the liquidation check has read (a cursor, like evaluated_ns)
    liq_price: float | None = None
    liq_evaluated_ns: int | None = None


@dataclass(frozen=True, slots=True)
class FundingPayment:
    """One strategy's cash flow at one funding settlement (tradepath3a, ADR-093; table `funding_payment`):
    `amount` = -qty * price * rate, `price_source` "mark" (the 1m mark open of the settlement's minute) or
    "record" (the mark price in the exchange's settlement record)."""

    spec_hash: str
    symbol: str
    event_ns: int
    rate: float
    price: float
    price_source: str
    qty: float
    amount: float


class PaperLedger:
    def __init__(self, conn: sqlite3.Connection, *, now_ns: Callable[[], int] = time.time_ns) -> None:
        self.conn = conn
        self.now_ns = now_ns

    @classmethod
    def open(cls, path: Path, *, now_ns: Callable[[], int] = time.time_ns) -> PaperLedger:
        conn = connect(path)
        migrate(conn, "quant_research.paper")
        return cls(conn, now_ns=now_ns)

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def transaction(self) -> Generator[None]:
        """One transaction; inside another one it only joins it (tradepath3a: a liquidation writes its
        order, fill and state together), so the outermost block commits or rolls everything back."""
        if self.conn.in_transaction:
            yield
            return
        self.conn.execute("begin immediate")
        try:
            yield
            self.conn.execute("commit")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("rollback")
            raise

    # ------------------------------------------------------------------ journal
    def _append(self, kind: str, ref: str, payload: Mapping[str, object]) -> int:
        prev = self.conn.execute("select hash from journal order by seq desc limit 1").fetchone()
        prev_hash = str(prev[0]) if prev is not None else GENESIS
        body = json.dumps(dict(payload), sort_keys=True, default=str)
        at = self.now_ns()
        cur = self.conn.execute(
            "insert into journal(kind, ref, payload_json, at_ns, prev_hash, hash) values (?,?,?,?,?,?)",
            (kind, ref, body, at, prev_hash, chain_hash(prev_hash, kind, ref, body, at)),
        )
        return int(cur.lastrowid or 0)

    def verify_chain(self) -> tuple[bool, str]:
        prev = GENESIS
        for seq, kind, ref, payload, at, prev_hash, h in self.conn.execute(
            "select seq, kind, ref, payload_json, at_ns, prev_hash, hash from journal order by seq"
        ):
            if prev_hash != prev:
                return False, f"seq {seq}: broken link"
            if h != chain_hash(prev, str(kind), str(ref), str(payload), int(at)):
                return False, f"seq {seq}: hash mismatch"
            prev = str(h)
        return True, "ok"

    # ------------------------------------------------------------------ orders
    def order(self, client_id: str) -> OrderRow | None:
        row = self.conn.execute(
            "select client_id, symbol, side, qty, filled_qty, state, limit_price, venue_order_id from order_ "
            "where client_id = ?",
            (client_id,),
        ).fetchone()
        if row is None:
            return None
        return OrderRow(
            str(row[0]),
            str(row[1]),
            cast(Side, str(row[2])),
            float(row[3]),
            float(row[4]),
            cast(OrderState, str(row[5])),
            None if row[6] is None else float(row[6]),
            None if row[7] is None else str(row[7]),
        )

    def submit(self, intent: OrderIntent) -> OrderRow:
        """Idempotent: an existing client_id returns the existing order unchanged (never a second order)."""
        existing = self.order(intent.client_id)
        if existing is not None:
            return existing
        if intent.qty <= 0:
            raise LedgerError(f"order {intent.client_id}: qty must be > 0")
        now = self.now_ns()
        with self.transaction():
            self._append("order", intent.client_id, asdict(intent))
            self.conn.execute(
                "insert into order_(client_id, run_id, spec_hash, venue, symbol, side, qty, limit_price, reduce_only, "
                "state, decision_ns, created_ns, updated_ns) values (?,?,?,?,?,?,?,?,?,'PENDING_SUBMIT',?,?,?)",
                (
                    intent.client_id,
                    intent.run_id,
                    intent.spec_hash,
                    intent.venue,
                    intent.symbol,
                    intent.side,
                    intent.qty,
                    intent.limit_price,
                    int(intent.reduce_only),
                    intent.decision_ns,
                    now,
                    now,
                ),
            )
        return cast(OrderRow, self.order(intent.client_id))

    def _move(
        self,
        client_id: str,
        dst: OrderState,
        kind: str,
        payload: Mapping[str, object],
        *,
        also: tuple[str, tuple[object, ...]] | None = None,
    ) -> OrderRow:
        cur = self.order(client_id)
        if cur is None:
            raise LedgerError(f"unknown order {client_id}")
        if dst not in TRANSITIONS[cur.state]:
            raise LedgerError(f"order {client_id}: {cur.state} -> {dst} is not allowed")
        with self.transaction():
            self._append(kind, client_id, {"from": cur.state, "to": dst, **payload})
            self.conn.execute(
                "update order_ set state = ?, updated_ns = ? where client_id = ?", (dst, self.now_ns(), client_id)
            )
            if also is not None:
                self.conn.execute(also[0], also[1])
        return cast(OrderRow, self.order(client_id))

    def ack(self, client_id: str, venue_order_id: str) -> OrderRow:
        """ACKED and the venue id in ONE transaction (review: a crash between them left an ACKED order without id)."""
        return self._move(
            client_id,
            "ACKED",
            "ack",
            {"venue_order_id": venue_order_id},
            also=("update order_ set venue_order_id = ? where client_id = ?", (venue_order_id, client_id)),
        )

    def reject(self, client_id: str, why: str) -> OrderRow:
        return self._move(client_id, "REJECTED", "reject", {"why": why})

    def cancel(self, client_id: str, why: str) -> OrderRow:
        return self._move(client_id, "CANCELED", "cancel", {"why": why})

    def mark_uncertain(self, client_id: str, why: str) -> OrderRow:
        """The venue state is unknown: query only from here on (§11); a resubmit is refused by `submit`."""
        return self._move(client_id, "UNCERTAIN", "uncertain", {"why": why})

    def fill(
        self,
        client_id: str,
        qty: float,
        price: float,
        *,
        fee: float,
        liquidity: str,
        at_ns: int,
        forced: bool = False,
        liquidated: bool = False,
    ) -> OrderRow:
        """`forced` (tradepath2c): booked without a quote, at the last close the paper process knew.
        `liquidated` (tradepath3a): booked at the position's liquidation price because the mark reached it.
        The journal entry says either; an ordinary fill's entry is unchanged."""
        cur = self.order(client_id)
        if cur is None:
            raise LedgerError(f"unknown order {client_id}")
        if qty <= 0 or price <= 0:
            raise LedgerError(f"order {client_id}: fill qty and price must be > 0")
        if cur.filled_qty + qty > cur.qty + 1e-12:
            raise LedgerError(f"order {client_id}: fill {qty} exceeds the remaining {cur.qty - cur.filled_qty}")
        done = cur.filled_qty + qty >= cur.qty - 1e-12
        dst: OrderState = "FILLED" if done else "PARTIALLY_FILLED"
        if dst not in TRANSITIONS[cur.state]:
            raise LedgerError(f"order {client_id}: {cur.state} -> {dst} is not allowed")
        with self.transaction():
            payload: dict[str, object] = {
                "qty": qty,
                "price": price,
                "fee": fee,
                "liquidity": liquidity,
                "at_ns": at_ns,
            }
            if forced:
                payload["forced"] = True
            if liquidated:
                payload["liquidated"] = True
            self._append("fill", client_id, payload)
            self.conn.execute(
                "insert into fill(client_id, qty, price, fee, at_ns, liquidity, forced, liquidated) "
                "values (?,?,?,?,?,?,?,?)",
                (client_id, qty, price, fee, at_ns, liquidity, int(forced), int(liquidated)),
            )
            self.conn.execute(
                "update order_ set state = ?, filled_qty = filled_qty + ?, updated_ns = ? where client_id = ?",
                (dst, qty, self.now_ns(), client_id),
            )
            self._apply_position(cur.symbol, cur.side, qty, price, fee)
        return cast(OrderRow, self.order(client_id))

    # ------------------------------------------------------------------ positions
    def _apply_position(self, symbol: str, side: Side, qty: float, price: float, fee: float) -> None:
        pos = self.position(symbol)
        signed = qty if side == "buy" else -qty
        if pos is None:
            new_qty, avg, realized = signed, price, 0.0
        else:
            same_sign = pos.qty == 0 or (pos.qty > 0) == (signed > 0)
            if same_sign:
                total = pos.qty + signed
                avg = (pos.avg_price * abs(pos.qty) + price * abs(signed)) / abs(total) if total else price
                new_qty, realized = total, 0.0
            else:
                closed = min(abs(pos.qty), abs(signed))
                realized = closed * (price - pos.avg_price) * (1 if pos.qty > 0 else -1)
                new_qty = pos.qty + signed
                avg = pos.avg_price if abs(new_qty) < abs(pos.qty) else price
        now = self.now_ns()
        self.conn.execute(
            "insert into position(symbol, qty, avg_price, realized_pnl, fees, updated_ns) values (?,?,?,?,?,?) "
            "on conflict(symbol) do update set qty = excluded.qty, avg_price = excluded.avg_price, "
            "realized_pnl = position.realized_pnl + ?, fees = position.fees + ?, updated_ns = excluded.updated_ns",
            (symbol, new_qty, avg, realized, fee, now, realized, fee),
        )
        self._append("position", symbol, {"qty": new_qty, "avg_price": avg, "realized": realized, "fee": fee})

    def position(self, symbol: str) -> Position | None:
        row = self.conn.execute(
            "select symbol, qty, avg_price, realized_pnl, fees from position where symbol = ?", (symbol,)
        ).fetchone()
        return (
            None if row is None else Position(str(row[0]), float(row[1]), float(row[2]), float(row[3]), float(row[4]))
        )

    def strategy_positions(self) -> dict[tuple[str, str], float]:
        """(spec_hash, symbol) -> signed quantity from the fills of that strategy's orders (the account-level
        `position` table nets all strategies; each strategy plans against its own quantity)."""
        out: dict[tuple[str, str], float] = {}
        for spec_hash, symbol, side, qty in self.conn.execute(
            "select o.spec_hash, o.symbol, o.side, f.qty from fill f join order_ o using (client_id) order by f.fill_id"
        ):
            key = (str(spec_hash), str(symbol))
            out[key] = out.get(key, 0.0) + (float(qty) if side == "buy" else -float(qty))
        return {k: v for k, v in out.items() if abs(v) > 1e-12}

    def strategy_open_qty(self) -> dict[tuple[str, str], float]:
        """(spec_hash, symbol) -> signed remaining quantity of that strategy's open orders (planned, not filled)."""
        out: dict[tuple[str, str], float] = {}
        for spec_hash, symbol, side, qty, filled in self.conn.execute(
            "select spec_hash, symbol, side, qty, filled_qty from order_ "
            "where state in ('PENDING_SUBMIT','ACKED','PARTIALLY_FILLED','UNCERTAIN')"
        ):
            key = (str(spec_hash), str(symbol))
            rest = float(qty) - float(filled)
            out[key] = out.get(key, 0.0) + (rest if side == "buy" else -rest)
        return out

    def last_order(self, spec_hash: str, symbol: str) -> LastOrder | None:
        """The newest order of one strategy in one symbol."""
        row = self.conn.execute(
            "select state, filled_qty, reduce_only, qty, decision_ns from order_ "
            "where spec_hash = ? and symbol = ? "
            "order by created_ns desc, rowid desc limit 1",
            (spec_hash, symbol),
        ).fetchone()
        if row is None:
            return None
        state = cast(OrderState, str(row[0]))
        return LastOrder(state, float(row[1]), bool(row[2]), float(row[3]), int(row[4]))

    def entry_fills(self, spec_hash: str) -> list[tuple[str, float, float, int, str]]:
        """(symbol, signed qty, price, the order's decision_ns, client_id) of one strategy's fills, in time order:
        what `paper.rules.entries` reads a position's entry from (tradepath2d)."""
        return [
            (str(sym), float(q) if side == "buy" else -float(q), float(px), int(decision), str(cid))
            for sym, side, q, px, decision, cid in self.conn.execute(
                "select o.symbol, o.side, f.qty, f.price, o.decision_ns, o.client_id "
                "from fill f join order_ o using (client_id) where o.spec_hash = ? order by f.at_ns, f.fill_id",
                (spec_hash,),
            )
        ]

    def stop_states(self, spec_hash: str) -> dict[str, StopState]:
        """symbol -> the stop state of one strategy (tradepath2d, ADR-092)."""
        return {
            str(r[0]): StopState(
                int(r[1]),
                None if r[2] is None else int(r[2]),
                None if r[3] is None else float(r[3]),
                None if r[4] is None else float(r[4]),
                bool(r[5]),
                int(r[6]),
                int(r[7]),
                None if r[8] is None else float(r[8]),
                None if r[9] is None else int(r[9]),
            )
            for r in self.conn.execute(
                "select symbol, side, entry_decision_ns, entry_price, stop_price, stop_hit, blocked, evaluated_ns, "
                "liq_price, liq_evaluated_ns from stop_state where spec_hash = ?",
                (spec_hash,),
            )
        }

    def set_stop_state(self, spec_hash: str, symbol: str, state: StopState) -> None:
        """Write one stop state. A change of anything but the cursor (`evaluated_ns`) is journaled as a `note`
        with ref `stop:<spec_hash>:<symbol>`; an unchanged state writes nothing."""
        self.set_stop_states(spec_hash, {symbol: state})

    def set_stop_states(self, spec_hash: str, states: Mapping[str, StopState]) -> None:
        """`set_stop_state` for several symbols of one strategy, in ONE transaction: a decision's stop step is
        kept whole or not at all."""
        before = self.stop_states(spec_hash)
        changed = {s: st for s, st in sorted(states.items()) if before.get(s) != st}
        if not changed:
            return
        with self.transaction():
            for symbol, state in changed.items():
                self._put_stop_state(spec_hash, symbol, state, before.get(symbol))

    def _put_stop_state(self, spec_hash: str, symbol: str, state: StopState, old: StopState | None) -> None:
        cursors = {"evaluated_ns": state.evaluated_ns, "liq_evaluated_ns": state.liq_evaluated_ns}
        if old is None or replace(old, **cursors) != state:
            body: dict[str, object] = {
                "side": state.side,
                "entry_decision_ns": state.entry_decision_ns,
                "entry_price": state.entry_price,
                "stop_price": state.stop_price,
                "stop_hit": state.stop_hit,
                "blocked": state.blocked,
            }
            if state.liq_price is not None:  # a state without one is journaled as before tradepath3a
                body["liq_price"] = state.liq_price
            self._append("note", f"stop:{spec_hash}:{symbol}", body)
        self.conn.execute(
            "insert into stop_state(spec_hash, symbol, side, entry_decision_ns, entry_price, stop_price, "
            "stop_hit, blocked, evaluated_ns, updated_ns, liq_price, liq_evaluated_ns) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?) "
            "on conflict(spec_hash, symbol) do update set side = excluded.side, "
            "entry_decision_ns = excluded.entry_decision_ns, entry_price = excluded.entry_price, "
            "stop_price = excluded.stop_price, stop_hit = excluded.stop_hit, blocked = excluded.blocked, "
            "evaluated_ns = excluded.evaluated_ns, updated_ns = excluded.updated_ns, "
            "liq_price = excluded.liq_price, liq_evaluated_ns = excluded.liq_evaluated_ns",
            (
                spec_hash,
                symbol,
                state.side,
                state.entry_decision_ns,
                state.entry_price,
                state.stop_price,
                int(state.stop_hit),
                state.blocked,
                state.evaluated_ns,
                self.now_ns(),
                state.liq_price,
                state.liq_evaluated_ns,
            ),
        )

    # ------------------------------------------------------------------ funding (tradepath3a, ADR-093)
    def book_funding(self, payment: FundingPayment) -> bool:
        """Book one strategy's cash flow at one settlement, once: False (nothing written) when that strategy,
        symbol and settlement is booked already. Journaled as a `note` with ref
        `funding:<spec_hash>:<symbol>:<event_ns>`."""
        values = (payment.rate, payment.price, payment.qty, payment.amount)
        if not all(math.isfinite(v) for v in values):
            raise ValueError(f"funding payment {payment.symbol}@{payment.event_ns}: every value must be finite")
        if payment.price_source not in ("mark", "record"):
            raise ValueError(f"funding payment price_source must be mark or record, got {payment.price_source!r}")
        key = (payment.spec_hash, payment.symbol, payment.event_ns)
        seen = self.conn.execute(
            "select 1 from funding_payment where spec_hash = ? and symbol = ? and event_ns = ?", key
        ).fetchone()
        if seen is not None:
            return False
        with self.transaction():
            self._append(
                "note",
                f"funding:{payment.spec_hash}:{payment.symbol}:{payment.event_ns}",
                {
                    "rate": payment.rate,
                    "price": payment.price,
                    "price_source": payment.price_source,
                    "qty": payment.qty,
                    "amount": payment.amount,
                },
            )
            self.conn.execute(
                "insert into funding_payment(spec_hash, symbol, event_ns, rate, price, price_source, qty, amount, "
                "booked_ns) values (?,?,?,?,?,?,?,?,?)",
                (*key, payment.rate, payment.price, payment.price_source, payment.qty, payment.amount, self.now_ns()),
            )
        return True

    def funding_total(self, spec_hash: str) -> float:
        """The sum of one strategy's booked funding cash flows (what `paper.rules.strategy_equity` adds)."""
        rows = self.conn.execute("select amount from funding_payment where spec_hash = ?", (spec_hash,))
        return math.fsum(float(a) for (a,) in rows)

    def funding_booked(self, spec_hash: str) -> set[tuple[str, int]]:
        """(symbol, event_ns) of every settlement booked for one strategy."""
        rows = self.conn.execute("select symbol, event_ns from funding_payment where spec_hash = ?", (spec_hash,))
        return {(str(s), int(t)) for s, t in rows}

    def liquidations(self, spec_hash: str) -> int:
        """How many of one strategy's fills were liquidations."""
        row = self.conn.execute(
            "select count(*) from fill f join order_ o using (client_id) where o.spec_hash = ? and f.liquidated = 1",
            (spec_hash,),
        ).fetchone()
        return int(row[0])

    def strategy_fills(self, spec_hash: str) -> list[tuple[int, str, float, float, float]]:
        """(at_ns, symbol, signed qty, price, fee) of one strategy's fills, in time order."""
        return [
            (int(at), str(sym), float(q) if side == "buy" else -float(q), float(px), float(fee))
            for at, sym, side, q, px, fee in self.conn.execute(
                "select f.at_ns, o.symbol, o.side, f.qty, f.price, f.fee from fill f join order_ o using (client_id) "
                "where o.spec_hash = ? order by f.at_ns, f.fill_id",
                (spec_hash,),
            )
        ]

    def realized_since(self, since_ns: int) -> float:
        """Account-level realized P&L net of fees booked at or after `since_ns` (journal position events), plus
        the funding cash flows booked since then (tradepath3a; by the time they were booked)."""
        total = 0.0
        for (payload,) in self.conn.execute(
            "select payload_json from journal where kind = 'position' and at_ns >= ?", (since_ns,)
        ):
            body = cast(dict[str, float], json.loads(str(payload)))
            total += float(body.get("realized", 0.0)) - float(body.get("fee", 0.0))
        for (amount,) in self.conn.execute("select amount from funding_payment where booked_ns >= ?", (since_ns,)):
            total += float(amount)
        return total

    def orders_since(self, since_ns: int) -> int:
        row = self.conn.execute("select count(*) from order_ where created_ns >= ?", (since_ns,)).fetchone()
        return int(row[0])

    def positions(self) -> dict[str, Position]:
        rows = self.conn.execute("select symbol, qty, avg_price, realized_pnl, fees from position").fetchall()
        return {str(r[0]): Position(str(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in rows}

    def reconcile(self) -> list[str]:
        """Positions recomputed from the fills must equal the projection (a mismatch means: stop, §11)."""
        rebuilt: dict[str, float] = {}
        for symbol, side, qty in self.conn.execute(
            "select o.symbol, o.side, f.qty from fill f join order_ o using (client_id) order by f.fill_id"
        ):
            rebuilt[str(symbol)] = rebuilt.get(str(symbol), 0.0) + (float(qty) if side == "buy" else -float(qty))
        problems: list[str] = []
        for symbol, pos in self.positions().items():
            if abs(rebuilt.get(symbol, 0.0) - pos.qty) > 1e-9:
                problems.append(f"{symbol}: projection {pos.qty} != fills {rebuilt.get(symbol, 0.0)}")
        for symbol, qty in rebuilt.items():
            if symbol not in self.positions() and abs(qty) > 1e-9:
                problems.append(f"{symbol}: fills {qty} but no position row")
        return problems

    def open_orders_of(self, spec_hash: str, symbol: str) -> list[tuple[str, int]]:
        """(client id, decision_ns) of one strategy's open orders in one symbol, oldest first (tradepath3a)."""
        rows = self.conn.execute(
            "select client_id, decision_ns from order_ where spec_hash = ? and symbol = ? "
            "and state in ('PENDING_SUBMIT','ACKED','PARTIALLY_FILLED','UNCERTAIN') order by created_ns",
            (spec_hash, symbol),
        )
        return [(str(r[0]), int(r[1])) for r in rows]

    def oldest_open_decisions(self) -> dict[tuple[str, str], int]:
        """(spec hash, symbol) -> the earliest decision_ns among that strategy's open orders in the symbol
        (tradepath3a: a settlement at or after it cannot be booked yet)."""
        rows = self.conn.execute(
            "select spec_hash, symbol, min(decision_ns) from order_ "
            "where state in ('PENDING_SUBMIT','ACKED','PARTIALLY_FILLED','UNCERTAIN') group by spec_hash, symbol"
        )
        return {(str(r[0]), str(r[1])): int(r[2]) for r in rows}

    def strategies_with_fills(self) -> list[str]:
        """The spec hash of every strategy that has a fill (tradepath3a: whose funding is to be booked)."""
        rows = self.conn.execute(
            "select distinct o.spec_hash from fill f join order_ o using (client_id) order by o.spec_hash"
        )
        return [str(r[0]) for r in rows]

    def open_orders(self) -> list[OrderRow]:
        rows = self.conn.execute(
            "select client_id from order_ where state in ('PENDING_SUBMIT','ACKED','PARTIALLY_FILLED','UNCERTAIN') "
            "order by created_ns"
        ).fetchall()
        return [o for o in (self.order(str(r[0])) for r in rows) if o is not None]
