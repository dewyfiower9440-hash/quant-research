"""The paper tick under the backtest's execution rules (tradepath2c, ADR-091): the rebalance schedule, the
strategy's own compounding equity, the no-trade band and the fee."""

from __future__ import annotations

from pathlib import Path

import pytest

from quant_research.backtest.costs import CostModel
from quant_research.backtest.panel import PanelConfig
from quant_research.paper.feed import newest_bar
from quant_research.paper.ledger import OrderIntent, PaperLedger, Side
from quant_research.paper.run import PaperConfig, Strategy, tick
from quant_research.strategy.spec import StrategySpec

from .test_feed_run import NOW, SYMBOLS, H, M, _FrameFeed, _paper_setup  # pyright: ignore[reportPrivateUsage]
from .test_tick_review import _wide  # pyright: ignore[reportPrivateUsage]


def _with_execution(strat: Strategy, name: str, **execution: object) -> Strategy:
    body = strat.spec.model_dump(mode="json")
    body["execution"] = {**body["execution"], **execution}
    return Strategy(name, StrategySpec.model_validate(body), "Paper")


def _orders(ledger: PaperLedger) -> list[tuple[str, str, float]]:
    return sorted(
        (str(s), str(side), float(q)) for s, side, q in ledger.conn.execute("select symbol, side, qty from order_")
    )


def _seed_round_trip(ledger: PaperLedger, spec_hash: str, pnl: float) -> None:
    """A closed position of `spec_hash` that made `pnl` (10 units bought at 2000, sold at 2000 + pnl / 10)."""
    legs: list[tuple[str, Side, float]] = [("seed-in", "buy", 2000.0), ("seed-out", "sell", 2000.0 + pnl / 10.0)]
    for cid, side, price in legs:
        ledger.submit(OrderIntent(cid, "run", spec_hash, "binance", "SEEDUSDT", side, 10.0, None, False, NOW - H))
        ledger.ack(cid, cid)
        ledger.fill(cid, 10.0, price, fee=0.0, liquidity="taker", at_ns=NOW - H)


def _decision_1h(now_ns: int) -> int:
    hourly = PanelConfig(H)
    return newest_bar(now_ns, hourly) + H + hourly.decision_delay_ns


def test_a_strategy_orders_only_on_its_rebalance_bars(tmp_path: Path) -> None:
    """`rebalance_bars` 2: of two consecutive hourly decisions exactly one is a rebalance bar
    ((decision // bar) % 2 == 0, the engines' rule); on the other the strategy sends nothing and is named."""
    seen: dict[bool, dict[str, object]] = {}
    for i, now in enumerate((NOW - H, NOW)):
        settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path / str(i))
        every_two = _with_execution(_wide(strat), "h-k2", rebalance_bars=2)
        clock["t"] = now
        feed = _FrameFeed(q, visible_until=now)
        out = tick(settings, cfg, ledger, policy, now_ns=now, symbols=SYMBOLS, strategies=[every_two], feed=feed)
        on = (_decision_1h(now) // H) % 2 == 0
        seen[on] = out
        assert "unsupported" not in out  # a rebalance schedule is reproduced now, not refused
        if on:
            assert int(str(out["submitted"])) >= 1 and "off_schedule" not in out
        else:
            assert out["submitted"] == 0 and out["off_schedule"] == [every_two.spec_hash]
            assert ledger.open_orders() == []
        ledger.close()
    assert set(seen) == {True, False}


def test_a_strategy_with_every_bar_rebalancing_is_never_off_schedule(tmp_path: Path) -> None:
    for i, now in enumerate((NOW - H, NOW)):
        settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path / str(i))
        clock["t"] = now
        feed = _FrameFeed(q, visible_until=now)
        out = tick(settings, cfg, ledger, policy, now_ns=now, symbols=SYMBOLS, strategies=[_wide(strat)], feed=feed)
        assert int(str(out["submitted"])) >= 1 and "off_schedule" not in out
        ledger.close()


