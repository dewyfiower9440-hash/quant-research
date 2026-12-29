"""tradepath3a: the D0 jobs binance-mark-klines-1m and binance-funding-settled (fake transport and clock, no
network). Mark bars are fetched like the traded ones (same cursor rules, own minutes); settlements per symbol
after its cursor."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from quant_research.d0 import budget, store
from quant_research.d0 import jobs as jobs_module
from quant_research.d0.cli import JOB_PERIOD_S, due_jobs
from quant_research.d0.jobs import (
    FUNDING_SOURCE,
    KLINE_SOURCE,
    MARK_SOURCE,
    Run,
    funding_rows,
    job_binance_funding_settled,
    job_binance_mark_klines_1m,
    kline_key,
)
from quant_research.d0.net import Fetcher, Guard

from .test_klines import MIN_MS, FakeClock, at, bar, records

HOUR_MS = 3_600_000


class FakeFutures:
    """Serves /fapi/v1/time, /fapi/v1/markPriceKlines (every minute has a bar) and /fapi/v1/fundingRate (a
    settlement every 8 hours per symbol, some a millisecond late, as the exchange's)."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.mark_calls: list[tuple[str, int, int, int, int]] = []
        self.funding_calls: list[tuple[str, int, int, int]] = []  # symbol, startTime, limit, clock ns
        self.funding_status: dict[int, int] = {}
        self.funding_all_status: int | None = None
        self.funding_fail_first = 0  # every symbol answers 503 this many times before it answers
        self.funding_failed: dict[str, int] = {}
        self.funding_body: dict[int, object] = {}  # the n-th funding call answers with this body

    def __call__(self, req: httpx.Request) -> httpx.Response:
        now_ms = self.clock.t // 1_000_000
        q = req.url.params
        if req.url.path == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": now_ms}, headers={"X-MBX-USED-WEIGHT-1M": "100"})
        if req.url.path == "/fapi/v1/markPriceKlines":
            assert q["interval"] == "1m"
            symbol, start, end, limit = q["symbol"], int(q["startTime"]), int(q["endTime"]), int(q["limit"])
            self.mark_calls.append((symbol, start, end, limit, self.clock.t))
            first = -(-start // MIN_MS) * MIN_MS
            opens = list(range(first, min(end, now_ms) + 1, MIN_MS))
            return httpx.Response(200, json=[bar(t) for t in opens[-limit:]], headers={"X-MBX-USED-WEIGHT-1M": "100"})
        assert req.url.path == "/fapi/v1/fundingRate"
        symbol, start, limit = q["symbol"], int(q["startTime"]), int(q["limit"])
        n = len(self.funding_calls)
        self.funding_calls.append((symbol, start, limit, self.clock.t))
        status = self.funding_status.get(n, self.funding_all_status)
        if self.funding_failed.get(symbol, 0) < self.funding_fail_first:
            self.funding_failed[symbol] = self.funding_failed.get(symbol, 0) + 1
            status = 503
        if status is not None:
            return httpx.Response(status, json={"code": -1, "msg": "x"})  # no weight header: an IP-limit endpoint
        if n in self.funding_body:
            return httpx.Response(200, json=self.funding_body[n])
        first = -(-start // (8 * HOUR_MS)) * 8 * HOUR_MS
        rows = [
            settlement(symbol, t + (1 if (t // HOUR_MS) % 16 else 0)) for t in range(first, now_ms + 1, 8 * HOUR_MS)
        ]
        return httpx.Response(200, json=[r for r in rows if int(str(r["fundingTime"])) >= start][:limit])


def settlement(symbol: str, t_ms: int) -> dict[str, store.Json]:
    return {
        "symbol": symbol,
        "fundingTime": t_ms,
        "fundingRate": "0.00010000",
        "markPrice": "100.50000000",
        "rateType": "Regular",
    }


def setup(tmp_path: Path, t_ns: int, symbols: list[str] | None):
    root = tmp_path / "d0"
    root.mkdir()
    if symbols is not None:
        (tmp_path / "run").mkdir()
        (tmp_path / "run" / "universe-symbols.json").write_text(json.dumps({"symbols": symbols}), encoding="utf-8")
    clock = FakeClock(t_ns)
    server = FakeFutures(clock)
    client = httpx.Client(transport=httpx.MockTransport(server))
    fetcher = Fetcher(client=client, guard=Guard(root, clock), clock=clock, jitter=lambda: 0.0)
    return root, clock, server, fetcher


def mark(root: Path, fetcher: Fetcher) -> int:
    return job_binance_mark_klines_1m(Run(root=root, fetcher=fetcher, job="binance-mark-klines-1m"))


def funding(root: Path, fetcher: Fetcher) -> int:
    return job_binance_funding_settled(Run(root=root, fetcher=fetcher, job="binance-funding-settled"))


def mark_opens(root: Path, symbol: str) -> list[int]:
    out: list[int] = []
    for rec in records(root, MARK_SOURCE):
        payload = rec["payload"]
        assert isinstance(payload, dict)
        if payload["symbol"] == symbol:
            rows = payload["rows"]
            assert isinstance(rows, list)
            out.extend(int(str(r[0])) for r in rows if isinstance(r, list))
    return out


def funding_times(root: Path, symbol: str) -> list[int]:
    out: list[int] = []
    for rec in records(root, FUNDING_SOURCE):
        payload = rec["payload"]
        assert isinstance(payload, dict)
        if payload["symbol"] == symbol:
            rows = payload["rows"]
            assert isinstance(rows, list)
            out.extend(int(str(r["fundingTime"])) for r in rows if isinstance(r, dict))
    return out


# --- budget and schedule --------------------------------------------------------------------------------


def test_every_minute_of_the_hour_fits_the_d0_cap_with_all_four_shares() -> None:
    for name in ("mark_klines_recent", "funding_rate"):
        assert budget.reserved_weight(name) == 1
    assert budget.reserved_weight("mark_klines_page") == 2
    kinds: tuple[budget.KlineKind, ...] = ("forward", "backfill", "mark", "funding")
    for minute in range(60):
        other = 11  # 1m, every minute
        other += 97 if minute in (7, 8) else 0
        other += 61 if minute in (37, 38) else 0
        other += 42 if minute in (17, 18) else 0
        other += 1 if minute % 5 == 0 else 0
        shares = [budget.kline_share(kind, minute) for kind in kinds]
        assert other + sum(shares) <= budget.D0_WEIGHT_CAP_1M, (minute, shares)
        assert sum(1 for s in shares if s) <= 1, (minute, shares)  # the jobs never share a minute
    assert [m for m in range(60) if budget.kline_share("mark", m)] == [5, 6, 9, 10]
    assert [m for m in range(60) if budget.kline_share("funding", m)] == [11, 12, 13]
    assert [m for m in range(60) if budget.kline_share("forward", m)] == [1, 2, 3, 4]  # unchanged
    # 100 symbols an hour fit each job's minutes (the clock call included), the mark job with room to catch up
    assert sum(budget.kline_share("mark", m) for m in range(60)) >= 1 + 100 + 50
    assert sum(budget.kline_share("funding", m) for m in range(60)) >= 1 + 100


def test_the_two_jobs_run_by_their_timers_only_and_a_missed_hour_is_a_gap() -> None:
    for t in range(at(3, 0, 0) // 10**9, at(4, 0, 0) // 10**9, 7):
        assert not {"binance-mark-klines-1m", "binance-funding-settled"} & set(due_jobs(t))
    assert JOB_PERIOD_S["binance-mark-klines-1m"] == 3_600 and JOB_PERIOD_S["binance-funding-settled"] == 3_600


# --- mark klines ----------------------------------------------------------------------------------------


def test_the_first_mark_run_stores_the_last_two_hours_and_the_next_run_the_next_hour(tmp_path: Path) -> None:
    root, clock, server, f = setup(tmp_path, at(3, 5, 20), ["BTCUSDT", "ETHUSDT"])
    assert mark(root, f) == 2
    newest = at(3, 4, 0) // 10**6  # the bar that opened at 03:04 closed at 03:05
    assert mark_opens(root, "BTCUSDT") == list(range(newest - 119 * MIN_MS, newest + 1, MIN_MS))
    assert [(s, lim) for s, _, _, lim, _ in server.mark_calls] == [("BTCUSDT", 499), ("ETHUSDT", 499)]
    assert store.load_state(root, kline_key("mark", "BTCUSDT")) == {
        "newest_ms": newest,
        "first_ms": newest - 119 * MIN_MS,
    }
    # the traded klines' cursors and source are another job's: untouched
    assert store.load_state(root, kline_key("fwd", "BTCUSDT")) is None and records(root, KLINE_SOURCE) == []

    clock.t = at(4, 5, 20)
    assert mark(root, f) == 2
    assert mark_opens(root, "ETHUSDT") == list(range(newest - 119 * MIN_MS, newest + 60 * MIN_MS + 1, MIN_MS))
    assert [lim for _, _, _, lim, _ in server.mark_calls[2:]] == [60, 60]  # one weight-1 call per symbol


def test_the_mark_job_spends_only_its_share_in_its_own_minutes(tmp_path: Path) -> None:
    symbols = [f"S{i}USDT" for i in range(120)]
    root, _clock, server, f = setup(tmp_path, at(3, 5, 20), symbols)
    for s in symbols:  # every symbol one bar behind: 120 weight-1 calls
        store.save_state(root, kline_key("mark", s), {"newest_ms": at(3, 3, 0) // 10**6})
    assert mark(root, f) == 120
    per_minute: dict[int, int] = {}
    for *_, t_ns in server.mark_calls:
        minute = t_ns // (60 * 10**9) % 60
        per_minute[minute] = per_minute.get(minute, 0) + 1
    assert set(per_minute) <= {5, 6, 9, 10} and max(per_minute.values()) <= 50
    assert 7 not in per_minute and 8 not in per_minute  # the 1h job's minutes are waited out


def test_without_the_symbols_file_neither_job_asks_anything(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 5, 20), None)
    assert mark(root, f) == 0 and funding(root, f) == 0
    assert server.mark_calls == [] and server.funding_calls == []


# --- funding settlements --------------------------------------------------------------------------------


def test_funding_rows_keeps_this_symbols_settlements_after_the_cursor_once() -> None:
    rows: list[store.Json] = [
        settlement("BTCUSDT", 2_000),
        settlement("BTCUSDT", 1_000),
        settlement("BTCUSDT", 2_000),  # the same settlement again
        settlement("ETHUSDT", 3_000),  # another symbol's
        {"symbol": "BTCUSDT", "fundingTime": "x", "fundingRate": "0.1"},
        {"symbol": "BTCUSDT", "fundingTime": 4_000},  # no rate
        "junk",
    ]
    kept = funding_rows(rows, symbol="BTCUSDT", after_ms=1_000)
    assert [r["fundingTime"] for r in kept] == [2_000]
    with pytest.raises(ValueError, match="not a list"):
        funding_rows({"code": -1}, symbol="BTCUSDT", after_ms=0)


def test_the_first_funding_run_stores_the_last_day_and_the_next_only_what_is_new(tmp_path: Path) -> None:
    root, clock, server, f = setup(tmp_path, at(9, 11, 20, day=2), ["BTCUSDT", "ETHUSDT"])
    assert funding(root, f) == 2
    day_ms = at(0, 0, 0, day=2) // 10**6
    # the settlements of the last 24 hours: 16:00 the day before, 00:00 and 08:00 (one of them a millisecond late)
    got = funding_times(root, "BTCUSDT")
    assert [t // HOUR_MS * HOUR_MS for t in got] == [day_ms - 8 * HOUR_MS, day_ms, day_ms + 8 * HOUR_MS]
    assert any(t % HOUR_MS == 1 for t in got)  # stored as the exchange gave it
    assert [(s, lim) for s, _, lim, _ in server.funding_calls] == [("BTCUSDT", 100), ("ETHUSDT", 100)]
    assert store.load_state(root, kline_key("fund", "BTCUSDT")) == {"newest_ms": got[-1]}
    rec = records(root, FUNDING_SOURCE)[0]
    payload = rec["payload"]
    assert isinstance(payload, dict) and isinstance(payload["rows"], list)
    assert payload["rows"][0] == settlement("BTCUSDT", got[0]) and rec["exchange_ts_ms"] == got[-1]

    clock.t = at(10, 11, 20, day=2)  # an hour later: nothing new, nothing written, the cursor stays
    assert funding(root, f) == 2
    assert funding_times(root, "BTCUSDT") == got
    assert server.funding_calls[2][1] == got[-1] + 1  # asked from just after the cursor
    clock.t = at(16, 11, 20, day=2)
    assert funding(root, f) == 2
    later = funding_times(root, "BTCUSDT")
    assert later[:3] == got and [t // HOUR_MS * HOUR_MS for t in later[3:]] == [day_ms + 16 * HOUR_MS]


def test_a_refused_symbol_and_a_malformed_answer_leave_the_others_and_the_cursor(tmp_path: Path) -> None:
    root, _clock, server, f = setup(tmp_path, at(9, 11, 20, day=2), ["AUSDT", "BUSDT", "CUSDT"])
    server.funding_status = {0: 400}  # a delisted member: the exchange's answer about this symbol only
    server.funding_body = {1: {"code": -1}}  # not a list
    assert funding(root, f) == 3
    assert funding_times(root, "AUSDT") == [] and funding_times(root, "BUSDT") == []
    assert len(funding_times(root, "CUSDT")) == 3
    assert store.load_state(root, kline_key("fund", "AUSDT")) is None


def test_an_outage_ends_the_funding_run_after_three_failed_calls_in_a_row(tmp_path: Path) -> None:
    root, _clock, server, f = setup(tmp_path, at(9, 11, 20, day=2), [f"S{i}USDT" for i in range(10)])
    server.funding_all_status = 503
    assert funding(root, f) == 3
    assert records(root, FUNDING_SOURCE) == []


def test_the_funding_job_spends_only_its_share_in_its_own_minutes(tmp_path: Path) -> None:
    root, _clock, server, f = setup(tmp_path, at(9, 11, 20, day=2), [f"S{i}USDT" for i in range(120)])
    assert funding(root, f) == 120
    per_minute: dict[int, int] = {}
    for *_, t_ns in server.funding_calls:
        minute = t_ns // (60 * 10**9) % 60
        per_minute[minute] = per_minute.get(minute, 0) + 1
    assert set(per_minute) <= {11, 12, 13} and max(per_minute.values()) <= 50


# --- review follow-ups (tradepath3a step 2) -------------------------------------------------------------


def test_funding_rows_drops_a_settlement_dated_after_now() -> None:
    rows: list[store.Json] = [settlement("BTCUSDT", 2_000), settlement("BTCUSDT", 9_000)]
    kept = funding_rows(rows, symbol="BTCUSDT", after_ms=1_000, until_ms=5_000)
    assert [r["fundingTime"] for r in kept] == [2_000]


def test_a_settlement_dated_in_the_future_never_moves_the_cursor_past_now(tmp_path: Path) -> None:
    root, clock, server, f = setup(tmp_path, at(9, 11, 20, day=2), ["BTCUSDT"])
    now_ms = clock.t // 10**6
    good = now_ms - HOUR_MS
    server.funding_body = {0: [settlement("BTCUSDT", good), settlement("BTCUSDT", now_ms + 30 * 24 * HOUR_MS)]}
    assert funding(root, f) == 1
    assert funding_times(root, "BTCUSDT") == [good]
    assert store.load_state(root, kline_key("fund", "BTCUSDT")) == {"newest_ms": good}
    clock.t = at(16, 11, 20, day=2)  # the 16:00 settlement is still taken
    assert funding(root, f) == 1
    assert len(funding_times(root, "BTCUSDT")) == 2


def test_a_full_page_is_continued_by_the_next_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs_module, "FUNDING_LIMIT", 2)
    root, clock, server, f = setup(tmp_path, at(9, 11, 20, day=2), ["BTCUSDT"])
    assert funding(root, f) == 1
    first = funding_times(root, "BTCUSDT")
    assert len(first) == 2 and server.funding_calls[0][2] == 2  # the two oldest of the day's three
    clock.t = at(10, 11, 20, day=2)
    assert funding(root, f) == 1
    later = funding_times(root, "BTCUSDT")
    assert later[:2] == first and len(later) == 3 and later == sorted(set(later))


def test_retried_funding_calls_count_against_the_jobs_share(tmp_path: Path) -> None:
    root, _clock, server, f = setup(tmp_path, at(9, 11, 20, day=2), [f"S{i}USDT" for i in range(40)])
    server.funding_fail_first = 2  # every symbol answers 503 twice, then 200: 120 requests
    assert funding(root, f) == 40
    assert len(server.funding_calls) == 120
    per_minute: dict[int, int] = {}
    for *_, t_ns in server.funding_calls:
        minute = t_ns // (60 * 10**9) % 60
        per_minute[minute] = per_minute.get(minute, 0) + 1
    # the clock call is charged to the first minute; a call is admitted while the share has room for one more,
    # so a minute can end at most two retries over it
    assert set(per_minute) <= {11, 12, 13} and max(per_minute.values()) <= 50 + 2
    assert sum(len(funding_times(root, f"S{i}USDT")) for i in range(40)) == 120
