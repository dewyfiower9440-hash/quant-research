"""Paper trading process (Phase 6 step 16; design v2.1 §11 "paper=on", §4 K). One instance (lock), a
heartbeat, a STOP file, dependence on the collector heartbeat; one tick every `--interval` minutes:

  1. settle: every open paper order is matched against the quotes that arrived after it (partial fills,
     `max_wait`); unmatched after the wait -> canceled (paper venue: nothing is ever "uncertain" except on
     a crash between journal and projection, which the ledger surfaces at the next reconcile);
  2. decide: for every strategy in lifecycle state Validated / Paper (validator.db, read-only) whose
     holdout verdict passed and that the paper path can reproduce (`paper.support`; the others are reported in
     the summary's `unsupported` and neither decided nor promoted), build the backtest's panel of the
     strategy's timeframe from D0's traded klines (tradepath2b: universe v3 members since univ3b, the judged
     top-M, stale and dead bars), compile the spec, take the newest decision's target weights and, on the strategy's
     rebalance bars, size them on its own compounding equity outside the no-trade band (`paper.rules`),
     check the risk policy (`risk.limits`, signed policy or refuse everything), submit idempotent orders;
  3. reconcile positions; write the heartbeat; record divergence inputs for the measurement report.

Between 1 and 2, at every tick (tradepath3a, ADR-093): positions whose mark reached their liquidation price are
closed in the ledger and funding settlements are booked (`liquidate_positions`, `book_funding_payments`).

Strategy specs are read from research.db (the submitted S3 trial's experiment spec_json) read-only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sqlite3
import time
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import numpy as np
import numpy.typing as npt
import polars as pl
import structlog

from quant_research.backtest.costs import CostModel
from quant_research.backtest.engines import forced_exit_rate
from quant_research.backtest.market import prepare
from quant_research.backtest.panel import PanelConfig, select_top_liquidity
from quant_research.backtest.panel_store import rank_volumes, top_m_by_month
from quant_research.backtest.run import unblob
from quant_research.capture.lock import AlreadyRunningError, InstanceLock
from quant_research.capture.run import Health
from quant_research.config import Settings, load_settings
from quant_research.log import configure_logging
from quant_research.paper.engine import client_id, plan_orders, simulate_fills, slippage_bps
from quant_research.paper.feed import (
    FeedWindow,
    LakeFeed,
    MarketFeed,
    bar_mid,
    latest_mid,
    newest_bar,
    panel_from_klines,
    quotes_after,
)
from quant_research.paper.ledger import FundingPayment, OrderIntent, PaperLedger, Side, StopState
from quant_research.paper.monitor import (
    StrategyFill,
    check_paper_health,
    daily_returns_from_fills,
    promote_validated,
)
from quant_research.paper.rules import (
    FLAT,
    Entry,
    atr_stop_hit,
    band_holds,
    entries,
    funding_cash,
    liq_price,
    liquidated,
    liquidation_fee,
    on_schedule,
    stop_price,
    strategy_equity,
    time_stop_due,
    unblock,
)
from quant_research.paper.support import request_top_m, request_universe_problem, unsupported_reasons
from quant_research.risk.limits import Exposure, approve_in_order
from quant_research.risk.policy import (
    FakeVerifier,
    Policy,
    PolicyError,
    PolicyStore,
    RefuseAllVerifier,
    Verifier,
    parse_policy,
)
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec
from quant_research.validator.lifecycle import LifecycleLedger
from quant_research.validator.store import ValidatorStore, open_readonly

log = structlog.get_logger(__name__)
STOP_FILE = "STOP"
HOUR_NS = 3_600 * 10**9
POLICY_KEY_BYTES = 32  # what tools/paper_policy.py init-key writes; a shorter key is refused
DAY_NS = 24 * HOUR_NS
MINUTE_NS = 60 * 10**9
QTY_STEP = 1e-6  # `plan_orders` rounds an order down to this step: a close may be that much short
PAPER_FEE = CostModel().fee  # the backtest's fee rate on every fill (ADR-091)
FORCED_EXIT_RATE = forced_exit_rate(CostModel(), "L1")  # a close booked without a quote (ADR-087, ADR-091)
# tradepath3a (ADR-093). D0 fetches the mark minutes once an hour (hh:05..hh:10): a held position whose newest
# mark minute is older than this is named, since no liquidation can be seen there
MARK_LATE_NS = 130 * MINUTE_NS
# the longest funding interval is 8 hours and the settlements are fetched once an hour (hh:11): a position held
# longer than this without any settlement record is named
FUNDING_LATE_NS = 10 * HOUR_NS
FUNDING_WINDOW_NS = 7 * DAY_NS  # how far back a settlement that is not booked yet is still booked
# a settlement that still waits (an open order, no price) this long after its time leaves the window within a
# day and would then never be booked: it is named before that happens (re-review)
FUNDING_LAPSE_NS = FUNDING_WINDOW_NS - DAY_NS
FILL_PAD_NS = 5 * 60 * 10**9  # quotes this long before the earliest arrival (reference mid for slippage)
HEALTH_LOOKBACK_DAYS = 45  # the daily health check's mid closes (quote bars: one lake file per hour)


@dataclass(frozen=True, slots=True)
class PaperConfig:
    run_id: str
    capital: float = 10_000.0
    latency_ns: int = 60 * 10**9  # decision -> arrival (one minute: the feed's resolution)
    max_wait_ns: int = 10 * 60 * 10**9
    # history of the decision panel: the search spaces cap a window at 90 days and the daily volatility windows
    # reach 60 bars; D0 backfills 150 days before a symbol's first bar (ADR-089)
    lookback_days: int = 140
    # the hourly kline job writes symbol after symbol: decide once every symbol's bar is in, or after this long
    settle_ns: int = 10 * 60 * 10**9
    min_notional: float = 10.0
    venue: str = "binance"


@dataclass(frozen=True, slots=True)
class Strategy:
    spec_hash: str
    spec: StrategySpec
    state: str
    expected: tuple[float, float] | None = None  # (mean, sd) of the confirmation-split daily returns (S3)
    top_m: int | None = None  # the universe it was judged on: its cell's top-M, None = all members
    universe_problem: str | None = None  # why that universe is not known (then it is refused)


def approved_strategies(validator_db: Path, research_db: Path) -> list[Strategy]:
    """Strategies research may paper-trade: passed verdict + lifecycle Validated / Paper (both read-only)."""
    if not validator_db.exists():
        return []
    v = open_readonly(validator_db)
    r = sqlite3.connect(f"file:{research_db.as_posix()}?mode=ro", uri=True)
    try:
        states = {
            str(h): str(s)
            for h, s in v.execute("select spec_hash, state from strategy_state where state in ('Validated', 'Paper')")
        }
        passed = {
            str(row[0]): str(row[1])
            for row in v.execute(
                "select s.spec_hash, s.experiment_key from verdict x join submission s using (submission_id) "
                "where x.passed = 1"
            )
        }
        out: list[Strategy] = []
        for h, state in sorted(states.items()):
            if h not in passed:
                continue
            row = r.execute("select spec_json from experiment where spec_hash = ? limit 1", (h,)).fetchone()
            if row is None:
                continue
            spec = StrategySpec.model_validate_json(str(row[0]))
            top_m, problem = _judged_universe(r, h, passed[h])
            out.append(Strategy(h, spec, state, _expected(r, passed[h]), top_m, problem))
        return out
    finally:
        v.close()
        r.close()


def _judged_universe(
    research: sqlite3.Connection, spec_hash: str, experiment_key: str
) -> tuple[int | None, str | None]:
    """(top-M, None) of the request the strategy passed on, or (None, why it is not known): the validator judged
    a cell's candidate on its cell's top-M (ADR-081 addendum 1), so paper trades it there too."""
    # a research.db from before the outbox or migration 0005 (`validator.process.has_request_kind`); any other
    # database error is the tick's failure, never read as "no kind"
    if not any(str(r[1]) == "kind" for r in research.execute("pragma table_info(validation_request)")):
        return None, "research.db has no request kind (no validation_request.kind column)"
    row = research.execute(
        "select v.kind, t.fold, e.config_json from validation_request v join trial t on t.trial_id = v.trial_id "
        "left join experiment e on e.experiment_key = v.experiment_key "
        "where v.spec_hash = ? and v.experiment_key = ? order by v.request_id desc limit 1",
        (spec_hash, experiment_key),
    ).fetchone()
    if row is None:
        return None, "no validation request of this spec and the judged experiment in research.db"
    # univ3b (ADR-096 decision 7): judged on other members than the ones the tick decides on -> not traded
    if (why := request_universe_problem(None if row[2] is None else str(row[2]))) is not None:
        return None, why
    try:
        return request_top_m(None if row[0] is None else str(row[0]), None if row[1] is None else str(row[1])), None
    except ValueError as e:
        return None, str(e)


def _expected(research: sqlite3.Connection, experiment_key: str) -> tuple[float, float] | None:
    """Mean and sd of the submitted experiment's S3 (confirmation) daily returns, the degradation baseline."""
    row = research.execute(
        "select b.pnl_daily from backtest_run b join trial t using (trial_id) where t.experiment_key = ? "
        "and t.stage = 'S3' and t.status = 'done' order by t.trial_id desc limit 1",
        (experiment_key,),
    ).fetchone()
    if row is None or row[0] is None:
        return None
    daily = unblob(bytes(row[0]))
    if daily.shape[0] < 2:
        return None
    return float(np.mean(daily)), float(np.std(daily, ddof=1))


