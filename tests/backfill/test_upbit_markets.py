"""Data expansion 1: which KRW markets the 1-minute candle backfill takes (user decision 7) and how it shares the
candle request group with D0's seconds candles. Pure, no network."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable

import pytest

from quant_research.backfill import upbit_markets
from quant_research.backfill.upbit_markets import (
    BACKFILL_MARKETS,
    D0_MAX_WAIT_S,
    D0_UPBIT_SEC_LOCK,
    D0_UPBIT_SEC_STALE_S,
    MAX_SHARED_RATE,
    check_rate,
    d0_seconds_busy,
    d0_wait_gives_up,
    krw_listed,
    long_term_value,
    select_backfill_markets,
)
from quant_research.d0 import budget
from quant_research.d0.jobs import STALE_LOCK_S, UPBIT_FIXED, UPBIT_PACE_S

NS = 10**9


def test_fixed_majors_come_first_then_long_term_value_fifty_in_all() -> None:
    others = [f"KRW-C{i:03d}" for i in range(80)]
    listed = [*others, *UPBIT_FIXED]
    value = {m: float(i) for i, m in enumerate(others)}  # C079 traded the most
    chosen = select_backfill_markets(listed, value)
    assert len(chosen) == BACKFILL_MARKETS == 50
    assert chosen[: len(UPBIT_FIXED)] == list(UPBIT_FIXED)
    assert chosen[len(UPBIT_FIXED)] == "KRW-C079"
    assert len(set(chosen)) == len(chosen)
    assert "KRW-C000" not in chosen  # the least traded is left out


def test_an_unlisted_fixed_major_or_a_bad_name_is_never_chosen() -> None:
    listed = ["KRW-BTC", "KRW-ETH", "KRW-AAA", "KRW-bad", "KRW-A.B", "KRW-ZZZ", "KRW-AAA"]
    value = {"KRW-AAA": 1.0, "KRW-ZZZ": 1.0, "KRW-bad": 99.0, "KRW-A.B": 99.0}
    chosen = select_backfill_markets(listed, value, n=4)
    assert chosen == ["KRW-BTC", "KRW-ETH", "KRW-AAA", "KRW-ZZZ"]  # ties by name; KRW-XRP etc. are not listed
    with pytest.raises(ValueError, match="at least one"):
        select_backfill_markets(listed, value, n=0)


def test_long_term_value_sums_the_daily_traded_value_and_ignores_junk() -> None:
    page: list[object] = [
        {"candle_acc_trade_price": 1.5e9},
        {"candle_acc_trade_price": 2.5e9},
        {"candle_acc_trade_price": "3"},  # not a number in the answer: ignored
        {"candle_acc_trade_price": float("nan")},
        "row",
    ]
    assert long_term_value(page) == 4.0e9
    assert long_term_value({"error": "x"}) == 0.0


def test_krw_listed_keeps_only_krw_market_names() -> None:
    body: list[object] = [{"market": "KRW-BTC"}, {"market": "BTC-ETH"}, {"market": 5}, "x", {"name": "KRW-ETH"}]
    assert krw_listed(body) == ["KRW-BTC"]
    assert krw_listed({"error": 1}) == []


def test_the_backfill_rate_leaves_d0_its_share_of_the_candle_group() -> None:
    d0_rate = 1.0 / UPBIT_PACE_S  # D0 seconds candles: 5 per second
    assert d0_rate + MAX_SHARED_RATE < budget.UPBIT_GROUP_LIMIT_SEC  # 5 + 4 < 10
    assert check_rate(4.0) == 4.0 and check_rate(0.5) == 0.5
    for bad in (4.01, 6.0, 0.0, -1.0, float("inf"), float("nan")):
        with pytest.raises(ValueError, match="shared with D0"):
            check_rate(bad)


UP = 10 * 86_400 * NS  # a machine up for days: the stale-age rule alone decides (F-029: never the host's uptime)


def test_a_fresh_d0_lock_holds_the_backfill_and_a_stale_or_missing_one_does_not() -> None:
    now = 1_800_000_000 * NS
    assert not d0_seconds_busy(None, None, now_ns=now, uptime_ns=UP)  # no lock file
    assert d0_seconds_busy(f"{now - 60 * NS} 1234\n", now - 60 * NS, now_ns=now, uptime_ns=UP)
    # stale by its written time
    assert not d0_seconds_busy(f"{now - 901 * NS} 1234\n", now - 1 * NS, now_ns=now, uptime_ns=UP)
    # just created, not written yet: judged by the file's age
    assert d0_seconds_busy("", now - 5 * NS, now_ns=now, uptime_ns=UP)
    assert not d0_seconds_busy("", now - 1_000 * NS, now_ns=now, uptime_ns=UP)


def test_the_lock_tests_hold_on_a_machine_that_booted_seconds_ago(monkeypatch: pytest.MonkeyPatch) -> None:
    """F-029 (c3fix1): the CI runner's clock since boot (`time.monotonic_ns` on Linux) can be shorter than the lock
    ages the tests use; a test that leaves `uptime_ns` out then judged a 60 s old lock "from before the boot" and
    failed on CI only. The tests pass `uptime_ns`, so they hold whatever the machine's uptime is."""
    monkeypatch.setattr(upbit_markets, "_since_boot_ns", lambda: 30 * NS)  # the host clock: a process boundary
    test_a_fresh_d0_lock_holds_the_backfill_and_a_stale_or_missing_one_does_not()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="CLOCK_BOOTTIME is Linux")
