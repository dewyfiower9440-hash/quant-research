"""Paper trading process (Phase 6 step 16; design v2.1 §11 "paper=on", §4 K). One instance (lock), a
heartbeat, a STOP file, dependence on the collector heartbeat; one tick every `--interval` minutes:

  1. settle: every open paper order is matched against the quotes that arrived after it (partial fills,
     `max_wait`); unmatched after the wait -> canceled (paper venue: nothing is ever "uncertain" except on
     a crash between journal and projection, which the ledger surfaces at the next reconcile);
  2. decide: for every strategy in lifecycle state Validated / Paper (validator.db, read-only) whose
     holdout verdict passed and that the paper path can reproduce (`paper.support`; the others are reported in
     the summary's `unsupported` and neither decided nor promoted), build the backtest's panel of the
     strategy's timeframe from D0's traded klines (tradepath2b: universe v2 members, the judged top-M, stale and
     dead bars), compile the spec, take the newest decision's target weights, size them with the paper capital,
     check the risk policy (`risk.limits`, signed policy or refuse everything), submit idempotent orders;
  3. reconcile positions; write the heartbeat; record divergence inputs for the measurement report.

Strategy specs are read from research.db (the submitted S3 trial's experiment spec_json) read-only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sqlite3
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import numpy as np
import polars as pl
import structlog

from quant_research.backtest.market import prepare
from quant_research.backtest.panel import PanelConfig, select_top_liquidity
from quant_research.backtest.panel_store import rank_volumes, top_m_by_month
from quant_research.backtest.run import unblob
from quant_research.capture.lock import AlreadyRunningError, InstanceLock
from quant_research.capture.run import Health
from quant_research.config import Settings, load_settings
from quant_research.log import configure_logging
from quant_research.paper.engine import plan_orders, simulate_fills, slippage_bps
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
from quant_research.paper.ledger import OrderIntent, PaperLedger
from quant_research.paper.monitor import (
    StrategyFill,
    check_paper_health,
    daily_returns_from_fills,
    promote_validated,
)
from quant_research.paper.support import request_top_m, unsupported_reasons
from quant_research.risk.limits import Exposure, Limits, approve_in_order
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
FILL_PAD_NS = 5 * 60 * 10**9  # quotes this long before the earliest arrival (reference mid for slippage)
HEALTH_LOOKBACK_DAYS = 45  # the daily health check's mid closes (quote bars: one lake file per hour)
DEFAULT_LIMITS = Limits(
    max_gross_notional=20_000.0,
    max_symbol_notional=8_000.0,
    max_leverage=2.0,
    max_daily_loss=500.0,
    max_weekly_loss=1_500.0,
    max_total_loss=3_000.0,
    max_orders_per_minute=30,
    max_order_notional=5_000.0,
)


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
            top_m, problem = _judged_universe(r, h)
            out.append(Strategy(h, spec, state, _expected(r, passed[h]), top_m, problem))
        return out
    finally:
        v.close()
        r.close()


def _judged_universe(research: sqlite3.Connection, spec_hash: str) -> tuple[int | None, str | None]:
    """(top-M, None) of the request the strategy passed on, or (None, why it is not known): the validator judged
    a cell's candidate on its cell's top-M (ADR-081 addendum 1), so paper trades it there too."""
    # a research.db from before the outbox or migration 0005 (`validator.process.has_request_kind`); any other
    # database error is the tick's failure, never read as "no kind"
    if not any(str(r[1]) == "kind" for r in research.execute("pragma table_info(validation_request)")):
        return None, "research.db has no request kind (no validation_request.kind column)"
    row = research.execute(
        "select v.kind, t.fold from validation_request v join trial t on t.trial_id = v.trial_id "
        "where v.spec_hash = ? order by v.request_id desc limit 1",
        (spec_hash,),
    ).fetchone()
    if row is None:
        return None, "no validation request of this spec in research.db"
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


def target_weights(spec: StrategySpec, frame: pl.DataFrame, config: PanelConfig) -> dict[str, float]:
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
        return {}
    last = targets.weight[-1]
    return {s: float(w) for s, w in zip(market.symbols, last, strict=True) if math.isfinite(float(w)) and w != 0.0}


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


def select_by_liquidity(frame: pl.DataFrame, liquidity: dict[str, float], *, n: int) -> pl.DataFrame:
    """Not used by the tick since tradepath2b (it ranks like the backtest, `select_top_liquidity` on the 30-day
    traded quote volume of D0's klines); kept with its test, removal is proposed for tradepath2c.

    `selected` = the n members with the largest traded quote volume (one value per symbol for the month, ties by
    name). Symbols without a value are never selected (A6-A12 review: they were ranked as 0 and could be picked;
    the backtest's selector leaves them out). Ranking the monthly value directly also avoids weighting it by the
    number of bookTicker bars, which a collection gap would distort."""
    top = [s for s, _v in sorted(liquidity.items(), key=lambda kv: (-kv[1], kv[0]))]
    members = set(frame.filter(pl.col("member"))["symbol"].unique().to_list())
    chosen = [s for s in top if s in members][:n]
    return frame.with_columns((pl.col("member") & pl.col("symbol").is_in(chosen)).alias("selected"))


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
    the universe v2 members of the lookback (the catalog's spans); a list is for tests and trials."""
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
            ledger.fill(o.client_id, f.qty, f.price, fee=f.qty * f.price * 0.0005, liquidity=f.liquidity, at_ns=f.at_ns)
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
    # tradepath2b: the bars are D0's TRADED klines (hourly), the symbols the universe v2 members of the lookback
    spans = feed.members()
    first_ns = now_ns - cfg.lookback_days * DAY_NS
    names = list(symbols) if symbols is not None else universe_symbols(spans, first_ns, now_ns)
    if (as_of := universe_as_of(spans)) is not None:
        summary["universe_as_of"] = as_of
    if not names:  # no catalog, or no v2 span in it: said, never a tick that does nothing without a word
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
    # a position without a price gets no order (`plan_orders` skips it): a symbol that left the universe and
    # whose bars ended is held until somebody closes it, so it is named at every tick that gets this far
    unpriced = sorted({s for (_h, s), qty in held.items() if abs(qty) > 1e-12 and s not in prices})
    if unpriced:
        summary["held_without_price"] = unpriced
        log.warning("paper.held_without_price", symbols=unpriced)
    capital_each = cfg.capital / max(1, len(kept))  # equal capital per approved strategy
    targets: dict[str, dict[str, float]] = {}
    decided: dict[str, int] = {}
    deciding = [] if no_data else kept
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
            weights = target_weights(st.spec, frames[st.top_m], config)
            targets[st.spec_hash] = {s: w * capital_each for s, w in weights.items()}
            decided[st.spec_hash] = last_bar + tf + config.decision_delay_ns
    if decided:
        summary["decisions"] = {h: decided[h] for h in sorted(decided)}
    # every strategy trades against ITS OWN position at ITS OWN decision time (`paper.engine.plan_orders`, one call
    # and one decision per strategy: a 1d strategy keeps the day's client ids, so it is planned once a day); a strategy
    # with a position but no target (no longer approved) is flattened under its own spec hash
    intents: list[OrderIntent] = []
    # an approved strategy that was not decided at this tick (a member without klines) is left as it is
    undecided = {st.spec_hash for st in kept} - set(targets)
    holders = {h for (h, _s), q in held.items() if abs(q) > 1e-12} - undecided
    for spec_hash in sorted(set(targets) | holders):
        intents.extend(
            plan_orders(
                run_id=cfg.run_id,
                spec_hash=spec_hash,
                venue=cfg.venue,
                decision_ns=decided.get(spec_hash, decision_1h),
                targets=targets.get(spec_hash, {}),
                positions={s: q for (h, s), q in held.items() if h == spec_hash},
                prices=prices,
                min_notional=cfg.min_notional,
                filled={s: q for (h, s), q in filled.items() if h == spec_hash},
            )
        )
    intents = [i for i in intents if ledger.order(i.client_id) is None]  # an existing id is not re-checked
    exposure = account_exposure(ledger, prices, capital=cfg.capital, now_ns=now_ns)
    signed = [(i.symbol, i.qty * prices.get(i.symbol, 0.0) * (1 if i.side == "buy" else -1)) for i in intents]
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
                        if health_due(feed, now_ns=now_ns, last_day=health_day):
                            first_ns = now_ns - HEALTH_LOOKBACK_DAYS * DAY_NS
                            # the closes of every symbol the checked strategies filled: the check marks
                            # fills only, and the feed keeps every minute bar it read (the whole universe
                            # was 16 x more)
                            names = health_symbols(ledger, [s.spec_hash for s in traded])
                            bars = feed.bars(names, FeedWindow(first_ns, now_ns))
                            moved = paper_health(ledger, lifecycle, bars, traded, cfg, now_ns=now_ns)
                            if moved:
                                log.warning("paper.degraded", moved=moved)
                            health_day = now_ns // DAY_NS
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
    ap.add_argument("--symbols", default="", help="for trials; default: the universe v2 members (catalog)")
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
