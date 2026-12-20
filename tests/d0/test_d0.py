"""D0 behaviour with fake HTTP (httpx.MockTransport) and a fake clock: budget, 429/418, retries, header skip,
Upbit pacing, atomic parts + idempotent compaction, locks, and seconds-candle increments/backfill resume."""

from __future__ import annotations

import gzip
import json
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from quant_research.d0 import budget, store
from quant_research.d0 import jobs as jobs_module
from quant_research.d0.budget import Decision
from quant_research.d0.cli import (
    EXIT_FAILED,
    EXIT_LOCKED,
    EXIT_OK,
    EXIT_STOPPED,
    due_jobs,
    jobs_due_between,
    run_once,
)
from quant_research.d0.jobs import (
    COINALYZE_PACE_S,
    COINALYZE_SYMBOLS,
    CONTRACT_MAX_CALLS,
    CONTRACT_WINDOW_MS,
    EXT_STATE,
    MAX_OPTION_OI_CALLS,
    STALE_LOCK_S,
    KeyFiles,
    Run,
    coinalyze_cursor_key,
    coinalyze_points,
    contract_series,
    exchange_ts_ms,
    ext_due,
    ext_tried_key,
    job_1d,
    job_1h,
    job_binance_contract_ls,
    job_upbit_sec,
    next_start_ms,
    option_pairs,
    quarter_symbols,
)
from quant_research.d0.keys import Secret
from quant_research.d0.net import STOP_STATE, CallFailedError, CycleSkippedError, Fetcher, Guard, HardStopError

T0_NS = 1_796_000_000_000_000_000  # 2026-12-01T...Z, whole second


class FakeClock:
    def __init__(self, t_ns: int = T0_NS) -> None:
        self.t = t_ns
        self.sleeps: list[float] = []

    def now_ns(self) -> int:
        self.t += 1_000_000  # every read moves 1 ms
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += int(seconds * 1e9)


Handler = Callable[[httpx.Request], httpx.Response]