def daily_closes(bars: pl.DataFrame, *, before_ns: int) -> dict[int, dict[str, float]]:
    """UTC day start -> symbol -> the day's last mid close, for complete days before `before_ns`."""
    day = pl.col("event_ns") // DAY_NS * DAY_NS
    last = (
        bars.filter(pl.col("event_ns") < before_ns // DAY_NS * DAY_NS)
        .with_columns(day.alias("day"))
        .sort(["symbol", "event_ns"])
        .group_by("day", "symbol", maintain_order=True)
        .agg(pl.col("close").last())
    )
    out: dict[int, dict[str, float]] = {}
    for d, s, c in last.select("day", "symbol", "close").iter_rows():
        out.setdefault(int(d), {})[str(s)] = float(c)
    return out


def paper_health(
    ledger: PaperLedger,
    lifecycle: LifecycleLedger,
    bars: pl.DataFrame,
    strategies: list[Strategy],
    cfg: PaperConfig,
    *,
    now_ns: int,
) -> dict[str, str]:
    """The daily degradation check of every Paper strategy (review finding 11); returns the moved ones."""
    closes = daily_closes(bars, before_ns=now_ns)
    capital_each = cfg.capital / max(1, len(strategies))
    moved: dict[str, str] = {}
    for st in strategies:
        fills = [StrategyFill(*f) for f in ledger.strategy_fills(st.spec_hash)]
        returns = daily_returns_from_fills(fills, closes, capital=capital_each)
        new = check_paper_health(
            lifecycle, st.spec_hash, returns, expected=st.expected, evidence_ref=f"paper:{cfg.run_id}"
        )
        if new is not None:
            moved[st.spec_hash] = new
    return moved


def health_symbols(ledger: PaperLedger, spec_hashes: Sequence[str]) -> list[str]:
    """The symbols the daily check needs closes for: every symbol in the fills of the strategies it checks, also
    one that is flat today (`daily_returns_from_fills` drops the holding P&L of a symbol without closes, so the
    symbols held NOW hid the loss of a position opened and closed inside the window)."""
    return sorted({f[1] for h in spec_hashes for f in ledger.strategy_fills(h)})


def health_due(feed: MarketFeed, *, now_ns: int, last_day: int | None) -> bool:
    """Once per UTC day, and only when the lake covers the whole previous day (it lags about an hour; a truncated
    last day could trip an irreversible Degraded move, review 3)."""
    today = now_ns // DAY_NS
    if last_day == today:
        return False
    midnight = today * DAY_NS
    return feed.covers(FeedWindow(midnight - HOUR_NS, midnight - 1))


def run_health_check(
    feed: MarketFeed,
    ledger: PaperLedger,
    lifecycle: LifecycleLedger,
    traded: Sequence[Strategy],
    cfg: PaperConfig,
    *,
    now_ns: int,
    last_day: int | None,
) -> int | None:
    """The loop's daily health check, when it is due (`health_due`). Returns the UTC day it last ran for:
    today's after a run, `last_day` unchanged otherwise. It reads the closes of every symbol the checked
    strategies filled (`health_symbols`): the check marks fills only, and the feed keeps every minute bar it
    read (the whole universe was 16 x more)."""
    if not health_due(feed, now_ns=now_ns, last_day=last_day):
        return last_day
    names = health_symbols(ledger, [s.spec_hash for s in traded])
    bars = feed.bars(names, FeedWindow(now_ns - HEALTH_LOOKBACK_DAYS * DAY_NS, now_ns))
    moved = paper_health(ledger, lifecycle, bars, list(traded), cfg, now_ns=now_ns)
    if moved:
        log.warning("paper.degraded", moved=moved)
    return now_ns // DAY_NS


def paper_verifier(data_root: Path) -> Verifier:
    """HMAC with <data_root>/paper/policy.key (made by tools/paper_policy.py init-key). Nothing verifies (fail
    closed) without a key, with one shorter than `POLICY_KEY_BYTES`, with one that anybody but its owner can read
    or write, or with one that cannot be read at all: the process goes on and refuses every order."""
    key = data_root / "paper" / "policy.key"
    try:
        mode = key.stat().st_mode
        secret = key.read_bytes()
    except FileNotFoundError:
        log.error("paper.policy_key_missing", path=str(key))
        return RefuseAllVerifier()
    except OSError as e:
        log.error("paper.policy_key_unreadable", path=str(key), error=type(e).__name__)
        return RefuseAllVerifier()
    if len(secret) < POLICY_KEY_BYTES or mode & 0o077:
        log.error("paper.policy_key_weak", path=str(key), bytes=len(secret), mode=oct(mode & 0o777))
        return RefuseAllVerifier()
    return FakeVerifier(secret)


def finite_limits_problem(policy: Policy) -> str | None:
    """NaN passes every `> 0` check and makes every later comparison False: a signed policy without a limit."""
    bad = [name for name, value in asdict(policy.limits).items() if not math.isfinite(float(value))]
    return f"policy {policy.version}: limits not finite: {', '.join(bad)}" if bad else None


def load_policy(data_root: Path, store: PolicyStore, *, now_ns: int) -> None:
    """Paper policy = <data_root>/paper/policy.json + policy.sig (HMAC with <data_root>/paper/policy.key)."""
    folder = data_root / "paper"
    body, sig = folder / "policy.json", folder / "policy.sig"
    if body.exists() and sig.exists():
        message = body.read_bytes()
        parsed = parse_policy(message)
        if store.current is not None and parsed == store.current:
            return  # the policy in force, re-read every tick: nothing to apply (review finding 1)
        problem = finite_limits_problem(parsed)
        if problem is not None:  # before `apply`: such a policy never becomes the one in force, signed or not
            raise PolicyError(problem)
        store.apply(message, bytes.fromhex(sig.read_text(encoding="utf-8").strip()), now_ns=now_ns)


@dataclass(frozen=True, slots=True)
class Decision:
    """A strategy's newest decision: its signed target weights (symbols without a view left out), whether that
    decision is one of its rebalance bars (`paper.rules.on_schedule`), and the symbols whose newest bar is dead."""

    weights: dict[str, float]
    on_schedule: bool
    dead: frozenset[str]
    # tradepath2d: what the stop rules read, as `prepare` gave it: every decision of the panel, the symbols (the
    # matrices' columns), each decision's desire and ATR, and which rows are dead bars (None: no dead-bar rule)
    decisions: npt.NDArray[np.int64] = field(default_factory=lambda: np.zeros(0, dtype=np.int64))
    symbols: tuple[str, ...] = ()
    desire: npt.NDArray[np.int8] = field(default_factory=lambda: np.zeros((0, 0), dtype=np.int8))
    atr: npt.NDArray[np.float64] = field(default_factory=lambda: np.zeros((0, 0), dtype=np.float64))
    dead_rows: npt.NDArray[np.bool_] | None = None
    # tradepath3a: every decision's target weight (a new position's liquidation price reads its entry row's)
    weight: npt.NDArray[np.float64] = field(default_factory=lambda: np.zeros((0, 0), dtype=np.float64))


@dataclass(frozen=True, slots=True)
class StopStep:
    """One strategy's stop rules applied at one decision (`stop_step`): the state of every symbol it holds or
    has a state for, the stops that fired now (symbol -> "time" | "atr"), the new positions under an ATR stop
    rule whose entry decision has no ATR in the window (no stop price could be placed), and the HELD symbols
    whose newest decision could not be evaluated now (no rows for it, or its newest bar or price not there yet)."""

    states: dict[str, StopState]
    fired: dict[str, str]
    unplaced: list[str]
    unevaluated: list[str] = field(default_factory=lambda: list[str]())
    # tradepath3a: held positions whose liquidation price could not be placed (the entry decision's target
    # weight is not in the window)
    liq_unplaced: list[str] = field(default_factory=lambda: list[str]())


def stop_step(
    spec: StrategySpec,
    decision: Decision,
    frame: pl.DataFrame,
    old: Mapping[str, StopState],
    held: Mapping[str, Entry],
    *,
    decision_ns: int,
    bar_ns: int,
    live_now: AbstractSet[str],
) -> StopStep:
    """The event engine's stop rules at the newest decision (tradepath2d, ADR-092; `paper.rules`), pure.

    Per symbol: the position is what the fills say (`held`: a new entry gets its stop price from the ATR of its
    entry decision's row, later fills of the entry order move the price and the stop with it, a closed one loses
    its entry and its fired stop). Then the decisions after the last one evaluated are walked IN ORDER, each
    once, as the engine does: the bar that ends at a decision is the engine's interval before it, so first the
    ATR stop (that bar's range against the stop price; a hit blocks the side), then the block against that
    decision's desire (only a row the engine would act on: a bar of its own that is not dead), and at the
    newest decision the time stop. Decisions missed while the process was down are replayed from the window.

    The cursor (`evaluated_ns`) moves only over what was read: a trailing row without a bar of its own (the bar
    is late) and a newest row without a price are left for a later tick, so a bar that arrives late is still
    read; a row without a bar BEFORE one that has it is a gap (D0 fetches a symbol's bars in time order) and is
    passed over like the engine passes an untradable bar. A fired stop stays (`stop_hit`) until the position is
    gone. A decision already evaluated is not evaluated again."""
    k_time, k_atr = spec.exit.time_stop_bars, spec.exit.stop_loss_atr
    col = {s: i for i, s in enumerate(decision.symbols)}
    rows = decision.decisions
    names = sorted(set(old) | set(held))
    parts = {
        str(s): part.sort("decision_ns")
        for (s,), part in frame.filter(pl.col("symbol").is_in(names)).partition_by("symbol", as_dict=True).items()
    }
    states: dict[str, StopState] = {}
    fired: dict[str, str] = {}
    unplaced: list[str] = []
    unevaluated: list[str] = []
    liq_unplaced: list[str] = []
    for symbol in names:
        prev, entry, i = old.get(symbol), held.get(symbol), col.get(symbol)
        since = prev.evaluated_ns if prev is not None else (entry.decision_ns if entry is not None else decision_ns)
        blocked = prev.blocked if prev is not None else 0
        if entry is None:
            side, entry_ns, entry_price, stop, hit = 0, None, None, None, False
            liq, liq_seen = None, None
        elif prev is not None and prev.side == entry.side and prev.entry_decision_ns == entry.decision_ns:
            side, entry_ns, hit = entry.side, entry.decision_ns, prev.stop_hit
            entry_price, stop = prev.entry_price, prev.stop_price
            liq, liq_seen = prev.liq_price, prev.liq_evaluated_ns
            if not hit and entry_price is not None and entry.price != entry_price:
                # the entry ORDER was filled further since the last look: its average moved, the stop with it
                stop = None if stop is None else stop + (entry.price - entry_price)
                liq = None if liq is None else liq * entry.price / entry_price  # a multiple of the entry
                entry_price = entry.price
        else:  # a position the state does not know yet: entered (or flipped) by fills since the last look
            at = np.flatnonzero(rows == entry.decision_ns)
            atr = float(decision.atr[int(at[0]), i]) if i is not None and len(at) else None
            side, entry_ns, entry_price, hit = entry.side, entry.decision_ns, entry.price, False
            stop = stop_price(entry.price, entry.side, k_atr, atr)
            if k_atr is not None and stop is None:
                unplaced.append(symbol)
            liq, liq_seen = None, None
        if entry is not None and liq is None:
            # tradepath3a (ADR-093): the engine's liquidation price, from the entry order's fill price and the
            # target weight of its decision's row; the mark minutes from that decision on are read against it
            at = np.flatnonzero(rows == entry.decision_ns)
            known = i is not None and len(at) > 0 and decision.weight.shape == decision.desire.shape
            w = float(decision.weight[int(at[0]), cast(int, i)]) if known else math.nan
            if math.isfinite(w) and w != 0.0:
                paid = entry_price if entry_price is not None else entry.price
                liq, liq_seen = liq_price(paid, entry.side, w, spec.universe.n), entry.decision_ns - 1
            else:
                liq_unplaced.append(symbol)
        part = parts.get(symbol)
        aligned = (
            i is not None
            and part is not None
            and len(rows) > 0
            and part.height == len(rows)
            and bool(np.array_equal(part["decision_ns"].to_numpy(), rows))
        )
        if i is None or part is None or not aligned or decision_ns <= since:
            if side != 0 and not aligned:
                unevaluated.append(symbol)
            states[symbol] = StopState(side, entry_ns, entry_price, stop, hit, blocked, max(since, 0), liq, liq_seen)
            continue
        own_bar = part["close"].is_not_null().to_numpy()
        if "bar_stale" in part.columns:
            own_bar = own_bar & ~part["bar_stale"].fill_null(True).to_numpy()
        dead = np.zeros(len(rows), dtype=np.bool_) if decision.dead_rows is None else decision.dead_rows[:, i]
        ready = own_bar.copy()
        if int(rows[-1]) == decision_ns and symbol not in live_now and not bool(dead[-1]):
            ready[-1] = False  # the newest bar is there but no price yet: a later tick of this decision reads it
        new = np.flatnonzero((rows > since) & (rows <= decision_ns))
        done = [int(j) for j in new if bool(ready[j])]
        cursor = max(since, 0)
        if done:
            last = done[-1]
            lows, highs = part["low"].to_numpy(), part["high"].to_numpy()
            for j in (int(v) for v in new if int(v) <= last):
                if not bool(own_bar[j]):
                    continue  # a gap: no bar of its own although a later one is there
                after_entry = side != 0 and not hit and int(rows[j]) > cast(int, entry_ns)
                if after_entry and atr_stop_hit(side, stop, [float(lows[j])], [float(highs[j])]):
                    hit, blocked, fired[symbol] = True, side, "atr"
                if not bool(dead[j]):
                    blocked = unblock(blocked, [int(decision.desire[j, i])])
            cursor = int(rows[last])
            if side != 0 and not hit and cursor == decision_ns and not bool(dead[last]):
                desire = int(decision.desire[last, i])
                desire = 0 if blocked and desire == blocked else desire
                if time_stop_due(
                    decision_ns,
                    cast(int, entry_ns),
                    bar_ns,
                    k_time,
                    desire=desire,
                    side=side,
                    on_schedule=decision.on_schedule,
                ):
                    hit, blocked, fired[symbol] = True, side, "time"
        if side != 0 and cursor < decision_ns:
            unevaluated.append(symbol)
        states[symbol] = StopState(side, entry_ns, entry_price, stop, hit, blocked, cursor, liq, liq_seen)
    return StopStep(states, fired, unplaced, unevaluated, liq_unplaced)


def stop_weights(spec: StrategySpec, decision: Decision, states: Mapping[str, StopState]) -> dict[str, float]:
    """The newest decision's weights the stop rules let through (`run_event`): not the side a stop blocked, not
    the side of a position a fired stop is still closing, and under an ATR stop rule no NEW position (an entry
    or a flip) at a decision without an ATR estimate, because its stop could not be placed. A symbol left out
    has no target, so what is held of it is closed."""
    col = {s: i for i, s in enumerate(decision.symbols)}
    needs_atr = spec.exit.stop_loss_atr is not None
    out: dict[str, float] = {}
    for symbol, weight in decision.weights.items():
        side = 1 if weight > 0 else -1
        state = states.get(symbol)
        if state is not None and (state.blocked == side or (state.stop_hit and state.side == side)):
            continue
        entering = state is None or state.side != side
        if entering and needs_atr and math.isnan(float(decision.atr[-1, col[symbol]])):
            continue
        out[symbol] = weight
    return out


def target_weights(spec: StrategySpec, frame: pl.DataFrame, config: PanelConfig) -> dict[str, float]:
    """The newest decision's signed target weights per symbol: `newest_decision(...).weights`."""
    return newest_decision(spec, frame, config).weights


def newest_decision(spec: StrategySpec, frame: pl.DataFrame, config: PanelConfig) -> Decision:
    """The newest decision's signed target weights per symbol (0 when the spec has no view), as the backtest's
    `prepare` gives them on a real panel (tradepath2b): a `pit_top_liquidity` spec selects its n symbols by the
    30-day traded quote volume (`select_top_liquidity`), a bar that traded nothing carries no target (ADR-087:
    `dead_bars`), a carried bar (`bar_stale`) is never dead. `Market.tradable` is not read: the newest decision's
    execution interval lies in the future, so it is always False there; the tick gives no order to a symbol whose
    bar has not arrived."""
    if spec.universe.selector == "pit_top_liquidity":
        frame = select_top_liquidity(frame, spec.universe.n)
    compiled = compile_spec(spec, frame)
    market, targets = prepare(
        spec, compiled, frame, _empty_funding(), fidelity="L1", config_latency_ns=config.latency_ns, dead_bars=True
    )
    if targets.weight.shape[0] == 0:
        return Decision({}, False, frozenset())
    last = targets.weight[-1]
    weights = {s: float(w) for s, w in zip(market.symbols, last, strict=True) if math.isfinite(float(w)) and w != 0.0}
    dead: frozenset[str] = frozenset()
    if market.dead is not None:
        dead = frozenset(s for s, gone in zip(market.symbols, market.dead[-1], strict=True) if bool(gone))
    return Decision(
        weights,
        on_schedule(market.decisions, spec.execution.rebalance_bars),
        dead,
        market.decisions,
        tuple(market.symbols),
        targets.desire,
        market.atr,
        market.dead,
        targets.weight,
    )


def tradable(
    strategies: Sequence[Strategy], *, lookback_days: int
) -> tuple[list[Strategy], dict[str, tuple[str, ...]]]:
    """(the strategies the paper path can reproduce, the others' reasons by spec hash): `paper.support`. Only the
    first list is decided, ordered and promoted to Paper."""
    kept: list[Strategy] = []
    refused: dict[str, tuple[str, ...]] = {}
    for st in strategies:
        if why := unsupported_reasons(st.spec, lookback_days=lookback_days, universe_problem=st.universe_problem):
            refused[st.spec_hash] = why
        else:
            kept.append(st)
    return kept, refused


def _month(column: str) -> pl.Expr:
    return pl.from_epoch(pl.col(column), time_unit="ns").dt.strftime("%Y-%m")


def _month_start_ns(month: str) -> int:
    return int(datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC).timestamp()) * 10**9


