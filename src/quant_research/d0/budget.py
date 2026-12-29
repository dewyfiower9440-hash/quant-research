"""Request budget and HTTP outcome policy (pure, no I/O).

Sources (read 2026-12-01; see README "Endpoint sources"):
- Binance USD-M futures market data:
  https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api
- Binance options market data: https://developers.binance.com/docs/derivatives/options-trading/market-data
- Binance limits / 429 / 418: https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info
- Upbit limits: https://docs.upbit.com/kr/reference/rate-limits

The IP weight limit (2400 / minute) is the `REQUEST_WEIGHT` entry of the exchangeInfo example in the docs;
the live value is checked through the `X-MBX-USED-WEIGHT-1M` header on every response instead.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

Venue = Literal["binance", "upbit", "bithumb", "coinalyze", "deribit"]
# Isolated venues: T0 does not use them and they share no IP budget with Binance or Upbit, so their blocks and
# errors (418, 403, 429, 5xx) only pause that venue: a cooldown of its own, no stop file, no weight. Bithumb by
# user memo 1 of data expansion 1; Coinalyze and Deribit by the user instruction of data expansion 2.
ISOLATED_VENUES: frozenset[str] = frozenset({"bithumb", "coinalyze", "deribit"})
BITHUMB_COOLDOWN_S = 3_600.0  # one hourly cycle, or the server's Retry-After when it sends one
ISOLATED_COOLDOWN_S = BITHUMB_COOLDOWN_S
BITHUMB_COOLDOWN_STATUSES = frozenset({403, 418, 429})
# The keyed Upbit wallet call (data expansion 2): an auth failure (401 / 403: allowed-IP list, key, nonce) is the
# normal state away from home, so it cools down that call alone (cooldown key `upbit-wallet`) for three hourly
# runs, with one warn line each time. Upbit's 418 stays the global stop (the IP is shared with T0).
UPBIT_AUTH_COOLDOWN_S = 3 * 3_600.0 - 60.0
UPBIT_AUTH_STATUSES = frozenset({401, 403})

BINANCE_IP_WEIGHT_LIMIT_1M = 2400
D0_SHARE = 0.05  # D0 may use at most 5 % of the IP budget: T0 shares the same IP
D0_WEIGHT_CAP_1M = int(BINANCE_IP_WEIGHT_LIMIT_1M * D0_SHARE)  # 120
SKIP_ABOVE_USED_RATIO = 0.60  # used weight above 60 % of the limit -> skip the rest of the cycle
UPBIT_GROUP_LIMIT_SEC = 10  # candle / orderbook / ticker / market groups: 10 per second per IP
UPBIT_WAIT_BELOW_SEC = UPBIT_GROUP_LIMIT_SEC // 2  # wait when fewer than half of the second's budget remain
DEFAULT_RETRY_AFTER_S = 60.0  # Binance docs do not document Retry-After; used when the header is absent


@dataclass(frozen=True, slots=True)
class Endpoint:
    venue: Venue
    path: str
    weight: int  # Binance IP weight; Upbit endpoints count requests, weight 0 here
    group: str  # Upbit rate-limit group, "ip" for Binance
    doc: str
    cooldown: str | None = None  # the cooldown state's key; None = the venue (data expansion 2)
    private: bool = False  # keyed: the job passes the auth header, every error text is redacted

    @property
    def cooldown_key(self) -> str:
        return self.cooldown or self.venue


FAPI_DOC = "https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api"
EAPI_DOC = "https://developers.binance.com/docs/derivatives/options-trading/market-data"

ENDPOINTS: dict[str, Endpoint] = {
    "fapi_time": Endpoint("binance", "/fapi/v1/time", 1, "ip", FAPI_DOC + "#check-server-time"),
    "premium_index_all": Endpoint("binance", "/fapi/v1/premiumIndex", 10, "ip", FAPI_DOC + "#mark-price"),
    # Docs say weight 1; the probe of 2026-12-01 saw X-MBX-USED-WEIGHT-1M go 11 -> 51 on the no-symbol call
    # (the calls just before and after moved it by 1), so D0 budgets 40 until a quiet re-measurement says less.
    "insurance_balance": Endpoint(
        "binance", "/fapi/v1/insuranceBalance", 40, "ip", FAPI_DOC + "#query-insurance-fund-balance-snapshot"
    ),
    "adl_risk": Endpoint("binance", "/fapi/v1/symbolAdlRisk", 1, "ip", FAPI_DOC + "#adl-risk"),
    "funding_info": Endpoint("binance", "/fapi/v1/fundingInfo", 0, "ip", FAPI_DOC + "#get-funding-rate-info"),
    "constituents": Endpoint("binance", "/fapi/v1/constituents", 2, "ip", FAPI_DOC + "#query-index-price-constituents"),
    "option_mark": Endpoint("binance", "/eapi/v1/mark", 5, "ip", EAPI_DOC + "#option-mark-price"),
    "option_oi": Endpoint("binance", "/eapi/v1/openInterest", 0, "ip", EAPI_DOC + "#open-interest"),
    "upbit_candles_sec": Endpoint(
        "upbit", "/v1/candles/seconds", 0, "candle", "https://docs.upbit.com/kr/reference/list-candles-seconds"
    ),
    "upbit_orderbook_instruments": Endpoint(
        "upbit",
        "/v1/orderbook/instruments",
        0,
        "orderbook",
        "https://docs.upbit.com/kr/reference/list-orderbook-instruments",
    ),
    # Used once a day to rank KRW markets for the seconds-candle backfill (same calls T0 makes at start-up:
    # quant_research/capture/upbit.py:25-30). Rate-limit groups `market` / `ticker` per the Upbit limits page.
    "upbit_market_all": Endpoint(
        "upbit", "/v1/market/all", 0, "market", "https://docs.upbit.com/kr/reference/rate-limits"
    ),
    "upbit_ticker": Endpoint("upbit", "/v1/ticker", 0, "ticker", "https://docs.upbit.com/kr/reference/rate-limits"),
    # Data expansion 1, job binance-contract-ls: the 30-day statistics of each quarterly by its own symbol
    # (BTCUSDT_261225; the `contractType` parameter of these endpoints is ignored, checked 2026-12-03), and the
    # basis endpoint, which takes `pair` + `contractType`. Documented weight 0: reserved as 1 each (ledger rule).
    "oi_hist": Endpoint("binance", "/futures/data/openInterestHist", 0, "ip", FAPI_DOC + "#open-interest-statistics"),
    "top_ls_account": Endpoint(
        "binance", "/futures/data/topLongShortAccountRatio", 0, "ip", FAPI_DOC + "#top-trader-long-short-ratio-accounts"
    ),
    "top_ls_position": Endpoint(
        "binance", "/futures/data/topLongShortPositionRatio", 0, "ip", FAPI_DOC + "#top-trader-long-short-ratio"
    ),
    "global_ls_account": Endpoint(
        "binance", "/futures/data/globalLongShortAccountRatio", 0, "ip", FAPI_DOC + "#long-short-ratio"
    ),
    "basis": Endpoint("binance", "/futures/data/basis", 0, "ip", FAPI_DOC + "#basis"),
    # tradepath2a, jobs binance-klines-1m / -backfill: one path, two names, because the weight follows `limit`
    # (docs: [1,100) = 1, [100,500) = 2, [500,1000] = 5, above = 10). `klines_recent` is only ever called with a
    # limit of at most 99, `klines_page` with 499 (the most bars per weight).
    "klines_recent": Endpoint("binance", "/fapi/v1/klines", 1, "ip", FAPI_DOC + "#klinecandlestick-data"),
    "klines_page": Endpoint("binance", "/fapi/v1/klines", 2, "ip", FAPI_DOC + "#klinecandlestick-data"),
    # tradepath3a, job binance-mark-klines-1m: the same weights by `limit` (docs; one live answer of 2026-12-29
    # had the traded klines' 12 slots with the volume slots "0"), called with at most 99 / with 499.
    "mark_klines_recent": Endpoint(
        "binance", "/fapi/v1/markPriceKlines", 1, "ip", FAPI_DOC + "#mark-price-klinecandlestick-data"
    ),
    "mark_klines_page": Endpoint(
        "binance", "/fapi/v1/markPriceKlines", 2, "ip", FAPI_DOC + "#mark-price-klinecandlestick-data"
    ),
    # tradepath3a, job binance-funding-settled: no request weight (its answers carry no used-weight header);
    # an IP limit of 500 / 5 min shared with fundingInfo for limit <= 200 (docs). Reserved as 1 (ledger rule).
    "funding_rate": Endpoint("binance", "/fapi/v1/fundingRate", 0, "ip", FAPI_DOC + "#get-funding-rate-history"),
    # Data expansion 1, job bithumb-wallet: public deposit / withdrawal status of every asset and network
    "bithumb_assets_status": Endpoint(
        "bithumb",
        "/public/assetsstatus/multichain/ALL",
        0,
        "public",
        "https://apidocs.bithumb.com/reference/%EC%9E%85%EC%B6%9C%EA%B8%88-%EC%A7%80%EC%9B%90-%ED%98%84%ED%99%A9-multichain",
    ),
    # Data expansion 2 (docs/measurements/2026-12-03-data-x2-endpoints.md). Upbit wallet: keyed (JWT), group
    # `default` (30 / s; one call an hour), its own cooldown key so an auth failure never pauses the public calls.
    "upbit_wallet_status": Endpoint(
        "upbit",
        "/v1/status/wallet",
        0,
        "default",
        "https://docs.upbit.com/kr/reference/rate-limits",  # the wallet page's own URL was not recorded
        cooldown="upbit-wallet",
        private=True,
    ),
    # Coinalyze: 40 calls / minute per key, each symbol one call; the job paces at half (one call per 3 s)
    "coinalyze_liquidations": Endpoint(
        "coinalyze", "/v1/liquidation-history", 0, "key", "https://api.coinalyze.net/v1/doc/", private=True
    ),
    "deribit_rv": Endpoint(
        "deribit",
        "/api/v2/public/get_historical_volatility",
        0,
        "public",
        "https://docs.deribit.com/#public-get_historical_volatility",
    ),
}


class OverBudgetError(ValueError):
    """A job's planned Binance weight per minute exceeds D0's share of the IP budget."""


def reserved_weight(name: str) -> int:
    """What one Binance call takes from D0's shared minute ledger: the documented weight, at least 1 (weight 0
    is unmeasured, and insuranceBalance's documented 1 proved to be 40). Same rule as net.Fetcher._precheck,
    which reserves `max(1, weight)`; test_planned_weight_matches_what_the_fetcher_reserves keeps them equal."""
    return max(1, ENDPOINTS[name].weight)


def planned_weight(calls: Mapping[str, int]) -> int:
    """Total Binance weight of a cycle as the ledger counts it: {endpoint name: number of calls}."""
    return sum(reserved_weight(name) * n for name, n in calls.items() if ENDPOINTS[name].venue == "binance")


def check_plan(calls_per_minute: Mapping[str, int], *, cap: int = D0_WEIGHT_CAP_1M) -> int:
    total = planned_weight(calls_per_minute)
    if total > cap:
        raise OverBudgetError(f"planned Binance weight {total}/min exceeds the D0 cap {cap}/min")
    return total


# --- tradepath2a: the kline jobs' share of each minute ---------------------------------------------------
# A reservation over the cap ends the asking job's cycle (it never waits), so a job that filled a minute would
# make the others skip theirs. The kline jobs therefore spend only their own share of a minute and wait for the
# next one (docs/measurements/2026-12-28-tradepath2a-endpoints.md holds the table).
KlineKind = Literal["forward", "backfill", "mark", "funding"]
KLINE_SHARE = 50
KLINE_FORWARD_MINUTES = frozenset({1, 2, 3, 4})  # the hourly job starts at hh:01:20
KLINE_QUIET_MINUTES = frozenset({7, 8})  # 1h at hh:07:15: 11 + 97 leave nothing
KLINE_REDUCED_MINUTES = frozenset({37, 38})  # binance-contract-ls at hh:37:15: 11 + 61 + 40 = 112
KLINE_REDUCED_SHARE = 40
# tradepath3a: the mark klines (hourly at hh:05:20) and the funding settlements (hourly at hh:11:20) have
# minutes of their own, in which the backfill asks nothing
KLINE_MARK_MINUTES = frozenset({5, 6, 9, 10})
KLINE_FUNDING_MINUTES = frozenset({11, 12, 13})


def kline_share(kind: KlineKind, minute_of_hour: int) -> int:
    """The Binance weight a kline job may reserve in this minute of the hour (UTC; the schedule's minutes are the
    same in every whole-hour zone). No two of the jobs share a minute."""
    owners: tuple[tuple[KlineKind, frozenset[int]], ...] = (
        ("forward", KLINE_FORWARD_MINUTES),
        ("mark", KLINE_MARK_MINUTES),
        ("funding", KLINE_FUNDING_MINUTES),
    )
    for owner, minutes in owners:
        if minute_of_hour in minutes:
            return KLINE_SHARE if kind == owner else 0
    if kind != "backfill" or minute_of_hour in KLINE_QUIET_MINUTES:
        return 0
    return KLINE_REDUCED_SHARE if minute_of_hour in KLINE_REDUCED_MINUTES else KLINE_SHARE


class Decision(StrEnum):
    PROCEED = "proceed"
    SKIP_CYCLE = "skip_cycle"  # stop this cycle; the next scheduled run tries again
    COOLDOWN = "cooldown"  # 429: no request to this venue until the cooldown ends, this cycle is skipped
    HARD_STOP = "hard_stop"  # 418: every D0 job stops until a person clears the stop file
    RETRY = "retry"  # transient (5xx / transport): bounded retry with backoff
    FAIL = "fail"  # other 4xx: give up this call, record it


@dataclass(frozen=True, slots=True)
class Outcome:
    decision: Decision
    wait_s: float = 0.0
    reason: str = ""


def retry_after_s(headers: Mapping[str, str], default_s: float = DEFAULT_RETRY_AFTER_S) -> float:
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return default_s
    try:
        value = float(raw)
    except ValueError:
        return default_s
    return value if math.isfinite(value) and value >= 0 else default_s


def used_weight_1m(headers: Mapping[str, str]) -> int | None:
    raw = headers.get("x-mbx-used-weight-1m") or headers.get("X-MBX-USED-WEIGHT-1M")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def classify(status: int, headers: Mapping[str, str], *, venue: Venue, private: bool = False) -> Outcome:
    """What to do after a response. 418 stops everything on Binance or Upbit (stricter than T0 for Upbit). An
    isolated venue (Bithumb, Coinalyze, Deribit) never stops D0: its 418, 403, 429 and 5xx are a cooldown of that
    venue only. The keyed Upbit wallet call's 401 / 403 cool down that call only (data expansion 2)."""
    if venue in ISOLATED_VENUES:
        if status in BITHUMB_COOLDOWN_STATUSES or status >= 500:
            wait = retry_after_s(headers, ISOLATED_COOLDOWN_S)
            return Outcome(Decision.COOLDOWN, wait, f"{venue} HTTP {status}")
        if not 200 <= status < 300:
            return Outcome(Decision.FAIL, 0.0, f"{venue} HTTP {status}")
        return Outcome(Decision.PROCEED)
    if status == 418:
        return Outcome(Decision.HARD_STOP, retry_after_s(headers), f"{venue} HTTP 418 (IP ban)")
    if private and venue == "upbit" and status in UPBIT_AUTH_STATUSES:
        return Outcome(Decision.COOLDOWN, UPBIT_AUTH_COOLDOWN_S, f"upbit keyed HTTP {status} (auth / allowed IP)")
    if status == 429:
        return Outcome(Decision.COOLDOWN, retry_after_s(headers), f"{venue} HTTP 429")
    if status >= 500:
        return Outcome(Decision.RETRY, 1.0, f"{venue} HTTP {status}")
    if not 200 <= status < 300:
        return Outcome(Decision.FAIL, 0.0, f"{venue} HTTP {status}")
    if venue == "binance":
        used = used_weight_1m(headers)
        if used is not None and used > SKIP_ABOVE_USED_RATIO * BINANCE_IP_WEIGHT_LIMIT_1M:
            return Outcome(Decision.SKIP_CYCLE, 0.0, f"used weight {used} > 60% of {BINANCE_IP_WEIGHT_LIMIT_1M}")
    return Outcome(Decision.PROCEED)


