"""The D0 jobs. Each run: clock offset from /fapi/v1/time, the job's calls, one part file per source.

Budget per job as the shared ledger counts it (documented weight, at least 1; D0 cap 120/min;
see working/2026-12-01-d0-budget.md):
- 1m        time 1 + premiumIndex(all) 10                                              = 11 per run
- 1h        time 1 + insuranceBalance 40 (probe; docs 1) + ADL 1 + option mark 5 + OI 1 x <= 50 pairs = <= 97
- 1d        time 1 + fundingInfo 1 (docs 0) + constituents 2 x 20 symbols              = 42 (paced over >= 30 s)
- upbit-sec time 1 (Binance) + Upbit candle group only, at most `max_requests` per run, <= 5 per second
- binance-contract-ls (data expansion 1) time 1 + at most CONTRACT_MAX_CALLS (60) /futures/data calls
- bithumb-wallet (data expansion 1) no Binance call at all: one Bithumb call, no clock measurement
Worst real minutes: hh:07 = 1m + 1h <= 108, 00:17 = 1m + 1d = 53, upbit-sec minutes = 1m + 1 = 12,
hh:37 = 1m + binance-contract-ls <= 72 (the tasks run it at hh:37:15, bithumb-wallet at hh:22:15).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

import structlog

from quant_research.d0 import store
from quant_research.d0.net import CallFailedError, CycleSkippedAfterError, Fetcher, Response
from quant_research.d0.store import Json, Record

log = structlog.get_logger(__name__)

JobName = Literal["1m", "1h", "1d", "upbit-sec", "bithumb-wallet", "binance-contract-ls"]
JOBS: tuple[JobName, ...] = ("1m", "1h", "1d", "upbit-sec", "bithumb-wallet", "binance-contract-ls")
STALE_LOCK_S: dict[JobName, float] = {
    "1m": 120,
    "1h": 1800,
    "1d": 3 * 3600,
    "upbit-sec": 900,
    "bithumb-wallet": 1800,
    "binance-contract-ls": 1800,
}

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
                params: dict[str, str | int] = {
                    **fixed,
                    "period": CONTRACT_PERIOD,
                    "limit": CONTRACT_PAGE,
                    "startTime": start,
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
                if last is None or last < start:  # nothing newer yet (or an empty answer): next run
                    break
                cursors[key] = last
                start = last + 1
                if not isinstance(r.body, list) or len(r.body) < CONTRACT_PAGE:
                    break  # a short page is the end of what the endpoint has: the other series get their turn
    finally:
        run.write("binance.contract_ls", rows)  # raises on failure: the cursors below are then not moved
        for key, newest_ms in cursors.items():
            store.save_state(run.root, key, {"newest_ms": newest_ms})
    return calls


RUNNERS: dict[JobName, Callable[[Run], object]] = {
    "1m": job_1m,
    "1h": job_1h,
    "1d": job_1d,
    "upbit-sec": job_upbit_sec,
    "bithumb-wallet": job_bithumb_wallet,
    "binance-contract-ls": job_binance_contract_ls,
}