def universe_symbols(spans: pl.DataFrame | None, first_ns: int, last_ns: int) -> list[str]:
    """The symbols with a member span overlapping [first_ns, last_ns] (`backtest.panel_store.window_symbols`)."""
    if spans is None:
        return []
    hit = spans.filter((pl.col("from_ns") <= last_ns) & (pl.col("to_ns").is_null() | (pl.col("to_ns") > first_ns)))
    return sorted(set(hit["symbol"].to_list()))


def members_at(spans: pl.DataFrame, at_ns: int) -> set[str]:
    hit = spans.filter((pl.col("from_ns") <= at_ns) & (pl.col("to_ns").is_null() | (pl.col("to_ns") > at_ns)))
    return set(hit["symbol"].to_list())


def universe_as_of(spans: pl.DataFrame | None) -> str | None:
    """The UTC day of the universe's newest change (a span's start or end): how old the catalog's membership is.
    The catalog's universe is refreshed by the bulk universe job; a date months back means the members the tick
    trades are no longer today's."""
    if spans is None or spans.height == 0:
        return None
    newest = max(int(v) for v in [*spans["from_ns"].to_list(), *spans["to_ns"].drop_nulls().to_list()])
    return datetime.fromtimestamp(newest / 1e9, UTC).strftime("%Y-%m-%d")


