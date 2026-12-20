"""Which KRW markets the Upbit 1-minute candle backfill takes, and how it shares the candle request group with D0
(data expansion 1, plan docs/plans/2026-12-03-data-expansion-1.md step 4). Pure: the tool does the I/O.

- Markets (user decision 7, 2026-12-03, the same rule D0 follows for its seconds candles): the fixed majors
  (`quant_research.d0.jobs.UPBIT_FIXED`) plus the markets with the most traded value over the last
  `LONG_VALUE_DAYS` daily candles, `BACKFILL_MARKETS` in all. The list is fixed by the first full run (the run
  manifest) and never re-ranked, so a resumed run backfills the same markets. Only markets listed when the run
  starts can be chosen: a delisted market's history is not asked for (a collection list, not a research universe).
- Rate: the candle group allows 10 requests per second per IP and D0's seconds-candle job (`upbit-sec`) uses up
  to 5 of them, so the backfill runs at `MAX_SHARED_RATE` (4) per second at most, and waits while D0's
  `upbit-sec` lock is held (a fresh lock; a stale one, left by a crash, does not hold the backfill).
"""

from __future__ import annotations

import math
import sys
import time
from collections.abc import Mapping, Sequence
from typing import cast

from quant_research.d0.jobs import STALE_LOCK_S, UPBIT_FIXED, UPBIT_MARKET

BACKFILL_MARKETS = 50
LONG_VALUE_DAYS = 200  # one /v1/candles/days page per market
MAX_SHARED_RATE = 4.0  # requests per second: 10 per IP for the group, minus D0's 5, minus a margin of 1
D0_UPBIT_SEC_LOCK = ("_state", "locks", "upbit-sec.lock")  # under the D0 root (quant_research.d0.store.job_lock)
D0_UPBIT_SEC_STALE_S = STALE_LOCK_S["upbit-sec"]
D0_WAIT_S = 5.0
D0_MAX_WAIT_S = 1800.0  # 3 x D0's 600 s run budget: longer means a lock that cannot be judged, not a running job


def krw_listed(market_all: object) -> list[str]:
    """The KRW market names of a /v1/market/all answer (anything that is not a list of objects gives none)."""
    if not isinstance(market_all, list):
        return []
    names = [cast(dict[str, object], m).get("market") for m in cast(list[object], market_all) if isinstance(m, dict)]
    return [n for n in names if isinstance(n, str) and n.startswith("KRW-")]


def long_term_value(daily_candles: object) -> float:
    """Sum of `candle_acc_trade_price` over an Upbit daily candle page; 0 for an answer that is not a list (a
    market without days is ranked last, not an error)."""
    if not isinstance(daily_candles, list):
        return 0.0
    total = 0.0
    for row in cast(list[object], daily_candles):
        value = cast(dict[str, object], row).get("candle_acc_trade_price") if isinstance(row, dict) else None
        if isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value):
            total += float(value)
    return total


def select_backfill_markets(
    listed: Sequence[str],
    long_value: Mapping[str, float],
    *,
    fixed: Sequence[str] = UPBIT_FIXED,
    n: int = BACKFILL_MARKETS,
) -> list[str]:
    """The fixed majors that are listed, then the other listed markets by long-term traded value (ties by name),
    `n` in all. Names that are not `KRW-` + upper-case letters or digits are never chosen (they become request
    parameters and file names)."""
    if n < 1:
        raise ValueError(f"the backfill needs at least one market, got n={n}")
    valid = [m for m in dict.fromkeys(listed) if UPBIT_MARKET.fullmatch(m)]
    core = [m for m in fixed if m in valid][:n]
    rest = sorted((m for m in valid if m not in core), key=lambda m: (-long_value.get(m, 0.0), m))
    return [*core, *rest[: n - len(core)]]


def check_rate(rate: float) -> float:
    """The backfill's requests per second: positive and at most MAX_SHARED_RATE (the share left beside D0)."""
    if not (math.isfinite(rate) and 0 < rate <= MAX_SHARED_RATE):
        raise ValueError(f"--rate must be in (0, {MAX_SHARED_RATE}] requests/s (the candle group is shared with D0)")
    return rate


def _since_boot_ns() -> int:
    """Time since this boot, as D0's `store.since_boot_ns` (GetTickCount64 on Windows, CLOCK_BOOTTIME on Linux;
    this module does not import D0, so the lines are repeated)."""
    if sys.platform == "win32":
        import ctypes

        tick = ctypes.windll.kernel32.GetTickCount64
        tick.restype = ctypes.c_ulonglong
        return int(tick()) * 1_000_000
    if sys.platform.startswith("linux"):
        return time.clock_gettime_ns(time.CLOCK_BOOTTIME)  # suspended time included, as GetTickCount64
    return time.monotonic_ns()


def d0_seconds_busy(
    lock_text: str | None,
    lock_mtime_ns: int | None,
    *,
    now_ns: int,
    stale_after_s: float = D0_UPBIT_SEC_STALE_S,
    uptime_ns: int | None = None,
) -> bool:
    """Whether D0's seconds-candle job is running: its lock exists (`lock_mtime_ns` not None) and is younger than
    `stale_after_s`, judged like D0 judges it (the start time written in the file, else the file's age). A lock
    older than the machine's uptime (`uptime_ns`, default this boot's) was left by a run a reboot killed (F-025,
    as `d0.store.job_lock`)."""
    if lock_mtime_ns is None:
        return False
    held_ns = lock_mtime_ns
    first = (lock_text or "").split()
    if first and first[0].isdigit():
        held_ns = int(first[0])
    since_boot = _since_boot_ns() if uptime_ns is None else uptime_ns
    age_ns = now_ns - held_ns
    return age_ns / 1e9 < stale_after_s and age_ns <= since_boot


def d0_wait_gives_up(*, started_s: float, now_s: float, max_wait_s: float = D0_MAX_WAIT_S) -> bool:
    """Whether the backfill stops waiting for D0's seconds-candle lock: it has waited `max_wait_s` or longer since
    `started_s` (monotonic seconds). An unreadable lock counts as busy, so without this cap the wait had no end
    (data expansion 2, step 3); the tool then exits with its D0-busy code and a rerun resumes."""
    if not (math.isfinite(max_wait_s) and max_wait_s > 0):
        raise ValueError(f"max_wait_s must be a positive number of seconds, got {max_wait_s}")
    return now_s - started_s >= max_wait_s
