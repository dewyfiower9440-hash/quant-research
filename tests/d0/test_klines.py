"""tradepath2a: the D0 jobs binance-klines-1m and binance-klines-backfill (fake transport and clock, no network)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from quant_research.d0 import budget, store
from quant_research.d0 import jobs as jobs_module
from quant_research.d0.cli import EXIT_FAILED, EXIT_OK, EXIT_STOPPED, JOB_PERIOD_S, due_jobs, run_once
from quant_research.d0.jobs import (
    KLINE_BACKFILL_SOURCE,
    KLINE_COLUMNS,
    KLINE_SOURCE,
    KlineState,
    Run,
    job_binance_klines_1m,
    job_binance_klines_backfill,
    kline_key,
    kline_rows,
    kline_symbols,
)
from quant_research.d0.net import Fetcher, Guard

MIN_MS = 60_000
MIN_NS = 60 * 10**9


def at(h: int, m: int, s: int, day: int = 1) -> int:
    return int(datetime(2026, 12, day, h, m, s, tzinfo=UTC).timestamp()) * 10**9


class FakeClock:
    def __init__(self, t_ns: int) -> None:
        self.t = t_ns
        self.sleeps: list[float] = []

    def now_ns(self) -> int:
        self.t += 1_000_000  # every read moves 1 ms
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += int(seconds * 1e9)


Has = Callable[[str, int], bool]


class FakeBinance:
    """Serves /fapi/v1/time and /fapi/v1/klines. A bar exists when `has(symbol, open_ms)`; the forming bar is
    served too (the exchange does), and a window longer than `limit` gives its newest `limit` bars."""

    def __init__(self, clock: FakeClock, has: Has | None = None) -> None:
        self.clock = clock
        self.has: Has = has or (lambda _s, _t: True)
        self.kline_calls: list[tuple[str, int, int, int, int]] = []  # symbol, start, end, limit, clock ns
        self.status: dict[int, int] = {}  # the n-th klines call (0-based) answers with this status
        self.all_status: int | None = None  # every klines call answers with this status
        self.used: dict[int, str] = {}  # the n-th klines call reports this X-MBX-USED-WEIGHT-1M

    def __call__(self, req: httpx.Request) -> httpx.Response:
        now_ms = self.clock.t // 1_000_000
        if req.url.path == "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": now_ms}, headers={"X-MBX-USED-WEIGHT-1M": "100"})
        assert req.url.path == "/fapi/v1/klines"
        q = req.url.params
        assert q["interval"] == "1m"
        symbol, start, end, limit = q["symbol"], int(q["startTime"]), int(q["endTime"]), int(q["limit"])
        n = len(self.kline_calls)
        self.kline_calls.append((symbol, start, end, limit, self.clock.t))
        status = self.status.get(n, self.all_status)
        if status is not None:
            return httpx.Response(status, json={"code": -1003, "msg": "x"}, headers={"Retry-After": "30"})
        first = -(-start // MIN_MS) * MIN_MS
        opens = [t for t in range(first, min(end, now_ms) + 1, MIN_MS) if self.has(symbol, t)]
        used = self.used.get(n, "100")
        return httpx.Response(200, json=[bar(t) for t in opens[-limit:]], headers={"X-MBX-USED-WEIGHT-1M": used})


def bar(open_ms: int) -> list[store.Json]:
    return [open_ms, "1.0", "2.0", "0.5", "1.5", "10", open_ms + MIN_MS - 1, "15.5", 3, "4", "6.2", "0"]


def setup(tmp_path: Path, t_ns: int, symbols: list[str] | None, has: Has | None = None):
    root = tmp_path / "d0"
    root.mkdir()
    if symbols is not None:
        (tmp_path / "run").mkdir()
        (tmp_path / "run" / "universe-symbols.json").write_text(json.dumps({"symbols": symbols}), encoding="utf-8")
    clock = FakeClock(t_ns)
    server = FakeBinance(clock, has)
    client = httpx.Client(transport=httpx.MockTransport(server))
    fetcher = Fetcher(client=client, guard=Guard(root, clock), clock=clock, jitter=lambda: 0.0)
    return root, clock, server, fetcher


def records(root: Path, source: str) -> list[dict[str, store.Json]]:
    rows: list[dict[str, store.Json]] = []
    for p in sorted((root / source).rglob("*.jsonl.gz")):
        rows.extend(store.read_records(p))
    return rows


def opens(root: Path, source: str, symbol: str) -> list[int]:
    out: list[int] = []
    for rec in records(root, source):
        payload = rec["payload"]
        assert isinstance(payload, dict)
        if payload["symbol"] == symbol:
            rows = payload["rows"]
            assert isinstance(rows, list)
            out.extend(int(str(r[0])) for r in rows if isinstance(r, list))
    return out


def state(root: Path, kind: KlineState, symbol: str) -> dict[str, store.Json]:
    return store.load_state(root, kline_key(kind, symbol)) or {}


def forward(root: Path, fetcher: Fetcher) -> int:
    return job_binance_klines_1m(Run(root=root, fetcher=fetcher, job="binance-klines-1m"))


def backfill(root: Path, fetcher: Fetcher) -> int:
    return job_binance_klines_backfill(Run(root=root, fetcher=fetcher, job="binance-klines-backfill"))


# --- budget and schedule --------------------------------------------------------------------------------


def test_every_minute_of_the_hour_fits_the_d0_cap_with_the_kline_shares() -> None:
    assert budget.reserved_weight("klines_recent") == 1 and budget.reserved_weight("klines_page") == 2
    for minute in range(60):
        other = 11  # 1m, every minute
        other += 97 if minute in (7, 8) else 0  # 1h at hh:07:15 (a run that spills into hh:08 counted whole)
        other += 61 if minute in (37, 38) else 0  # binance-contract-ls at hh:37:15, the same
        other += 42 if minute in (17, 18) else 0  # 1d at 00:17:15, paced over >= 30 s
        other += 1 if minute % 5 == 0 else 0  # upbit-sec's clock call
        total = other + budget.kline_share("forward", minute) + budget.kline_share("backfill", minute)
        assert total <= budget.D0_WEIGHT_CAP_1M, (minute, total)
    assert [m for m in range(60) if budget.kline_share("forward", m)] == [1, 2, 3, 4]
    assert all(budget.kline_share("backfill", m) == 0 for m in (1, 2, 3, 4, 7, 8))
    # an hourly run of 100 symbols fits the forward minutes with room for a catch-up
    assert sum(budget.kline_share("forward", m) for m in range(60)) >= 1 + 100 + 50


def test_the_kline_jobs_run_by_their_timers_only_and_never_in_the_loop() -> None:
    """`--loop` runs the jobs one after another in one process: a backfill of up to 540 s there would keep the 1m
    slots from running (review, tradepath2a). The timers' own times are pinned in tests/deploy."""
    for t in range(at(3, 0, 0) // 10**9, at(4, 0, 0) // 10**9):
        assert not {"binance-klines-1m", "binance-klines-backfill"} & set(due_jobs(t))
    assert JOB_PERIOD_S["binance-klines-1m"] == 3_600  # a missed hour is a recorded gap
    assert "binance-klines-backfill" not in JOB_PERIOD_S  # a backfill run that did not happen is not a gap


# --- pure helpers ---------------------------------------------------------------------------------------


def test_kline_rows_keeps_closed_whole_minute_bars_inside_the_window_once() -> None:
    body: list[store.Json] = [
        bar(120_000),
        bar(60_000),
        bar(60_000),  # twice
        bar(180_000),  # still forming at closed_before
        bar(0),  # before the window
        [90_000, "1", "1", "1", "1", "1", 149_999, "1", 1, "1", "1", "0"],  # not on a minute
        [240_000, "1"],  # short
        "junk",
    ]
    got = kline_rows(body, start_ms=60_000, end_ms=240_000, closed_before_ms=200_000)
    assert [r[0] for r in got] == [60_000, 120_000]
    with pytest.raises(ValueError, match="not a list"):
        kline_rows({"code": -1}, start_ms=0, end_ms=1, closed_before_ms=2)


def test_kline_symbols_reads_the_export_and_refuses_a_malformed_one(tmp_path: Path) -> None:
    root = tmp_path / "d0"
    assert kline_symbols(root) is None  # no file: the jobs do nothing
    (tmp_path / "run").mkdir()
    path = tmp_path / "run" / "universe-symbols.json"
    path.write_text(json.dumps({"symbols": ["BTCUSDT", "1000PEPEUSDT", "币安人生USDT", "BTCUSDT"]}), encoding="utf-8")
    assert kline_symbols(root) == ["BTCUSDT", "1000PEPEUSDT", "币安人生USDT"]
    for bad in ('{"symbols": "BTCUSDT"}', '{"symbols": ["A/B"]}', '{"symbols": [""]}', '{"symbols": [1]}', "[", "[]"):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(store.StoreError):
            kline_symbols(root)
    assert kline_key("fwd", "BTCUSDT") == "klines-fwd-BTCUSDT"
    assert kline_key("fwd", "币安人生USDT") == "klines-fwd-u_" + "币安人生USDT".encode().hex()


# --- the hourly job -------------------------------------------------------------------------------------


def test_the_first_run_stores_the_last_hour_of_closed_bars_and_the_next_run_the_next_hour(tmp_path: Path) -> None:
    root, clock, server, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT", "ETHUSDT"])
    assert forward(root, f) == 2
    newest = at(3, 0, 0) // 10**6  # the bar that opened at 03:00 closed at 03:01; 03:01 is still forming
    assert opens(root, KLINE_SOURCE, "BTCUSDT") == list(range(newest - 59 * MIN_MS, newest + 1, MIN_MS))
    assert f.weight_used == 1 + 2  # the clock call and one weight-1 call per symbol
    assert [(s, lim) for s, _, _, lim, _ in server.kline_calls] == [("BTCUSDT", 60), ("ETHUSDT", 60)]
    rec = records(root, KLINE_SOURCE)[0]
    payload = rec["payload"]
    assert isinstance(payload, dict)
    assert payload["interval"] == "1m" and payload["columns"] == list(KLINE_COLUMNS)
    assert rec["exchange_ts_ms"] == newest + MIN_MS - 1
    assert state(root, "fwd", "BTCUSDT") == {"newest_ms": newest, "first_ms": newest - 59 * MIN_MS}

    clock.t = at(4, 1, 20)
    assert forward(root, f) == 2
    got = opens(root, KLINE_SOURCE, "ETHUSDT")
    assert got == list(range(newest - 59 * MIN_MS, newest + 60 * MIN_MS + 1, MIN_MS))  # no hole, no duplicate
    assert state(root, "fwd", "ETHUSDT")["first_ms"] == newest - 59 * MIN_MS  # the first bar never moves


def test_without_the_symbols_file_nothing_is_asked_or_written(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 1, 20), None)
    assert run_once(root, "binance-klines-1m", f) == EXIT_OK
    assert run_once(root, "binance-klines-backfill", f) == EXIT_OK
    assert server.kline_calls == [] and not (root / KLINE_SOURCE).exists()