def apply_top_m(frame: pl.DataFrame, spans: pl.DataFrame | None, m: int) -> pl.DataFrame:
    """`member` narrowed to the month's top-M, by the rule the validator's panel uses
    (`backtest.panel_store.load_universe_panel`): month k's universe = the m members at the month's start with the
    largest quote volume in month k-1, as the first decision of month k sees it (`rank_volumes`,
    `top_m_by_month`). The panel's first month has no earlier month and gets no member (warm-up only, as there)."""
    months = sorted(set(frame.select(_month("decision_ns").alias("m"))["m"].to_list()))
    symbols = sorted(set(frame["symbol"].to_list()))
    first_ns = int(cast(int, frame["decision_ns"].min()))
    qv = {s: rank_volumes(frame.filter(pl.col("symbol") == s), months) for s in symbols}
    members = {
        month: set(symbols)
        if spans is None
        else members_at(spans, max(_month_start_ns(month), first_ns)) & set(symbols)
        for month in months
    }
    top = top_m_by_month(qv, members, months, m=m)
    pairs = pl.DataFrame(
        [(s, month) for month, chosen in top.items() for s in sorted(chosen)],
        schema={"symbol": pl.String, "_month": pl.String},
        orient="row",
    ).with_columns(pl.lit(True).alias("_top"))
    out = frame.with_columns(_month("decision_ns").alias("_month")).join(pairs, on=["symbol", "_month"], how="left")
    return out.with_columns((pl.col("member") & pl.col("_top").fill_null(False)).alias("member")).drop("_month", "_top")


def _empty_funding() -> pl.DataFrame:
    return pl.DataFrame(schema={"symbol": pl.String, "event_ns": pl.Int64, "rate": pl.Float64, "mark": pl.Float64})


