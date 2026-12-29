"""The ledger's stop state (tradepath2d, ADR-092): the table migration 0003 adds, its journal notes, and the
fills an entry is read from."""

from __future__ import annotations

import json
from pathlib import Path

from quant_research.adapters.sqlite import connect, migrate, migrations, split_sql
from quant_research.paper.ledger import OrderIntent, PaperLedger, Side, StopState
from quant_research.paper.rules import Entry, entries

T0 = 1_782_864_000_000_000_000
H = 3_600_000_000_000


def _ledger(tmp_path: Path) -> PaperLedger:
    return PaperLedger.open(tmp_path / "ledger.db", now_ns=lambda: T0)


def _order(
    ledger: PaperLedger, cid: str, symbol: str, side: Side, qty: float, decision_ns: int, fills: list[float]
) -> None:
    ledger.submit(OrderIntent(cid, "run", "h", "binance", symbol, side, qty, None, False, decision_ns))
    ledger.ack(cid, cid)
    for i, price in enumerate(fills):
        ledger.fill(cid, qty / len(fills), price, fee=0.0, liquidity="taker", at_ns=decision_ns + i)
    if not fills:
        ledger.cancel(cid, "no fill")


def test_the_migration_adds_the_table_to_a_ledger_that_has_rows(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = connect(path)
    for number, sql in migrations("quant_research.paper"):
        if number > 2:
            continue
        for statement in split_sql(sql):
            conn.execute(statement)
    conn.execute("pragma user_version = 2")
    conn.execute(
        "insert into order_(client_id, run_id, spec_hash, venue, symbol, side, qty, state, filled_qty, decision_ns, "
        "created_ns, updated_ns) values ('a', 'run', 'h', 'binance', 'AAAUSDT', 'buy', 1.0, 'FILLED', 1.0, 0, 0, 0)"
    )
    conn.execute(
        "insert into fill(client_id, qty, price, fee, at_ns, liquidity) values ('a', 1.0, 10.0, 0.0, 0, 'taker')"
    )
    conn.commit()

    migrate(conn, "quant_research.paper")

    assert int(conn.execute("pragma user_version").fetchone()[0]) >= 3
    assert conn.execute("select count(*) from stop_state").fetchone()[0] == 0
    assert conn.execute("select count(*) from fill").fetchone()[0] == 1  # nothing existing was touched
    conn.close()
    ledger = PaperLedger.open(path, now_ns=lambda: T0)
    assert ledger.verify_chain() == (True, "ok")
    assert ledger.stop_states("h") == {}
    ledger.close()


def test_a_stop_state_is_kept_and_its_changes_are_journaled_as_notes(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    first = StopState(1, T0, 100.0, 97.0, False, 0, T0)
    ledger.set_stop_state("h", "AAAUSDT", first)
    assert ledger.stop_states("h") == {"AAAUSDT": first}
    assert ledger.stop_states("other") == {}

    def notes() -> list[tuple[str, dict[str, object]]]:
        return [
            (str(ref), json.loads(p))
            for ref, p in ledger.conn.execute("select ref, payload_json from journal where kind = 'note' order by seq")
        ]

    assert [ref for ref, _ in notes()] == ["stop:h:AAAUSDT"]
    assert notes()[0][1] == {
        "side": 1,
        "entry_decision_ns": T0,
        "entry_price": 100.0,
        "stop_price": 97.0,
        "stop_hit": False,
        "blocked": 0,
    }
    ledger.set_stop_state("h", "AAAUSDT", first)  # unchanged: nothing written
    moved = StopState(1, T0, 100.0, 97.0, False, 0, T0 + H)
    ledger.set_stop_state("h", "AAAUSDT", moved)  # the cursor alone: kept, not journaled
    assert ledger.stop_states("h")["AAAUSDT"] == moved and len(notes()) == 1
    hit = StopState(1, T0, 100.0, 97.0, True, 1, T0 + 2 * H)
    ledger.set_stop_state("h", "AAAUSDT", hit)
    flat = StopState(0, None, None, None, False, 1, T0 + 3 * H)
    ledger.set_stop_state("h", "AAAUSDT", flat)
    assert ledger.stop_states("h")["AAAUSDT"] == flat
    assert [(n["stop_hit"], n["blocked"], n["side"]) for _, n in notes()] == [
        (False, 0, 1),
        (True, 1, 1),
        (False, 1, 0),
    ]
    assert ledger.verify_chain() == (True, "ok")
    ledger.close()
    again = PaperLedger.open(tmp_path / "ledger.db", now_ns=lambda: T0)  # a new process reads the same state
    assert again.stop_states("h")["AAAUSDT"] == flat
    again.close()


def test_entries_from_the_ledgers_fills(tmp_path: Path) -> None:
    """An entry is the decision of the order whose fill opened the side; a canceled entry order is none, a partial
    fill is one, a same-side rebalance keeps it, a flip moves it, a close removes it."""
    ledger = _ledger(tmp_path)
    _order(ledger, "a1", "AAAUSDT", "buy", 2.0, T0, [100.0, 102.0])  # entry in two fills
    _order(ledger, "a2", "AAAUSDT", "buy", 1.0, T0 + H, [110.0])  # same-side rebalance
    _order(ledger, "b1", "BBBUSDT", "sell", 3.0, T0, [])  # canceled without a fill: no entry
    _order(ledger, "c1", "CCCUSDT", "buy", 1.0, T0, [10.0])
    _order(ledger, "c2", "CCCUSDT", "sell", 4.0, T0 + 2 * H, [12.0])  # flip
    _order(ledger, "d1", "DDDUSDT", "sell", 1.0, T0, [5.0])
    _order(ledger, "d2", "DDDUSDT", "buy", 1.0, T0 + H, [4.0])  # closed
    ledger.submit(OrderIntent("e1", "run", "h", "binance", "EEEUSDT", "buy", 4.0, None, False, T0 + H))
    ledger.ack("e1", "e1")
    ledger.fill("e1", 1.0, 20.0, fee=0.0, liquidity="taker", at_ns=T0 + H)  # partially filled, then canceled
    ledger.cancel("e1", "rest unfilled")
    assert entries(ledger.entry_fills("h")) == {
        "AAAUSDT": Entry(1, T0, 101.0),
        "CCCUSDT": Entry(-1, T0 + 2 * H, 12.0),
        "EEEUSDT": Entry(1, T0 + H, 20.0),
    }
    assert ledger.entry_fills("other") == []
    ledger.close()
