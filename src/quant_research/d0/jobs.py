"""The D0 jobs. Each run: clock offset from /fapi/v1/time, the job's calls, one part file per source.

Budget per job as the shared ledger counts it (documented weight, at least 1; D0 cap 120/min;
see working/2026-12-01-d0-budget.md):
- 1m        time 1 + premiumIndex(all) 10                                              = 11 per run
- 1h        time 1 + insuranceBalance 40 (probe; docs 1) + ADL 1 + option mark 5 + OI 1 x <= 50 pairs = <= 97
- 1d        time 1 + fundingInfo 1 (docs 0) + constituents 2 x 20 symbols              = 42 (paced over >= 30 s)
- upbit-sec time 1 (Binance) + Upbit candle group only, at most `max_requests` per run, <= 5 per second
- binance-contract-ls (data expansion 1) time 1 + at most CONTRACT_MAX_CALLS (60) /futures/data calls
- bithumb-wallet (data expansion 1) no Binance call at all: one Bithumb call, no clock measurement
Worst real minutes without the kline jobs (their lines are at the end):
hh:07 = 1m + 1h <= 108, 00:17 = 1m + 1d = 53,upbit-sec minutes = 1m + 1 = 12,
hh:37 = 1m + binance-contract-ls <= 72 (the tasks run it at hh:37:15, ext at hh:22:15).
- ext (data expansion 2; replaces the bithumb-wallet task) no Binance call: bithumb-wallet and the keyed
  upbit-wallet every hour, deribit-rv daily, Coinalyze minute liquidations (1m every 6 h, 5m daily, never in the
  same run, 18 symbols at one call per 3 s = 20 / minute, half of Coinalyze's 40)
- binance-klines-1m (tradepath2a) time 1 + one weight-1 call per symbol (weight-2 pages when over 99 bars behind),
  at most `budget.kline_share` = 50 in each of the minutes hh:01..hh:04 -> 1m + 50 = 61
- binance-klines-backfill (tradepath2a) time 1 + weight-2 pages, at most 50 a minute, 0 in hh:01..04 / 07 / 08,
  40 in hh:37 / 38 -> by the table worst hh:37 = 1m + binance-contract-ls + 40 <= 112, 00:17 = 1m + 1d + 50 = 103.
  In practice less: both kline jobs ask nothing while 1h, 1d or binance-contract-ls runs (its lock) or once the
  minute's shared ledger reached 100, and count every retry against their share (`_KlinePace`). Timers only,
  never in `--loop`
- binance-mark-klines-1m (tradepath3a) time 1 + one weight-1 call per symbol, at most 50 in each of hh:05, 06,
  09, 10 -> 1m + 50 = 61; binance-funding-settled (tradepath3a) time 1 + one call per symbol (no request weight,
  reserved as 1), at most 50 in each of hh:11..13. The backfill asks nothing in those seven minutes. Same pace
  rules, timers only
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

import structlog

from quant_research.d0 import store
from quant_research.d0.budget import KlineKind, kline_share, reserved_weight
from quant_research.d0.keys import (
    COINALYZE_KEY_NAMES,
    DEFAULT_COINALYZE_ENV,
    DEFAULT_UPBIT_ENV,
    UPBIT_KEY_NAMES,
    KeyMissingError,
    load_keys,
    upbit_auth_header,
)
from quant_research.d0.net import (
    CallFailedError,
    CycleSkippedAfterError,
    CycleSkippedError,
    Fetcher,
    HardStopError,
    Response,
)
from quant_research.d0.store import Json, Record

log = structlog.get_logger(__name__)

JobName = Literal[
    "1m",
    "1h",
    "1d",
    "upbit-sec",
    "bithumb-wallet",
    "binance-contract-ls",
    "upbit-wallet",
    "deribit-rv",
    "coinalyze-1m",
    "coinalyze-5m",
    "ext",
    "binance-klines-1m",
    "binance-klines-backfill",
    "binance-mark-klines-1m",
    "binance-funding-settled",
]
JOBS: tuple[JobName, ...] = (
    "1m",
    "1h",
    "1d",
    "upbit-sec",
    "bithumb-wallet",
    "binance-contract-ls",
    "upbit-wallet",
    "deribit-rv",
    "coinalyze-1m",
    "coinalyze-5m",
    "ext",
    "binance-klines-1m",
    "binance-klines-backfill",
    "binance-mark-klines-1m",
    "binance-funding-settled",
)
STALE_LOCK_S: dict[JobName, float] = {
    "1m": 120,
    "1h": 1800,
    "1d": 3 * 3600,
    "upbit-sec": 900,
    "bithumb-wallet": 1800,
    "binance-contract-ls": 1800,
    "upbit-wallet": 1800,
    "deribit-rv": 1800,
    "coinalyze-1m": 1800,
    "coinalyze-5m": 1800,
    "ext": 1800,  # sub-job budgets: Coinalyze 120 s, the others one or two calls of <= 10 s each
    "binance-klines-1m": 900,  # a run ends after 285 s
    "binance-klines-backfill": 900,  # a run ends after 540 s; the next one starts 600 s after it began
    "binance-mark-klines-1m": 900,  # a run ends after 335 s
    "binance-funding-settled": 900,  # a run ends after 155 s
}


@dataclass(frozen=True, slots=True)
class KeyFiles:
    """Where the keyed jobs read their keys (data expansion 2; paths are settings, the defaults the user's)."""

    upbit: Path = DEFAULT_UPBIT_ENV
    coinalyze: Path = DEFAULT_COINALYZE_ENV


MAX_ABS_OFFSET_MS = 250.0  # same threshold as quant_research.capture.clockref.ClockReference
CONSTITUENT_SYMBOLS: tuple[str, ...] = (
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "TRXUSDT", "LINKUSDT", "AVAXUSDT",
    "SUIUSDT", "LTCUSDT", "BCHUSDT", "DOTUSDT", "TONUSDT", "XLMUSDT", "HBARUSDT", "UNIUSDT", "AAVEUSDT", "NEARUSDT",
)  # fmt: skip
CONSTITUENT_PACE_S = 1.5  # 20 calls x weight 2 spread over 30 s
OPTION_OI_PACE_S = 0.2
# Each OI call reserves 1 in the ledger. The 1h minute (hh:07) also holds 1m's 11 and 1h's fixed 47:
# 11 + 47 + 50 = 108 <= 120, leaving room for a few retries. The probe of 2026-12-01 saw 41 pairs.
MAX_OPTION_OI_CALLS = 50
UPBIT_TOP_N = 10  # the request budget of upbit-sec is planned for this many markets
# User decision 7 (2026-12-03): these are followed whatever their rank; the other slots are appended by traded
# value over the last UPBIT_SEEN_WINDOW daily rankings and are kept once given (`select_upbit_targets`).
UPBIT_FIXED: tuple[str, ...] = ("KRW-BTC", "KRW-ETH", "KRW-XRP", "KRW-SOL", "KRW-USDT", "KRW-DOGE")
UPBIT_SEEN_WINDOW = 7
UPBIT_ABSENT_RUNS = 2  # an appended market gives its slot back after this many rankings in a row without it
UPBIT_ABSENT_GAP_NS = 12 * 3_600 * 10**9  # rankings closer than this to the last counted one add no absence
UPBIT_MARKET = re.compile(r"KRW-[A-Z0-9]+")  # the only market names D0 accepts (user decision, 2026-12-03)
UPBIT_PACE_S = 0.2  # <= 5 requests per second: half of the candle group's 10/s
UPBIT_PAGE = 200
UPBIT_LAG_S = 5  # never ask for the last few seconds (candle still forming)
UPBIT_RETENTION_S = 92 * 86_400  # docs: seconds candles are kept "up to 3 months" (3 calendar months <= 92 days)
# Backfill ends after this many empty pages in a row (each moves `to` 200 s back): 108 x 200 s = 6 h without a
# single trade. A top-10 KRW market has no such gap outside a long exchange outage (assumption, 미확인), while
# with count-style pages an empty page already means the start of the data: 108 extra requests once per market.
UPBIT_MAX_EMPTY_PAGES = 108
# One upbit-sec run stops after 600 s even with requests left: a run must end before the next one (every 5 min)
# would judge its lock stale (STALE_LOCK_S["upbit-sec"] = 900 s) and run the same cursors at the same time.
UPBIT_RUN_BUDGET_S = 600.0


@dataclass
class Run:
    root: Path
    fetcher: Fetcher
    job: JobName
    offset_ms: float | None = None
    clock_suspect: bool = True
    parts: dict[str, int] = field(default_factory=dict[str, int])
    keys: KeyFiles = field(default_factory=KeyFiles)

    def now_ns(self) -> int:
        return self.fetcher.clock.now_ns()

    def sleep(self, seconds: float) -> None:
        self.fetcher.clock.sleep(seconds)

    def record(self, recv_ns: int, payload: Json, exchange_ts_ms: int | None) -> Record:
        return Record(recv_ns, self.offset_ms, self.clock_suspect, exchange_ts_ms, payload)

    def write(self, source: str, records: Iterable[Record]) -> None:
        rows = list(records)
        if store.write_part(self.root, source, self.job, rows, now_ns=self.now_ns()) is not None:
            self.parts[source] = self.parts.get(source, 0) + len(rows)


def _int(value: Json) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def exchange_ts_ms(body: Json) -> int | None:
    """Largest of the time / updateTime / timestamp fields of an object or of the objects of a list."""
    items: list[Json] = body if isinstance(body, list) else [body]
    best: int | None = None
    for item in items:
        if isinstance(item, dict):
            for key in ("time", "updateTime", "timestamp"):
                v = _int(item.get(key))
                if v is not None and (best is None or v > best):
                    best = v
    return best


def measure_clock(run: Run) -> None:
    """offset = server - local midpoint (quant_research.domain.probe.clock_offset_ms); suspect when |offset| or
    rtt/2 exceeds 250 ms, or when the measurement failed."""
    try:
        r = run.fetcher.get("fapi_time")
    except CallFailedError as e:
        log.warning("d0.clock_failed", error=str(e))
        run.offset_ms, run.clock_suspect = None, True
        return
    server = _int(r.body.get("serverTime")) if isinstance(r.body, dict) else None
    if server is None:
        run.offset_ms, run.clock_suspect = None, True
        return
    send_ms, recv_ms = r.sent_ns / 1e6, r.recv_ns / 1e6
    run.offset_ms = round(server - (send_ms + recv_ms) / 2, 3)
    rtt_ms = recv_ms - send_ms
    run.clock_suspect = abs(run.offset_ms) > MAX_ABS_OFFSET_MS or rtt_ms / 2 > MAX_ABS_OFFSET_MS


def _snapshot(run: Run, source: str, endpoint: str, params: dict[str, str | int] | None = None) -> Response:
    """One call, one record. A response kept by a 60 % skip is written before the skip propagates."""
    try:
        r = run.fetcher.get(endpoint, params)
    except CycleSkippedAfterError as e:
        r = e.response
        run.write(source, [run.record(r.recv_ns, r.body, exchange_ts_ms(r.body))])
        raise
    run.write(source, [run.record(r.recv_ns, r.body, exchange_ts_ms(r.body))])
    return r


def job_1m(run: Run) -> None:
    measure_clock(run)
    _snapshot(run, "binance.premium_index", "premium_index_all")


def option_pairs(mark_body: Json) -> list[tuple[str, str]]:
    """(underlyingAsset, expiration YYMMDD) pairs from option symbols like BTC-251226-100000-C."""
    pairs: set[tuple[str, str]] = set()
    if isinstance(mark_body, list):
        for item in mark_body:
            sym = item.get("symbol") if isinstance(item, dict) else None
            if isinstance(sym, str):
                bits = sym.split("-")
                if len(bits) == 4 and bits[1].isdigit() and len(bits[1]) == 6:
                    pairs.add((bits[0], bits[1]))
    return sorted(pairs)


def job_1h(run: Run) -> None:
    measure_clock(run)
    _snapshot(run, "binance.insurance_balance", "insurance_balance")
    _snapshot(run, "binance.adl_risk", "adl_risk")
    mark = _snapshot(run, "binance.option_mark", "option_mark")
    rows: list[Record] = []
    pairs = option_pairs(mark.body)
    if len(pairs) > MAX_OPTION_OI_CALLS:
        log.warning("d0.option_oi_truncated", pairs=len(pairs), kept=MAX_OPTION_OI_CALLS)
    try:
        for underlying, expiration in pairs[:MAX_OPTION_OI_CALLS]:
            try:
                r = run.fetcher.get("option_oi", {"underlyingAsset": underlying, "expiration": expiration})
            except CallFailedError as e:
                log.warning("d0.option_oi_failed", underlying=underlying, expiration=expiration, error=str(e))
                continue
            except CycleSkippedAfterError as e:  # keep the response that crossed 60 %, then end the cycle
                payload_last: Json = {"underlyingAsset": underlying, "expiration": expiration, "data": e.response.body}
                rows.append(run.record(e.response.recv_ns, payload_last, exchange_ts_ms(e.response.body)))
                raise
            payload: Json = {"underlyingAsset": underlying, "expiration": expiration, "data": r.body}
            rows.append(run.record(r.recv_ns, payload, exchange_ts_ms(r.body)))
            run.sleep(OPTION_OI_PACE_S)
    finally:
        run.write("binance.option_oi", rows)


def _krw_markets(run: Run) -> list[str]:
    r = run.fetcher.get("upbit_market_all")
    body = r.body if isinstance(r.body, list) else []
    raw = [item.get("market") for item in body if isinstance(item, dict)]
    kept = sorted(set(_names(raw)))
    dropped = len({m for m in raw if isinstance(m, str) and m.startswith("KRW-")} - set(kept))
    if dropped:  # a KRW market D0 does not follow because of its name: say so (the count only, never the text)
        log.warning("d0.upbit_names_dropped", n=dropped, kept=len(kept))
    return kept


def _names(value: Json) -> list[str]:
    """Market names out of untrusted JSON (an exchange answer, a state file). A name becomes a request parameter
    and a state file name (`upbit-sec-<market>.json`), so anything but `KRW-` and upper-case letters or digits
    is dropped here: no separator, no dot, no lower case."""
    if not isinstance(value, list):
        return []
    return [m for m in value if isinstance(m, str) and UPBIT_MARKET.fullmatch(m)]


def select_upbit_targets(
    prev: Mapping[str, Json] | None,
    ranked: Sequence[str],
    listed: Collection[str],
    *,
    n: int = UPBIT_TOP_N,
    fixed: Sequence[str] = UPBIT_FIXED,
    window: int = UPBIT_SEEN_WINDOW,
    absent_runs: int = UPBIT_ABSENT_RUNS,
    day: str | None = None,
    now_ns: int | None = None,
) -> dict[str, Json]:
    """The markets the seconds candles follow (user decision 7, 2026-12-03): the fixed majors plus up to
    `n - len(fixed)` appended markets, and an appended market stays once it is in. Pure: the new `upbit-top` state.

    `ranked` is today's KRW markets by 24 h traded value (best first), `listed` every KRW market the exchange
    lists now. A free slot goes to the market that was in the daily top `n` most often over the last `window`
    rankings (ties: today's rank, then name), so one loud day does not take a slot for good on its own merit
    alone once history exists. Only a market the exchange has not listed for `absent_runs` rankings in a row
    gives its slot back (kept under `delisted`; the running count is `absent`). With `now_ns` (the time of the
    ranking) an absence counts only when `UPBIT_ABSENT_GAP_NS` (12 h) have passed since the last counted ranking
    (`absent_at_ns`): a late daily run and the timed run minutes after it, on two UTC days, count once. A state
    without `absent_at_ns` (written before this rule), or a call without `now_ns`, uses the day rule: with `day`
    (the UTC day of the ranking) a day is counted once, however often it is ranked (`absent_day`). A market that
    is not listed now, fixed or appended, is left out of `markets` for this run and keeps its place.

    `markets` keeps its meaning and `at_ns` its key (set by the caller), so the collector outside the repository
    still reads this state. A state without `sticky` (written by that collector) seeds the appended slots with
    its first non-fixed markets: everything it ever followed would not fit the budget of `n`.
    """
    core = list(fixed[:n])
    slots = n - len(core)
    history = (
        [_names(ranking) for ranking in cast(list[Json], prev.get("seen"))]
        if prev and isinstance(prev.get("seen"), list)
        else []
    )
    history = [*history, [m for m in ranked[:n]]][-window:]
    if prev is not None and isinstance(prev.get("sticky"), list):
        kept = _names(prev.get("sticky"))
    else:
        kept = [m for m in _names(prev.get("markets") if prev else None) if m not in core]
    kept = [m for m in dict.fromkeys(kept) if m not in core][:slots]
    # One ranking without a market is not a delisting (a partial answer would hand a slot away for good): the
    # slot is given back only after `absent_runs` rankings in a row, and a market that is back starts at zero.
    # A second ranking on a day that was already counted (a manual run, a delayed task right before the timed
    # one) adds nothing: two rankings minutes apart would otherwise read one short outage as two absences.
    before = prev.get("absent") if prev else None
    counted = prev.get("absent_day") if prev else None
    counted_at = _int(prev.get("absent_at_ns")) if prev else None
    if now_ns is not None and counted_at is not None:
        step = 1 if now_ns - counted_at >= UPBIT_ABSENT_GAP_NS else 0
    else:
        step = 0 if day is not None and counted == day else 1
    missed = {m: _int(c) or 0 for m, c in before.items()} if isinstance(before, dict) else {}
    absent = {m: missed.get(m, 0) + step for m in kept if m not in listed}
    gone = [m for m in kept if absent.get(m, 0) >= absent_runs]
    sticky = [m for m in kept if m not in gone]
    absent = {m: c for m, c in absent.items() if m not in gone and c > 0}
    count: dict[str, int] = {}
    for ranking in history:
        for m in dict.fromkeys(ranking):
            count[m] = count.get(m, 0) + 1
    today = {m: i for i, m in enumerate(ranked)}
    waiting = [m for m in count if m in listed and m not in core and m not in sticky]
    waiting.sort(key=lambda m: (-count[m], today.get(m, len(today)), m))
    sticky = [*sticky, *waiting[: slots - len(sticky)]]
    targets = [m for m in [*core, *sticky] if m in listed]  # a market that is away now is not asked for
    targets.sort(key=lambda m: (today.get(m, len(today)), m))
    delisted = list(dict.fromkeys([*_names(prev.get("delisted") if prev else None), *gone]))
    return {
        "markets": cast(list[Json], targets),
        "fixed": cast(list[Json], core),
        "sticky": cast(list[Json], sticky),
        "seen": cast(list[Json], history),
        "absent": cast(dict[str, Json], absent),
        "absent_day": day if step else counted,  # the last day whose ranking was counted
        "absent_at_ns": now_ns if step and now_ns is not None else counted_at,  # ... and its time
        "delisted": cast(list[Json], delisted),
    }


def rank_upbit_top(run: Run, n: int = UPBIT_TOP_N) -> list[str]:
    """Rank the KRW markets by 24 h traded value (acc_trade_price_24h) and save the markets to follow to state
    `upbit-top` (`select_upbit_targets`). When the exchange lists no KRW market at all (a malformed answer), the
    state is left as it is: an empty list would hand every appended slot back."""
    markets = _krw_markets(run)
    prev = store.load_state(run.root, "upbit-top")
    if not markets:
        log.warning("d0.upbit_no_markets", kept=prev is not None)
        return _names(prev.get("markets")) if prev else []
    values: dict[str, float] = {}
    asked = set(markets)
    for i in range(0, len(markets), 100):
        r = run.fetcher.get("upbit_ticker", {"markets": ",".join(markets[i : i + 100])})
        for item in r.body if isinstance(r.body, list) else []:
            if isinstance(item, dict):
                m, v = item.get("market"), item.get("acc_trade_price_24h")
                if isinstance(m, str) and m in asked and isinstance(v, int | float) and not isinstance(v, bool):
                    values[m] = float(v)
        run.sleep(UPBIT_PACE_S)
    ranked = sorted(values, key=lambda m: (-values[m], m))
    now = run.now_ns()
    state = select_upbit_targets(prev, ranked, set(markets), n=n, day=store.utc_day(now), now_ns=now)
    gone = [m for m in _names(state["delisted"]) if m not in _names(prev.get("delisted") if prev else None)]
    if gone:
        log.warning("d0.upbit_delisted", markets=gone)
    store.save_state(run.root, "upbit-top", {**state, "at_ns": run.now_ns()})
    return _names(state["markets"])


def job_1d(run: Run) -> None:
    measure_clock(run)
    _snapshot(run, "binance.funding_info", "funding_info")
    rows: list[Record] = []
    try:
        for sym in CONSTITUENT_SYMBOLS:
            try:
                r = run.fetcher.get("constituents", {"symbol": sym})
            except CallFailedError as e:
                log.warning("d0.constituents_failed", symbol=sym, error=str(e))
                continue
            except CycleSkippedAfterError as e:  # keep the response that crossed 60 %, then end the cycle
                rows.append(run.record(e.response.recv_ns, e.response.body, exchange_ts_ms(e.response.body)))
                raise
            rows.append(run.record(r.recv_ns, r.body, exchange_ts_ms(r.body)))
            run.sleep(CONSTITUENT_PACE_S)
    finally:
        run.write("binance.constituents", rows)
    top_all = _krw_markets(run)
    _snapshot(run, "upbit.orderbook_instruments", "upbit_orderbook_instruments", {"markets": ",".join(top_all)})
    rank_upbit_top(run)
    store.compact_finished(run.root, today=store.utc_day(run.now_ns()))


# --- Upbit seconds candles ------------------------------------------------------------------------------


def _iso(t_s: int) -> str:
    return datetime.fromtimestamp(t_s, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def candle_second(row: Json) -> int | None:
    if not isinstance(row, dict):
        return None
    raw = row.get("candle_date_time_utc")
    if not isinstance(raw, str):
        return None
    return int(datetime.fromisoformat(raw).replace(tzinfo=UTC).timestamp())


@dataclass
class Cursor:
    """Checked range [oldest_s, newest_s] of a market, contiguous: every candle in it has been written (seconds
    without trades have no candle). Backfill walks oldest down, increments walk newest up, so a run cut short
    resumes where it stopped and never leaves a hole. `empty_streak` counts consecutive empty backfill pages."""

    newest_s: int
    oldest_s: int
    backfill_done: bool = False
    empty_streak: int = 0

    @classmethod
    def load(cls, root: Path, market: str, now_s: int) -> Cursor:
        st = store.load_state(root, f"upbit-sec-{market}")
        if st is None:
            start = now_s - UPBIT_LAG_S
            return cls(start, start + 1)  # empty range: oldest > newest
        newest, oldest = _int(st.get("newest_s")), _int(st.get("oldest_s"))
        if newest is None or oldest is None:
            raise store.StoreError(f"cursor upbit-sec-{market} is malformed")
        return cls(newest, oldest, st.get("backfill_done") is True, _int(st.get("empty_streak")) or 0)

    def save(self, root: Path, market: str) -> None:
        store.save_state(
            root,
            f"upbit-sec-{market}",
            {
                "newest_s": self.newest_s,
                "oldest_s": self.oldest_s,
                "backfill_done": self.backfill_done,
                "empty_streak": self.empty_streak,
            },
        )


def _candles(run: Run, market: str, to_s: int) -> tuple[Response, list[Json]]:
    """One page. A 200 whose body is not a list is a failure, not an empty page: treating it as empty would mark
    up to 199 seconds as checked without their candles (a permanent hole)."""
    r = run.fetcher.get("upbit_candles_sec", {"market": market, "to": _iso(to_s), "count": UPBIT_PAGE})
    run.sleep(UPBIT_PACE_S)
    if not isinstance(r.body, list):
        raise CallFailedError(f"upbit_candles_sec {market}: 200 with a non-list body {str(r.body)[:200]!r}")
    return r, r.body


def _rows(run: Run, r: Response, candles: list[Json], keep: Callable[[int], bool]) -> list[Record]:
    out: list[Record] = []
    for c in candles:
        t = candle_second(c)
        if t is not None and keep(t):
            ts = _int(c.get("timestamp")) if isinstance(c, dict) else None
            out.append(run.record(r.recv_ns, c, ts))
    return out


def backfill_step(cur: Cursor, candles: list[Json], *, floor_s: int, max_empty: int) -> int | None:
    """Advance the backfill cursor by one page asked with `to = cur.oldest_s`. Returns the exclusive upper bound
    of the rows to keep (the old `oldest_s`), or None when the page had nothing older.

    Correct for both readings of the API: a count page (the 200 candles before `to`, however far back) and a
    time-window page (only the candles in the 200 seconds before `to`). An empty page is NOT the end: the
    window moves 200 s further back. The end is the retention floor, or `max_empty` empty pages in a row.
    """
    hi = cur.oldest_s
    older = [t for c in candles if (t := candle_second(c)) is not None and t < hi]
    if older:
        cur.oldest_s = min(older)
        cur.empty_streak = 0
    else:
        # One second of overlap: if the API's window were (to-200, to] instead of [to-200, to), hi-200 would
        # otherwise be marked checked without being asked. The `t < hi` filter drops any duplicate.
        cur.oldest_s = hi - UPBIT_PAGE + 1
        cur.empty_streak += 1
    if cur.oldest_s <= floor_s or cur.empty_streak >= max_empty:
        cur.backfill_done = True
    return hi if older else None


def job_upbit_sec(
    run: Run,
    *,
    max_requests: int = 600,
    markets: list[str] | None = None,
    retention_s: int = UPBIT_RETENTION_S,
    max_empty: int = UPBIT_MAX_EMPTY_PAGES,
    max_seconds: float = UPBIT_RUN_BUDGET_S,
) -> int:
    """Increment every market forward, then backfill toward the 3-month retention with what is left.
    Per market and phase: write the part, then save the cursor (at-least-once; readers dedupe on
    market+second). A market whose call fails (4xx after retries) is left for the next run; the others go on."""
    measure_clock(run)
    if markets is None:
        st = store.load_state(run.root, "upbit-top")
        listed = st.get("markets") if st else None
        markets = _names(listed) if isinstance(listed, list) else rank_upbit_top(run)
    used = 0
    now_s = run.now_ns() // 1_000_000_000
    deadline_ns = run.now_ns() + int(max_seconds * 1e9)

    def time_left() -> bool:  # wall-time budget, well under STALE_LOCK_S["upbit-sec"] (900 s)
        return run.now_ns() < deadline_ns

    cursors = {m: Cursor.load(run.root, m, now_s) for m in markets}
    floor_s = now_s - retention_s
    # After a long stop, the first market's increments must not use the whole run: each gets an equal share,
    # so every market keeps up (a market left behind could lose seconds to the retention edge).
    share = max(1, max_requests // max(1, len(cursors)))
    for m, cur in cursors.items():
        rows: list[Record] = []
        market_used = 0
        try:
            while used < max_requests and market_used < share and time_left():
                to_s = min(cur.newest_s + UPBIT_PAGE, now_s - UPBIT_LAG_S)
                if to_s <= cur.newest_s + 1:
                    break
                r, candles = _candles(run, m, to_s)
                used += 1
                market_used += 1
                low = cur.newest_s
                rows.extend(_rows(run, r, candles, lambda t, lo=low, hi=to_s: lo < t < hi))
                cur.newest_s = to_s - 1
        except CallFailedError as e:
            log.warning("d0.upbit_increment_failed", market=m, error=str(e))
        finally:  # one part per market and phase (not per page); the cursor only moves past written rows
            run.write("upbit.candles_1s", rows)
            cur.save(run.root, m)
    for m, cur in cursors.items():
        rows = []
        try:
            while used < max_requests and not cur.backfill_done and time_left():
                r, candles = _candles(run, m, cur.oldest_s)
                used += 1
                hi = backfill_step(cur, candles, floor_s=floor_s, max_empty=max_empty)
                if hi is not None:
                    rows.extend(_rows(run, r, candles, lambda t, hi=hi: t < hi))
            if cur.backfill_done:
                log.info("d0.upbit_backfill_done", market=m, oldest_s=cur.oldest_s, empty_streak=cur.empty_streak)
        except CallFailedError as e:
            log.warning("d0.upbit_backfill_failed", market=m, error=str(e))
        finally:
            run.write("upbit.candles_1s", rows)
            cur.save(run.root, m)
    return used


# --- data expansion 1: Bithumb wallet status and per-quarterly statistics --------------------------------------


def job_bithumb_wallet(run: Run) -> None:
    """One snapshot of Bithumb's public deposit / withdrawal status. No Binance call (no clock measurement: the
    records carry `clock_suspect`), so the job never touches the Binance weight ledger. A non-"0000" status is a
    failure of this run only; a block or a 5xx is a Bithumb cooldown (budget.classify), never a D0 stop."""
    r = run.fetcher.get("bithumb_assets_status")
    status = r.body.get("status") if isinstance(r.body, dict) else None
    if status != "0000":
        raise CallFailedError(f"bithumb_assets_status: status {status!r}, not '0000'")
    run.write("bithumb.wallet_status", [run.record(r.recv_ns, r.body, None)])


CONTRACT_PAIRS: tuple[str, ...] = ("BTCUSDT", "ETHUSDT")
CONTRACT_STATS: tuple[str, ...] = ("oi_hist", "top_ls_account", "top_ls_position", "global_ls_account")
CONTRACT_TYPES: tuple[str, ...] = ("CURRENT_QUARTER", "NEXT_QUARTER")
CONTRACT_PERIOD = "1h"
CONTRACT_PAGE = 500  # rows per request (documented maximum)
CONTRACT_WINDOW_MS = 30 * 86_400_000  # the endpoints keep 30 days
CONTRACT_MAX_CALLS = 60  # per run: with 1m's 11 and the time call, <= 72 in the job's minute
CONTRACT_PACE_S = 0.2
HOUR_MS = 3_600_000
DELIVERY_HOUR_UTC = 8  # quarterly contracts settle at 08:00 UTC on the last Friday of Mar / Jun / Sep / Dec


def _last_friday(year: int, month: int) -> datetime:
    nxt = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
    day = nxt.toordinal() - 1  # the month's last day
    last = datetime.fromordinal(day).replace(tzinfo=UTC)
    back = (last.weekday() - 4) % 7  # Friday = 4
    return datetime.fromordinal(day - back).replace(hour=DELIVERY_HOUR_UTC, tzinfo=UTC)


def quarter_symbols(pair: str, now_ms: int) -> tuple[str, str]:
    """(current, next) quarterly symbols of a pair at `now_ms`, e.g. ("BTCUSDT_261225", "BTCUSDT_270326"): the
    two nearest quarterly settlements (last Friday of Mar / Jun / Sep / Dec, 08:00 UTC) after `now_ms`."""
    now = datetime.fromtimestamp(now_ms / 1000, UTC)
    found: list[datetime] = []
    year, month = now.year, (now.month - 1) // 3 * 3 + 3
    while len(found) < 2:
        settle = _last_friday(year, month)
        if settle > now:
            found.append(settle)
        year, month = (year + 1, 3) if month == 12 else (year, month + 3)
    return f"{pair}_{found[0]:%y%m%d}", f"{pair}_{found[1]:%y%m%d}"


def contract_series(now_ms: int) -> list[tuple[str, dict[str, str]]]:
    """(endpoint, fixed params) of every series the job follows: the four statistics of each quarterly symbol and
    the basis of each pair and contract type."""
    out: list[tuple[str, dict[str, str]]] = []
    for pair in CONTRACT_PAIRS:
        for symbol in quarter_symbols(pair, now_ms):
            out.extend((stat, {"symbol": symbol}) for stat in CONTRACT_STATS)
        out.extend(("basis", {"pair": pair, "contractType": ct}) for ct in CONTRACT_TYPES)
    return out


def _series_key(endpoint: str, params: Mapping[str, str]) -> str:
    return "contract-" + "-".join([endpoint, *params.values()]).replace("_", "-").lower()


def next_start_ms(newest_ms: int | None, now_ms: int) -> int:
    """Where a series continues: after its newest stored row, never before the 30 days the endpoint keeps."""
    floor = now_ms - CONTRACT_WINDOW_MS + HOUR_MS  # a whole hour inside the window
    return floor if newest_ms is None else max(newest_ms + 1, floor)


def job_binance_contract_ls(run: Run) -> int:
    """Per-quarterly open interest and long / short ratios (1 h) and the basis by contract type, each series kept
    up to date from its newest stored row over the endpoints' 30-day window. At most CONTRACT_MAX_CALLS calls; a
    series whose call fails is left for the next run. Returns the calls made. The cursors move only after the part
    with their rows is written: a failed write (or a killed process) leaves them where the stored rows end."""
    measure_clock(run)
    now_ms = run.now_ns() // 1_000_000
    calls = 0
    rows: list[Record] = []
    cursors: dict[str, int] = {}
    try:
        for endpoint, fixed in contract_series(now_ms):
            key = _series_key(endpoint, fixed)
            st = store.load_state(run.root, key)
            newest = _int(st.get("newest_ms")) if st else None
            start = next_start_ms(newest, now_ms)
            while calls < CONTRACT_MAX_CALLS and start < now_ms - HOUR_MS:
                # F-024 (c3prep): `basis` refuses a startTime without endTime (HTTP 400 -1102, every run from
                # 2026-12-04); every series now asks a bounded window of one page, as T0's capture does
                end = min(start + CONTRACT_PAGE * HOUR_MS - 1, now_ms)
                params: dict[str, str | int] = {
                    **fixed,
                    "period": CONTRACT_PERIOD,
                    "limit": CONTRACT_PAGE,
                    "startTime": start,
                    "endTime": end,
                }
                try:
                    calls += 1
                    r = run.fetcher.get(endpoint, params)
                except CallFailedError as e:
                    log.warning("d0.contract_failed", endpoint=endpoint, params=fixed, error=str(e))
                    break
                except CycleSkippedAfterError as e:  # keep the response that crossed 60 %, then end the cycle
                    kept = exchange_ts_ms(e.response.body)
                    rows.append(
                        run.record(e.response.recv_ns, {**fixed, "endpoint": endpoint, "data": e.response.body}, kept)
                    )
                    if kept is not None and kept >= start:  # its rows are kept: the next run continues after them
                        cursors[key] = kept
                    raise
                run.sleep(CONTRACT_PACE_S)
                last = exchange_ts_ms(r.body)
                rows.append(run.record(r.recv_ns, {**fixed, "endpoint": endpoint, "data": r.body}, last))
                if last is not None and last >= start:
                    cursors[key] = last
                    start = last + 1
                    if isinstance(r.body, list) and len(r.body) >= CONTRACT_PAGE:
                        continue  # a full page: the window may hold more
                if end >= now_ms - HOUR_MS:
                    break  # the window reached the present: nothing newer yet, the other series get their turn
                # a past window that is empty or ends short: go on after it within this run. The cursor never moves
                # on an empty answer alone; a later window's stored rows do move it past an empty one (the price of
                # crossing a hole: a transiently empty window followed by rows is not asked again).
                start = max(start, end + 1)  # never back before a row the answer already held
    finally:
        run.write("binance.contract_ls", rows)  # raises on failure: the cursors below are then not moved
        for key, newest_ms in cursors.items():
            store.save_state(run.root, key, {"newest_ms": newest_ms})
    return calls


# --- tradepath2a: traded 1m klines of the universe's symbols, for the paper process ----------------------
# Not registered in the catalog: research and the validator never read these sources (docs/d0.md). The symbols
# come from the file tools/export_universe_symbols.py writes; D0 opens no catalog.

KLINE_SYMBOLS_FILE = Path("run") / "universe-symbols.json"  # under the data root (the D0 root's parent)
KLINE_SOURCE = "binance.klines_1m"
KLINE_BACKFILL_SOURCE = "binance.klines_1m_backfill"
# the names of quant_research.bulk.klines.COLUMNS, in the order the endpoint returns a bar (D0 imports no bulk code)
KLINE_COLUMNS: tuple[str, ...] = (
    "open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume", "count",
    "taker_buy_volume", "taker_buy_quote_volume", "ignore",
)  # fmt: skip
MINUTE_MS = 60_000
MINUTE_NS = 60 * 10**9
KLINE_RECENT_LIMIT = 99  # weight 1 up to here
KLINE_PAGE_LIMIT = 499  # weight 2: the most bars per weight
KLINE_LAG_MS = 5_000  # a bar counts as closed 5 s after its minute ended
KLINE_FIRST_SPAN = 60  # a symbol's first run stores the last hour; the backfill fills what lies before
KLINE_SCAN_HOLD_MS = 10 * MINUTE_MS  # an empty answer about the last ten minutes is asked again next run
KLINE_BACKFILL_DAYS = 150
# The backfill of a symbol ends after this many empty pages in a row (9 x 499 min = about 3 days without a bar):
# taken as the start of its data. A longer halt after the listing would end it early (assumption, 미확인).
KLINE_BACKFILL_MAX_EMPTY = 9
KLINE_PACE_S = 0.25
KLINE_FLUSH_CALLS = 20  # rows are written and cursors saved this often, so a killed run loses little
# The forward minutes hold 4 x 50 less the clock call. More symbols than that would starve the last ones every
# hour, so a longer file is cut (with a warning) well below it: the rest is room for catching up.
KLINE_MAX_SYMBOLS = 150
KLINE_FORWARD_BUDGET_S = 285.0  # hh:01:20 + 285 s: the forward minutes are over
KLINE_BACKFILL_BUDGET_S = 540.0  # ends before the next run (every 600 s) starts
KLINE_FILE_MAX_BYTES = 1_000_000  # the export of 100 symbols is about 2 kB
KLINE_FILE_MAX_NAMES = 1_000
KLINE_NAME_MAX_BYTES = 60  # UTF-8 bytes: its hex spelling still fits a file name (255 bytes)
# The kline jobs keep away from a minute's last 20 of the D0 cap (120): a 1m run (11) and retries still fit.
KLINE_LEDGER_CEILING = 100
# While one of these runs (its lock is held and not stale) the kline jobs ask nothing: the minute shares assume
# those jobs run in their own minutes, and a catch-up after a suspend or a slow run does not.
KLINE_YIELD_TO: tuple[JobName, ...] = ("1h", "1d", "binance-contract-ls")
KLINE_MAX_FAILURES = 3  # failed calls in a row (each already retried by the Fetcher) end the run
_KLINE_SAFE = re.compile(r"[A-Za-z0-9]+")
KlineState = Literal["fwd", "back", "mark", "fund"]


def kline_key(kind: KlineState, symbol: str) -> str:
    """The state name of a symbol's cursor. A symbol that is not plain ASCII letters and digits (Binance lists
    contracts with CJK names) is spelled `u_` + the hex of its UTF-8 bytes: state names are file names, and no
    accepted symbol holds an underscore, so two symbols never share a name."""
    safe = symbol if _KLINE_SAFE.fullmatch(symbol) else "u_" + symbol.encode("utf-8").hex()
    return f"klines-{kind}-{safe}"


def kline_symbols(root: Path) -> list[str] | None:
    """The symbols of the export file, in its order, each once; None when there is no file (the jobs then do
    nothing). A file that is not `{"symbols": [names]}` with clean names, or is larger than any real export, is a
    StoreError: a run fails loudly rather than fetching for a damaged list."""
    path = root.parent / KLINE_SYMBOLS_FILE
    try:
        if path.stat().st_size > KLINE_FILE_MAX_BYTES:
            raise store.StoreError(f"symbols file {path} is larger than {KLINE_FILE_MAX_BYTES} bytes")
        obj: Json = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as e:
        raise store.StoreError(f"symbols file {path} is unreadable") from e
    names = obj.get("symbols") if isinstance(obj, dict) else None
    if not isinstance(names, list):
        raise store.StoreError(f"symbols file {path} has no `symbols` list")
    if len(names) > KLINE_FILE_MAX_NAMES:
        raise store.StoreError(f"symbols file {path} holds {len(names)} names (at most {KLINE_FILE_MAX_NAMES})")
    out: list[str] = []
    seen: set[str] = set()
    for name in names:
        if (
            not isinstance(name, str)
            or not 0 < len(name) <= 40
            or not name.isalnum()
            or len(name.encode("utf-8")) > KLINE_NAME_MAX_BYTES
        ):
            raise store.StoreError(f"symbols file {path} holds a name D0 does not accept: {name!r:.60}")
        if name not in seen:
            seen.add(name)
            out.append(name)
    if len(out) > KLINE_MAX_SYMBOLS:
        log.warning("d0.klines_symbols_cut", symbols=len(out), kept=KLINE_MAX_SYMBOLS)
    return out[:KLINE_MAX_SYMBOLS]


def kline_rows(body: Json, *, start_ms: int, end_ms: int, closed_before_ms: int) -> list[list[Json]]:
    """The bars of an answer that may be stored: whole rows on a minute, opened inside [start_ms, end_ms], closed
    before `closed_before_ms` (the endpoint also returns the forming bar), each open time once, oldest first."""
    if not isinstance(body, list):
        raise ValueError("klines answer is not a list")
    kept: dict[int, list[Json]] = {}
    for row in body:
        if not isinstance(row, list) or len(row) < len(KLINE_COLUMNS) - 1:
            continue
        opened, closed = _int(row[0]), _int(row[6])
        if opened is None or closed is None or opened % MINUTE_MS or not start_ms <= opened <= end_ms:
            continue
        if closed < closed_before_ms:
            kept.setdefault(opened, row)
    return [kept[t] for t in sorted(kept)]


def _kline_open(row: Sequence[Json]) -> int:
    opened = _int(row[0])
    if opened is None:  # kline_rows only returns rows with one
        raise ValueError("kline row without an open time")
    return opened


@dataclass
class _KlinePace:
    """Spends at most `budget.kline_share` of each minute and waits for the next one; False once the run's time
    budget is over. Three things hold a call back until the next minute: this run's own spend (every attempt the
    Fetcher made, retries included: `settle`), the minute's shared ledger (what all D0 processes sent) reaching
    KLINE_LEDGER_CEILING, and a run of one of KLINE_YIELD_TO in progress. What remains: these checks hold back
    later calls only. A catch-up run of 1h (97) that starts in a minute the backfill already spent 13 or more of
    can still be skipped once (right after a boot or a resume; recorded as that job's gap)."""

    run: Run
    kind: KlineKind
    started_ns: int
    budget_s: float
    spent: dict[int, int] = field(default_factory=dict[int, int])
    failures: int = 0  # failed calls in a row

    def charge(self, weight: int) -> None:
        minute = self.run.now_ns() // MINUTE_NS
        self.spent[minute] = self.spent.get(minute, 0) + weight

    def settle(self, taken: int, sent: int) -> None:
        """After a call: `sent` is what the Fetcher counted for it (one weight per attempt), `taken` what `take`
        charged before it."""
        if sent > taken:
            self.charge(sent - taken)

    def _others_running(self) -> bool:
        """A lock of KLINE_YIELD_TO that `store.job_lock` would still respect: younger than the job's stale limit
        and written during this boot (a run a reboot killed leaves its lock behind)."""
        since_boot_s = store.since_boot_ns() / 1e9
        for job in KLINE_YIELD_TO:
            try:
                age_s = time.time() - (self.run.root / "_state" / "locks" / f"{job}.lock").stat().st_mtime
            except OSError:
                continue  # no lock: that job is not running
            if age_s < STALE_LOCK_S[job] and age_s <= since_boot_s:
                return True
        return False

    def take(self, weight: int) -> bool:
        while True:
            now = self.run.now_ns()
            if (now - self.started_ns) / 1e9 > self.budget_s:
                return False
            minute = now // MINUTE_NS
            if (
                self.spent.get(minute, 0) + weight <= kline_share(self.kind, minute % 60)
                and not self._others_running()
                and self.run.fetcher.guard.minute_weight(minute) + weight <= KLINE_LEDGER_CEILING
            ):
                self.spent[minute] = self.spent.get(minute, 0) + weight
                return True
            self.run.sleep(((minute + 1) * MINUTE_NS - now) / 1e9 + 0.5)


@dataclass
class _KlineSink:
    """Rows and the cursors that depend on them. `flush` writes the part first and saves the cursors after it: a
    failed write (or a killed process) leaves every cursor where the stored rows end."""

    run: Run
    source: str
    rows: list[Record] = field(default_factory=list[Record])
    states: dict[str, dict[str, Json]] = field(default_factory=dict[str, dict[str, Json]])
    calls: int = 0

    def add(self, symbol: str, r: Response, bars: list[list[Json]]) -> None:
        payload: Json = {"symbol": symbol, "interval": "1m", "columns": list(KLINE_COLUMNS), "rows": cast(Json, bars)}
        self.put(r, payload, _int(bars[-1][6]))

    def put(self, r: Response, payload: Json, event_ms: int | None) -> None:
        self.rows.append(self.run.record(r.recv_ns, payload, event_ms))

    def flush(self) -> None:
        rows, states = self.rows, self.states
        self.rows, self.states = [], {}
        self.run.write(self.source, rows)  # raises on failure: the cursors below are then not moved
        for key, state in states.items():
            store.save_state(self.run.root, key, state)


def _kline_now_ms(run: Run) -> int:
    """The exchange's clock as far as this run measured it (the local clock when the measurement failed)."""
    return run.now_ns() // 1_000_000 + round(run.offset_ms or 0.0)


def _kline_call(
    run: Run,
    sink: _KlineSink,
    pace: _KlinePace,
    endpoint: str,
    symbol: str,
    start_ms: int,
    end_ms: int,
    limit: int,
    now_ms: int,
) -> list[list[Json]] | None:
    """One page: the storable bars, or None when the call failed (the symbol waits for the next run; `pace`
    counts the failures in a row). Whatever the outcome, the attempts the Fetcher made are settled against the
    minute's share. An answer that crossed 60 % of the IP limit propagates as CycleSkippedAfterError; the jobs
    keep its bars (`_kline_kept`)."""
    params: dict[str, str | int] = {
        "symbol": symbol,
        "interval": "1m",
        "startTime": start_ms,
        "endTime": end_ms,
        "limit": limit,
    }
    sink.calls += 1
    sent_before = run.fetcher.weight_used
    try:
        r = run.fetcher.get(endpoint, params)
    except CallFailedError as e:
        # only an outage counts towards giving up: a 4xx is this symbol's answer (a delisted member), the venue
        # is there, and the symbols after it must still be asked
        pace.failures = pace.failures + 1 if e.transient else 0
        log.warning("d0.klines_failed", symbol=symbol, start_ms=start_ms, error=str(e))
        return None
    finally:
        pace.settle(reserved_weight(endpoint), run.fetcher.weight_used - sent_before)
    try:
        bars = kline_rows(r.body, start_ms=start_ms, end_ms=end_ms, closed_before_ms=now_ms)
    except ValueError as e:
        pace.failures = 0
        log.warning("d0.klines_failed", symbol=symbol, start_ms=start_ms, error=str(e))
        return None
    pace.failures = 0
    if bars:
        sink.add(symbol, r, bars)
    run.sleep(KLINE_PACE_S)
    return bars


def _kline_kept(
    sink: _KlineSink, symbol: str, e: CycleSkippedAfterError, start_ms: int, end_ms: int, now_ms: int
) -> list[list[Json]]:
    """The bars of the answer that crossed 60 % of the IP limit, added to the sink before the cycle ends."""
    try:
        bars = kline_rows(e.response.body, start_ms=start_ms, end_ms=end_ms, closed_before_ms=now_ms)
    except ValueError:
        return []
    if bars:
        sink.add(symbol, e.response, bars)
    return bars


def _forward_state(newest: int | None, scanned: int | None, first: int | None) -> dict[str, Json]:
    named = {"newest_ms": newest, "scanned_ms": scanned, "first_ms": first}
    return {k: v for k, v in named.items() if v is not None}


def job_binance_klines_1m(run: Run) -> int:
    """Hourly: for every symbol of the export file the closed 1m bars after its cursor, up to the newest closed
    bar (a symbol's first run: the last KLINE_FIRST_SPAN bars). Up to 99 bars behind is one weight-1 call; further
    behind, weight-2 pages of 499. An empty window moves `scanned_ms` (never past the last ten minutes) so a
    contract without bars is not asked for the same window again; `first_ms`, the oldest bar this job stored, is
    where the backfill starts. Each minute's spend stays inside `budget.kline_share`. Returns the klines calls."""
    return _forward_bars(run, _FORWARD)


@dataclass(frozen=True, slots=True)
class _ForwardPlan:
    """What tells the two hourly 1m-bar jobs apart: the traded klines and the mark klines (tradepath3a)."""

    kind: KlineKind  # whose minutes it spends
    state: KlineState  # its cursors' names
    source: str
    recent: str  # the endpoint name for up to KLINE_RECENT_LIMIT bars (weight 1)
    page: str  # the endpoint name for pages of KLINE_PAGE_LIMIT (weight 2)
    first_span: int  # the bars a symbol's first run stores
    budget_s: float


_FORWARD = _ForwardPlan(
    "forward", "fwd", KLINE_SOURCE, "klines_recent", "klines_page", KLINE_FIRST_SPAN, KLINE_FORWARD_BUDGET_S
)
MARK_SOURCE = "binance.mark_klines_1m"
MARK_FIRST_SPAN = 120  # no backfill: the paper process needs the mark only after a position's entry
MARK_BUDGET_S = 335.0  # hh:05:20 + 335 s: its minutes (hh:05, 06, 09, 10) are over
_MARK = _ForwardPlan(
    "mark", "mark", MARK_SOURCE, "mark_klines_recent", "mark_klines_page", MARK_FIRST_SPAN, MARK_BUDGET_S
)


def job_binance_mark_klines_1m(run: Run) -> int:
    """Hourly (tradepath3a): the closed 1m MARK price bars of every symbol of the export file after its cursor,
    by the rules of `job_binance_klines_1m` (a symbol's first run stores the last MARK_FIRST_SPAN bars; there
    is no backfill). Its own source, cursors and minutes (`budget.kline_share("mark", ...)`). Not registered
    in the catalog: only the paper process reads it (liquidation, funding price)."""
    return _forward_bars(run, _MARK)


def _forward_bars(run: Run, plan: _ForwardPlan) -> int:
    started = run.now_ns()
    measure_clock(run)
    symbols = kline_symbols(run.root)
    if symbols is None:
        log.warning("d0.klines_no_symbols", job=run.job, file=str(run.root.parent / KLINE_SYMBOLS_FILE))
        return 0
    pace = _KlinePace(run, plan.kind, started, plan.budget_s)
    pace.charge(reserved_weight("fapi_time"))
    now_ms = _kline_now_ms(run)
    end_open = (now_ms - KLINE_LAG_MS) // MINUTE_MS * MINUTE_MS - MINUTE_MS  # the newest closed bar's open time
    sink = _KlineSink(run, plan.source)
    try:
        for symbol in symbols:
            key = kline_key(plan.state, symbol)
            st = store.load_state(run.root, key) or {}
            newest, scanned, first = _int(st.get("newest_ms")), _int(st.get("scanned_ms")), _int(st.get("first_ms"))
            seen = [t for t in (newest, scanned) if t is not None]
            start = max(seen) + MINUTE_MS if seen else end_open - (plan.first_span - 1) * MINUTE_MS
            while start <= end_open:
                behind = (end_open - start) // MINUTE_MS + 1
                endpoint, limit = (
                    (plan.recent, behind) if behind <= KLINE_RECENT_LIMIT else (plan.page, KLINE_PAGE_LIMIT)
                )
                if not pace.take(reserved_weight(endpoint)):
                    log.warning("d0.klines_budget", job=run.job, next_symbol=symbol, calls=sink.calls)
                    return sink.calls
                last_open = start + (limit - 1) * MINUTE_MS
                try:
                    bars = _kline_call(run, sink, pace, endpoint, symbol, start, last_open, limit, now_ms)
                except CycleSkippedAfterError as e:
                    kept = _kline_kept(sink, symbol, e, start, last_open, now_ms)
                    if kept:
                        first = _kline_open(kept[0]) if first is None else first
                        sink.states[key] = _forward_state(_kline_open(kept[-1]), scanned, first)
                    raise
                if bars is None:
                    if pace.failures >= KLINE_MAX_FAILURES:
                        log.warning("d0.klines_giving_up", job=run.job, symbol=symbol, calls=sink.calls)
                        return sink.calls
                    break
                if bars:
                    newest = _kline_open(bars[-1])
                    first = _kline_open(bars[0]) if first is None else first
                    start = newest + MINUTE_MS
                else:
                    held = min(last_open, end_open - KLINE_SCAN_HOLD_MS)
                    if held >= start:
                        scanned = held
                    start = last_open + MINUTE_MS
                sink.states[key] = _forward_state(newest, scanned, first)
                if sink.calls % KLINE_FLUSH_CALLS == 0:
                    sink.flush()
    finally:
        sink.flush()
    return sink.calls


# --- tradepath3a: the funding settlements of the universe's symbols, for the paper process --------------
FUNDING_SOURCE = "binance.funding_settled"
FUNDING_LIMIT = 100  # <= 200: the 500 / 5 min IP limit shared with fundingInfo (docs); a run asks each symbol once
FUNDING_FIRST_SPAN_MS = 24 * 3_600_000  # a symbol's first run stores the last day's settlements
FUNDING_AHEAD_MS = 60_000  # a settlement dated further ahead of the measured exchange clock is not stored
FUNDING_BUDGET_S = 155.0  # hh:11:20 + 155 s: its minutes (hh:11, 12, 13) are over


def funding_rows(body: Json, *, symbol: str, after_ms: int, until_ms: int | None = None) -> list[dict[str, Json]]:
    """The settlements of an answer that may be stored: rows of this symbol with a funding time after `after_ms`
    and a rate, each time once, oldest first, as the exchange gave them (the time can lie a millisecond or more
    past the hour; `markPrice` is kept whatever it holds). A row dated after `until_ms` (the exchange's clock
    now) is dropped: stored, it would move the cursor past every settlement still to come."""
    if not isinstance(body, list):
        raise ValueError("fundingRate answer is not a list")
    kept: dict[int, dict[str, Json]] = {}
    for row in body:
        if not isinstance(row, dict) or row.get("symbol") != symbol:
            continue
        at_ms = row.get("fundingTime")
        if not isinstance(at_ms, int) or isinstance(at_ms, bool) or at_ms <= after_ms:
            continue
        if until_ms is not None and at_ms > until_ms:
            continue
        if not isinstance(row.get("fundingRate"), str):
            continue
        kept.setdefault(at_ms, row)
    return [kept[t] for t in sorted(kept)]


def job_binance_funding_settled(run: Run) -> int:
    """Hourly (tradepath3a): for every symbol of the export file its funding settlements after the cursor (a
    symbol's first run: the last day), one call per symbol and run (a full page is continued by the next run).
    Spends `budget.kline_share("funding", ...)` in its own minutes, ends after KLINE_MAX_FAILURES outage failures
    in a row. Not registered in the catalog: only the paper process reads it. Returns the calls."""
    started = run.now_ns()
    measure_clock(run)
    symbols = kline_symbols(run.root)
    if symbols is None:
        log.warning("d0.klines_no_symbols", job=run.job, file=str(run.root.parent / KLINE_SYMBOLS_FILE))
        return 0
    pace = _KlinePace(run, "funding", started, FUNDING_BUDGET_S)
    pace.charge(reserved_weight("fapi_time"))
    now_ms = _kline_now_ms(run)
    sink = _KlineSink(run, FUNDING_SOURCE)

    def keep(symbol: str, key: str, r: Response, after_ms: int) -> None:
        rows = funding_rows(r.body, symbol=symbol, after_ms=after_ms, until_ms=now_ms + FUNDING_AHEAD_MS)
        if rows:
            newest = cast(int, rows[-1]["fundingTime"])
            sink.put(r, {"symbol": symbol, "rows": cast(Json, rows)}, newest)
            sink.states[key] = {"newest_ms": newest}

    try:
        for symbol in symbols:
            key = kline_key("fund", symbol)
            newest = _int((store.load_state(run.root, key) or {}).get("newest_ms"))
            after_ms = newest if newest is not None else now_ms - FUNDING_FIRST_SPAN_MS
            if not pace.take(reserved_weight("funding_rate")):
                log.warning("d0.funding_budget", job=run.job, next_symbol=symbol, calls=sink.calls)
                return sink.calls
            params: dict[str, str | int] = {"symbol": symbol, "startTime": after_ms + 1, "limit": FUNDING_LIMIT}
            sink.calls += 1
            # the endpoint has no request weight, so the Fetcher's weight does not move: its attempts are counted
            sent_before = run.fetcher.calls.get("funding_rate", 0)
            try:
                r = run.fetcher.get("funding_rate", params)
            except CallFailedError as e:
                # as for the klines: only an outage counts towards giving up, a 4xx is this symbol's answer
                pace.failures = pace.failures + 1 if e.transient else 0
                log.warning("d0.funding_failed", symbol=symbol, error=str(e))
                if pace.failures >= KLINE_MAX_FAILURES:
                    log.warning("d0.funding_giving_up", job=run.job, symbol=symbol, calls=sink.calls)
                    return sink.calls
                continue
            except CycleSkippedAfterError as e:
                with contextlib.suppress(ValueError):  # an answer that is no list: nothing of it is kept
                    keep(symbol, key, e.response, after_ms)
                raise
            finally:
                attempts = run.fetcher.calls.get("funding_rate", 0) - sent_before
                pace.settle(reserved_weight("funding_rate"), attempts * reserved_weight("funding_rate"))
            pace.failures = 0
            try:
                keep(symbol, key, r, after_ms)
            except ValueError as e:
                log.warning("d0.funding_failed", symbol=symbol, error=str(e))
            run.sleep(KLINE_PACE_S)
            if sink.calls % KLINE_FLUSH_CALLS == 0:
                sink.flush()
    finally:
        sink.flush()
    return sink.calls


def job_binance_klines_backfill(run: Run) -> int:
    """Every ten minutes until done: for every symbol the hourly job has a first bar of, the 1m bars before it,
    backwards in pages of 499, down to KLINE_BACKFILL_DAYS before that first bar or to the start of the symbol's
    data (KLINE_BACKFILL_MAX_EMPTY empty pages in a row). A filled symbol is never asked again; a symbol new in
    the file is filled once the hourly job stored its first bar. Stays inside `budget.kline_share` and ends
    after KLINE_BACKFILL_BUDGET_S. Returns the klines calls."""
    started = run.now_ns()
    measure_clock(run)
    symbols = kline_symbols(run.root)
    if symbols is None:
        log.warning("d0.klines_no_symbols", job=run.job, file=str(run.root.parent / KLINE_SYMBOLS_FILE))
        return 0
    pace = _KlinePace(run, "backfill", started, KLINE_BACKFILL_BUDGET_S)
    pace.charge(reserved_weight("fapi_time"))
    now_ms = _kline_now_ms(run)
    weight = reserved_weight("klines_page")
    sink = _KlineSink(run, KLINE_BACKFILL_SOURCE)
    try:
        for symbol in symbols:
            first = _int((store.load_state(run.root, kline_key("fwd", symbol)) or {}).get("first_ms"))
            if first is None:
                continue
            key = kline_key("back", symbol)
            st = store.load_state(run.root, key) or {}
            if st.get("done") is True:
                continue
            floor = _int(st.get("floor_ms"))
            floor = first - KLINE_BACKFILL_DAYS * 1_440 * MINUTE_MS if floor is None else floor
            oldest = _int(st.get("oldest_ms"))
            oldest = first if oldest is None else oldest
            empty = _int(st.get("empty")) or 0
            while oldest > floor and empty < KLINE_BACKFILL_MAX_EMPTY:
                if not pace.take(weight):
                    log.info("d0.klines_budget", job=run.job, next_symbol=symbol, calls=sink.calls)
                    return sink.calls
                start = max(floor, oldest - KLINE_PAGE_LIMIT * MINUTE_MS)
                try:
                    bars = _kline_call(
                        run, sink, pace, "klines_page", symbol, start, oldest - MINUTE_MS, KLINE_PAGE_LIMIT, now_ms
                    )
                except CycleSkippedAfterError as e:
                    kept = _kline_kept(sink, symbol, e, start, oldest - MINUTE_MS, now_ms)
                    if kept:
                        sink.states[key] = _back_state(_kline_open(kept[0]), floor, 0)
                    raise
                if bars is None:
                    if pace.failures >= KLINE_MAX_FAILURES:
                        log.warning("d0.klines_giving_up", job=run.job, symbol=symbol, calls=sink.calls)
                        return sink.calls
                    break
                oldest, empty = (_kline_open(bars[0]), 0) if bars else (start, empty + 1)
                sink.states[key] = _back_state(oldest, floor, empty)
                if sink.calls % KLINE_FLUSH_CALLS == 0:
                    sink.flush()
    finally:
        sink.flush()
    return sink.calls


def _back_state(oldest: int, floor: int, empty: int) -> dict[str, Json]:
    done = oldest <= floor or empty >= KLINE_BACKFILL_MAX_EMPTY
    return {"oldest_ms": oldest, "floor_ms": floor, "empty": empty, "done": done}


# --- data expansion 2: keyed Upbit wallet status, Coinalyze minute liquidations, Deribit realized vol, `ext` ------


def job_upbit_wallet(run: Run) -> None:
    """The whole answer of Upbit `GET /v1/status/wallet` (keyed, one call). No Binance call. A missing key file or
    empty variable raises KeyMissingError (a skip, never a failure); a 401 / 403 (allowed IP, key) cools down this
    call alone (budget.classify); the call is never retried (one nonce per JWT, net.Fetcher.get)."""
    keys = load_keys(run.keys.upbit, UPBIT_KEY_NAMES)
    access, secret = (keys[n] for n in UPBIT_KEY_NAMES)
    r = run.fetcher.get("upbit_wallet_status", headers=upbit_auth_header(access, secret), secrets=(access, secret))
    if not isinstance(r.body, list):
        raise CallFailedError("upbit_wallet_status: the answer is not a list")
    run.write("upbit.wallet_status", [run.record(r.recv_ns, r.body, None)])


DERIBIT_RV_CURRENCIES: tuple[str, ...] = ("BTC", "ETH")


def job_deribit_rv(run: Run) -> None:
    """Deribit's realized volatility (the ~16 days of hourly points the API keeps) of each currency, the whole
    `result` list per record; daily runs accumulate the history (data expansion 2). Isolated venue: a block or a
    5xx is a Deribit cooldown only."""
    rows: list[Record] = []
    try:
        for currency in DERIBIT_RV_CURRENCIES:
            r = run.fetcher.get("deribit_rv", {"currency": currency})
            result = r.body.get("result") if isinstance(r.body, dict) else None
            if not isinstance(result, list):
                raise CallFailedError(f"deribit_rv {currency}: no `result` list in the answer")
            stamps = [_int(p[0]) for p in result if isinstance(p, list) and p]
            newest = max((t for t in stamps if t is not None), default=None)
            rows.append(run.record(r.recv_ns, {"currency": currency, "result": result}, newest))
    finally:
        run.write("deribit.realized_vol_1h", rows)


COINALYZE_BASES: tuple[str, ...] = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB")
# USDT perpetuals on Binance (A), Bybit (6) and OKX (3); the same list as bulk/external.py (a test keeps them equal)
COINALYZE_SYMBOLS: tuple[str, ...] = tuple(
    s for b in COINALYZE_BASES for s in (f"{b}USDT_PERP.A", f"{b}USDT.6", f"{b}USDT_PERP.3")
)
COINALYZE_PACE_S = 3.0  # 20 calls / minute: half of the documented 40 per key (each symbol is one call)
COINALYZE_RUN_BUDGET_S = 120.0  # 18 calls x 3 s = 54 s; a slower run leaves the rest for the next one
CoinalyzeJob = Literal["coinalyze-1m", "coinalyze-5m"]


@dataclass(frozen=True, slots=True)
class CoinalyzeSeries:
    interval: str  # the API's interval name
    step_s: int
    source: str  # the D0 source (dataset) the records go to
    first_span_s: int  # how far back a symbol without a cursor starts (the API keeps 1500-2000 points)


COINALYZE_SERIES: dict[CoinalyzeJob, CoinalyzeSeries] = {
    "coinalyze-1m": CoinalyzeSeries("1min", 60, "coinalyze.liquidations_1m", 2 * 86_400),
    "coinalyze-5m": CoinalyzeSeries("5min", 300, "coinalyze.liquidations_5m", 7 * 86_400),
}


def coinalyze_cursor_key(job: CoinalyzeJob, symbol: str) -> str:
    """The cursor state of one symbol of one series: 1m and 5m never share a cursor."""
    return f"{job}-" + symbol.lower().replace("_", "-").replace(".", "-")


def coinalyze_points(body: Json, symbol: str, *, after_s: int | None, to_s: int) -> list[Json]:
    """The history points of `symbol` with after_s < t <= to_s, ascending and one per t. An answer of another
    shape is a ValueError (malformed exchange data)."""
    if not isinstance(body, list):
        raise ValueError(f"coinalyze {symbol}: the answer is not a list")
    out: dict[int, Json] = {}
    for item in body:
        if not isinstance(item, dict) or item.get("symbol") != symbol:
            continue
        history = item.get("history")
        if not isinstance(history, list):
            raise ValueError(f"coinalyze {symbol}: `history` is not a list")
        for point in history:
            t = _int(point.get("t")) if isinstance(point, dict) else None
            if t is None:
                raise ValueError(f"coinalyze {symbol}: a point without an integer `t`")
            if (after_s is None or t > after_s) and t <= to_s:
                out[t] = point
    return [out[t] for t in sorted(out)]


def _job_coinalyze(run: Run, job: CoinalyzeJob) -> None:
    """Minute liquidations of COINALYZE_SYMBOLS for one series, each symbol from its cursor (or the series' first
    span) to the last closed interval. Records hold only points after the cursor, so overlapping runs write no
    duplicates. The cursors move only after the part with their points is written. A failed call ends this series'
    run (its fetched points are still written); a missing key raises KeyMissingError (a skip)."""
    series = COINALYZE_SERIES[job]
    key = load_keys(run.keys.coinalyze, COINALYZE_KEY_NAMES)[COINALYZE_KEY_NAMES[0]]
    now_s = run.now_ns() // 10**9
    to_s = now_s // series.step_s * series.step_s - 1  # the forming interval is never asked for
    started = run.now_ns()
    rows: list[Record] = []
    cursors: dict[str, int] = {}
    try:
        for symbol in COINALYZE_SYMBOLS:
            if (run.now_ns() - started) / 1e9 > COINALYZE_RUN_BUDGET_S:
                log.warning("d0.coinalyze_budget", job=job, next_symbol=symbol)
                break
            ckey = coinalyze_cursor_key(job, symbol)
            st = store.load_state(run.root, ckey)
            newest = _int(st.get("newest_s")) if st else None
            start = now_s - series.first_span_s if newest is None else max(newest + 1, now_s - series.first_span_s)
            if start > to_s:
                continue
            params: dict[str, str | int] = {
                "symbols": symbol,
                "interval": series.interval,
                "from": start,
                "to": to_s,
                "convert_to_usd": "true",
            }
            r = run.fetcher.get("coinalyze_liquidations", params, headers={"api_key": key.reveal()}, secrets=(key,))
            run.sleep(COINALYZE_PACE_S)
            points = coinalyze_points(r.body, symbol, after_s=newest, to_s=to_s)
            if points:
                last = _int(cast(dict[str, Json], points[-1]).get("t"))
                payload: Json = {"symbol": symbol, "interval": series.interval, "history": points}
                rows.append(run.record(r.recv_ns, payload, None if last is None else last * 1000))
                if last is not None:
                    cursors[ckey] = last
    finally:
        run.write(series.source, rows)  # raises on failure: the cursors below are then not moved
        for ckey, newest_s in cursors.items():
            store.save_state(run.root, ckey, {"newest_s": newest_s})


def job_coinalyze_1m(run: Run) -> None:
    _job_coinalyze(run, "coinalyze-1m")


def job_coinalyze_5m(run: Run) -> None:
    _job_coinalyze(run, "coinalyze-5m")


DAY_NS = 86_400 * 10**9
COINALYZE_1M_EVERY_NS = 6 * 3_600 * 10**9 - 10 * 60 * 10**9  # every sixth hourly `ext` run (10 min of slack)
EXT_STATE = "ext-schedule"


def ext_tried_key(sub: str) -> str:
    """The EXT_STATE key of a sub-job's last attempt (the plain name holds its last success)."""
    return f"tried:{sub}"


def ext_due(now_ns: int, state: Mapping[str, int]) -> list[JobName]:
    """The sub-jobs of one hourly `ext` run: the two wallet snapshots every run, Deribit realized vol once per UTC
    day (by its last success), Coinalyze 1m every 6 h by its last attempt, and Coinalyze 5m once per UTC day (by
    its last success) but never in the same run as 1m (the two series never share a minute of the key's rate
    limit). 1m follows its attempts, not its successes: a 1m that keeps failing would otherwise be due every hour
    and starve 5m (review of data expansion 2)."""
    due: list[JobName] = ["bithumb-wallet", "upbit-wallet"]
    today = now_ns // DAY_NS
    rv = state.get("deribit-rv")
    if rv is None or rv // DAY_NS < today:
        due.append("deribit-rv")
    one = max((t for t in (state.get("coinalyze-1m"), state.get(ext_tried_key("coinalyze-1m"))) if t is not None),
              default=None)  # fmt: skip
    five = state.get("coinalyze-5m")
    if one is None or now_ns - one >= COINALYZE_1M_EVERY_NS:
        due.append("coinalyze-1m")
    elif five is None or five // DAY_NS < today:
        due.append("coinalyze-5m")
    return due


def _load_ext_state(root: Path) -> dict[str, int]:
    """EXT_STATE, or an empty one (every sub-job due) when it cannot be read: a damaged schedule file must not stop
    the hourly bundle (review of data expansion 2)."""
    try:
        st = store.load_state(root, EXT_STATE) or {}
    except (store.StoreError, OSError) as e:
        log.warning("d0.ext_state_unreadable", detail=str(e))
        return {}
    return {k: v for k, v in st.items() if isinstance(v, int) and not isinstance(v, bool)}


def _save_ext_state(root: Path, state: Mapping[str, int]) -> None:
    try:
        store.save_state(root, EXT_STATE, dict(state))
    except OSError as e:  # the sub-job ran; at worst it runs again next hour
        log.warning("d0.ext_state_unwritable", detail=str(e))


def job_ext(run: Run) -> None:
    """The hourly bundle (data expansion 2, design choice 1: one scheduled task, `qr-d0-ext`). Its sub-jobs are
    isolated: a skip (cooldown, a sub-job's lock held by a run of it alone), a missing key or a failure of one never
    stops the others. Each sub-job runs under its own job lock, the one `--once <sub-job>` takes, so the two never
    read the same cursors at once. Only a D0 stop (418 of Binance or Upbit) ends the run early. A sub-job counts as
    done only when it ran without an error. After all ran, a failure raises CallFailedError (exit code 2)."""
    state = _load_ext_state(run.root)
    failed: list[str] = []
    for sub in ext_due(run.now_ns(), state):
        state[ext_tried_key(sub)] = run.now_ns()
        try:
            with store.job_lock(run.root, sub, now_ns=run.now_ns(), stale_after_s=STALE_LOCK_S[sub]):
                RUNNERS[sub](run)
        except HardStopError:
            raise
        except store.LockedError as e:
            log.warning("d0.ext_locked", sub=sub, detail=str(e))
            continue
        except KeyMissingError as e:
            log.warning("d0.ext_key_missing", sub=sub, detail=str(e))
            continue
        except CycleSkippedError as e:
            log.warning("d0.ext_skipped", sub=sub, detail=str(e))
            continue
        except (CallFailedError, store.StoreError, OSError, ValueError) as e:
            log.warning("d0.ext_failed", sub=sub, detail=str(e))
            failed.append(sub)
            continue
        finally:
            _save_ext_state(run.root, state)
        state[sub] = run.now_ns()
        _save_ext_state(run.root, state)
    if failed:
        raise CallFailedError(f"ext: {', '.join(failed)} failed (the other sub-jobs ran)")


RUNNERS: dict[JobName, Callable[[Run], object]] = {
    "1m": job_1m,
    "1h": job_1h,
    "1d": job_1d,
    "upbit-sec": job_upbit_sec,
    "bithumb-wallet": job_bithumb_wallet,
    "binance-contract-ls": job_binance_contract_ls,
    "upbit-wallet": job_upbit_wallet,
    "deribit-rv": job_deribit_rv,
    "coinalyze-1m": job_coinalyze_1m,
    "coinalyze-5m": job_coinalyze_5m,
    "ext": job_ext,
    "binance-klines-1m": job_binance_klines_1m,
    "binance-klines-backfill": job_binance_klines_backfill,
    "binance-mark-klines-1m": job_binance_mark_klines_1m,
    "binance-funding-settled": job_binance_funding_settled,
}