def tick(
    settings: Settings,
    cfg: PaperConfig,
    ledger: PaperLedger,
    policy: PolicyStore,
    *,
    now_ns: int,
    symbols: list[str] | None,
    strategies: list[Strategy],
    feed: MarketFeed | None = None,
) -> dict[str, object]:
    """One paper step; pure apart from reading the feed and writing the ledger. Returns a summary.

    Raw quotes are read only for the fill window of open orders (earliest arrival - 5 min .. now); the
    decision panels come from D0's traded klines as hourly bars (`paper.klines`, tradepath2b). `symbols` None =
    the universe v3 members of the lookback (the catalog's spans); a list is for tests and trials."""
    feed = feed if feed is not None else LakeFeed(settings.data_root)
    open_orders = ledger.open_orders()
    summary: dict[str, object] = {"quotes": 0, "settled": 0, "canceled": 0, "submitted": 0, "refused": 0}
    # 1. settle open orders against the quotes that arrived after them: one short window per order
    #    [arrival - pad, min(now, arrival + max_wait)] (simulate_fills never uses quotes after the wait).
    #    Arrival = the later of submission and decision, plus the latency: an order submitted at 10:05 for the
    #    09:00 decision is never filled against 09:01 quotes (review finding 6: that made paper a backtest).
    #    An order is settled ONCE, when the feed covers its whole fill window (the lake lags about an hour;
    #    canceling on the wall clock canceled every order before its quotes were readable, review 2 finding 1).
    for o in open_orders:
        row = ledger.conn.execute(
            "select decision_ns, run_id, spec_hash, venue, symbol, side, qty, limit_price, reduce_only, created_ns "
            "from order_ where client_id = ?",
            (o.client_id,),
        ).fetchone()
        decision_ns = int(row[0])
        arrive = max(decision_ns, int(row[9])) + cfg.latency_ns
        end = arrive + cfg.max_wait_ns
        if o.state == "PENDING_SUBMIT":
            ledger.ack(o.client_id, f"paper-{o.client_id[:8]}")
        if not feed.covers(FeedWindow(arrive - FILL_PAD_NS, end)):
            summary["waiting"] = int(cast(int, summary.get("waiting", 0))) + 1
            continue
        quotes = feed.quotes([o.symbol], FeedWindow(arrive - FILL_PAD_NS, end))
        summary["quotes"] = int(cast(int, summary["quotes"])) + quotes.height
        stream = quotes_after(quotes, o.symbol, arrive, until_ns=end)

        intent = OrderIntent(
            o.client_id,
            str(row[1]),
            str(row[2]),
            str(row[3]),
            o.symbol,
            o.side,
            o.qty - o.filled_qty,
            o.limit_price,
            bool(row[8]),
            decision_ns,
        )
        fills = simulate_fills(intent, stream, arrive_ns=arrive, max_wait_ns=cfg.max_wait_ns)
        for f in fills:
            ledger.fill(
                o.client_id, f.qty, f.price, fee=f.qty * f.price * PAPER_FEE, liquidity=f.liquidity, at_ns=f.at_ns
            )
            summary["settled"] = int(cast(int, summary["settled"])) + 1
        still = ledger.order(o.client_id)
        if still is not None and still.state in ("ACKED", "PARTIALLY_FILLED"):  # the whole window was simulated
            ledger.cancel(o.client_id, "paper: no fill within max_wait")
            summary["canceled"] = int(cast(int, summary["canceled"])) + 1
        ref = latest_mid(quotes, o.symbol, arrive)
        if fills and ref:
            summary.setdefault("slippage_bps", []).append(slippage_bps(fills, ref, o.side))  # type: ignore[union-attr]
        elif fills:  # no quote within the pad before arrival (a collection gap): say so instead of dropping it
            summary["slippage_ref_missing"] = int(cast(int, summary.get("slippage_ref_missing", 0))) + 1
    problems = ledger.reconcile()
    if problems:
        summary["reconcile"] = problems
        log.error("paper.reconcile_mismatch", problems=problems)
        return summary  # §11: stop on a mismatch, no new orders
    # tradepath3a (ADR-093): what the exchange does to a position whatever the strategy decides, at every tick:
    # a liquidation when the mark reached the position's liquidation price, then the funding settlements
    liquidated_now, liq_late = liquidate_positions(cfg, ledger, feed, now_ns=now_ns)
    funding_paid, funding_unpriced, funding_missing, funding_waiting, funding_lapsing = book_funding_payments(
        ledger, feed, now_ns=now_ns
    )
    for name, found in (
        ("liquidations", liquidated_now),
        ("liq_unevaluated", liq_late),
        ("funding_unpriced", funding_unpriced),
        ("funding_missing", funding_missing),
        ("funding_waiting", funding_waiting),
        ("funding_lapsing", funding_lapsing),
    ):
        if found:
            summary[name] = {h: sorted(found[h]) for h in sorted(found)}
    if liq_late:
        log.warning("paper.liq_unevaluated", positions=summary["liq_unevaluated"])
    if funding_unpriced or funding_missing:
        log.warning("paper.funding_gaps", unpriced=funding_unpriced, missing=funding_missing)
    if funding_lapsing:
        log.error("paper.funding_lapsing", positions=summary["funding_lapsing"])
    if funding_paid:
        summary["funding"] = {h: funding_paid[h] for h in sorted(funding_paid)}
    # 2. decide for each approved strategy at the latest complete decision
    try:
        active = policy.active(now_ns=now_ns)
    except PolicyError as e:
        summary["policy"] = str(e)
        return summary
    # tradepath1: only what the paper path can reproduce is decided; the rest is refused with its reasons (a
    # combination was compiled as a plain spec and held nothing, a 1d strategy was skipped, both without a word)
    kept, refused = tradable(strategies, lookback_days=cfg.lookback_days)
    if refused:
        summary["unsupported"] = {h: list(why) for h, why in refused.items()}
        log.warning("paper.strategy_unsupported", strategies=summary["unsupported"])
    other = {st.spec_hash for st in strategies} - {st.spec_hash for st in kept}
    # each strategy's own position + its open orders' remainder (an order not yet settled is not planned
    # again, review 2 finding 4); approved strategies paper cannot reproduce are left alone (not decided, not
    # flattened)
    filled = {k: q for k, q in ledger.strategy_positions().items() if k[0] not in other}
    held = dict(filled)
    for k, q in ledger.strategy_open_qty().items():
        if k[0] not in other:
            held[k] = held.get(k, 0.0) + q
    if not kept and not held:
        summary["bars"] = 0
        return summary
    # tradepath2b: the bars are D0's TRADED klines (hourly), the symbols the universe v3 members of the lookback
    spans = feed.members()
    first_ns = now_ns - cfg.lookback_days * DAY_NS
    names = list(symbols) if symbols is not None else universe_symbols(spans, first_ns, now_ns)
    if (as_of := universe_as_of(spans)) is not None:
        summary["universe_as_of"] = as_of
    # univ3b (ADR-096): rows that are not rule v3's, a load too old for this month, or collectors reading
    # another rule's symbols: no strategy gets a NEW decision. Liquidation and funding ran above; what the stops
    # and the must-close rules still do is decided where the strategies are walked (`hold_only`)
    universe_hold = feed.universe_problems(now_ns)
    if universe_hold:
        summary.update(universe_hold)
        log.error("paper.universe_hold", **universe_hold)
    if not names:  # no catalog, or no v3 span in it: said, never a tick that does nothing without a word
        summary["no_universe"] = True
        log.warning("paper.no_universe", catalog=spans is not None)
        return summary
    hours = feed.klines(names, FeedWindow(first_ns, now_ns))
    summary["bars"] = hours.height
    # what the reader left out: a file it could not read is a hole of unknown size in the window, so nothing is
    # decided on it; dropped rows and duplicates are counted and the tick goes on
    report = feed.kline_report()
    if report.dropped:
        summary["klines_dropped"] = report.dropped
    if report.duplicates:
        summary["klines_duplicates"] = report.duplicates
    if report.unreadable:
        summary["klines_unreadable"] = list(report.unreadable)
        log.error("paper.klines_unreadable", files=list(report.unreadable))
        return summary
    latest = {str(s): int(a) for s, a in hours.group_by("symbol").agg(pl.col("available_ns").max()).iter_rows()}
    # a member of today without a single bar: its rank is unknown, so NO strategy is decided until the universe
    # file and D0 agree again (never a ranking with a hole in it); the position of a strategy that is no longer
    # approved is still closed below
    current = set(names) if spans is None else members_at(spans, now_ns)
    no_data = [s for s in names if s in current and s not in latest]
    if no_data:
        summary["no_data"] = no_data
        log.warning("paper.members_without_klines", symbols=no_data)
    # a symbol is fresh when the last minute of the newest hour is in (visible at the hourly decision time). The
    # hourly job writes symbol after symbol: deciding on a half-arrived hour would rank fresh bars against carried
    # ones, so the tick waits for every symbol, at most `settle_ns`; after that a missing bar is a gap, as the
    # backtest sees one (stale: no order, the position stays)
    hourly = PanelConfig(HOUR_NS)
    decision_1h = newest_bar(now_ns, hourly) + HOUR_NS + hourly.decision_delay_ns
    fresh = [s for s in names if latest.get(s, 0) >= decision_1h]
    # only today's members are waited for: D0 stops collecting a symbol that left the universe and its old bars
    # stay, which made every decision wait `settle_ns` (review 2026-12-29); in the panel such a symbol is no
    # member and its carried bar is stale
    stale = [s for s in names if s in current and s in latest and s not in fresh]
    short = {
        str(s): int(n)
        for s, n in hours.filter(
            (pl.col("event_ns") == newest_bar(now_ns, hourly))
            & (pl.col("minutes") < 60)
            & pl.col("symbol").is_in(fresh)
        )
        .select("symbol", "minutes")
        .iter_rows()
    }
    if short:  # the hour's last minute is in but others are missing (a collection hole): decided on, and said
        summary["klines_short_hours"] = short
        log.warning("paper.klines_short_hours", symbols=short)
    if stale:
        summary["stale"] = stale
    if not fresh:
        return summary
    if stale and now_ns < decision_1h + cfg.settle_ns:
        summary["waiting_bars"] = len(stale)
        return summary
    prices = {s: m for s in fresh if (m := bar_mid(hours, s, now_ns)) is not None}  # the newest hour's close
    # the newest close the window holds for each symbol, carried when its newest hour is missing (as the backtest
    # marks a position on a bar without data): the strategy's equity and a forced exit read it
    marks = {
        str(s): float(c)
        for s, c in hours.sort("event_ns")
        .group_by("symbol", maintain_order=True)
        .agg(pl.col("close").last())
        .iter_rows()
    }
    # a position without a price gets no order (`plan_orders` skips it): a held symbol with no close in the
    # window, or a member whose newest bar has not arrived, is named at every tick that gets this far
    # tradepath2c: a held symbol that is no member any more is closed, at the last close the window holds for it
    # (D0 collects no bar of it, so it has no fresh price); the backtest has no such rule (a position in a symbol
    # whose bars ended stays there), this is the paper process's own
    left = {s for (_h, s), qty in held.items() if abs(qty) > FLAT and s not in current and s in marks}
    order_prices = {**{s: marks[s] for s in left}, **prices}
    unpriced = sorted({s for (_h, s), qty in held.items() if abs(qty) > FLAT and s not in order_prices})
    if unpriced:
        summary["held_without_price"] = unpriced
        log.warning("paper.held_without_price", symbols=unpriced)
    # tradepath2c (ADR-091): weights are fractions of the strategy's OWN compounding equity, as in the engines:
    # its starting capital (equal per approved strategy) + the cash flow of its fills + its positions at `marks`
    capital_each = cfg.capital / max(1, len(kept))
    if (
        kept and not no_data and not universe_hold
    ):  # it moves with the number of strategies (ADR-091): every deciding tick says it
        summary["capital_each"] = capital_each
    dead_of: dict[str, frozenset[str]] = {}
    off_schedule: list[str] = []
    equity_unknown: list[str] = []
    exhausted: list[str] = []
    equities: dict[str, float] = {}
    band_held: dict[str, list[str]] = {}
    stops_fired: dict[str, dict[str, str]] = {}
    blocked_of: dict[str, list[str]] = {}
    stop_pending: dict[str, list[str]] = {}
    stop_unplaced: dict[str, list[str]] = {}
    stop_unevaluated: dict[str, list[str]] = {}
    liq_unplaced: dict[str, list[str]] = {}
    targets: dict[str, dict[str, float]] = {}
    decided: dict[str, int] = {}
    # univ3b (review): rows that are not the rule's (`universe_invalid`) stop every step that reads membership, as
    # `no_data` does. A universe that is only too old, or not the collectors' (`universe_stale`,
    # `universe_symbols_mismatch`), stops NEW decisions alone: what is held keeps its rules (stops, dead bars, a
    # symbol that left), so a stale month never keeps a position the backtest would have closed
    hold_only = bool(universe_hold) and "universe_invalid" not in universe_hold
    universe_held: list[str] = []
    deciding = [] if no_data or (universe_hold and not hold_only) else kept
    for timeframe in sorted({st.spec.timeframe for st in deciding}):
        tf = TIMEFRAME_NS[timeframe]
        config = PanelConfig(tf)  # the research panels' convention: decision = bar end + 1 min
        last_bar = newest_bar(now_ns, config)
        first_bar = last_bar - (cfg.lookback_days - 1) * DAY_NS // tf * tf
        panel = panel_from_klines(hours, names, config, first_bar_ns=first_bar, last_bar_ns=last_bar, members=spans)
        frames: dict[int | None, pl.DataFrame] = {None: panel.frame}
        for st in deciding:
            if st.spec.timeframe != timeframe:
                continue
            if st.top_m not in frames:
                frames[st.top_m] = apply_top_m(panel.frame, spans, cast(int, st.top_m))
            decision = newest_decision(st.spec, frames[st.top_m], config)
            own = {s: q for (h, s), q in held.items() if h == st.spec_hash and abs(q) > FLAT}
            # what it holds stays as it is unless a rule below says otherwise (a target of the held notional = no order)
            # ... and what MUST be closed is closed whatever the schedule or the equity says: a dead bar (the
            # engines) and a symbol that left the universe, also while D0 still has bars of it (paper's rule)
            decided[st.spec_hash] = last_bar + tf + config.decision_delay_ns
            dead_of[st.spec_hash] = decision.dead
            # tradepath2d (ADR-092): the engine's stops. A fired stop closes its position whatever the schedule
            # says and blocks its side until the signal changes; the close is an ordinary order at quotes
            # tradepath3a (ADR-093): the state is kept for EVERY strategy: a position's liquidation price and
            # the side a liquidation blocked; the stop reports stay those of a strategy with a stop rule
            has_stop = st.spec.exit.time_stop_bars is not None or st.spec.exit.stop_loss_atr is not None
            step = stop_step(
                st.spec,
                decision,
                frames[st.top_m],
                ledger.stop_states(st.spec_hash),
                entries(ledger.entry_fills(st.spec_hash)),
                decision_ns=decided[st.spec_hash],
                bar_ns=tf,
                live_now=set(prices) - decision.dead,
            )
            ledger.set_stop_states(st.spec_hash, step.states)
            closing = {s for s, x in step.states.items() if x.stop_hit}
            if barred := sorted(s for s, x in step.states.items() if x.blocked):
                blocked_of[st.spec_hash] = barred
            if step.liq_unplaced:
                liq_unplaced[st.spec_hash] = sorted(step.liq_unplaced)
                log.error("paper.liq_unplaced", spec_hash=st.spec_hash, symbols=sorted(step.liq_unplaced))
            weights = stop_weights(st.spec, decision, step.states)
            if has_stop:
                if step.fired:
                    stops_fired[st.spec_hash] = dict(sorted(step.fired.items()))
                    log.warning("paper.stop", spec_hash=st.spec_hash, stops=stops_fired[st.spec_hash])
                if late := sorted(s for s in closing if s not in step.fired and abs(own.get(s, 0.0)) > FLAT):
                    stop_pending[st.spec_hash] = late
                if step.unplaced:
                    stop_unplaced[st.spec_hash] = sorted(step.unplaced)
                    log.error("paper.stop_unplaced", spec_hash=st.spec_hash, symbols=sorted(step.unplaced))
                if step.unevaluated:
                    stop_unevaluated[st.spec_hash] = sorted(step.unevaluated)
                    log.warning("paper.stop_unevaluated", spec_hash=st.spec_hash, symbols=sorted(step.unevaluated))
            keep = {
                s: 0.0 if s in decision.dead or s in left or s in closing else q * prices[s]
                for s, q in own.items()
                if s in prices
            }
            if hold_only:  # nothing new on members that may not be decided on: only the closes above go out
                targets[st.spec_hash] = keep
                universe_held.append(st.spec_hash)
                continue
            if not decision.on_schedule:
                targets[st.spec_hash] = keep  # between rebalance bars nothing else goes out
                off_schedule.append(st.spec_hash)
                continue
            equity = strategy_equity(
                capital_each,
                ledger.strategy_fills(st.spec_hash),
                marks,
                funding=ledger.funding_total(st.spec_hash),
            )
            if equity is None:  # a held symbol without any bar in the window: no size can be computed
                targets[st.spec_hash] = keep
                equity_unknown.append(st.spec_hash)
                continue
            equities[st.spec_hash] = equity
            if equity <= 0:  # nothing left to size on: close what is held, open nothing
                targets[st.spec_hash] = {}
                exhausted.append(st.spec_hash)
                continue
            band = st.spec.execution.min_trade_weight
            wanted = {s: w * equity for s, w in weights.items()}
            banded = sorted(
                s for s, w in weights.items() if s in prices and band_holds(w, own.get(s, 0.0), prices[s], equity, band)
            )
            for s in banded:
                wanted[s] = keep[s]
            if banded:
                band_held[st.spec_hash] = banded
            targets[st.spec_hash] = wanted
    if universe_held:
        summary["universe_held"] = sorted(universe_held)
    if off_schedule:
        summary["off_schedule"] = sorted(off_schedule)
    if equities:
        summary["equity"] = {h: equities[h] for h in sorted(equities)}
    if equity_unknown:
        summary["equity_unknown"] = sorted(equity_unknown)
        log.warning("paper.equity_unknown", strategies=sorted(equity_unknown))
    if exhausted:
        summary["equity_exhausted"] = sorted(exhausted)
        log.error("paper.equity_exhausted", strategies=sorted(exhausted))
    if band_held:
        summary["band_held"] = {h: band_held[h] for h in sorted(band_held)}
    for name, found in (
        ("stops", stops_fired),
        ("blocked", blocked_of),
        ("stop_pending", stop_pending),
        ("stop_unplaced", stop_unplaced),
        ("stop_unevaluated", stop_unevaluated),
        ("liq_unplaced", liq_unplaced),
    ):
        if found:
            summary[name] = {h: found[h] for h in sorted(found)}
    if decided:
        summary["decisions"] = {h: decided[h] for h in sorted(decided)}
    # every strategy trades against ITS OWN position at ITS OWN decision time (`paper.engine.plan_orders`, one call
    # and one decision per strategy: a 1d strategy keeps the day's client ids, so it is planned once a day); a strategy
    # with a position but no target (no longer approved) is flattened under its own spec hash
    intents: list[OrderIntent] = []
    # an approved strategy that was not decided at this tick (a member without klines) is left as it is
    undecided = {st.spec_hash for st in kept} - set(targets)
    holders = {h for (h, _s), q in held.items() if abs(q) > 1e-12} - undecided
    # tradepath2c: a position that must be closed and that quotes could not close is closed here. "Must" = its
    # newest bar is dead, its symbol left the universe, or its strategy is no longer approved; "could not" = the
    # newest order of that strategy in that symbol was a reduce-only order for the WHOLE position (a close, not a
    # partial reduction: review), placed at this decision or the one before (not an old leftover), and it was
    # canceled after its whole fill window without a single fill. Quotes come first
    approved = {st.spec_hash for st in kept}
    span_of = {st.spec_hash: TIMEFRAME_NS[st.spec.timeframe] for st in kept}
    forced_n = 0
    pending: dict[str, list[str]] = {}
    for (spec_hash, symbol), qty in sorted(filled.items()):
        if abs(qty) <= FLAT or spec_hash in undecided:
            continue  # nothing held, or a strategy left as it is
        if not (spec_hash not in approved or symbol in left or symbol in dead_of.get(spec_hash, frozenset())):
            continue
        # named until it is gone: a close that is never canceled in time (a lake more than a decision late) or
        # never planned (under `min_notional`) would otherwise stay held without a word (re-review)
        pending.setdefault(spec_hash, []).append(symbol)
        mark = marks.get(symbol)
        if mark is None or held.get((spec_hash, symbol), 0.0) != qty:
            continue  # no close to book it at, or an order of it is still open
        decision_ns = decided.get(spec_hash, decision_1h)
        last = ledger.last_order(spec_hash, symbol)
        if (
            last is None
            or last.state != "CANCELED"
            or last.filled_qty != 0.0
            or not last.reduce_only
            or last.qty < abs(qty) - QTY_STEP
            or last.decision_ns < decision_ns - span_of.get(spec_hash, HOUR_NS)
        ):
            continue
        forced_id = client_id(cfg.run_id, spec_hash, symbol, decision_ns, 1)  # sequence 0 is the ordinary order
        if ledger.order(forced_id) is not None:
            continue
        side: Side = "sell" if qty > 0 else "buy"
        ledger.submit(
            OrderIntent(forced_id, cfg.run_id, spec_hash, cfg.venue, symbol, side, abs(qty), None, True, decision_ns)
        )
        ledger.ack(forced_id, f"paper-forced-{forced_id[:8]}")
        fee = abs(qty) * mark * FORCED_EXIT_RATE
        ledger.fill(forced_id, abs(qty), mark, fee=fee, liquidity="taker", at_ns=now_ns, forced=True)
        log.warning("paper.forced_exit", spec_hash=spec_hash, symbol=symbol, qty=qty, price=mark, fee=fee)
        held[(spec_hash, symbol)] = 0.0
        filled[(spec_hash, symbol)] = 0.0
        forced_n += 1
        pending[spec_hash].remove(symbol)
    if forced_n:
        summary["forced_exits"] = forced_n
    if any(pending.values()):
        summary["must_close_pending"] = {h: pending[h] for h in sorted(pending) if pending[h]}
    for spec_hash in sorted(set(targets) | holders):
        intents.extend(
            plan_orders(
                run_id=cfg.run_id,
                spec_hash=spec_hash,
                venue=cfg.venue,
                decision_ns=decided.get(spec_hash, decision_1h),
                targets=targets.get(spec_hash, {}),
                positions={s: q for (h, s), q in held.items() if h == spec_hash},
                prices=order_prices,
                min_notional=cfg.min_notional,
                filled={s: q for (h, s), q in filled.items() if h == spec_hash},
            )
        )
    intents = [i for i in intents if ledger.order(i.client_id) is None]  # an existing id is not re-checked
    exposure = account_exposure(ledger, order_prices, capital=cfg.capital, now_ns=now_ns)
    signed = [(i.symbol, i.qty * order_prices.get(i.symbol, 0.0) * (1 if i.side == "buy" else -1)) for i in intents]
    for intent, violations in zip(intents, approve_in_order(signed, exposure, active.limits), strict=True):
        if violations:
            summary["refused"] = int(cast(int, summary["refused"])) + 1
            log.warning("paper.order_refused", client_id=intent.client_id, violations=violations)
            continue
        before = ledger.order(intent.client_id)
        ledger.submit(intent)
        if before is None:
            summary["submitted"] = int(cast(int, summary["submitted"])) + 1
    return summary


