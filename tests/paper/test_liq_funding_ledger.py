"""The ledger side of tradepath3a (ADR-093): what migration 0004 adds (a position's liquidation price and its
minute cursor, the mark of a liquidation fill, the funding payments) and their journal notes."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from quant_research.adapters.sqlite import connect, migrate, migrations, split_sql
from quant_research.paper.ledger import FundingPayment, OrderIntent, PaperLedger, Side, StopState

T0 = 1_782_864_000_000_000_000
H = 3_600_000_000_000


def _ledger(tmp_path: Path) -> PaperLedger:
    return PaperLedger.open(tmp_path / "ledger.db", now_ns=lambda: T0)


def _notes(ledger: PaperLedger, prefix: str) -> list[tuple[str, dict[str, object]]]:
    return [
        (str(ref), json.loads(p))
        for ref, p in ledger.conn.execute("select ref, payload_json from journal where kind = 'note' order by seq")
        if str(ref).startswith(prefix)
    ]


def test_the_migration_adds_to_a_ledger_that_has_rows_and_touches_nothing(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = connect(path)
    for number, sql in migrations("quant_research.paper"):
        if number > 3:
            continue
        for statement in split_sql(sql):
            conn.execute(statement)
    conn.execute("pragma user_version = 3")
    conn.execute(
        "insert into order_(client_id, run_id, spec_hash, venue, symbol, side, qty, state, filled_qty, decision_ns, "
        "created_ns, updated_ns) values ('a', 'run', 'h', 'binance', 'AAAUSDT', 'buy', 1.0, 'FILLED', 1.0, 0, 0, 0)"
    )
    conn.execute(
        "insert into fill(client_id, qty, price, fee, at_ns, liquidity, forced) "
        "values ('a', 1.0, 10.0, 0.0, 0, 'taker', 1)"
    )
    conn.execute(
        "insert into stop_state(spec_hash, symbol, side, entry_decision_ns, entry_price, stop_price, stop_hit, "
        "blocked, evaluated_ns, updated_ns) values ('h', 'AAAUSDT', 1, 0, 10.0, 9.0, 0, 0, 5, 5)"
    )
    conn.commit()

    migrate(conn, "quant_research.paper")

    assert int(conn.execute("pragma user_version").fetchone()[0]) >= 4
    assert conn.execute("select forced, liquidated from fill").fetchall() == [(1, 0)]  # old fills read 0
    assert conn.execute("select count(*) from funding_payment").fetchone()[0] == 0
    conn.close()
    ledger = PaperLedger.open(path, now_ns=lambda: T0)
    assert ledger.verify_chain() == (True, "ok")
    # an old state reads without a liquidation price: the tick places one
    assert ledger.stop_states("h") == {"AAAUSDT": StopState(1, 0, 10.0, 9.0, False, 0, 5)}
    assert ledger.stop_states("h")["AAAUSDT"].liq_price is None
    assert ledger.funding_total("h") == 0.0 and ledger.funding_booked("h") == set()
    ledger.close()


def test_a_liquidation_price_is_journaled_and_its_minute_cursor_is_not(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    plain = StopState(1, T0, 100.0, None, False, 0, T0)
    ledger.set_stop_state("h", "AAAUSDT", plain)
    assert "liq_price" not in _notes(ledger, "stop:")[0][1]  # a state without one is journaled as before
    placed = StopState(1, T0, 100.0, None, False, 0, T0, liq_price=91.0, liq_evaluated_ns=T0)
    ledger.set_stop_state("h", "AAAUSDT", placed)
    assert ledger.stop_states("h") == {"AAAUSDT": placed}
    notes = _notes(ledger, "stop:")
    assert len(notes) == 2 and notes[1][1]["liq_price"] == 91.0
    moved = StopState(1, T0, 100.0, None, False, 0, T0 + H, liq_price=91.0, liq_evaluated_ns=T0 + 60_000_000_000)
    ledger.set_stop_state("h", "AAAUSDT", moved)
    assert ledger.stop_states("h") == {"AAAUSDT": moved}
    assert len(_notes(ledger, "stop:")) == 2  # both cursors move without a journal entry
    assert ledger.verify_chain() == (True, "ok")


def test_a_liquidation_fill_is_marked_in_the_table_and_the_journal(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    sides: tuple[tuple[str, Side], ...] = (("in", "buy"), ("out", "sell"))
    for cid, side in sides:
        ledger.submit(OrderIntent(cid, "run", "h", "binance", "AAAUSDT", side, 2.0, None, cid == "out", T0))
        ledger.ack(cid, cid)
    ledger.fill("in", 2.0, 100.0, fee=0.1, liquidity="taker", at_ns=T0)
    ledger.fill("out", 2.0, 91.0, fee=0.91, liquidity="taker", at_ns=T0 + H, liquidated=True)
    assert ledger.conn.execute("select liquidated, forced from fill order by fill_id").fetchall() == [(0, 0), (1, 0)]
    bodies = [
        json.loads(p)
        for (p,) in ledger.conn.execute("select payload_json from journal where kind = 'fill' order by seq")
    ]
    assert "liquidated" not in bodies[0] and bodies[1]["liquidated"] is True
    assert ledger.liquidations("h") == 1 and ledger.liquidations("other") == 0
    position = ledger.position("AAAUSDT")
    assert position is not None and position.qty == 0.0
    assert ledger.verify_chain() == (True, "ok")
    with pytest.raises(sqlite3.IntegrityError):
        ledger.conn.execute(
            "insert into fill(client_id, qty, price, fee, at_ns, liquidity, liquidated) "
            "values ('in', 1, 1, 0, 0, 't', 2)"
        )


def test_a_funding_payment_is_booked_once_and_adds_to_the_strategys_cash(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    first = FundingPayment("h", "AAAUSDT", T0 + 1_000_000, 0.0001, 100.5, "mark", 2.0, -0.0201)
    assert ledger.book_funding(first) is True
    assert ledger.book_funding(first) is False  # the same settlement again: nothing written
    again = FundingPayment("h", "AAAUSDT", T0 + 1_000_000, 0.0009, 1.0, "record", 2.0, -9.0)
    assert ledger.book_funding(again) is False  # whatever it says the second time
    assert ledger.book_funding(FundingPayment("h", "BBBUSDT", T0 + 1_000_000, -0.0002, 10.0, "record", -3.0, -0.006))
    assert ledger.book_funding(FundingPayment("other", "AAAUSDT", T0 + 1_000_000, 0.0001, 100.5, "mark", 1.0, -0.01))
    assert ledger.funding_total("h") == pytest.approx(-0.0261)
    assert ledger.funding_total("other") == pytest.approx(-0.01) and ledger.funding_total("none") == 0.0
    assert ledger.funding_booked("h") == {("AAAUSDT", T0 + 1_000_000), ("BBBUSDT", T0 + 1_000_000)}
    notes = _notes(ledger, "funding:")
    assert [ref for ref, _ in notes] == [
        f"funding:h:AAAUSDT:{T0 + 1_000_000}",
        f"funding:h:BBBUSDT:{T0 + 1_000_000}",
        f"funding:other:AAAUSDT:{T0 + 1_000_000}",
    ]
    assert notes[0][1] == {"rate": 0.0001, "price": 100.5, "price_source": "mark", "qty": 2.0, "amount": -0.0201}
    assert ledger.verify_chain() == (True, "ok")
    for sql in ("update funding_payment set amount = 0", "delete from funding_payment"):
        with pytest.raises(sqlite3.IntegrityError):
            ledger.conn.execute(sql)


def test_a_funding_payment_with_a_value_that_is_no_number_is_refused(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError, match="finite"):
            ledger.book_funding(FundingPayment("h", "AAAUSDT", T0, 0.0001, 100.0, "mark", 2.0, bad))
    with pytest.raises(ValueError, match="price_source"):
        ledger.book_funding(FundingPayment("h", "AAAUSDT", T0, 0.0001, 100.0, "guess", 2.0, -0.02))
    assert ledger.funding_booked("h") == set()


def test_realized_since_counts_funding_from_the_time_it_was_booked(tmp_path: Path) -> None:
    now = [T0]
    ledger = PaperLedger.open(tmp_path / "ledger.db", now_ns=lambda: now[0])
    ledger.book_funding(FundingPayment("h", "AAAUSDT", T0 - H, 0.0001, 100.0, "mark", 2.0, -0.02))
    now[0] = T0 + H
    ledger.book_funding(FundingPayment("h", "AAAUSDT", T0, 0.0001, 100.0, "mark", 2.0, -0.03))
    assert ledger.realized_since(T0) == pytest.approx(-0.05)
    assert ledger.realized_since(T0 + 1) == pytest.approx(-0.03)  # by the journal's time, as position events are
    ledger.close()