@pytest.mark.parametrize("pnl", [1_000.0, -2_500.0])
def test_orders_are_sized_on_the_strategys_own_equity(tmp_path: Path, pnl: float) -> None:
    """Compounding, as the engines size (`w * equity / price`): a strategy that made `pnl` orders exactly what a
    fresh strategy with that much more (or less) capital orders."""
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path / "earned")
    wide = _wide(strat)
    _seed_round_trip(ledger, wide.spec_hash, pnl)
    feed = _FrameFeed(q, visible_until=NOW)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[wide], feed=feed)
    assert out["equity"] == {wide.spec_hash: pytest.approx(cfg.capital + pnl)}
    earned = [o for o in _orders(ledger) if o[0] != "SEEDUSDT"]
    assert earned  # the precondition: the strategy trades
    ledger.close()

    settings2, fresh, policy2, _s, cfg2, _q, _c = _paper_setup(tmp_path / "fresh")
    richer = PaperConfig(
        cfg2.run_id,
        capital=cfg2.capital + pnl,
        lookback_days=cfg2.lookback_days,
        latency_ns=cfg2.latency_ns,
        max_wait_ns=cfg2.max_wait_ns,
    )
    tick(settings2, richer, fresh, policy2, now_ns=NOW, symbols=SYMBOLS, strategies=[wide], feed=feed)
    assert _orders(fresh) == earned
    fresh.close()


def test_a_strategy_whose_equity_is_gone_gets_no_new_position(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, _clock = _paper_setup(tmp_path)
    wide = _wide(strat)
    _seed_round_trip(ledger, wide.spec_hash, -cfg.capital)
    feed = _FrameFeed(q, visible_until=NOW)
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[wide], feed=feed)
    assert out["equity_exhausted"] == [wide.spec_hash] and out["submitted"] == 0
    assert [o for o in _orders(ledger) if o[0] != "SEEDUSDT"] == []
    ledger.close()


def _two_decisions(tmp_path: Path, band: float) -> tuple[dict[str, object], PaperLedger, Strategy, set[str]]:
    """The strategy enters at NOW - H, its orders fill, and it decides again at NOW. Returns the second tick's
    summary, the ledger, the strategy and the symbols it held before the second decision."""
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    banded = _with_execution(_wide(strat), f"h-band-{band}", min_trade_weight=band)
    first = NOW - H
    for now in (first, first + 20 * M):  # decide, then settle the fills
        clock["t"] = now
        feed = _FrameFeed(q, visible_until=now)
        tick(settings, cfg, ledger, policy, now_ns=now, symbols=SYMBOLS, strategies=[banded], feed=feed)
    held = {s for (_h, s) in ledger.strategy_positions()}
    assert held and ledger.open_orders() == []  # the precondition: it holds something, nothing is pending
    clock["t"] = NOW
    out = tick(settings, cfg, ledger, policy, now_ns=NOW, symbols=SYMBOLS, strategies=[banded], feed=_FrameFeed(q, NOW))
    return out, ledger, banded, held


def test_a_change_inside_the_band_sends_no_order(tmp_path: Path) -> None:
    """Without a band the second decision rebalances what it holds (prices and equity moved); with a wide band
    the same-side positions are left alone and named. Entries, exits and flips ignore the band."""
    plain, ledger0, _s0, held0 = _two_decisions(tmp_path / "plain", 0.0)
    assert "band_held" not in plain
    rebalanced = {o.symbol for o in ledger0.open_orders()} & held0
    assert rebalanced  # the precondition: without a band a held symbol IS traded again
    ledger0.close()

    out, ledger, banded, held = _two_decisions(tmp_path / "banded", 0.9)
    kept = set(out["band_held"][banded.spec_hash])  # type: ignore[index]
    assert kept and kept <= held
    assert not ({o.symbol for o in ledger.open_orders()} & kept)  # no order for a symbol the band holds
    ledger.close()


def test_fills_pay_the_backtests_fee(tmp_path: Path) -> None:
    settings, ledger, policy, strat, cfg, q, clock = _paper_setup(tmp_path)
    for now in (NOW, NOW + 20 * M):
        clock["t"] = now
        feed = _FrameFeed(q, visible_until=now)
        tick(settings, cfg, ledger, policy, now_ns=now, symbols=SYMBOLS, strategies=[_wide(strat)], feed=feed)
    rows = ledger.conn.execute("select qty, price, fee from fill").fetchall()
    assert rows  # the precondition: something filled
    for qty, price, fee in rows:
        assert float(fee) == pytest.approx(float(qty) * float(price) * CostModel().fee, rel=1e-12)
    ledger.close()