_REMAINING = re.compile(r"group=([\w-]+).*?sec=(\d+)")


def parse_remaining_req(header: str | None) -> tuple[str | None, int | None]:
    """`Remaining-Req: group=candle; min=1800; sec=9` -> ("candle", 9). `min` is deprecated (Upbit docs)."""
    m = _REMAINING.search(header or "")
    return (m.group(1), int(m.group(2))) if m else (None, None)


def upbit_wait_s(remaining_sec: int | None, *, now_s: float, margin_s: float = 0.05) -> float:
    """Wait for the next wall-clock second when fewer than half of the group's per-second budget remain."""
    if remaining_sec is None or remaining_sec >= UPBIT_WAIT_BELOW_SEC:
        return 0.0
    return 1.0 - math.fmod(now_s, 1.0) + margin_s


def backoff_s(attempt: int, *, base_s: float = 1.0, cap_s: float = 8.0, jitter: float = 0.0) -> float:
    """Exponential backoff for transient errors; `jitter` in [0, 1) is supplied by the caller."""
    return min(cap_s, base_s * (2**attempt)) * (1.0 + jitter)


# --- seconds-candle backfill arithmetic ------------------------------------------------------------------

SECONDS_PER_PAGE = 200  # Upbit `count` max 200
UPBIT_RETENTION_DAYS = 92  # "초 캔들 조회 지원 기간은 최대 3개월" (upper bound: 3 calendar months <= 92 days)


def backfill_requests_upper(days: int = UPBIT_RETENTION_DAYS) -> int:
    """Requests for one market when it trades every second (fewer when seconds without trades are skipped)."""
    return math.ceil(days * 86_400 / SECONDS_PER_PAGE)


def backfill_hours(requests: int, *, rate_per_s: float) -> float:
    return requests / rate_per_s / 3600.0