def test_since_boot_uses_the_boot_clock_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    """As D0's `store.since_boot_ns`: suspended time counts (CLOCK_BOOTTIME), not `time.monotonic`."""
    read: list[int] = []

    def clock(clk_id: int) -> int:  # the host clock: a process boundary
        read.append(clk_id)
        return 77 * NS

    monkeypatch.setattr(time, "clock_gettime_ns", clock)
    since_boot: Callable[[], int] = getattr(upbit_markets, "_since_boot_ns")  # noqa: B009
    assert since_boot() == 77 * NS
    assert read == [time.CLOCK_BOOTTIME]


def test_a_d0_lock_from_before_this_boot_does_not_hold_the_backfill() -> None:
    """F-025 (c3prep): like D0's own lock rule, a lock older than the machine's uptime was left by a run that a
    reboot killed (upbit-sec lost two slots on 2026-12-09): it does not hold the backfill."""
    now = 1_800_000_000 * NS
    text = f"{now - 300 * NS} 1234\n"  # 5 minutes old: fresh by the 900 s stale age
    assert not d0_seconds_busy(text, now - 300 * NS, now_ns=now, uptime_ns=60 * NS)
    assert d0_seconds_busy(text, now - 300 * NS, now_ns=now, uptime_ns=3_600 * NS)


def test_the_d0_lock_rule_matches_d0() -> None:
    assert STALE_LOCK_S["upbit-sec"] == D0_UPBIT_SEC_STALE_S
    assert D0_UPBIT_SEC_LOCK == ("_state", "locks", "upbit-sec.lock")  # quant_research.d0.store.job_lock


def test_the_d0_wait_is_capped_so_an_unreadable_lock_cannot_hold_the_backfill_forever() -> None:
    # data-x1 defect: an OSError on the lock counts as busy, so the old loop could wait without end
    assert D0_MAX_WAIT_S == 1800.0
    assert not d0_wait_gives_up(started_s=100.0, now_s=100.0)
    assert not d0_wait_gives_up(started_s=100.0, now_s=100.0 + D0_MAX_WAIT_S - 0.001)
    assert d0_wait_gives_up(started_s=100.0, now_s=100.0 + D0_MAX_WAIT_S)
    assert d0_wait_gives_up(started_s=0.0, now_s=10.0, max_wait_s=5.0)


def test_the_d0_wait_cap_must_be_positive() -> None:
    with pytest.raises(ValueError, match="max_wait_s"):
        d0_wait_gives_up(started_s=0.0, now_s=0.0, max_wait_s=0.0)