def make(root: Path, handler: Handler, clock: FakeClock | None = None) -> tuple[Fetcher, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrap(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return handler(req)

    clk = clock or FakeClock()
    client = httpx.Client(transport=httpx.MockTransport(wrap))
    return Fetcher(client=client, guard=Guard(root, clk), clock=clk, jitter=lambda: 0.0), seen


def ok(body: object, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(200, json=body, headers=headers or {})


def server_time(clock: FakeClock, skew_ms: int = 0) -> Handler:
    def h(req: httpx.Request) -> httpx.Response:
        return ok({"serverTime": clock.t // 1_000_000 + skew_ms}, {"X-MBX-USED-WEIGHT-1M": "100"})

    return h


# --- budget ---------------------------------------------------------------------------------------------


def test_plans_fit_the_d0_cap_in_every_minute_where_jobs_meet() -> None:
    one_m = budget.check_plan({"fapi_time": 1, "premium_index_all": 1})
    one_h = budget.check_plan(
        {"fapi_time": 1, "insurance_balance": 1, "adl_risk": 1, "option_mark": 1, "option_oi": MAX_OPTION_OI_CALLS}
    )
    one_d = budget.check_plan({"fapi_time": 1, "funding_info": 1, "constituents": 20})
    upbit = budget.check_plan({"fapi_time": 1, "upbit_candles_sec": 600})
    # ledger counting: weight-0 calls take 1, insuranceBalance 40 (probe; docs 1)
    assert (one_m, one_h, one_d, upbit) == (11, 97, 42, 1)
    cap = budget.D0_WEIGHT_CAP_1M
    # Schedule (cli.due_jobs): 1m every minute; 1h at hh:07; 1d at 00:17; upbit-sec in minutes divisible by 5.
    # 07 and 17 are not divisible by 5, so at most two jobs meet in a minute:
    assert one_m + one_h <= cap  # hh:07 -> 108
    assert one_m + one_d <= cap  # 00:17 -> 53
    assert one_m + upbit <= cap  # hh:00, :05, ... -> 12


def test_the_schedule_never_puts_three_jobs_in_one_minute() -> None:
    day = int(datetime(2026, 12, 2, tzinfo=UTC).timestamp())
    per_minute: dict[int, set[str]] = {}
    for t in range(day, day + 86_400):
        for job in due_jobs(t):
            per_minute.setdefault(t // 60, set()).add(job)
    assert max(len(jobs) for jobs in per_minute.values()) == 2
    assert not any({"1h", "upbit-sec"} <= jobs or {"1d", "upbit-sec"} <= jobs for jobs in per_minute.values())


def test_planned_weight_matches_what_the_fetcher_reserves(tmp_path: Path) -> None:
    f, _ = make(tmp_path, lambda r: ok([]))
    calls = {"fapi_time": 1, "premium_index_all": 1, "funding_info": 1, "option_oi": 1, "constituents": 1}
    for name in calls:
        f.get(name, {"symbol": "BTCUSDT"} if name == "constituents" else None)
    assert f.guard.minute_weight(_minute(f)) == budget.planned_weight(calls) == 1 + 10 + 1 + 1 + 2


def test_check_plan_over_the_cap_raises() -> None:
    with pytest.raises(budget.OverBudgetError):
        budget.check_plan({"premium_index_all": 13})


@pytest.mark.parametrize(
    ("status", "headers", "venue", "decision", "wait"),
    [
        (418, {}, "binance", Decision.HARD_STOP, 60.0),
        (418, {}, "upbit", Decision.HARD_STOP, 60.0),
        (429, {"retry-after": "30"}, "binance", Decision.COOLDOWN, 30.0),
        (429, {"retry-after": "junk"}, "upbit", Decision.COOLDOWN, 60.0),
        (503, {}, "binance", Decision.RETRY, 1.0),
        (400, {}, "binance", Decision.FAIL, 0.0),
        (200, {"x-mbx-used-weight-1m": "1441"}, "binance", Decision.SKIP_CYCLE, 0.0),
        (200, {"x-mbx-used-weight-1m": "1440"}, "binance", Decision.PROCEED, 0.0),
        (200, {"x-mbx-used-weight-1m": "2000"}, "upbit", Decision.PROCEED, 0.0),
    ],
)
def test_classify_maps_status_and_headers(
    status: int, headers: dict[str, str], venue: budget.Venue, decision: Decision, wait: float
) -> None:
    out = budget.classify(status, headers, venue=venue)
    assert (out.decision, out.wait_s) == (decision, wait)


def test_remaining_req_parsing_and_wait_below_half() -> None:
    assert budget.parse_remaining_req("group=candle; min=1800; sec=4") == ("candle", 4)
    assert budget.parse_remaining_req(None) == (None, None)
    assert budget.upbit_wait_s(5, now_s=10.3) == 0.0
    assert budget.upbit_wait_s(4, now_s=10.25) == pytest.approx(0.8)


def test_backfill_arithmetic_matches_the_39k_assumption() -> None:
    assert budget.backfill_requests_upper(92) == 39_744
    assert budget.backfill_hours(39_744, rate_per_s=5) == pytest.approx(2.208, abs=0.001)


# --- fetcher guard rails --------------------------------------------------------------------------------


def test_418_writes_stop_file_and_alert_and_blocks_every_later_call(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: httpx.Response(418))
    with pytest.raises(HardStopError):
        f.get("premium_index_all")
    assert store.load_state(tmp_path, STOP_STATE) is not None
    assert '"critical"' in (tmp_path / "alerts.log").read_text(encoding="utf-8")
    with pytest.raises(HardStopError):
        f.get("upbit_candles_sec", {"market": "KRW-BTC"})
    assert len(seen) == 1


def test_run_once_exits_stopped_after_418_and_sends_nothing_next_time(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: httpx.Response(418))
    assert run_once(tmp_path, "1m", f) == EXIT_STOPPED
    assert run_once(tmp_path, "1h", f) == EXIT_STOPPED
    assert len(seen) == 1


def test_429_sets_a_cooldown_that_skips_until_retry_after(tmp_path: Path) -> None:
    clock = FakeClock()
    answers = [httpx.Response(429, headers={"Retry-After": "30"}), ok([])]
    f, seen = make(tmp_path, lambda r: answers.pop(0), clock)
    with pytest.raises(CycleSkippedError):
        f.get("premium_index_all")
    with pytest.raises(CycleSkippedError):
        f.get("premium_index_all")  # still cooling down: no request
    assert len(seen) == 1
    assert '"warn"' in (tmp_path / "alerts.log").read_text(encoding="utf-8")
    clock.sleep(31)
    assert f.get("premium_index_all").status == 200
    assert len(seen) == 2


def test_cooldown_is_per_venue(tmp_path: Path) -> None:
    clock = FakeClock()
    answers = [httpx.Response(429, headers={"Retry-After": "30"}), ok([])]
    f, _ = make(tmp_path, lambda r: answers.pop(0), clock)
    with pytest.raises(CycleSkippedError):
        f.get("premium_index_all")
    assert f.get("upbit_candles_sec", {"market": "KRW-BTC"}).status == 200


def test_5xx_is_retried_twice_with_backoff_then_succeeds(tmp_path: Path) -> None:
    clock = FakeClock()
    answers = [httpx.Response(503), httpx.Response(502), ok({"serverTime": 1})]
    f, seen = make(tmp_path, lambda r: answers.pop(0), clock)
    assert f.get("fapi_time").status == 200
    assert len(seen) == 3
    assert clock.sleeps == [1.0, 2.0]


def test_5xx_after_retries_fails_without_a_fourth_call(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: httpx.Response(500))
    with pytest.raises(CallFailedError):
        f.get("fapi_time")
    assert len(seen) == 3


def test_transport_errors_are_retried_then_fail(tmp_path: Path) -> None:
    def boom(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    f, seen = make(tmp_path, boom)
    with pytest.raises(CallFailedError):
        f.get("fapi_time")
    assert len(seen) == 3


def test_4xx_fails_without_retry(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: httpx.Response(400, json={"code": -1121}))
    with pytest.raises(CallFailedError):
        f.get("constituents", {"symbol": "NOPEUSDT"})
    assert len(seen) == 1


def _minute(f: Fetcher) -> int:
    return f.clock.now_ns() // 60_000_000_000


def test_retry_of_a_heavy_call_is_skipped_when_it_would_cross_the_d0_minute_cap(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: httpx.Response(503))
    f.guard.add_weight(_minute(f), 11)  # the 1m job already ran this minute (another process)
    with pytest.raises(CycleSkippedError, match="131/120"):
        f.get("insurance_balance")  # weight 40: 11+40=51 sent, retry 1 -> 91 sent, retry 2 -> 131 > 120: skipped
    assert len(seen) == 2


def test_weight_is_reserved_in_the_ledger_before_the_request_is_sent(tmp_path: Path) -> None:
    clock = FakeClock()
    during: list[int] = []
    f_box: list[Fetcher] = []

    def h(req: httpx.Request) -> httpx.Response:
        during.append(f_box[0].guard.minute_weight(_minute(f_box[0])))  # what another process would see now
        return ok([])

    f, _ = make(tmp_path, h, clock)
    f_box.append(f)
    f.get("premium_index_all")
    assert during == [10]
    assert not (tmp_path / "_state" / "weight" / ".lock").exists()


def test_a_busy_ledger_lock_skips_the_cycle_without_sending(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: ok([]))
    lock = tmp_path / "_state" / "weight" / ".lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("", encoding="utf-8")  # another process is inside the critical section
    with pytest.raises(CycleSkippedError, match="busy"):
        f.get("premium_index_all")
    assert seen == []
    assert lock.exists()  # someone else's lock is not removed


def test_a_stale_ledger_lock_is_taken_over(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: ok([]))
    lock = tmp_path / "_state" / "weight" / ".lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("", encoding="utf-8")
    old = time.time() - 60
    os.utime(lock, (old, old))  # its holder died a minute ago
    assert f.get("premium_index_all").status == 200
    assert len(seen) == 1
    assert not lock.exists()


def test_ledger_files_older_than_ten_minutes_are_pruned(tmp_path: Path) -> None:
    f, _ = make(tmp_path, lambda r: ok([]))
    now = _minute(f)
    f.guard.add_weight(now - 11, 5)
    f.guard.add_weight(now - 3, 5)
    f.guard.add_weight(now, 1)
    names = sorted(p.stem for p in (tmp_path / "_state" / "weight").glob("*.log"))
    assert names == sorted([str(now - 3), str(now)])


def test_the_minute_ledger_is_shared_by_separate_processes(tmp_path: Path) -> None:
    clock = FakeClock()
    one, _ = make(tmp_path, lambda r: ok([]), clock)  # e.g. the 1h process
    other, seen = make(tmp_path, lambda r: ok([]), clock)  # e.g. the 1m process, same root, own memory
    one.guard.add_weight(_minute(one), 111)
    with pytest.raises(CycleSkippedError, match="121/120"):
        other.get("premium_index_all")  # first try is checked too: 111 + 10 > 120
    assert seen == []
    assert other.get("upbit_candles_sec", {"market": "KRW-BTC"}).status == 200  # Upbit is not in the ledger
    assert one.guard.minute_weight(_minute(one)) == 111


def test_retry_is_skipped_when_the_ip_header_is_near_60_percent(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: httpx.Response(503, headers={"X-MBX-USED-WEIGHT-1M": "1440"}))
    with pytest.raises(CycleSkippedError):
        f.get("fapi_time")
    assert len(seen) == 1


def test_retry_rechecks_the_stop_file_written_by_another_process(tmp_path: Path) -> None:
    def h(req: httpx.Request) -> httpx.Response:
        store.save_state(tmp_path, STOP_STATE, {"reason": "418 seen by another job"})
        return httpx.Response(503)

    f, seen = make(tmp_path, h)
    with pytest.raises(HardStopError):
        f.get("fapi_time")
    assert len(seen) == 1


def test_the_stop_flag_alone_blocks_every_request(tmp_path: Path) -> None:
    (tmp_path / "STOP-418.flag").write_text("418 earlier\n", encoding="utf-8")  # no STOP-418.json
    f, seen = make(tmp_path, lambda r: ok([]))
    assert run_once(tmp_path, "1m", f) == EXIT_STOPPED
    with pytest.raises(HardStopError):
        f.get("upbit_candles_sec", {"market": "KRW-BTC"})
    assert seen == []


def test_unwritable_state_sends_nothing(tmp_path: Path) -> None:
    (tmp_path / "_state").write_text("not a directory", encoding="utf-8")  # every state write fails
    f, seen = make(tmp_path, lambda r: ok([]))
    with pytest.raises(OSError):
        f.get("premium_index_all")  # the ledger reservation fails before the request
    assert seen == []


class DiskFullOnStop(Guard):
    """Filesystem fake: the stop file cannot be written (e.g. disk full); everything else works."""

    def hard_stop(self, reason: str) -> None:
        raise OSError(28, "No space left on device")


def test_418_with_an_unwritable_stop_file_ends_the_process(tmp_path: Path) -> None:
    exits: list[int] = []
    f, seen = make(tmp_path, lambda r: httpx.Response(418))
    f.guard = DiskFullOnStop(tmp_path, f.clock)
    f.exit_process = exits.append
    with pytest.raises(HardStopError):
        f.get("premium_index_all")
    assert exits == [EXIT_STOPPED]
    with pytest.raises(HardStopError):
        f.get("fapi_time")  # the in-process flag holds even without the file
    assert len(seen) == 1
    # the next scheduled run (a new process) sees the second marker and sends nothing
    g, seen_g = make(tmp_path, lambda r: ok([]))
    assert (tmp_path / "STOP-418.flag").exists()
    with pytest.raises(HardStopError):
        g.get("fapi_time")
    assert seen_g == []


def test_upbit_low_remaining_waits_for_the_next_second(tmp_path: Path) -> None:
    clock = FakeClock()
    f, _ = make(tmp_path, lambda r: ok([], {"Remaining-Req": "group=candle; min=1800; sec=2"}), clock)
    f.get("upbit_candles_sec", {"market": "KRW-BTC"})
    assert len(clock.sleeps) == 1
    assert 0 < clock.sleeps[0] <= 1.05


def test_requests_carry_no_credentials(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: ok([]))
    f.get("premium_index_all")
    f.get("upbit_candles_sec", {"market": "KRW-BTC"})
    for req in seen:
        assert not {"x-mbx-apikey", "authorization", "origin"} & {k.lower() for k in req.headers}
        assert "signature" not in str(req.url)


# --- jobs -----------------------------------------------------------------------------------------------


def _parts(root: Path, source: str) -> list[dict[str, store.Json]]:
    rows: list[dict[str, store.Json]] = []
    for p in sorted((root / source).rglob("*.jsonl.gz")):
        rows.extend(store.read_records(p))
    return rows


def test_job_1m_writes_premium_index_with_offset_and_exchange_time(tmp_path: Path) -> None:
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock, skew_ms=100)(req)
        return ok([{"symbol": "BTCUSDT", "time": 1_796_000_000_123}, {"symbol": "ETHUSDT", "time": 1_796_000_000_456}])

    f, seen = make(tmp_path, h, clock)
    assert run_once(tmp_path, "1m", f) == EXIT_OK
    [rec] = _parts(tmp_path, "binance.premium_index")
    assert rec["exchange_ts_ms"] == 1_796_000_000_456
    assert isinstance(rec["offset_ms"], float)
    assert 95 < rec["offset_ms"] < 105
    assert rec["clock_suspect"] is False
    assert rec["collector_version"] == store.COLLECTOR_VERSION
    assert [r.url.path for r in seen] == ["/fapi/v1/time", "/fapi/v1/premiumIndex"]
    assert "symbol" not in seen[1].url.params
    assert f.weight_used == 11


def test_large_clock_offset_is_flagged_suspect(tmp_path: Path) -> None:
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock, skew_ms=3336)(req)
        return ok([])

    f, _ = make(tmp_path, h, clock)
    assert run_once(tmp_path, "1m", f) == EXIT_OK
    [rec] = _parts(tmp_path, "binance.premium_index")
    assert rec["clock_suspect"] is True


def test_used_weight_over_60_percent_keeps_the_response_and_ends_the_cycle(tmp_path: Path) -> None:
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock)(req)
        return ok({"assets": []}, {"X-MBX-USED-WEIGHT-1M": "1500"})

    f, seen = make(tmp_path, h, clock)
    assert run_once(tmp_path, "1h", f) == EXIT_OK
    assert len(_parts(tmp_path, "binance.insurance_balance")) == 1
    assert [r.url.path for r in seen] == ["/fapi/v1/time", "/fapi/v1/insuranceBalance"]  # nothing after the skip


def test_job_1h_asks_open_interest_per_underlying_and_expiry(tmp_path: Path) -> None:
    clock = FakeClock()
    marks = [{"symbol": s} for s in ("BTC-251226-100000-C", "BTC-251226-90000-P", "ETH-251231-4000-C", "junk")]

    def h(req: httpx.Request) -> httpx.Response:
        match req.url.path:
            case "/fapi/v1/time":
                return server_time(clock)(req)
            case "/eapi/v1/mark":
                return ok(marks)
            case "/eapi/v1/openInterest":
                return ok([{"symbol": "x", "sumOpenInterest": "1", "timestamp": "1796000000000"}])
            case _:
                return ok({"updateTime": 5})

    f, seen = make(tmp_path, h, clock)
    run = Run(root=tmp_path, fetcher=f, job="1h")
    job_1h(run)
    oi = [dict(r.url.params) for r in seen if r.url.path == "/eapi/v1/openInterest"]
    assert oi == [
        {"underlyingAsset": "BTC", "expiration": "251226"},
        {"underlyingAsset": "ETH", "expiration": "251231"},
    ]
    rows = _parts(tmp_path, "binance.option_oi")
    assert [r["exchange_ts_ms"] for r in rows] == [1_796_000_000_000] * 2
    assert run.parts == {
        "binance.insurance_balance": 1,
        "binance.adl_risk": 1,
        "binance.option_mark": 1,
        "binance.option_oi": 2,
    }


def test_job_1d_collects_ranks_upbit_and_compacts_yesterday(tmp_path: Path) -> None:
    clock = FakeClock()
    yesterday_ns = clock.t - 86_400 * 10**9
    store.write_part(tmp_path, "binance.premium_index", "1m", [_rec(1)], now_ns=yesterday_ns)
    markets = [{"market": m} for m in ("KRW-BTC", "KRW-ETH", "KRW-XRP", "BTC-ETH")]
    value = {"KRW-BTC": 3.0, "KRW-ETH": 1.0, "KRW-XRP": 2.0}

    def h(req: httpx.Request) -> httpx.Response:
        match req.url.path:
            case "/fapi/v1/time":
                return server_time(clock)(req)
            case "/fapi/v1/constituents":
                if req.url.params["symbol"] == "TONUSDT":
                    return httpx.Response(400, json={"code": -1121})
                return ok({"symbol": req.url.params["symbol"], "time": 9, "constituents": []})
            case "/v1/market/all":
                return ok(markets)
            case "/v1/ticker":
                names = req.url.params["markets"].split(",")
                return ok([{"market": m, "acc_trade_price_24h": value[m]} for m in names])
            case _:
                return ok([])

    f, seen = make(tmp_path, h, clock)
    assert run_once(tmp_path, "1d", f) == EXIT_OK
    assert len(_parts(tmp_path, "binance.constituents")) == 19  # TONUSDT failed and was skipped
    instr = next(r for r in seen if r.url.path == "/v1/orderbook/instruments")
    assert instr.url.params["markets"] == "KRW-BTC,KRW-ETH,KRW-XRP"
    top = store.load_state(tmp_path, "upbit-top")
    assert top is not None
    assert top["markets"] == ["KRW-BTC", "KRW-XRP", "KRW-ETH"]
    day = store.utc_day(yesterday_ns)
    assert (tmp_path / "binance.premium_index" / f"{day}.jsonl.gz").exists()
    assert not (tmp_path / "binance.premium_index" / "_parts" / day).exists()
    assert f.weight_used == 1 + 0 + 2 * 20


def test_the_response_that_crosses_60_percent_is_kept_in_loops(tmp_path: Path) -> None:
    clock = FakeClock()
    marks = [{"symbol": "BTC-251226-100000-C"}, {"symbol": "ETH-251231-4000-C"}]

    def h(req: httpx.Request) -> httpx.Response:
        match req.url.path:
            case "/fapi/v1/time":
                return server_time(clock)(req)
            case "/eapi/v1/mark":
                return ok(marks)
            case "/eapi/v1/openInterest":
                return ok([{"timestamp": "1"}], {"X-MBX-USED-WEIGHT-1M": "1500"})  # first OI call crosses 60 %
            case _:
                return ok({})

    f, seen = make(tmp_path, h, clock)
    with pytest.raises(CycleSkippedError):
        job_1h(Run(root=tmp_path, fetcher=f, job="1h"))
    assert len(_parts(tmp_path, "binance.option_oi")) == 1  # that response is stored, not dropped
    assert sum(r.url.path == "/eapi/v1/openInterest" for r in seen) == 1  # and nothing more was sent


def test_job_1d_keeps_the_constituents_response_that_crosses_60_percent(tmp_path: Path) -> None:
    clock = FakeClock()
    n = {"c": 0}

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock)(req)
        if req.url.path == "/fapi/v1/constituents":
            n["c"] += 1
            used = "1500" if n["c"] == 3 else "100"
            return ok({"symbol": req.url.params["symbol"], "time": 1}, {"X-MBX-USED-WEIGHT-1M": used})
        return ok([])

    f, seen = make(tmp_path, h, clock)
    with pytest.raises(CycleSkippedError):
        job_1d(Run(root=tmp_path, fetcher=f, job="1d"))
    assert len(_parts(tmp_path, "binance.constituents")) == 3  # two before + the one that crossed 60 %
    assert sum(r.url.path == "/fapi/v1/constituents" for r in seen) == 3


def test_weight_zero_calls_still_take_one_unit_of_the_ledger(tmp_path: Path) -> None:
    f, _ = make(tmp_path, lambda r: ok([]))
    f.get("option_oi", {"underlyingAsset": "BTC", "expiration": "251226"})
    f.get("funding_info")
    assert f.guard.minute_weight(_minute(f)) == 2  # documented weight 0, budgeted as at least 1 (unmeasured)


def test_option_pairs_and_exchange_ts_helpers() -> None:
    assert option_pairs([{"symbol": "SOL-260102-200-P"}, {"symbol": "BAD"}, 3]) == [("SOL", "260102")]
    assert option_pairs({"not": "a list"}) == []
    assert exchange_ts_ms([{"time": 3}, {"updateTime": "7"}, {"timestamp": True}]) == 7
    assert exchange_ts_ms({"x": 1}) is None


def test_due_jobs_schedule() -> None:
    def at(h: int, m: int, s: int) -> int:
        return int(datetime(2026, 12, 2, h, m, s, tzinfo=UTC).timestamp())

    assert due_jobs(at(3, 4, 5)) == ["1m"]
    assert due_jobs(at(3, 10, 30)) == ["upbit-sec"]
    assert due_jobs(at(3, 7, 15)) == ["1h"]
    assert due_jobs(at(0, 17, 15)) == ["1d"]
    assert due_jobs(at(3, 4, 6)) == []


def test_loop_catches_up_slots_missed_during_a_long_run() -> None:
    def at(h: int, m: int, s: int) -> int:
        return int(datetime(2026, 12, 2, h, m, s, tzinfo=UTC).timestamp())

    # upbit-sec started at 03:05:30 and ran until 03:07:40: the 1h slot (03:07:15) and two 1m slots were missed
    assert jobs_due_between(at(3, 5, 30), at(3, 7, 40)) == ["1m", "1h"]
    assert jobs_due_between(at(0, 15, 0), at(0, 17, 20)) == ["1m", "1d", "upbit-sec"]
    assert jobs_due_between(at(3, 4, 6), at(3, 4, 6)) == []


# --- Upbit seconds candles: increments + backfill resume, no duplicates, no holes -----------------------


class FakeUpbit:
    """Candles exist every second in [first_s, clock now - 1] except inside `gaps` (seconds without trades).
    `to` is exclusive, newest first. mode "window": only the `count` seconds before `to` (an empty page inside
    a long gap); mode "count": the `count` newest candles before `to`, however far back."""

    def __init__(
        self, clock: FakeClock, first_s: int, *, mode: str = "window", gaps: tuple[tuple[int, int], ...] = ()
    ) -> None:
        self.clock, self.first_s, self.mode, self.gaps = clock, first_s, mode, gaps
        self.candle_calls = 0

    def exists(self, t: int) -> bool:
        return t >= self.first_s and not any(a <= t < b for a, b in self.gaps)

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(self.clock)(req)
        assert req.url.path == "/v1/candles/seconds"
        self.candle_calls += 1
        to_s = int(datetime.fromisoformat(req.url.params["to"]).timestamp())
        to_s = min(to_s, self.clock.t // 1_000_000_000)
        count = int(req.url.params["count"])
        secs: list[int] = []
        if self.mode == "window":
            secs = [t for t in range(to_s - 1, to_s - count - 1, -1) if self.exists(t)]
        else:
            t = to_s - 1
            while len(secs) < count and t >= self.first_s:
                if self.exists(t):
                    secs.append(t)
                t -= 1
        rows = [
            {
                "market": req.url.params["market"],
                "candle_date_time_utc": datetime.fromtimestamp(t, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S"),
                "timestamp": t * 1000 + 999,
                "trade_price": 1.0,
            }
            for t in secs
        ]
        return ok(rows, {"Remaining-Req": "group=candle; min=1800; sec=9"})


def _seconds(root: Path) -> list[int]:
    out: list[int] = []
    for r in _parts(root, "upbit.candles_1s"):
        p = r["payload"]
        assert isinstance(p, dict)
        raw = p["candle_date_time_utc"]
        assert isinstance(raw, str)
        out.append(int(datetime.fromisoformat(raw).replace(tzinfo=UTC).timestamp()))
    return out


def _cursor(root: Path) -> tuple[int, int, bool, int]:
    cur = store.load_state(root, "upbit-sec-KRW-BTC")
    assert cur is not None
    newest, oldest, done, streak = cur["newest_s"], cur["oldest_s"], cur["backfill_done"], cur["empty_streak"]
    assert isinstance(newest, int)
    assert isinstance(oldest, int)
    assert isinstance(done, bool)
    assert isinstance(streak, int)
    return newest, oldest, done, streak


def _run_sec(root: Path, f: Fetcher, **kw: int) -> int:
    return job_upbit_sec(Run(root=root, fetcher=f, job="upbit-sec"), markets=["KRW-BTC"], **kw)


@pytest.mark.parametrize("mode", ["window", "count"])
def test_upbit_backfill_crosses_no_trade_gaps_and_resumes_without_holes_or_duplicates(
    tmp_path: Path, mode: str
) -> None:
    clock = FakeClock()
    start_s = clock.t // 1_000_000_000
    first = start_s - 2_000
    # a 450 s gap without trades (more than two pages) and a 150 s one, both inside the backfill range
    upbit = FakeUpbit(
        clock, first_s=first, mode=mode, gaps=((first + 400, first + 850), (first + 1_200, first + 1_350))
    )
    f, _ = make(tmp_path, upbit, clock)
    # The floor (now - retention) moves with each run's clock; keep it below the first candle for the whole test
    retention = start_s - first + 2_000

    used = [_run_sec(tmp_path, f, max_requests=3, retention_s=retention)]
    clock.sleep(450)  # later runs also have new seconds to increment
    for _ in range(12):
        used.append(_run_sec(tmp_path, f, max_requests=3, retention_s=retention))
        clock.sleep(60)

    secs = _seconds(tmp_path)
    assert len(secs) == len(set(secs)), "duplicate seconds"
    newest, oldest, done, _ = _cursor(tmp_path)
    assert done is True
    assert oldest <= first
    expected = [t for t in range(first, newest + 1) if upbit.exists(t)]
    assert sorted(secs) == expected, "a candle in the checked range is missing"
    assert all(u <= 3 for u in used)


def test_upbit_backfill_ends_after_max_empty_pages_in_a_row(tmp_path: Path) -> None:
    clock = FakeClock()
    first = clock.t // 1_000_000_000 - 500
    upbit = FakeUpbit(clock, first_s=first, mode="count")
    f, _ = make(tmp_path, upbit, clock)
    _run_sec(tmp_path, f, max_requests=50, max_empty=3)  # retention default (92 days): only the streak can end it
    _, oldest, done, streak = _cursor(tmp_path)
    assert (done, streak) == (True, 3)
    assert oldest == first - 3 * 199  # each empty page steps 200 s back with 1 s of overlap
    assert upbit.candle_calls == 3 + 3  # 3 data pages (500 s) + 3 empty ones


def test_upbit_backfill_stops_at_the_retention_floor(tmp_path: Path) -> None:
    clock = FakeClock()
    start_s = clock.t // 1_000_000_000
    upbit = FakeUpbit(clock, first_s=start_s - 5_000)  # data older than the floor exists but is not asked for
    f, _ = make(tmp_path, upbit, clock)
    _run_sec(tmp_path, f, max_requests=50, retention_s=1_000)
    _, oldest, done, _ = _cursor(tmp_path)
    assert done is True
    assert start_s - 1_000 - 200 < oldest <= start_s - 1_000


def test_upbit_failing_market_does_not_block_the_others(tmp_path: Path) -> None:
    clock = FakeClock()
    upbit = FakeUpbit(clock, first_s=clock.t // 1_000_000_000 - 300)

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/candles/seconds" and req.url.params["market"] == "KRW-BAD":
            return httpx.Response(400, json={"error": {"name": "invalid"}})
        return upbit(req)

    f, _ = make(tmp_path, h, clock)
    job_upbit_sec(
        Run(root=tmp_path, fetcher=f, job="upbit-sec"),
        max_requests=20,
        markets=["KRW-BAD", "KRW-BTC"],
        retention_s=600,
    )
    _, _, done, _ = _cursor(tmp_path)
    assert done is True
    assert len(_seconds(tmp_path)) > 0


def test_upbit_200_with_a_non_list_body_is_a_failure_and_the_cursor_does_not_move(tmp_path: Path) -> None:
    clock = FakeClock()
    upbit = FakeUpbit(clock, first_s=clock.t // 1_000_000_000 - 1_000)
    bad = {"on": False}

    def h(req: httpx.Request) -> httpx.Response:
        if bad["on"] and req.url.path == "/v1/candles/seconds":
            return ok({"error": {"name": "temporarily_unavailable"}})  # 200, but not a list of candles
        return upbit(req)

    f, _ = make(tmp_path, h, clock)
    _run_sec(tmp_path, f, max_requests=1)  # one backfill page: cursor now somewhere inside the history
    before = _cursor(tmp_path)
    rows_before = len(_seconds(tmp_path))
    bad["on"] = True
    clock.sleep(400)  # increments are due too
    _run_sec(tmp_path, f, max_requests=10)
    assert _cursor(tmp_path) == before  # neither newest (increment) nor oldest (backfill) moved
    assert len(_seconds(tmp_path)) == rows_before


def test_upbit_run_stops_at_its_wall_time_budget(tmp_path: Path) -> None:
    clock = FakeClock()
    upbit = FakeUpbit(clock, first_s=clock.t // 1_000_000_000 - 100_000)
    f, _ = make(tmp_path, upbit, clock)
    start = clock.t
    used = job_upbit_sec(
        Run(root=tmp_path, fetcher=f, job="upbit-sec"), max_requests=10_000, markets=["KRW-BTC"], max_seconds=10
    )
    assert used < 10_000
    assert (clock.t - start) / 1e9 < 10 + 2  # stops within one page (0.2 s pace) after the budget
    _, _, done, _ = _cursor(tmp_path)
    assert done is False  # resumes next run


def test_upbit_increments_share_the_run_budget_between_markets(tmp_path: Path) -> None:
    clock = FakeClock()
    upbit = FakeUpbit(clock, first_s=clock.t // 1_000_000_000 - 10)
    f, _ = make(tmp_path, upbit, clock)
    markets = ["KRW-BTC", "KRW-ETH"]
    job_upbit_sec(Run(root=tmp_path, fetcher=f, job="upbit-sec"), max_requests=1, markets=markets, retention_s=20)
    clock.sleep(3_600)  # an hour behind: 18 pages per market
    job_upbit_sec(Run(root=tmp_path, fetcher=f, job="upbit-sec"), max_requests=10, markets=markets, retention_s=20)
    behind: dict[str, int] = {}
    for m in markets:
        st = store.load_state(tmp_path, f"upbit-sec-{m}")
        assert st is not None
        newest = st["newest_s"]
        assert isinstance(newest, int)
        behind[m] = clock.t // 1_000_000_000 - newest
    assert behind["KRW-BTC"] < 3_600
    assert behind["KRW-ETH"] < 3_600  # the second market also moved: 5 pages each, not 10 + 0


def test_upbit_429_mid_backfill_keeps_fetched_rows_and_resumes_without_holes(tmp_path: Path) -> None:
    clock = FakeClock()
    upbit = FakeUpbit(clock, first_s=clock.t // 1_000_000_000 - 1_000)

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/candles/seconds" and upbit.candle_calls == 2:
            upbit.candle_calls += 1
            return httpx.Response(429, headers={"Retry-After": "2"})
        return upbit(req)

    f, _ = make(tmp_path, h, clock)
    with pytest.raises(CycleSkippedError):
        job_upbit_sec(Run(root=tmp_path, fetcher=f, job="upbit-sec"), max_requests=50, markets=["KRW-BTC"])
    after_429 = store.load_state(tmp_path, "upbit-sec-KRW-BTC")
    assert after_429 is not None
    assert after_429["backfill_done"] is False
    assert len(_seconds(tmp_path)) == 400  # the two pages before the 429 were written
    parts = list((tmp_path / "upbit.candles_1s").rglob("*.jsonl.gz"))
    assert len(parts) == 1  # one part per market and phase, not one per page

    clock.sleep(3)
    job_upbit_sec(
        Run(root=tmp_path, fetcher=f, job="upbit-sec"), max_requests=50, markets=["KRW-BTC"], retention_s=1_400
    )
    newest, _, done, _ = _cursor(tmp_path)
    assert done is True
    assert sorted(_seconds(tmp_path)) == list(range(upbit.first_s, newest + 1))


def test_upbit_increment_does_not_ask_for_the_forming_seconds(tmp_path: Path) -> None:
    clock = FakeClock()
    upbit = FakeUpbit(clock, first_s=clock.t // 1_000_000_000)  # no history
    f, _ = make(tmp_path, upbit, clock)
    job_upbit_sec(Run(root=tmp_path, fetcher=f, job="upbit-sec"), max_requests=10, markets=["KRW-BTC"])
    clock.sleep(30)
    job_upbit_sec(Run(root=tmp_path, fetcher=f, job="upbit-sec"), max_requests=10, markets=["KRW-BTC"])
    cur = store.load_state(tmp_path, "upbit-sec-KRW-BTC")
    assert cur is not None
    newest = cur["newest_s"]
    assert isinstance(newest, int)
    assert newest <= clock.t // 1_000_000_000 - 5


# --- store ----------------------------------------------------------------------------------------------


def _rec(i: int) -> store.Record:
    return store.Record(recv_ns=i, offset_ms=1.0, clock_suspect=False, exchange_ts_ms=i, payload={"i": i})


def test_parts_compact_into_a_daily_file_idempotently(tmp_path: Path) -> None:
    day_ns = T0_NS
    day = store.utc_day(day_ns)
    p1 = store.write_part(tmp_path, "src", "1m", [_rec(1), _rec(2)], now_ns=day_ns)
    p2 = store.write_part(tmp_path, "src", "1m", [_rec(3)], now_ns=day_ns + 60 * 10**9)
    assert p1 is not None
    assert p2 is not None
    assert store.write_part(tmp_path, "src", "1m", [], now_ns=day_ns) is None
    keep = tmp_path / "copy.gz"
    shutil.copy(p1, keep)

    assert store.compact_day(tmp_path, "src", day) == 2
    daily = tmp_path / "src" / f"{day}.jsonl.gz"
    assert [r["payload"] for r in store.read_records(daily)] == [{"i": 1}, {"i": 2}, {"i": 3}]
    assert not (tmp_path / "src" / "_parts" / day).exists()

    # a crash after the replace left a part behind, and a late part arrived: only the late one is appended
    (tmp_path / "src" / "_parts" / day).mkdir(parents=True)
    shutil.copy(keep, tmp_path / "src" / "_parts" / day / p1.name)
    store.write_part(tmp_path, "src", "1m", [_rec(4)], now_ns=day_ns + 120 * 10**9)
    assert store.compact_day(tmp_path, "src", day) == 1
    assert [r["payload"] for r in store.read_records(daily)] == [{"i": 1}, {"i": 2}, {"i": 3}, {"i": 4}]


def test_a_leftover_tmp_file_does_not_block_compaction(tmp_path: Path) -> None:
    store.write_part(tmp_path, "src", "1m", [_rec(1)], now_ns=T0_NS)
    day = store.utc_day(T0_NS)
    (tmp_path / "src" / "_parts" / day / ".x.jsonl.gz.123.tmp").write_bytes(b"torn")
    assert store.compact_finished(tmp_path, today="2099-01-01") == 1
    assert not (tmp_path / "src" / "_parts" / day).exists()


def test_one_failing_source_day_does_not_stop_the_others_but_is_reported(tmp_path: Path) -> None:
    store.write_part(tmp_path, "a", "1m", [_rec(1)], now_ns=T0_NS)
    store.write_part(tmp_path, "b", "1m", [_rec(2)], now_ns=T0_NS)
    day = store.utc_day(T0_NS)
    (tmp_path / "a" / "_parts" / day / "stray-dir").mkdir()  # rmdir of a's day fails
    with pytest.raises(store.StoreError, match="a/"):
        store.compact_finished(tmp_path, today="2099-01-01")
    assert (tmp_path / "b" / f"{day}.jsonl.gz").exists()


def test_part_header_carries_the_segment_meta_keys(tmp_path: Path) -> None:
    p = store.write_part(tmp_path, "src", "1h", [_rec(1)], now_ns=T0_NS)
    assert p is not None
    first = json.loads(gzip.decompress(p.read_bytes()).splitlines()[0])
    assert set(first["header"]) >= {"format", "source", "collector_version", "git_sha", "created_ns", "pid"}
    assert not list(p.parent.glob("*.tmp"))


def test_root_inside_raw_is_refused(tmp_path: Path) -> None:
    with pytest.raises(store.StoreError):
        store.check_root(tmp_path / "qr-data" / "raw" / "d0")
    with pytest.raises(store.StoreError):
        store.check_root(tmp_path / "RAW")
    assert store.check_root(tmp_path / "qr-data" / "d0").name == "d0"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="CLOCK_BOOTTIME is Linux")
def test_since_boot_reads_the_clock_that_counts_suspended_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """F-025 on Linux: the boot clock includes suspended time (CLOCK_BOOTTIME), as GetTickCount64 does on Windows;
    `time.monotonic` leaves it out, so a lock written before a suspend would look younger than the boot."""
    read: list[int] = []

    def clock(clk_id: int) -> int:  # the host clock: a process boundary
        read.append(clk_id)
        return 123 * 10**9

    monkeypatch.setattr(time, "clock_gettime_ns", clock)
    assert store.since_boot_ns() == 123 * 10**9
    assert read == [time.CLOCK_BOOTTIME]


@pytest.mark.parametrize("since_boot_ns", [0, 500_000_000])
def test_the_lock_tests_hold_on_a_machine_that_booted_moments_ago(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, since_boot_ns: int
) -> None:
    """F-029 (c3fix1): `job_lock` judges a lock older than the machine's uptime as left before the boot. The tests
    pass `uptime_ns`, so a CI runner with a short clock since boot cannot make them take over a held lock."""
    monkeypatch.setattr(store, "since_boot_ns", lambda: since_boot_ns)  # the host clock: a process boundary
    test_job_lock_blocks_a_second_run_and_takes_over_a_stale_lock(tmp_path / "a")
    test_an_empty_fresh_job_lock_is_held_not_taken_over(tmp_path / "b")


def test_job_lock_blocks_a_second_run_and_takes_over_a_stale_lock(tmp_path: Path) -> None:
    up = 10 * 86_400 * 10**9  # F-029: a fixed uptime, never the host's (a fresh CI runner judged held locks stale)
    with store.job_lock(tmp_path, "1m", now_ns=T0_NS, stale_after_s=120, uptime_ns=up):
        with (
            pytest.raises(store.LockedError),
            store.job_lock(tmp_path, "1m", now_ns=T0_NS + 10**9, stale_after_s=120, uptime_ns=up),
        ):
            pass
        # a crashed holder 10 minutes ago: taken over
        with store.job_lock(tmp_path, "1m", now_ns=T0_NS + 600 * 10**9, stale_after_s=120, uptime_ns=up) as path:
            assert path.exists()
    assert not (tmp_path / "_state" / "locks" / "1m.lock").exists()


def test_a_lock_from_before_this_boot_is_taken_over(tmp_path: Path) -> None:
    """F-025 (c3prep): a run killed by a reboot left 1h.lock 15-20 minutes old, under the 1800 s stale age, and the
    next slot (2026-12-09 09:07 KST) exited 4. A lock older than the machine's uptime was written before this boot:
    its holder cannot be running, so it is taken over whatever its age."""
    held = T0_NS
    lock = tmp_path / "_state" / "locks" / "1h.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{held} 4242\n", encoding="utf-8")
    later = held + 300 * 10**9  # 5 minutes: young by the stale age
    with store.job_lock(tmp_path, "1h", now_ns=later, stale_after_s=1800, uptime_ns=60 * 10**9) as path:
        assert path.read_text(encoding="utf-8").split()[0] == str(later)  # taken over, rewritten by this run
    assert not lock.exists()


def test_a_fresh_lock_from_this_boot_still_blocks(tmp_path: Path) -> None:
    held = T0_NS
    lock = tmp_path / "_state" / "locks" / "1h.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{held} 4242\n", encoding="utf-8")
    with (
        pytest.raises(store.LockedError),
        store.job_lock(tmp_path, "1h", now_ns=held + 300 * 10**9, stale_after_s=1800, uptime_ns=3_600 * 10**9),
    ):
        pass
    assert lock.read_text(encoding="utf-8") == f"{held} 4242\n"  # untouched


def test_run_once_returns_locked_while_the_same_job_runs(tmp_path: Path) -> None:
    clock = FakeClock()
    f, seen = make(tmp_path, lambda r: ok([]), clock)
    with store.job_lock(tmp_path, "1m", now_ns=clock.t, stale_after_s=120):
        assert run_once(tmp_path, "1m", f) == EXIT_LOCKED
    assert seen == []


def test_state_write_waits_for_a_reader_that_holds_the_file_open(tmp_path: Path) -> None:
    store.save_state(tmp_path, "cooldown-binance", {"until_ns": 1})
    reader = store.state_path(tmp_path, "cooldown-binance").open("rb")  # another process reading it right now
    timer = threading.Timer(0.05, reader.close)
    timer.start()
    try:
        store.save_state(tmp_path, "cooldown-binance", {"until_ns": 2})  # Windows: replace fails while it is open
    finally:
        timer.join()
        reader.close()
    st = store.load_state(tmp_path, "cooldown-binance")
    assert st == {"until_ns": 2}


def test_an_empty_fresh_job_lock_is_held_not_taken_over(tmp_path: Path) -> None:
    lock = tmp_path / "_state" / "locks" / "1d.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("", encoding="utf-8")  # created by another run a moment ago, pid not written yet
    with (
        pytest.raises(store.LockedError),
        store.job_lock(tmp_path, "1d", now_ns=time.time_ns(), stale_after_s=3 * 3600, uptime_ns=10 * 86_400 * 10**9),
    ):
        pass
    assert lock.exists()


def test_malformed_state_is_an_error_not_a_silent_reset(tmp_path: Path) -> None:
    path = store.state_path(tmp_path, "upbit-sec-KRW-BTC")
    path.parent.mkdir(parents=True)
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(store.StoreError):
        store.load_state(tmp_path, "upbit-sec-KRW-BTC")


# --- data expansion 1: Bithumb wallet status (isolated venue) and per-quarterly statistics ---------------------

BITHUMB_ASSET = {"currency": "BTC", "net_type": "BTC", "deposit_status": 1, "withdrawal_status": 0}
BITHUMB_OK = {"status": "0000", "data": [BITHUMB_ASSET]}


@pytest.mark.parametrize("status", [418, 403, 429, 500, 503])
def test_a_bithumb_block_or_error_is_a_bithumb_cooldown_only(tmp_path: Path, status: int) -> None:
    """User memo 1: Bithumb shares no IP budget with T0. Its 418 / 403 / 429 / 5xx pause Bithumb alone: no stop
    file, nothing in the Binance weight ledger, and the same fetcher keeps calling Binance and Upbit."""
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.bithumb.com":
            return httpx.Response(status)
        return ok([])

    f, seen = make(tmp_path, h, clock)
    with pytest.raises(CycleSkippedError):
        f.get("bithumb_assets_status")
    assert len(seen) == 1  # no retry of a 5xx either
    assert store.load_state(tmp_path, STOP_STATE) is None and not f.guard.stop_flag.exists()
    assert f.guard.minute_weight(_minute(f)) == 0  # Bithumb never enters the Binance ledger
    assert f.guard.cooldown_until_ns("bithumb") > clock.t
    with pytest.raises(CycleSkippedError):
        f.get("bithumb_assets_status")  # cooling down: nothing sent
    assert len(seen) == 1
    assert f.get("premium_index_all").status == 200  # Binance goes on
    assert f.get("upbit_candles_sec", {"market": "KRW-BTC"}).status == 200  # Upbit goes on
    assert run_once(tmp_path, "1m", f) == EXIT_OK  # and so does every other job


def test_binance_and_upbit_418_still_stop_every_job(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: httpx.Response(418))
    with pytest.raises(HardStopError):
        f.get("upbit_candles_sec", {"market": "KRW-BTC"})
    with pytest.raises(HardStopError):
        f.get("bithumb_assets_status")  # the D0 stop holds every job, Bithumb's included
    assert len(seen) == 1


def test_bithumb_wallet_job_writes_one_snapshot_without_any_binance_call(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: ok(BITHUMB_OK))
    assert run_once(tmp_path, "bithumb-wallet", f) == EXIT_OK
    assert [(r.url.host, r.url.path) for r in seen] == [("api.bithumb.com", "/public/assetsstatus/multichain/ALL")]
    [rec] = _parts(tmp_path, "bithumb.wallet_status")
    assert rec["payload"] == BITHUMB_OK
    assert rec["clock_suspect"] is True  # no clock measurement (it would be a Binance call)
    assert f.guard.minute_weight(_minute(f)) == 0


def test_a_bithumb_answer_with_an_error_status_writes_nothing(tmp_path: Path) -> None:
    f, _ = make(tmp_path, lambda r: ok({"status": "5600", "message": "error"}))
    assert run_once(tmp_path, "bithumb-wallet", f) != EXIT_OK
    assert _parts(tmp_path, "bithumb.wallet_status") == []


@pytest.mark.parametrize(
    ("now", "current", "following"),
    [
        (datetime(2026, 12, 3, tzinfo=UTC), "BTCUSDT_261225", "BTCUSDT_270326"),
        (datetime(2026, 12, 25, 7, 59, tzinfo=UTC), "BTCUSDT_261225", "BTCUSDT_270326"),
        (datetime(2026, 12, 25, 8, 0, tzinfo=UTC), "BTCUSDT_270326", "BTCUSDT_270625"),
        (datetime(2027, 3, 1, tzinfo=UTC), "BTCUSDT_270326", "BTCUSDT_270625"),
    ],
)
def test_quarter_symbols_are_the_next_two_last_friday_settlements(now: datetime, current: str, following: str) -> None:
    assert quarter_symbols("BTCUSDT", int(now.timestamp() * 1000)) == (current, following)


def test_contract_series_cover_each_quarterly_and_the_basis_by_contract_type() -> None:
    series = contract_series(int(datetime(2026, 12, 3, tzinfo=UTC).timestamp() * 1000))
    assert len(series) == 2 * (2 * 4 + 2)
    assert ("oi_hist", {"symbol": "ETHUSDT_270326"}) in series
    assert ("basis", {"pair": "BTCUSDT", "contractType": "NEXT_QUARTER"}) in series
    stats_and_time = budget.check_plan({"fapi_time": 1, "oi_hist": CONTRACT_MAX_CALLS})
    one_m = budget.check_plan({"fapi_time": 1, "premium_index_all": 1})
    assert stats_and_time + one_m <= budget.D0_WEIGHT_CAP_1M  # hh:37: 61 + 11


def test_next_start_resumes_after_the_newest_row_inside_the_30_day_window() -> None:
    now = 1_796_000_000_000
    floor = now - CONTRACT_WINDOW_MS + 3_600_000
    assert next_start_ms(None, now) == floor
    assert next_start_ms(floor - 10, now) == floor  # older than the window: the window's start
    assert next_start_ms(now - 7_200_000, now) == now - 7_200_000 + 1


def test_contract_job_backfills_each_series_and_resumes_from_its_newest_row(tmp_path: Path) -> None:
    clock = FakeClock()
    hour = 3_600_000

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock)(req)
        start = int(req.url.params["startTime"])
        now_ms = clock.t // 1_000_000
        rows = [{"timestamp": t} for t in range(start - start % hour + hour, now_ms - hour, hour)][:500]
        return ok(rows)

    f, seen = make(tmp_path, h, clock)
    run = Run(root=tmp_path, fetcher=f, job="binance-contract-ls")
    calls = job_binance_contract_ls(run)
    # 20 series, 30 days = 720 hourly rows = a full page of 500 and a short one each; under the per-run cap
    assert calls == 20 * 2 <= CONTRACT_MAX_CALLS
    hosts = {r.url.host for r in seen}
    assert hosts == {"fapi.binance.com"}
    paths = {r.url.path for r in seen[1:]}
    assert paths <= {
        "/futures/data/openInterestHist",
        "/futures/data/topLongShortAccountRatio",
        "/futures/data/topLongShortPositionRatio",
        "/futures/data/globalLongShortAccountRatio",
        "/futures/data/basis",
    }
    assert f.guard.minute_weight(_minute(f)) <= budget.D0_WEIGHT_CAP_1M
    assert _parts(tmp_path, "binance.contract_ls")
    clock.sleep(3_600)  # an hour later: every series asks only after its newest row
    seen.clear()
    job_binance_contract_ls(Run(root=tmp_path, fetcher=f, job="binance-contract-ls"))
    starts = [int(r.url.params["startTime"]) for r in seen[1:]]
    assert starts and all(s > clock.t // 1_000_000 - 3 * hour for s in starts[:5])


def test_a_contract_cursor_moves_only_after_its_rows_are_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 (data expansion 1): the cursors were saved per response and the rows written once at the end, so a
    failed part write left every series' cursor past rows that were never stored (lost once out of the 30 days)."""
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock)(req)
        return ok([{"timestamp": clock.t // 1_000_000 - 2 * 3_600_000}])

    f, seen = make(tmp_path, h, clock)

    def disk_full(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "write_part", disk_full)
    with pytest.raises(OSError, match="disk full"):
        job_binance_contract_ls(Run(root=tmp_path, fetcher=f, job="binance-contract-ls"))
    assert not list((tmp_path / "_state").glob("contract-*.json"))  # no cursor moved past unwritten rows
    monkeypatch.undo()
    seen.clear()
    job_binance_contract_ls(Run(root=tmp_path, fetcher=f, job="binance-contract-ls"))
    floor = clock.t // 1_000_000 - CONTRACT_WINDOW_MS
    # every series is asked again from the start (since F-024 each series pages through bounded windows, so only
    # its FIRST request starts at the window's start)
    first: dict[tuple[str, str, str], int] = {}
    for r in seen[1:]:
        series = (
            r.url.path,
            r.url.params.get("symbol", ""),
            r.url.params.get("contractType", "") + r.url.params.get("pair", ""),
        )
        first.setdefault(series, int(r.url.params["startTime"]))
    assert len(first) == 20 and all(s <= floor + 2 * 3_600_000 for s in first.values())
    assert _parts(tmp_path, "binance.contract_ls")
    assert list((tmp_path / "_state").glob("contract-*.json"))


def _bounded(clock: FakeClock, *, empty_before_ms: int = 0) -> Callable[[httpx.Request], httpx.Response]:
    """A contract server that answers like Binance: `/futures/data/basis` without `endTime` is HTTP 400 -1102 (the
    D0 log from 2026-12-04 on, every run); rows are hourly inside [startTime, endTime], none before
    `empty_before_ms` (a hole in the endpoint's data)."""
    hour = 3_600_000

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock)(req)
        if req.url.path == "/futures/data/basis" and "endTime" not in req.url.params:
            return httpx.Response(
                400,
                json={
                    "code": -1102,
                    "msg": "Mandatory parameter 'endtime' was not sent, was empty/null, or malformed.",
                },
            )
        start = int(req.url.params["startTime"])
        end = int(req.url.params.get("endTime", clock.t // 1_000_000))
        last = min(end, clock.t // 1_000_000 - hour)
        first = max(start - start % hour + hour, empty_before_ms - empty_before_ms % hour)
        return ok([{"timestamp": t} for t in range(first, last + 1, hour)][:500])

    return h


def test_basis_is_asked_with_an_end_time_and_its_rows_are_stored(tmp_path: Path) -> None:
    """F-024 (c3prep): the basis endpoint requires endTime; D0 sent startTime only, so basis never stored a row."""
    clock = FakeClock()
    f, seen = make(tmp_path, _bounded(clock), clock)
    job_binance_contract_ls(Run(root=tmp_path, fetcher=f, job="binance-contract-ls"))
    basis = [r for r in seen if r.url.path == "/futures/data/basis"]
    assert basis and all("endTime" in r.url.params for r in basis)
    for r in basis:
        assert int(r.url.params["endTime"]) - int(r.url.params["startTime"]) < 500 * 3_600_000
    assert sorted(p.name for p in (tmp_path / "_state").glob("contract-basis-*.json")) == [
        "contract-basis-btcusdt-current-quarter.json",
        "contract-basis-btcusdt-next-quarter.json",
        "contract-basis-ethusdt-current-quarter.json",
        "contract-basis-ethusdt-next-quarter.json",
    ]
    stored = _parts(tmp_path, "binance.contract_ls")
    assert any(isinstance(r["payload"], dict) and r["payload"].get("endpoint") == "basis" for r in stored)


def test_an_empty_window_in_the_past_moves_the_series_on(tmp_path: Path) -> None:
    """With a bounded window an empty page no longer means "nothing newer": a past window without rows moves the
    series to the next window (its cursor then moves to the next window's stored rows), so a hole in the endpoint's
    data is crossed."""
    clock = FakeClock()
    now_ms = clock.t // 1_000_000
    hole_until = now_ms - 10 * 86_400_000  # the first 20 of the 30 days have no rows
    f, seen = make(tmp_path, _bounded(clock, empty_before_ms=hole_until), clock)
    job_binance_contract_ls(Run(root=tmp_path, fetcher=f, job="binance-contract-ls"))
    oi = [r for r in seen if r.url.path == "/futures/data/openInterestHist" and "ETHUSDT_" not in str(r.url)]
    first_symbol = oi[0].url.params["symbol"]
    mine = [r for r in oi if r.url.params["symbol"] == first_symbol]
    assert len(mine) >= 2  # the empty first window did not end the series
    assert int(mine[1].url.params["startTime"]) == int(mine[0].url.params["endTime"]) + 1
    saved = store.load_state(tmp_path, f"contract-oi-hist-{first_symbol.replace('_', '-').lower()}")
    assert saved is not None and int(str(saved["newest_ms"])) >= hole_until


def test_a_series_answered_only_with_empty_pages_keeps_its_cursor(tmp_path: Path) -> None:
    """Review of c3prep: a transient `200 []` from Binance must not move a cursor over 500 hours of rows that
    exist; an empty past window is crossed only within the run, and the cursor moves only to a stored row."""
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock)(req)
        return ok([])

    f, _seen = make(tmp_path, h, clock)
    job_binance_contract_ls(Run(root=tmp_path, fetcher=f, job="binance-contract-ls"))
    assert not list((tmp_path / "_state").glob("contract-*.json"))  # nothing stored, nothing skipped for good


def test_a_failed_contract_series_does_not_stop_the_others(tmp_path: Path) -> None:
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock)(req)
        if req.url.path.endswith("topLongShortAccountRatio"):
            return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
        return ok([{"timestamp": clock.t // 1_000_000 - 2 * 3_600_000}])

    f, seen = make(tmp_path, h, clock)
    job_binance_contract_ls(Run(root=tmp_path, fetcher=f, job="binance-contract-ls"))
    asked = {r.url.path for r in seen}
    assert "/futures/data/basis" in asked and "/futures/data/openInterestHist" in asked
    rows = _parts(tmp_path, "binance.contract_ls")
    assert rows and all(
        isinstance(r["payload"], dict) and r["payload"].get("endpoint") != "top_ls_account" for r in rows
    )


def test_the_new_jobs_run_in_their_own_minutes() -> None:
    day = int(datetime(2026, 12, 2, tzinfo=UTC).timestamp())
    minutes: dict[str, set[int]] = {}
    for t in range(day, day + 86_400):
        for job in due_jobs(t):
            minutes.setdefault(job, set()).add((t // 60) % 60)
    # data expansion 2 (design choice 1): the hh:22:15 task runs the `ext` bundle, which runs bithumb-wallet
    assert minutes["ext"] == {22} and minutes["binance-contract-ls"] == {37}
    assert "bithumb-wallet" not in minutes  # no task of its own any more
    assert not (minutes["binance-contract-ls"] & minutes["1h"]) and not (
        minutes["binance-contract-ls"] & minutes["upbit-sec"]
    )


# --- data expansion 2: isolated Coinalyze / Deribit venues, the keyed Upbit wallet endpoint ------------------

FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJhY2Nlc3Nfa2V5IjoiZmFrZSJ9.c2lnbmF0dXJlLWZha2UtZmFrZS1mYWtlLWZha2UtZmFrZQ"
FAKE_CA = "fake-coinalyze-key-0000-1111-2222-3333"


@pytest.mark.parametrize(
    ("status", "venue", "private", "decision"),
    [
        (418, "coinalyze", True, Decision.COOLDOWN),
        (403, "coinalyze", True, Decision.COOLDOWN),
        (429, "coinalyze", True, Decision.COOLDOWN),
        (502, "coinalyze", True, Decision.COOLDOWN),
        (401, "coinalyze", True, Decision.FAIL),  # a wrong key: recorded each run, nothing else stops
        (418, "deribit", False, Decision.COOLDOWN),
        (500, "deribit", False, Decision.COOLDOWN),
        (400, "deribit", False, Decision.FAIL),
        (200, "deribit", False, Decision.PROCEED),
        (401, "upbit", True, Decision.COOLDOWN),  # the keyed wallet: allowed-IP mismatch while away
        (403, "upbit", True, Decision.COOLDOWN),
        (418, "upbit", True, Decision.HARD_STOP),  # Upbit's IP block is shared with T0: still the global stop
        (401, "upbit", False, Decision.FAIL),
    ],
)
def test_classify_isolates_the_new_venues_and_the_keyed_upbit_call(
    status: int, venue: budget.Venue, private: bool, decision: Decision
) -> None:
    assert budget.classify(status, {}, venue=venue, private=private).decision is decision


@pytest.mark.parametrize(
    ("endpoint", "host"), [("coinalyze_liquidations", "api.coinalyze.net"), ("deribit_rv", "www.deribit.com")]
)
@pytest.mark.parametrize("status", [418, 403, 429, 500])
def test_a_coinalyze_or_deribit_block_is_a_cooldown_of_that_venue_only(
    tmp_path: Path, endpoint: str, host: str, status: int
) -> None:
    """User instruction (data expansion 2): Coinalyze and Deribit share no IP budget with T0. Their blocks and
    errors pause that venue alone: no stop file, nothing in the Binance ledger, every other venue goes on."""
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(status) if req.url.host == host else ok([])

    f, seen = make(tmp_path, h, clock)
    venue = budget.ENDPOINTS[endpoint].venue
    with pytest.raises(CycleSkippedError):
        f.get(endpoint)
    assert len(seen) == 1
    assert store.load_state(tmp_path, STOP_STATE) is None and not f.guard.stop_flag.exists()
    assert f.guard.minute_weight(_minute(f)) == 0
    assert f.guard.cooldown_until_ns(venue) > clock.t
    with pytest.raises(CycleSkippedError):
        f.get(endpoint)  # cooling down: nothing sent
    assert len(seen) == 1
    other = "deribit_rv" if endpoint == "coinalyze_liquidations" else "coinalyze_liquidations"
    assert f.get(other).status == 200
    assert f.get("bithumb_assets_status").status == 200
    assert f.get("premium_index_all").status == 200
    assert f.get("upbit_candles_sec", {"market": "KRW-BTC"}).status == 200


def test_the_new_endpoints_go_to_their_own_hosts(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: ok([]))
    f.get("coinalyze_liquidations", {"symbols": "BTCUSDT.6"}, headers={"api_key": FAKE_CA})
    f.get("deribit_rv", {"currency": "BTC"})
    f.get("upbit_wallet_status", headers={"Authorization": f"Bearer {FAKE_JWT}"})
    assert [(r.url.host, r.url.path) for r in seen] == [
        ("api.coinalyze.net", "/v1/liquidation-history"),
        ("www.deribit.com", "/api/v2/public/get_historical_volatility"),
        ("api.upbit.com", "/v1/status/wallet"),
    ]
    assert seen[0].headers["api_key"] == FAKE_CA and FAKE_CA not in str(seen[0].url)
    assert seen[2].headers["authorization"] == f"Bearer {FAKE_JWT}"
    assert "authorization" not in {k.lower() for k in seen[1].headers}  # headers belong to the one call
    assert f.guard.minute_weight(_minute(f)) == 0


def test_an_upbit_wallet_auth_failure_cools_down_the_wallet_only(tmp_path: Path) -> None:
    """User instruction: a 401 (allowed IP list, key) is normal away from home. It cools down `upbit-wallet` and
    writes one warn line naming the Upbit error; the public Upbit candles and every other job go on."""
    clock = FakeClock()
    error = {"error": {"name": "no_authorization_ip", "message": "This is not a verified IP."}}

    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json=error) if req.url.path == "/v1/status/wallet" else ok([])

    f, seen = make(tmp_path, h, clock)
    with pytest.raises(CycleSkippedError):
        f.get("upbit_wallet_status", headers={"Authorization": f"Bearer {FAKE_JWT}"})
    assert f.guard.cooldown_until_ns("upbit-wallet") > clock.t
    assert f.guard.cooldown_until_ns("upbit") == 0
    assert store.load_state(tmp_path, STOP_STATE) is None
    alerts = (tmp_path / "alerts.log").read_text(encoding="utf-8").splitlines()
    assert len(alerts) == 1 and "no_authorization_ip" in alerts[0] and '"warn"' in alerts[0]
    assert FAKE_JWT not in alerts[0]
    with pytest.raises(CycleSkippedError):
        f.get("upbit_wallet_status", headers={"Authorization": f"Bearer {FAKE_JWT}"})
    assert len(seen) == 1  # cooling down: nothing sent
    assert f.get("upbit_candles_sec", {"market": "KRW-BTC"}).status == 200
    assert run_once(tmp_path, "1m", f) == EXIT_OK


def test_an_upbit_wallet_418_still_stops_every_job(tmp_path: Path) -> None:
    f, seen = make(tmp_path, lambda r: httpx.Response(418))
    with pytest.raises(HardStopError):
        f.get("upbit_wallet_status", headers={"Authorization": f"Bearer {FAKE_JWT}"})
    with pytest.raises(HardStopError):
        f.get("coinalyze_liquidations")  # the D0 stop holds every job
    assert len(seen) == 1


def test_errors_of_keyed_calls_carry_no_key_token_or_chained_request(tmp_path: Path) -> None:
    mode = {"now": "400"}

    def h(req: httpx.Request) -> httpx.Response:
        if mode["now"] == "down":
            raise httpx.ConnectError(f"failed with Authorization: Bearer {FAKE_JWT} api_key={FAKE_CA}", request=req)
        if mode["now"] == "redirects":  # an httpx error that is not a TransportError (re-review, data-x2)
            raise httpx.TooManyRedirects(f"loop with Bearer {FAKE_JWT} api_key={FAKE_CA}", request=req)
        return httpx.Response(400, text=f"bad request echo Bearer {FAKE_JWT} key {FAKE_CA}")

    f, _ = make(tmp_path, h)
    for now in ("400", "down", "redirects"):
        mode["now"] = now
        for endpoint, headers in (
            ("upbit_wallet_status", {"Authorization": f"Bearer {FAKE_JWT}"}),
            ("coinalyze_liquidations", {"api_key": FAKE_CA}),
        ):
            with pytest.raises(CallFailedError) as caught:
                f.get(endpoint, headers=headers, secrets=(Secret(FAKE_CA),))
            text = str(caught.value)
            assert FAKE_JWT not in text and FAKE_CA not in text and FAKE_JWT.split(".")[2] not in text
            err = caught.value
            # security audit (low): `from None` only hides the httpx error; its request (auth header included)
            # stayed reachable as __context__. A keyed call's error now has no context at all.
            assert err.__cause__ is None and err.__context__ is None


@pytest.mark.parametrize("failure", ["502", "timeout"])
def test_a_keyed_call_is_never_retried_with_the_same_token(tmp_path: Path, failure: str) -> None:
    """Review of data expansion 2 (medium): a retry re-sent the same JWT; when Upbit had already used its nonce the
    retry answered 401 `nonce_used`, and one transient error became a three-hour auth cooldown. A keyed call is
    sent once per run: a 5xx or transport error fails the call, no cooldown is set, the next run tries again."""

    def h(req: httpx.Request) -> httpx.Response:
        if failure == "timeout":
            raise httpx.ReadTimeout("timed out", request=req)
        return httpx.Response(502)

    f, seen = make(tmp_path, h)
    with pytest.raises(CallFailedError):
        f.get("upbit_wallet_status", headers={"Authorization": f"Bearer {FAKE_JWT}"})
    assert len(seen) == 1
    assert f.guard.cooldown_until_ns("upbit-wallet") == 0
    public, seen_public = make(tmp_path / "public", h)
    with pytest.raises(CallFailedError):
        public.get("upbit_candles_sec", {"market": "KRW-BTC"})
    assert len(seen_public) == 1 + 2  # public calls keep their bounded retries


def test_an_upbit_wallet_429_cools_down_the_wallet_only(tmp_path: Path) -> None:
    clock = FakeClock()

    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/status/wallet":
            return httpx.Response(429, headers={"Retry-After": "30"})
        return ok([])

    f, _ = make(tmp_path, h, clock)
    with pytest.raises(CycleSkippedError):
        f.get("upbit_wallet_status", headers={"Authorization": f"Bearer {FAKE_JWT}"})
    assert f.guard.cooldown_until_ns("upbit-wallet") > clock.t
    assert f.guard.cooldown_until_ns("upbit") == 0
    assert f.get("upbit_candles_sec", {"market": "KRW-BTC"}).status == 200


# --- data expansion 2: the jobs ---------------------------------------------------------------------------------

HOUR_NS = 3_600 * 10**9
DAY0_NS = int(datetime(2026, 12, 4, tzinfo=UTC).timestamp()) * 10**9
WALLET_OK = [{"currency": "BTC", "wallet_state": "working", "net_type": "BTC", "network_name": "Bitcoin"}]
RV_OK = {"result": [[1_700_000_000_000, 41.5], [1_700_003_600_000, 42.0]]}


def _obj(value: store.Json) -> dict[str, store.Json]:
    """A JSON object of a stored record (the test fails if it is not one)."""
    assert isinstance(value, dict)
    return value


def _keys(tmp_path: Path, *, upbit: bool = True, coinalyze: bool = True) -> KeyFiles:
    up, ca = tmp_path / "secrets" / "upbit.env", tmp_path / "secrets" / "coinalyze.env"
    up.parent.mkdir(parents=True, exist_ok=True)
    if upbit:
        up.write_bytes(b"UPBIT_ACCESS_KEY=fake-access-key-0000000000\nUPBIT_SECRET_KEY=fake-secret-key-1111111111\n")
    if coinalyze:
        ca.write_bytes(f"COINALYZE_API_KEY={FAKE_CA}\n".encode())
    return KeyFiles(upbit=up, coinalyze=ca)


def _liq_answer(req: httpx.Request, points: dict[int, float]) -> httpx.Response:
    lo, hi = int(req.url.params["from"]), int(req.url.params["to"])
    history = [{"t": t, "l": v, "s": 0.0} for t, v in sorted(points.items()) if lo <= t <= hi]
    return ok([{"symbol": req.url.params["symbols"], "history": history}])


def _ext_handler(points: dict[int, float], failing: str | None = None) -> Handler:
    def h(req: httpx.Request) -> httpx.Response:
        host = req.url.host
        if failing is not None and failing in (host, req.url.path):
            return httpx.Response(400, text="bad request")
        if host == "api.bithumb.com":
            return ok(BITHUMB_OK)
        if req.url.path == "/v1/status/wallet":
            return ok(WALLET_OK)
        if host == "www.deribit.com":
            return ok(RV_OK)
        if host == "api.coinalyze.net":
            return _liq_answer(req, points)
        return ok([])

    return h


def test_ext_runs_the_wallets_hourly_deribit_daily_and_coinalyze_1m_and_5m_in_separate_runs() -> None:
    assert ext_due(DAY0_NS, {}) == ["bithumb-wallet", "upbit-wallet", "deribit-rv", "coinalyze-1m"]
    done = {"deribit-rv": DAY0_NS, "coinalyze-1m": DAY0_NS}
    assert ext_due(DAY0_NS + HOUR_NS, done) == ["bithumb-wallet", "upbit-wallet", "coinalyze-5m"]
    done["coinalyze-5m"] = DAY0_NS + HOUR_NS
    assert ext_due(DAY0_NS + 2 * HOUR_NS, done) == ["bithumb-wallet", "upbit-wallet"]
    assert ext_due(DAY0_NS + 6 * HOUR_NS - 9 * 60 * 10**9, done)[-1] == "coinalyze-1m"  # every sixth hourly run
    next_day = ext_due(DAY0_NS + 24 * HOUR_NS + 60 * 10**9, {**done, "coinalyze-1m": DAY0_NS + 23 * HOUR_NS})
    assert next_day == ["bithumb-wallet", "upbit-wallet", "deribit-rv", "coinalyze-5m"]


def test_ext_writes_every_sub_job_without_any_binance_call(tmp_path: Path) -> None:
    clock = FakeClock(DAY0_NS + 22 * 60 * 10**9)
    points = {DAY0_NS // 10**9 - 600: 1000.0}
    f, seen = make(tmp_path, _ext_handler(points), clock)
    assert run_once(tmp_path, "ext", f, _keys(tmp_path)) == EXIT_OK
    assert {r.url.host for r in seen} == {"api.bithumb.com", "api.upbit.com", "www.deribit.com", "api.coinalyze.net"}
    assert f.guard.minute_weight(_minute(f)) == 0
    [wallet] = _parts(tmp_path, "upbit.wallet_status")
    assert wallet["payload"] == WALLET_OK
    wallet_req = next(r for r in seen if r.url.path == "/v1/status/wallet")
    assert wallet_req.headers["authorization"].startswith("Bearer ey")
    currencies = sorted(str(_obj(rec["payload"])["currency"]) for rec in _parts(tmp_path, "deribit.realized_vol_1h"))
    assert currencies == ["BTC", "ETH"]
    liq = _parts(tmp_path, "coinalyze.liquidations_1m")
    assert len(liq) == len(COINALYZE_SYMBOLS) == 18
    calls = [r for r in seen if r.url.host == "api.coinalyze.net"]
    assert all(r.headers["api_key"] == FAKE_CA and FAKE_CA not in str(r.url) for r in calls)
    assert clock.sleeps.count(3.0) == 18  # one call per 3 s: half of Coinalyze's 40 per minute
    assert _parts(tmp_path, "coinalyze.liquidations_5m") == []  # never in the same run as 1m


def test_ext_sub_jobs_are_isolated_from_each_other(tmp_path: Path) -> None:
    f, seen = make(tmp_path, _ext_handler({}, failing="www.deribit.com"), FakeClock(DAY0_NS))
    assert run_once(tmp_path, "ext", f, _keys(tmp_path)) == EXIT_FAILED  # the failure is reported...
    assert _parts(tmp_path, "bithumb.wallet_status") and _parts(tmp_path, "upbit.wallet_status")  # ...others ran
    assert any(r.url.host == "api.coinalyze.net" for r in seen)
    st = store.load_state(tmp_path, EXT_STATE)
    assert st is not None and "deribit-rv" not in st and "upbit-wallet" in st  # only what succeeded counts done


def test_a_missing_key_skips_that_sub_job_only_and_exits_ok(tmp_path: Path) -> None:
    f, seen = make(tmp_path, _ext_handler({}), FakeClock(DAY0_NS))
    keys = _keys(tmp_path, upbit=False, coinalyze=False)
    assert run_once(tmp_path, "ext", f, keys) == EXIT_OK
    assert {r.url.host for r in seen} == {"api.bithumb.com", "www.deribit.com"}
    st = store.load_state(tmp_path, EXT_STATE)
    assert st is not None and "upbit-wallet" not in st and "coinalyze-1m" not in st  # still due next run
    assert run_once(tmp_path, "upbit-wallet", f, keys) == EXIT_OK  # alone too: a skip, not a failure
    assert run_once(tmp_path, "coinalyze-5m", f, keys) == EXIT_OK
    assert {r.url.host for r in seen} == {"api.bithumb.com", "www.deribit.com"}  # still no keyed call sent


def test_an_upbit_418_inside_ext_stops_d0(tmp_path: Path) -> None:
    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(418) if req.url.path == "/v1/status/wallet" else _ext_handler({})(req)

    f, _ = make(tmp_path, h, FakeClock(DAY0_NS))
    assert run_once(tmp_path, "ext", f, _keys(tmp_path)) == EXIT_STOPPED


def test_coinalyze_cursors_are_per_series_move_after_the_write_and_overlaps_write_no_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock(DAY0_NS)
    t0 = DAY0_NS // 10**9
    points = {t0 - 3_600: 1.0, t0 - 1_800: 2.0, t0 - 300: 3.0}
    f, seen = make(tmp_path, _ext_handler(points), clock)
    keys = _keys(tmp_path)
    assert run_once(tmp_path, "coinalyze-1m", f, keys) == EXIT_OK
    btc = coinalyze_cursor_key("coinalyze-1m", "BTCUSDT_PERP.A")
    assert store.load_state(tmp_path, btc) == {"newest_s": t0 - 300}
    assert store.load_state(tmp_path, coinalyze_cursor_key("coinalyze-5m", "BTCUSDT_PERP.A")) is None
    points[t0 + 60] = 4.0
    clock.t += 10 * 60 * 10**9
    seen.clear()
    assert run_once(tmp_path, "coinalyze-1m", f, keys) == EXIT_OK
    first = next(r for r in seen if r.url.params["symbols"] == "BTCUSDT_PERP.A")
    assert int(first.url.params["from"]) == t0 - 300 + 1  # continues after the cursor
    ts: list[store.Json] = []
    for rec in _parts(tmp_path, "coinalyze.liquidations_1m"):
        payload = _obj(rec["payload"])
        history = payload["history"]
        if payload["symbol"] == "BTCUSDT_PERP.A" and isinstance(history, list):
            ts.extend(_obj(p)["t"] for p in history)
    assert ts == [t0 - 3_600, t0 - 1_800, t0 - 300, t0 + 60]  # in order, no duplicate

    def broken_write(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    points[t0 + 900] = 5.0
    clock.t += 30 * 60 * 10**9
    monkeypatch.setattr(store, "write_part", broken_write)
    assert run_once(tmp_path, "coinalyze-1m", f, keys) == EXIT_FAILED
    assert store.load_state(tmp_path, btc) == {"newest_s": t0 + 60}  # the cursor did not move past unwritten rows


def test_the_d0_coinalyze_symbols_match_the_external_source() -> None:
    from quant_research.bulk.external import COINALYZE_BASES as EXTERNAL_BASES
    from quant_research.bulk.external import COINALYZE_EXCHANGES, coinalyze_symbol

    expected = tuple(coinalyze_symbol(b, c) for b in EXTERNAL_BASES for c in COINALYZE_EXCHANGES)
    assert expected == COINALYZE_SYMBOLS
    assert COINALYZE_PACE_S >= 60 / 20  # 20 calls / minute at most


def test_coinalyze_points_keep_the_symbol_after_the_cursor_and_reject_other_shapes() -> None:
    body: store.Json = [
        {"symbol": "BTCUSDT.6", "history": [{"t": 60, "l": 1}, {"t": 120, "l": 2}, {"t": 120, "l": 3}]},
        {"symbol": "ETHUSDT.6", "history": [{"t": 60, "l": 9}]},
    ]
    assert coinalyze_points(body, "BTCUSDT.6", after_s=60, to_s=179) == [{"t": 120, "l": 3}]
    assert coinalyze_points(body, "BTCUSDT.6", after_s=None, to_s=60) == [{"t": 60, "l": 1}]
    bads: list[store.Json] = [
        {"x": 1},
        [{"symbol": "BTCUSDT.6", "history": "x"}],
        [{"symbol": "BTCUSDT.6", "history": [{}]}],
    ]
    for bad in bads:
        with pytest.raises(ValueError, match="coinalyze"):
            coinalyze_points(bad, "BTCUSDT.6", after_s=None, to_s=10)


# --- review of step 6 (data expansion 2) ------------------------------------------------------------------------


def test_a_failing_coinalyze_1m_does_not_starve_5m() -> None:
    """Review (medium): 1m only counted successes, so while it kept failing it was due every hour and 5m (never in
    the same run) never ran. The 1m rhythm now follows its last attempt; done still means success."""
    state: dict[str, int] = {"deribit-rv": DAY0_NS}
    for hour in range(1, 7):
        now = DAY0_NS + hour * HOUR_NS
        due = ext_due(now, state)
        if "coinalyze-1m" in due:
            state[ext_tried_key("coinalyze-1m")] = now  # tried and failed: no success recorded
        if "coinalyze-5m" in due:
            state["coinalyze-5m"] = now
    assert "coinalyze-5m" in state  # 5m ran on the day 1m kept failing
    assert "coinalyze-1m" not in state  # 1m never counted done
    assert ext_due(DAY0_NS + 7 * HOUR_NS, state)[-1] == "coinalyze-1m"  # and is tried again six hours later


def test_ext_and_a_sub_job_run_alone_share_the_sub_jobs_lock(tmp_path: Path) -> None:
    """Review (medium): ext held only `ext.lock`, so `--once coinalyze-1m` beside it read the same cursors, wrote
    the same rows twice and doubled the calls on the key. ext now takes each sub-job's own lock and skips a held one."""
    f, seen = make(tmp_path, _ext_handler({}), FakeClock(DAY0_NS))
    with store.job_lock(tmp_path, "coinalyze-1m", now_ns=f.clock.now_ns(), stale_after_s=STALE_LOCK_S["coinalyze-1m"]):
        assert run_once(tmp_path, "ext", f, _keys(tmp_path)) == EXIT_OK
    assert not any(r.url.host == "api.coinalyze.net" for r in seen)  # the held sub-job was skipped...
    assert _parts(tmp_path, "upbit.wallet_status")  # ...the others ran
    st = store.load_state(tmp_path, EXT_STATE)
    assert st is not None and "coinalyze-1m" not in st


def test_a_corrupt_ext_schedule_does_not_stop_the_bundle(tmp_path: Path) -> None:
    """Review (low): an unreadable ext-schedule.json raised before any sub-job, so every hour collected nothing."""
    state = store.state_path(tmp_path, EXT_STATE)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_bytes(b"{not json")
    f, _ = make(tmp_path, _ext_handler({}), FakeClock(DAY0_NS))
    assert run_once(tmp_path, "ext", f, _keys(tmp_path)) == EXIT_OK
    assert _parts(tmp_path, "bithumb.wallet_status") and _parts(tmp_path, "upbit.wallet_status")


@pytest.mark.parametrize("endpoint", ["premium_index_all", "upbit_wallet_status"])
def test_an_undecodable_response_is_a_failed_call_not_a_crash(tmp_path: Path, endpoint: str) -> None:
    """Review (low): httpx DecodingError / TooManyRedirects are not TransportErrors and escaped every handler."""

    def h(req: httpx.Request) -> httpx.Response:
        raise httpx.DecodingError(f"broken gzip with Bearer {FAKE_JWT}", request=req)

    f, _ = make(tmp_path, h)
    headers = {"Authorization": f"Bearer {FAKE_JWT}"} if endpoint == "upbit_wallet_status" else None
    with pytest.raises(CallFailedError) as caught:
        f.get(endpoint, headers=headers)
    assert FAKE_JWT not in str(caught.value)


def test_coinalyze_asks_only_closed_intervals_and_stops_at_its_run_budget(tmp_path: Path) -> None:
    clock = FakeClock(DAY0_NS + 90 * 10**9)  # 00:01:30: the 00:01 minute is still forming
    budget_s = int(jobs_module.COINALYZE_RUN_BUDGET_S)

    def h(req: httpx.Request) -> httpx.Response:
        clock.t += 60 * 10**9  # each call takes a minute: the budget ends the run early
        return _ext_handler({})(req)

    f, seen = make(tmp_path, h, clock)
    assert run_once(tmp_path, "coinalyze-1m", f, _keys(tmp_path)) == EXIT_OK
    assert {int(r.url.params["to"]) for r in seen} == {DAY0_NS // 10**9 + 60 - 1}  # the last closed minute
    assert 1 < len(seen) <= budget_s // 60 + 1 < len(COINALYZE_SYMBOLS)


def test_a_coinalyze_cooldown_inside_ext_is_a_skip_and_the_others_run(tmp_path: Path) -> None:
    def h(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.coinalyze.net":
            return httpx.Response(429, headers={"Retry-After": "600"})
        return _ext_handler({})(req)

    f, _ = make(tmp_path, h, FakeClock(DAY0_NS))
    assert run_once(tmp_path, "ext", f, _keys(tmp_path)) == EXIT_OK
    assert f.guard.cooldown_until_ns("coinalyze") > 0
    assert _parts(tmp_path, "deribit.realized_vol_1h") and _parts(tmp_path, "upbit.wallet_status")
    st = store.load_state(tmp_path, EXT_STATE)
    assert st is not None and "coinalyze-1m" not in st and st[ext_tried_key("coinalyze-1m")] is not None


# --- fundfix 8-b: D0 collection gaps in the collectors' gap format (catalog `gap`, like T0) -------------------


def _gap_lines(root: Path, job: str) -> list[dict[str, object]]:
    path = root / "_gaps" / f"d0-{job}.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def _premium_ok(clock: FakeClock) -> Handler:
    def h(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fapi/v1/time":
            return server_time(clock)(req)
        return ok([{"symbol": "BTCUSDT", "time": clock.t // 1_000_000}])

    return h


def test_a_slot_skipped_by_the_job_lock_is_recorded_as_a_gap(tmp_path: Path) -> None:
    clock = FakeClock()
    f, _ = make(tmp_path, lambda r: ok([]), clock)
    with store.job_lock(tmp_path, "1m", now_ns=clock.t, stale_after_s=120):
        assert run_once(tmp_path, "1m", f) == EXIT_LOCKED
    [gap] = _gap_lines(tmp_path, "1m")
    assert set(gap) == {"source", "start_ns", "end_ns", "cause"}  # the T0 `Gap` fields (capture.recovery)
    assert gap["source"] == "d0.1m" and str(gap["cause"]).startswith("unknown:")
    start, end = gap["start_ns"], gap["end_ns"]
    assert isinstance(start, int) and isinstance(end, int) and end - start == 60 * 10**9


def test_a_failed_run_is_recorded_as_a_gap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock()
    f, _ = make(tmp_path, _premium_ok(clock), clock)

    def broken_write(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "write_part", broken_write)
    assert run_once(tmp_path, "1m", f) == EXIT_FAILED
    [gap] = _gap_lines(tmp_path, "1m")
    assert gap["source"] == "d0.1m" and "OSError" in str(gap["cause"])


def test_a_run_failing_before_the_lock_is_noted_as_an_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review finding: a failure before the job lock (stop check, lock folder) recorded its slot but left
    last-run behind, so the next good run recorded the same slots again as 'missed slots' (overlapping gaps)."""
    clock = FakeClock()
    store.save_state(tmp_path, "last-run-1m", {"at_ns": clock.t - 60 * 10**9})
    real_lock = store.job_lock

    def broken_lock(*_a: object, **_k: object) -> object:
        raise store.StoreError("lock folder unreadable")

    monkeypatch.setattr(store, "job_lock", broken_lock)
    for _ in range(3):
        f, _ = make(tmp_path, _premium_ok(clock), clock)
        assert run_once(tmp_path, "1m", f) == EXIT_FAILED
        clock.t += 60 * 10**9
    monkeypatch.setattr(store, "job_lock", real_lock)
    f, _ = make(tmp_path, _premium_ok(clock), clock)
    assert run_once(tmp_path, "1m", f) == EXIT_OK
    causes = [str(g["cause"]) for g in _gap_lines(tmp_path, "1m")]
    assert len(causes) == 3 and all("run failed (StoreError)" in c for c in causes)  # no 'missed slots' line


@pytest.mark.parametrize("failure", ["store", "stop"])
def test_an_offline_span_is_recorded_when_the_first_run_after_it_fails_before_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Re-review finding: a reboot, then a first tick that fails before the lock (lock folder, a 418 stop state).
    The offline span must still be recorded once as 'missed slots', next to the failed slot, without overlap."""
    clock = FakeClock()
    last = clock.t - 8 * 3600 * 10**9
    store.save_state(tmp_path, "last-run-1m", {"at_ns": last})
    f, _ = make(tmp_path, _premium_ok(clock), clock)
    if failure == "store":

        def broken_lock(*_a: object, **_k: object) -> object:
            raise store.StoreError("lock folder unreadable")

        monkeypatch.setattr(store, "job_lock", broken_lock)
        assert run_once(tmp_path, "1m", f) == EXIT_FAILED
    else:
        store.save_state(tmp_path, STOP_STATE, {"reason": "418", "at_ns": clock.t})
        assert run_once(tmp_path, "1m", f) == EXIT_STOPPED
    gaps = _gap_lines(tmp_path, "1m")
    missed = [g for g in gaps if str(g["cause"]).startswith("unknown:missed")]
    assert len(gaps) == 2 and len(missed) == 1
    assert missed[0]["start_ns"] == last + 60 * 10**9 and missed[0]["end_ns"] == clock.t


def test_slots_missed_since_the_last_run_are_recorded_once(tmp_path: Path) -> None:
    """A reboot or a stopped scheduler: the time between the slot after the last good run and this run."""
    clock = FakeClock()
    last = clock.t - 10 * 60 * 10**9
    store.save_state(tmp_path, "last-run-1m", {"at_ns": last})
    f, _ = make(tmp_path, _premium_ok(clock), clock)
    assert run_once(tmp_path, "1m", f) == EXIT_OK
    [gap] = _gap_lines(tmp_path, "1m")
    assert gap["start_ns"] == last + 60 * 10**9 and str(gap["cause"]).startswith("unknown:missed")
    assert isinstance(gap["end_ns"], int) and gap["end_ns"] > last + 9 * 60 * 10**9
    clock.t += 60 * 10**9  # the next slot on time: no new gap
    assert run_once(tmp_path, "1m", f) == EXIT_OK
    assert len(_gap_lines(tmp_path, "1m")) == 1


@pytest.mark.parametrize("jitter_ms", [-900, 0, 900])
def test_exactly_one_missed_slot_is_recorded_whatever_the_start_jitter(tmp_path: Path, jitter_ms: int) -> None:
    """Review finding: one missed slot puts this run about two periods after the last attempt, a few hundred ms
    either side; the threshold must not depend on that jitter."""
    clock = FakeClock()
    last = clock.t - 2 * 60 * 10**9 - jitter_ms * 10**6
    store.save_state(tmp_path, "last-run-1m", {"at_ns": last})
    f, _ = make(tmp_path, _premium_ok(clock), clock)
    assert run_once(tmp_path, "1m", f) == EXIT_OK
    [gap] = _gap_lines(tmp_path, "1m")
    assert gap["start_ns"] == last + 60 * 10**9


def test_a_late_start_inside_its_own_slot_records_no_gap(tmp_path: Path) -> None:
    clock = FakeClock()
    store.save_state(tmp_path, "last-run-1m", {"at_ns": clock.t - 85 * 10**9})  # 1.4 periods: late, not missed
    f, _ = make(tmp_path, _premium_ok(clock), clock)
    assert run_once(tmp_path, "1m", f) == EXIT_OK
    assert _gap_lines(tmp_path, "1m") == []


def test_a_slot_lost_to_a_418_stop_is_recorded_with_that_cause(tmp_path: Path) -> None:
    """Re-review: a stopped or cooled-down slot is recorded with its own cause, not later as 'missed slots'."""
    clock = FakeClock()
    stopped = [True]
    ok_1m = _premium_ok(clock)
    f, _ = make(tmp_path, lambda r: httpx.Response(418) if stopped[0] else ok_1m(r), clock)
    assert run_once(tmp_path, "1m", f) == EXIT_STOPPED  # the 418 itself
    for _ in range(3):  # the scheduler keeps starting the job while the stop state is set
        clock.t += 60 * 10**9
        assert run_once(tmp_path, "1m", f) == EXIT_STOPPED
    store.clear_state(tmp_path, STOP_STATE)  # the user clears the stop
    stopped[0] = False
    clock.t += 60 * 10**9
    fresh, _ = make(tmp_path, ok_1m, clock)  # each scheduled run is a new process with a new fetcher
    assert run_once(tmp_path, "1m", fresh) == EXIT_OK
    causes = [str(g["cause"]) for g in _gap_lines(tmp_path, "1m")]
    assert len(causes) == 4 and all(c.startswith("unknown:stopped") for c in causes)  # no 'missed slots' line


def test_a_slot_skipped_by_a_venue_cooldown_is_recorded_and_noted_as_an_attempt(tmp_path: Path) -> None:
    clock = FakeClock()
    answers = [httpx.Response(429, headers={"Retry-After": "600"})]
    f, _ = make(tmp_path, lambda r: answers.pop(0) if answers else ok([]), clock)
    run_once(tmp_path, "1m", f)  # the 429: the cooldown starts
    for _ in range(3):  # the scheduler runs every slot inside the cooldown
        clock.t += 60 * 10**9
        assert run_once(tmp_path, "1m", f) == EXIT_OK
    causes = [str(g["cause"]) for g in _gap_lines(tmp_path, "1m")]
    assert sum(c.startswith("unknown:cycle skipped") for c in causes) == 4  # the 429 slot and the three after it
    assert not any(c.startswith("unknown:missed") for c in causes)


def test_a_run_on_time_records_no_gap(tmp_path: Path) -> None:
    clock = FakeClock()
    store.save_state(tmp_path, "last-run-1m", {"at_ns": clock.t - 60 * 10**9})
    f, _ = make(tmp_path, _premium_ok(clock), clock)
    assert run_once(tmp_path, "1m", f) == EXIT_OK
    assert _gap_lines(tmp_path, "1m") == []