def test_a_malformed_symbols_file_fails_the_run(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT"])
    (tmp_path / "run" / "universe-symbols.json").write_text("{", encoding="utf-8")
    assert run_once(root, "binance-klines-1m", f) == EXIT_FAILED
    assert server.kline_calls == []


def test_the_hourly_job_never_spends_more_than_its_share_of_a_minute(tmp_path: Path) -> None:
    symbols = [f"S{i:03d}USDT" for i in range(120)]
    root, _, server, f = setup(tmp_path, at(3, 1, 20), symbols)
    assert forward(root, f) == 120
    per_minute: dict[int, int] = {}
    for _, _, _, _, t in server.kline_calls:
        per_minute[t // MIN_NS % 60] = per_minute.get(t // MIN_NS % 60, 0) + 1
    assert per_minute == {1: 49, 2: 50, 3: 21}  # minute 1 also holds the clock call
    for minute in (1, 2, 3):
        assert f.guard.minute_weight(at(3, minute, 0) // MIN_NS) <= budget.kline_share("forward", minute)
    assert all(len(opens(root, KLINE_SOURCE, s)) == 60 for s in symbols)


def test_a_run_that_cannot_finish_inside_the_forward_minutes_stops_and_the_next_one_goes_on(tmp_path: Path) -> None:
    symbols = [f"S{i:03d}USDT" for i in range(120)]
    root, clock, server, f = setup(tmp_path, at(3, 1, 20), symbols)
    forward(root, f)
    clock.t = at(15, 1, 20)  # twelve hours without a run: every symbol needs two weight-2 pages
    n_before = len(server.kline_calls)
    done = forward(root, f)
    assert done == 99  # 4 minutes x 50, less the clock call, in calls of weight 2
    assert max(t for *_, t in server.kline_calls[n_before:]) < at(15, 5, 0)
    assert "newest_ms" in state(root, "fwd", symbols[0]) and len(opens(root, KLINE_SOURCE, symbols[-1])) == 60
    for hour in range(16, 24):
        clock.t = at(hour, 1, 20)
        forward(root, f)
    newest = at(23, 0, 0) // 10**6
    for symbol in (symbols[0], symbols[60], symbols[-1]):  # everyone caught up, without a hole or a duplicate
        got = opens(root, KLINE_SOURCE, symbol)
        assert got == list(range(newest - (len(got) - 1) * MIN_MS, newest + 1, MIN_MS)) and len(got) == 60 + 20 * 60


def test_a_symbols_file_longer_than_the_forward_minutes_hold_is_cut(tmp_path: Path) -> None:
    symbols = [f"S{i:03d}USDT" for i in range(230)]
    root, _, _, f = setup(tmp_path, at(3, 1, 20), symbols)
    assert kline_symbols(root) == symbols[: jobs_module.KLINE_MAX_SYMBOLS]
    assert forward(root, f) == jobs_module.KLINE_MAX_SYMBOLS == 150


def test_a_symbol_more_than_99_bars_behind_catches_up_in_weight_2_pages(tmp_path: Path) -> None:
    root, clock, server, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT"])
    forward(root, f)
    clock.t = at(15, 1, 20)  # twelve hours later: 720 bars behind
    before = f.weight_used
    assert forward(root, f) == 2
    assert [lim for _, _, _, lim, _ in server.kline_calls[1:]] == [499, 499]
    assert f.weight_used - before == 1 + 2 + 2
    got = opens(root, KLINE_SOURCE, "BTCUSDT")
    assert got == list(range(got[0], got[0] + 780 * MIN_MS, MIN_MS))


def test_a_symbol_without_bars_is_not_asked_for_the_same_window_twice_and_gets_no_first_bar(tmp_path: Path) -> None:
    root, clock, server, f = setup(tmp_path, at(3, 1, 20), ["GONEUSDT"], has=lambda _s, _t: False)
    forward(root, f)
    newest = at(3, 0, 0) // 10**6
    assert state(root, "fwd", "GONEUSDT") == {"scanned_ms": newest - 10 * MIN_MS}  # the last minutes are asked again
    assert not (root / KLINE_SOURCE).exists()
    clock.t = at(4, 1, 20)
    forward(root, f)
    assert [(a, lim) for _, a, _, lim, _ in server.kline_calls] == [
        (newest - 59 * MIN_MS, 60),
        (newest - 9 * MIN_MS, 70),
    ]
    assert backfill(root, f) == 0  # no first bar: nothing to fill backwards from


def test_a_hole_longer_than_a_page_is_crossed_within_the_run(tmp_path: Path) -> None:
    hole = (at(4, 0, 0) // 10**6, at(14, 0, 0) // 10**6)  # ten hours without a bar
    root, clock, _, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT"], has=lambda _s, t: not hole[0] <= t < hole[1])
    forward(root, f)
    clock.t = at(15, 1, 20)
    forward(root, f)
    got = opens(root, KLINE_SOURCE, "BTCUSDT")
    assert got[-1] == at(15, 0, 0) // 10**6 and hole[1] in got and hole[0] - MIN_MS in got
    assert not any(hole[0] <= t < hole[1] for t in got) and len(got) == len(set(got))


def test_a_429_keeps_the_rows_already_fetched_and_sets_the_cooldown(tmp_path: Path) -> None:
    root, clock, server, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT", "ETHUSDT", "SOLUSDT"])
    server.status[1] = 429
    assert run_once(root, "binance-klines-1m", f) == EXIT_OK  # a skipped cycle
    assert len(opens(root, KLINE_SOURCE, "BTCUSDT")) == 60 and "newest_ms" in state(root, "fwd", "BTCUSDT")
    assert state(root, "fwd", "ETHUSDT") == {} and len(server.kline_calls) == 2
    assert f.guard.cooldown_until_ns("binance") > clock.t
    del server.status[1]
    clock.t = at(4, 1, 20)
    assert run_once(root, "binance-klines-1m", f) == EXIT_OK
    assert len(opens(root, KLINE_SOURCE, "BTCUSDT")) == 120 and len(opens(root, KLINE_SOURCE, "SOLUSDT")) == 60


def test_a_418_stops_d0(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT", "ETHUSDT"])
    server.status[0] = 418
    assert run_once(root, "binance-klines-1m", f) == EXIT_STOPPED
    assert run_once(root, "1m", f) == EXIT_STOPPED and len(server.kline_calls) == 1


def test_a_failed_call_leaves_that_symbol_for_the_next_run_and_goes_on(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT", "ETHUSDT"])
    server.status[0] = 400
    assert forward(root, f) == 2
    assert state(root, "fwd", "BTCUSDT") == {} and len(opens(root, KLINE_SOURCE, "ETHUSDT")) == 60


def test_the_cursor_does_not_move_when_the_part_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, _, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT"])

    def full(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "write_part", full)
    with pytest.raises(OSError, match="disk full"):
        forward(root, f)
    assert state(root, "fwd", "BTCUSDT") == {}


# --- the backfill ---------------------------------------------------------------------------------------


def test_the_backfill_walks_back_from_the_first_bar_to_its_floor_without_holes_or_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_module, "KLINE_BACKFILL_DAYS", 1)
    root, clock, server, f = setup(tmp_path, at(3, 1, 20, day=5), ["BTCUSDT", "ETHUSDT"])
    forward(root, f)
    first = at(2, 1, 0, day=5) // 10**6
    clock.t = at(3, 16, 40, day=5)  # hh:06 is a minute of the mark klines since tradepath3a: nothing is asked there
    n_before = len(server.kline_calls)
    assert backfill(root, f) == 6  # 1,440 bars in pages of 499: three calls per symbol
    assert {lim for *_, lim, _ in server.kline_calls[n_before:]} == {499}
    old = opens(root, KLINE_BACKFILL_SOURCE, "BTCUSDT")
    assert sorted(old) == list(range(first - 1440 * MIN_MS, first, MIN_MS)) and len(old) == len(set(old))
    assert state(root, "back", "BTCUSDT") == {
        "oldest_ms": first - 1440 * MIN_MS,
        "floor_ms": first - 1440 * MIN_MS,
        "empty": 0,
        "done": True,
    }
    assert f.guard.minute_weight(at(3, 16, 0, day=5) // MIN_NS) <= budget.kline_share("backfill", 16)
    clock.t = at(3, 26, 40, day=5)
    assert backfill(root, f) == 0  # filled: nothing is asked again


def test_the_backfill_stops_at_its_run_budget_and_resumes_where_it_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_module, "KLINE_BACKFILL_DAYS", 150)
    root, clock, _, f = setup(tmp_path, at(3, 1, 20, day=5), ["BTCUSDT"])
    forward(root, f)
    first = at(2, 1, 0, day=5) // 10**6
    clock.t = at(3, 6, 40, day=5)
    one = backfill(root, f)
    assert 0 < one < 433 and state(root, "back", "BTCUSDT")["done"] is False
    assert clock.t < at(3, 16, 40, day=5)  # ended before the next run starts
    for k in range(1, 8):
        clock.t = at(3 + (6 + 10 * k) // 60, (6 + 10 * k) % 60, 40, day=5)
        backfill(root, f)
    old = opens(root, KLINE_BACKFILL_SOURCE, "BTCUSDT")
    assert sorted(old) == list(range(first - 150 * 1440 * MIN_MS, first, MIN_MS)) and len(old) == len(set(old))
    assert state(root, "back", "BTCUSDT")["done"] is True


def test_the_backfill_ends_at_the_start_of_the_data_after_enough_empty_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_module, "KLINE_BACKFILL_MAX_EMPTY", 2)
    listed = at(0, 0, 0, day=5) // 10**6
    root, clock, server, f = setup(tmp_path, at(3, 1, 20, day=5), ["NEWUSDT"], has=lambda _s, t: t >= listed)
    forward(root, f)
    clock.t = at(3, 6, 40, day=5)
    n_before = len(server.kline_calls)
    assert backfill(root, f) == 3  # one page with the first 121 bars, then two empty ones
    assert len(server.kline_calls) - n_before == 3
    assert min(opens(root, KLINE_BACKFILL_SOURCE, "NEWUSDT")) == listed
    st = state(root, "back", "NEWUSDT")
    assert st["done"] is True and st["empty"] == 2


def test_a_symbol_added_to_the_file_later_is_filled_and_the_filled_ones_are_not_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs_module, "KLINE_BACKFILL_DAYS", 1)
    root, clock, server, f = setup(tmp_path, at(3, 1, 20, day=5), ["BTCUSDT"])
    forward(root, f)
    clock.t = at(3, 6, 40, day=5)
    backfill(root, f)
    (tmp_path / "run" / "universe-symbols.json").write_text(
        json.dumps({"symbols": ["BTCUSDT", "NEWUSDT"]}), encoding="utf-8"
    )
    clock.t = at(3, 16, 40, day=5)
    assert backfill(root, f) == 0  # the hourly job has not seen the new symbol yet: no first bar
    clock.t = at(4, 1, 20, day=5)
    forward(root, f)
    clock.t = at(4, 6, 40, day=5)
    n_before = len(server.kline_calls)
    assert backfill(root, f) == 3
    assert {s for s, *_ in server.kline_calls[n_before:]} == {"NEWUSDT"}
    assert state(root, "back", "NEWUSDT")["done"] is True


def test_the_backfill_waits_out_the_minutes_of_the_hourly_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs_module, "KLINE_BACKFILL_DAYS", 1)
    root, clock, server, f = setup(tmp_path, at(3, 1, 20, day=5), ["BTCUSDT"])
    forward(root, f)
    clock.t = at(3, 7, 5, day=5)  # started late, inside the 1h job's minute
    n_before = len(server.kline_calls)
    assert backfill(root, f) == 3
    assert min(t for *_, t in server.kline_calls[n_before:]) >= at(3, 9, 0, day=5)
    clock.t = at(3, 36, 59, day=5)
    (tmp_path / "run" / "universe-symbols.json").write_text(json.dumps({"symbols": ["ETHUSDT"]}), encoding="utf-8")
    store.save_state(root, kline_key("fwd", "ETHUSDT"), {"newest_ms": clock.t // 10**6, "first_ms": clock.t // 10**6})
    monkeypatch.setattr(jobs_module, "KLINE_BACKFILL_DAYS", 30)
    backfill(root, f)
    weight_37 = f.guard.minute_weight(at(3, 37, 0, day=5) // MIN_NS)
    assert 0 < weight_37 <= budget.kline_share("backfill", 37) == 40


# --- review fixes: the shared ledger, other jobs' runs, retries, the 60 % answer ---------------------------


def ledger(f: Fetcher, t_ns: int) -> int:
    return f.guard.minute_weight(t_ns // MIN_NS)


def test_retries_of_failing_calls_do_not_fill_the_d0_ledger(tmp_path: Path) -> None:
    """klines answering 503 only: the Fetcher tries every call three times. The run gives up after a few failed
    calls in a row instead of spending the minute's whole D0 cap on them (review, tradepath2a)."""
    symbols = [f"S{i:03d}" for i in range(100)]
    root, _, server, f = setup(tmp_path, at(0, 16, 40), symbols)
    for s in symbols:
        store.save_state(root, kline_key("fwd", s), {"newest_ms": at(0, 15, 0) // 10**6, "first_ms": 10**12})
    server.all_status = 503
    assert run_once(root, "binance-klines-backfill", f) == EXIT_OK
    assert len(server.kline_calls) == 3 * jobs_module.KLINE_MAX_FAILURES
    for minute in (16, 17, 18, 19):
        assert ledger(f, at(0, minute, 0)) <= budget.kline_share("backfill", minute) + 1


def test_a_retried_call_is_charged_to_the_share_with_all_its_attempts(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 1, 20), [f"S{i:03d}" for i in range(60)])
    server.status = {0: 503, 1: 503}  # the first call succeeds on its third attempt
    forward(root, f)
    assert ledger(f, at(3, 1, 0)) <= budget.kline_share("forward", 1)  # the attempts and the clock call
    assert len(opens(root, KLINE_SOURCE, "S059")) == 60


def test_the_kline_jobs_stand_back_while_another_binance_job_runs(tmp_path: Path) -> None:
    """A 1h run outside its minute (a catch-up after a suspend, or a slow run) holds its lock: the backfill asks
    nothing meanwhile and goes on once the lock is gone (review, tradepath2a)."""
    root, clock, server, f = setup(tmp_path, at(3, 16, 40), ["BTCUSDT"])
    store.save_state(root, kline_key("fwd", "BTCUSDT"), {"newest_ms": 1, "first_ms": at(3, 0, 0) // 10**6})
    lock = root / "_state" / "locks" / "1h.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("x", encoding="utf-8")
    plain_sleep = clock.sleep

    def sleep(seconds: float) -> None:
        plain_sleep(seconds)
        if clock.t >= at(3, 18, 0):
            lock.unlink(missing_ok=True)  # the 1h run ends during the second minute

    clock.sleep = sleep
    assert run_once(root, "binance-klines-backfill", f) == EXIT_OK
    assert server.kline_calls and min(c[4] for c in server.kline_calls) >= at(3, 18, 0)


def test_symbols_the_exchange_refuses_do_not_end_the_run_for_the_others(tmp_path: Path) -> None:
    """A 4xx is that symbol's answer (a delisted member), not an outage: three of them in a row must not keep the
    symbols after them from being fetched (re-review, tradepath2a)."""
    root, _, server, f = setup(tmp_path, at(3, 1, 20), ["AAA", "AAB", "AAC", "BTCUSDT"])
    server.status = {0: 400, 1: 400, 2: 400}
    assert run_once(root, "binance-klines-1m", f) == EXIT_OK
    assert len(server.kline_calls) == 4 and len(opens(root, KLINE_SOURCE, "BTCUSDT")) == 60
    assert state(root, "fwd", "AAA") == {}


def test_a_lock_left_by_a_run_before_this_boot_does_not_hold_the_kline_jobs_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _, server, f = setup(tmp_path, at(3, 16, 40), ["BTCUSDT"])
    store.save_state(root, kline_key("fwd", "BTCUSDT"), {"newest_ms": 1, "first_ms": at(3, 0, 0) // 10**6})
    lock = root / "_state" / "locks" / "1d.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("x", encoding="utf-8")
    monkeypatch.setattr(store, "since_boot_ns", lambda: 0)  # the machine booted after the lock was written
    assert run_once(root, "binance-klines-backfill", f) == EXIT_OK
    assert server.kline_calls and min(c[4] for c in server.kline_calls) < at(3, 17, 0)


def test_the_kline_jobs_leave_room_in_a_minute_another_run_already_filled(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 16, 40), ["BTCUSDT"])
    store.save_state(root, kline_key("fwd", "BTCUSDT"), {"newest_ms": 1, "first_ms": at(3, 0, 0) // 10**6})
    f.guard.add_weight(at(3, 16, 0) // MIN_NS, 99)  # someone else's weight in this minute
    assert run_once(root, "binance-klines-backfill", f) == EXIT_OK
    assert min(c[4] for c in server.kline_calls) >= at(3, 17, 0)
    assert ledger(f, at(3, 16, 0)) == 100  # the 99 and this run's clock call


def test_an_answer_over_60_percent_of_the_ip_limit_is_stored_and_ends_the_run(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 1, 20), ["BTCUSDT", "ETHUSDT", "SOLUSDT"])
    server.used[1] = "1500"
    assert run_once(root, "binance-klines-1m", f) == EXIT_OK
    got = opens(root, KLINE_SOURCE, "ETHUSDT")
    assert len(server.kline_calls) == 2 and len(got) == 60
    assert state(root, "fwd", "ETHUSDT")["newest_ms"] == max(got) and state(root, "fwd", "SOLUSDT") == {}


def test_a_backfill_answer_over_60_percent_is_stored_and_moves_the_cursor_that_far(tmp_path: Path) -> None:
    root, _, server, f = setup(tmp_path, at(3, 16, 40), ["BTCUSDT"])
    first = at(3, 0, 0) // 10**6
    store.save_state(root, kline_key("fwd", "BTCUSDT"), {"newest_ms": first, "first_ms": first})
    server.used[0] = "1500"
    assert run_once(root, "binance-klines-backfill", f) == EXIT_OK
    got = opens(root, KLINE_BACKFILL_SOURCE, "BTCUSDT")
    assert len(server.kline_calls) == 1 and len(got) == 499
    assert state(root, "back", "BTCUSDT")["oldest_ms"] == min(got)


def test_kline_symbols_bounds_the_file_and_the_names(tmp_path: Path) -> None:
    root = tmp_path / "d0"
    root.mkdir()
    (tmp_path / "run").mkdir()
    path = tmp_path / "run" / "universe-symbols.json"
    cjk = chr(0x4E2D)
    for text in (
        "[" * 100_000,  # nesting deep enough for a RecursionError
        json.dumps({"symbols": ["A" * 41]}),
        json.dumps({"symbols": [cjk * 40]}),  # 120 UTF-8 bytes: too long for a state file name
        json.dumps({"symbols": [f"S{i}" for i in range(jobs_module.KLINE_FILE_MAX_NAMES + 1)]}),
        " " * (jobs_module.KLINE_FILE_MAX_BYTES + 1),
    ):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(store.StoreError):
            kline_symbols(root)
    path.write_text(json.dumps({"symbols": ["BTCUSDT", "BTCUSDT", cjk + "USDT"]}), encoding="utf-8")
    assert kline_symbols(root) == ["BTCUSDT", cjk + "USDT"]


def test_kline_keys_of_different_symbols_never_collide() -> None:
    cjk = chr(0x4E2D)
    assert len({kline_key("fwd", cjk), kline_key("fwd", "xe4b8ad"), kline_key("fwd", "ue4b8ad")}) == 3
    assert kline_key("fwd", cjk) == "klines-fwd-u_e4b8ad" and kline_key("back", "BTCUSDT") == "klines-back-BTCUSDT"