def liquidate_positions(
    cfg: PaperConfig, ledger: PaperLedger, feed: MarketFeed, *, now_ns: int
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """The engine's liquidation (tradepath3a, ADR-093), at every tick: for each position with a liquidation
    price, the MARK minutes after the last one read (first: from the entry decision on) are compared with it,
    oldest first. A minute that reaches it closes the position IN THE LEDGER at that price for the cost model's
    liquidation fee (`fill.liquidated`; never a quote order: the exchange does this, not the strategy), cancels
    the strategy's open orders in the symbol and blocks the side until the signal changes; the cancels, the
    order, its fill and the state are ONE transaction (a process that dies inside leaves nothing of it and
    the next tick liquidates). Returns (liquidated,
    late): spec hash -> symbols; `late` = held positions whose newest mark minute is older than `MARK_LATE_NS`
    (no liquidation can be seen there)."""
    filled = ledger.strategy_positions()
    watch: dict[tuple[str, str], StopState] = {}
    for h in sorted({h for h, _s in filled}):
        for symbol, state in ledger.stop_states(h).items():
            qty = filled.get((h, symbol), 0.0)
            if state.side != 0 and state.liq_price is not None and abs(qty) > FLAT and (qty > 0) == (state.side > 0):
                watch[(h, symbol)] = state
    done: dict[str, list[str]] = {}
    late: dict[str, list[str]] = {}
    if not watch:
        return done, late

    def seen(state: StopState) -> int:
        if state.liq_evaluated_ns is not None:
            return state.liq_evaluated_ns
        return (state.entry_decision_ns or 0) - 1

    first = min(seen(s) for s in watch.values()) + 1
    minutes = feed.mark_minutes(sorted({s for _h, s in watch}), FeedWindow(first, now_ns))
    by = {str(s): part.sort("event_ns") for (s,), part in minutes.partition_by("symbol", as_dict=True).items()}
    for (h, symbol), state in sorted(watch.items()):
        cursor, liq = seen(state), cast(float, state.liq_price)
        part = by.get(symbol)
        part = part.filter(pl.col("event_ns") > cursor) if part is not None else None
        if part is None or part.height == 0:
            if now_ns - max(cursor, 0) > MARK_LATE_NS:
                late.setdefault(h, []).append(symbol)
            continue
        times = [int(t) for t in part["event_ns"].to_list()]
        # a minute without a low or a high decides nothing (the engine's NaN mark)
        lows = [math.nan if v is None else float(v) for v in part["low"].to_list()]
        highs = [math.nan if v is None else float(v) for v in part["high"].to_list()]
        hit = next((k for k in range(len(times)) if liquidated(state.side, liq, [lows[k]], [highs[k]])), None)
        if hit is None:
            ledger.set_stop_state(h, symbol, replace(state, liq_evaluated_ns=times[-1]))
            if now_ns - times[-1] > MARK_LATE_NS:
                late.setdefault(h, []).append(symbol)
            continue
        qty = filled[(h, symbol)]
        liq_id = client_id(cfg.run_id, h, symbol, times[hit], 2)  # 0 = the ordinary order, 1 = a forced exit
        if ledger.order(liq_id) is not None:
            # one liquidation per (strategy, symbol, minute), written whole: an order of that id beside a
            # position that is still held is a state this code never writes. Nothing is changed
            log.error("paper.liquidation_conflict", spec_hash=h, symbol=symbol, minute=times[hit], order=liq_id)
            late.setdefault(h, []).append(symbol)
            continue
        side: Side = "sell" if qty > 0 else "buy"
        fee = liquidation_fee(qty, liq)
        with ledger.transaction():
            for open_id, _decision in ledger.open_orders_of(h, symbol):
                ledger.cancel(open_id, "paper: the position was liquidated")
            ledger.submit(OrderIntent(liq_id, cfg.run_id, h, cfg.venue, symbol, side, abs(qty), None, True, times[hit]))
            ledger.ack(liq_id, f"paper-liq-{liq_id[:8]}")
            ledger.fill(liq_id, abs(qty), liq, fee=fee, liquidity="taker", at_ns=now_ns, liquidated=True)
            ledger.set_stop_state(h, symbol, StopState(0, None, None, None, False, state.side, state.evaluated_ns))
        log.error("paper.liquidation", spec_hash=h, symbol=symbol, qty=qty, price=liq, fee=fee, minute=times[hit])
        done.setdefault(h, []).append(symbol)
    return done, late


def book_funding_payments(
    ledger: PaperLedger, feed: MarketFeed, *, now_ns: int
) -> tuple[dict[str, float], dict[str, list[str]], dict[str, list[str]], dict[str, list[str]], dict[str, list[str]]]:
    """The engine's funding cash flow (tradepath3a, ADR-093), at every tick: every settlement of the last
    `FUNDING_WINDOW_NS` that a strategy held a quantity at and that is not booked yet is booked once
    (`paper.rules.funding_cash` on the quantity its fills had built by the settlement's time). The price is the
    engine's first choice, the 1m MARK open of the settlement's minute; without that minute the mark price of the
    exchange's own record (`price_source` "record": the paper process's fallback); without both it waits.
    A settlement waits while the strategy has an OPEN order in the symbol that was decided at or before it
    (review): that order's fills are written later with their own, earlier times, so the quantity held at the
    settlement is not known yet, and a booked payment is never corrected.
    Returns (paid now per spec hash, unpriced, missing, waiting, lapsing): `missing` = positions held longer
    than `FUNDING_LATE_NS` without any settlement record in that time; `lapsing` = symbols with a settlement
    that is still waiting or unpriced `FUNDING_LAPSE_NS` after its time (it leaves the window within a day
    and is then never booked: nothing is booked on a guess, the operator is told). A settlement held up by an
    open order is named whatever the fills so far say, also for a symbol or a strategy without any fill yet
    (third review: an entry order that stays open hid the settlements behind it)."""
    oldest_open = ledger.oldest_open_decisions()
    hashes = sorted({*ledger.strategies_with_fills(), *(h for h, _s in oldest_open)})
    fills = {h: ledger.strategy_fills(h) for h in hashes}
    symbols = sorted({*(f[1] for own in fills.values() for f in own), *(s for _h, s in oldest_open)})
    paid: dict[str, float] = {}
    unpriced: dict[str, list[str]] = {}
    missing: dict[str, list[str]] = {}
    waiting: dict[str, list[str]] = {}
    lapsing: dict[str, list[str]] = {}
    if not symbols:
        return paid, unpriced, missing, waiting, lapsing

    def held_up(into: dict[str, list[str]], h: str, symbol: str, event_ns: int) -> None:
        for names in (into, lapsing) if now_ns - event_ns > FUNDING_LAPSE_NS else (into,):
            if symbol not in names.setdefault(h, []):
                names[h].append(symbol)

    rows = feed.settlements(symbols, FeedWindow(now_ns - FUNDING_WINDOW_NS, now_ns))
    events = [
        (str(s), int(t), float(r), None if p is None else float(p))
        for s, t, r, p in rows.select("symbol", "event_ns", "rate", "mark_price").iter_rows()
    ]
    todo: list[tuple[str, str, int, float, float | None]] = []
    for h, own in fills.items():
        booked = ledger.funding_booked(h)
        traded = {f[1] for f in own}
        for symbol, event_ns, rate, record in events:
            if (symbol, event_ns) in booked:
                continue
            if oldest_open.get((h, symbol), event_ns + 1) <= event_ns:
                held_up(waiting, h, symbol, event_ns)
                continue
            if symbol not in traded:
                continue
            if funding_cash(own, symbol, event_ns, price=0.0, rate=0.0)[0] != 0.0:
                todo.append((h, symbol, event_ns, rate, record))
    opens: dict[tuple[str, int], float] = {}
    if todo:
        first = min(t for _h, _s, t, _r, _p in todo) // MINUTE_NS * MINUTE_NS
        marks = feed.mark_minutes(sorted({s for _h, s, _t, _r, _p in todo}), FeedWindow(first, now_ns))
        opens = {
            (str(s), int(t)): float(o)
            for s, t, o in marks.select("symbol", "event_ns", "open").iter_rows()
            if o is not None
        }
    for h, symbol, event_ns, rate, record in todo:
        minute_open = opens.get((symbol, event_ns // MINUTE_NS * MINUTE_NS))
        price, source = (minute_open, "mark") if minute_open is not None else (record, "record")
        if price is None:
            held_up(unpriced, h, symbol, event_ns)
            continue
        qty, amount = funding_cash(fills[h], symbol, event_ns, price=price, rate=rate)
        if ledger.book_funding(FundingPayment(h, symbol, event_ns, rate, price, source, qty, amount)):
            paid[h] = paid.get(h, 0.0) + amount
            log.info("paper.funding", spec_hash=h, symbol=symbol, event_ns=event_ns, amount=amount, source=source)
    recent = {s for s, t, _r, _p in events if t > now_ns - FUNDING_LATE_NS}
    for h in fills:
        for symbol, entry in entries(ledger.entry_fills(h)).items():
            if now_ns - entry.decision_ns > FUNDING_LATE_NS and symbol not in recent:
                missing.setdefault(h, []).append(symbol)
    return paid, unpriced, missing, waiting, lapsing


def account_exposure(ledger: PaperLedger, prices: dict[str, float], *, capital: float, now_ns: int) -> Exposure:
    """The account as the risk limits see it (review finding 5): positions AND open orders' remaining notional;
    loss windows = realized since the window start + the current unrealized P&L (conservative: the whole
    unrealized loss counts in every window); the order rate counts the orders created in the last minute."""
    positions = ledger.positions()
    per = {s: p.qty * prices.get(s, p.avg_price) for s, p in positions.items()}
    for o in ledger.open_orders():
        remaining = (o.qty - o.filled_qty) * prices.get(o.symbol, 0.0) * (1 if o.side == "buy" else -1)
        per[o.symbol] = per.get(o.symbol, 0.0) + remaining
    unrealized = sum(p.qty * (prices.get(s, p.avg_price) - p.avg_price) for s, p in positions.items())
    total = sum(p.realized_pnl - p.fees for p in positions.values()) + unrealized
    return Exposure(
        equity=capital + total,
        gross_notional=sum(abs(v) for v in per.values()),
        per_symbol=per,
        daily_pnl=ledger.realized_since(now_ns - DAY_NS) + unrealized,
        weekly_pnl=ledger.realized_since(now_ns - 7 * DAY_NS) + unrealized,
        total_pnl=total,
        orders_last_minute=ledger.orders_since(now_ns - MINUTE_NS),
    )


async def loop(
    settings: Settings, cfg: PaperConfig, *, interval_s: float, duration_s: float | None, symbols: list[str] | None
) -> int:
    run_dir = settings.data_root / "run"
    health = Health("paper", run_dir / "paper.heartbeat.json")
    ledger = PaperLedger.open(settings.data_root / "meta" / "ledger.db")
    policy = PolicyStore(paper_verifier(settings.data_root))
    feed = LakeFeed(settings.data_root)  # one per process: the per-file bar cache lives across ticks
    validator_db = settings.data_root / "meta" / "validator.db"
    vstore = ValidatorStore.open(validator_db) if validator_db.exists() else None  # lifecycle moves (signer paper)
    lifecycle = LifecycleLedger(vstore.conn) if vstore is not None else None
    health_day: int | None = None
    started = time.monotonic()
    try:
        while True:
            if (run_dir / STOP_FILE).exists():
                log.info("paper.stop_file")
                break
            now_ns = time.time_ns()
            rest_age = _heartbeat_age_s(run_dir / "rest.heartbeat.json", now_ns)
            if rest_age is None or rest_age > 120:
                health.fail("collector", RuntimeError(f"rest heartbeat age {rest_age}"))
                log.warning("paper.collector_stale", age_s=rest_age)
            else:
                try:
                    load_policy(settings.data_root, policy, now_ns=now_ns)
                    strategies = approved_strategies(validator_db, settings.data_root / "meta" / "research.db")
                    traded, _refused = tradable(strategies, lookback_days=cfg.lookback_days)  # = tick's
                    if lifecycle is not None:
                        ref = f"paper:{cfg.run_id}"
                        promote_validated(lifecycle, [s.spec_hash for s in traded], evidence_ref=ref)
                        health_day = run_health_check(
                            feed, ledger, lifecycle, traded, cfg, now_ns=now_ns, last_day=health_day
                        )
                    summary = tick(
                        settings, cfg, ledger, policy, now_ns=now_ns, symbols=symbols, strategies=strategies, feed=feed
                    )
                    health.ok["tick"] = health.ok.get("tick", 0) + 1
                    log.info("paper.tick", **{k: v for k, v in summary.items() if k != "slippage_bps"})
                except Exception as e:  # the job runner boundary: record and keep the loop alive
                    health.fail("tick", e)
                    log.exception("paper.tick_failed")
            health.write()
            if duration_s is not None and time.monotonic() - started >= duration_s:
                break
            await asyncio.sleep(interval_s)
    finally:
        ledger.close()
        if vstore is not None:
            vstore.close()
    return 0


def _heartbeat_age_s(path: Path, now_ns: int) -> float | None:
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    at = body.get("at_ns")
    return (now_ns - int(at)) / 1e9 if isinstance(at, int) else None


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="quant_research.paper.run")
    ap.add_argument("--interval-minutes", type=float, default=10.0)
    ap.add_argument("--duration", type=float, default=None)
    ap.add_argument("--run-id", default="paper-v1")
    ap.add_argument("--capital", type=float, default=10_000.0)
    ap.add_argument("--symbols", default="", help="for trials; default: the universe v3 members (catalog)")
    a = ap.parse_args(argv)
    settings = load_settings()
    configure_logging(settings.log_level, json=True)
    try:
        with InstanceLock(settings.data_root / "run" / "paper.lock"):
            code = asyncio.run(
                loop(
                    settings,
                    PaperConfig(a.run_id, capital=a.capital),
                    interval_s=a.interval_minutes * 60,
                    duration_s=a.duration,
                    symbols=[s for s in a.symbols.split(",") if s] or None,
                )
            )
            raise SystemExit(code)
    except AlreadyRunningError as e:
        log.error("paper.already_running", error=str(e))
        raise SystemExit(2) from e


if __name__ == "__main__":
    main()
