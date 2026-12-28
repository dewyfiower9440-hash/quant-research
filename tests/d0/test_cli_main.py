"""`main`, `probe`, `loop` and `configure_logging` of the D0 command line, end to end against a mock exchange.
The network boundary (`httpx.Client`) is replaced by a mock transport and `time.sleep` by a no-op; every path
is under `tmp_path`. Nothing here reaches an exchange or the real D0 root."""

from __future__ import annotations

import gzip
import io
import itertools
import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
import structlog

from quant_research.d0 import cli, store
from quant_research.d0.net import STOP_STATE

Handler = Callable[[httpx.Request], httpx.Response]


def healthy(req: httpx.Request) -> httpx.Response:
    weight = {"X-MBX-USED-WEIGHT-1M": "100"}
    match req.url.path:
        case "/fapi/v1/time":
            return httpx.Response(200, json={"serverTime": time.time_ns() // 1_000_000}, headers=weight)
        case "/fapi/v1/premiumIndex":
            return httpx.Response(200, json=[{"symbol": "BTCUSDT", "time": 1_764_547_200_000}], headers=weight)
        case "/eapi/v1/mark":
            return httpx.Response(200, json=[{"symbol": "BTC-251226-100000-C", "markPrice": "1"}], headers=weight)
        case "/eapi/v1/openInterest":
            return httpx.Response(200, json=[{"symbol": "x", "sumOpenInterest": "1"}], headers=weight)
        case path if path.startswith("/v1/"):
            return httpx.Response(
                200, json=[{"market": "KRW-BTC"}], headers={"Remaining-Req": "group=x; min=600; sec=9"}
            )
        case _:
            return httpx.Response(200, json={"updateTime": 5}, headers=weight)


@pytest.fixture
def exchange(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Handler], list[httpx.Request]]]:
    """Install a mock exchange: every `httpx.Client` the command line builds talks to `handler`."""
    real_client = httpx.Client

    def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(time, "sleep", no_sleep)

    def install(handler: Handler) -> list[httpx.Request]:
        seen: list[httpx.Request] = []

        def wrap(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return handler(req)

        def client(headers: dict[str, str]) -> httpx.Client:
            return real_client(headers=headers, transport=httpx.MockTransport(wrap))

        monkeypatch.setattr(cli.httpx, "Client", client)
        return seen

    yield install
    structlog.reset_defaults()  # `main` configures logging to a file under tmp_path


def log_events(root: Path) -> list[dict[str, object]]:
    files = sorted((root / "logs").glob("d0-*.log"))
    assert len(files) == 1
    return [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]


def test_once_runs_the_job_writes_a_part_and_logs_the_run(
    tmp_path: Path, exchange: Callable[[Handler], list[httpx.Request]]
) -> None:
    seen = exchange(healthy)
    assert cli.main(["--root", str(tmp_path), "--once", "1m"]) == cli.EXIT_OK
    assert [r.url.path for r in seen] == ["/fapi/v1/time", "/fapi/v1/premiumIndex"]
    assert {r.headers["user-agent"] for r in seen} == {cli.USER_AGENT}
    parts = list((tmp_path / "binance.premium_index" / "_parts").glob("*/*.jsonl.gz"))
    assert len(parts) == 1
    lines = [json.loads(x) for x in gzip.decompress(parts[0].read_bytes()).decode("utf-8").splitlines()]
    assert lines[0]["header"]["job"] == "1m"
    assert lines[1]["payload"] == [{"symbol": "BTCUSDT", "time": 1_764_547_200_000}]
    done = [e for e in log_events(tmp_path) if e["event"] == "d0.run_done"]
    assert len(done) == 1
    assert done[0]["job"] == "1m"
    assert done[0]["parts"] == {"binance.premium_index": 1}
    assert done[0]["weight"] == 11
    # tradepath2b: the IP's own counter as the venue reported it (the last and the largest value of the run)
    assert (done[0]["ip_used_1m"], done[0]["ip_used_1m_max"]) == (100, 100)
    assert not (tmp_path / "_state" / "locks" / "1m.lock").exists()


def test_once_stops_on_418_and_every_later_run_sends_nothing(
    tmp_path: Path, exchange: Callable[[Handler], list[httpx.Request]]
) -> None:
    seen = exchange(lambda _req: httpx.Response(418))
    assert cli.main(["--root", str(tmp_path), "--once", "1m"]) == cli.EXIT_STOPPED
    assert store.load_state(tmp_path, STOP_STATE) is not None
    assert "418" in (tmp_path / "alerts.log").read_text(encoding="utf-8")
    sent = len(seen)
    assert sent == 1
    for job in ("1m", "1h", "1d", "upbit-sec"):
        assert cli.main(["--root", str(tmp_path), "--once", job]) == cli.EXIT_STOPPED
    assert len(seen) == sent
    assert [e["event"] for e in log_events(tmp_path)].count("d0.hard_stop") == 5


def test_once_fails_with_exit_2_when_the_exchange_keeps_failing(
    tmp_path: Path, exchange: Callable[[Handler], list[httpx.Request]]
) -> None:
    def broken(req: httpx.Request) -> httpx.Response:
        return healthy(req) if req.url.path == "/fapi/v1/time" else httpx.Response(503)

    seen = exchange(broken)
    assert cli.main(["--root", str(tmp_path), "--once", "1m"]) == cli.EXIT_FAILED
    assert [r.url.path for r in seen].count("/fapi/v1/premiumIndex") == 3  # one try and two retries
    assert "d0.failed" in [e["event"] for e in log_events(tmp_path)]
    assert not (tmp_path / "binance.premium_index").exists()


def test_probe_calls_each_endpoint_once_prints_a_row_each_and_writes_no_data(
    tmp_path: Path, exchange: Callable[[Handler], list[httpx.Request]], capsys: pytest.CaptureFixture[str]
) -> None:
    seen = exchange(healthy)
    assert cli.main(["--root", str(tmp_path), "--probe"]) == cli.EXIT_OK
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["endpoint"] for r in rows[:-1]] == [name for name, _ in cli.PROBE] + ["option_oi"]
    assert all(r["status"] == 200 for r in rows[:-1])
    # documented weights of the Binance calls: time 1, premiumIndex 10, insurance 40, ADL 1, fundingInfo 0,
    # constituents 2, option mark 5, option OI 0
    assert rows[-1] == {"option_pairs": 1, "weight_used": 59}
    assert len(seen) == len(cli.PROBE) + 1
    oi = next(r for r in seen if r.url.path == "/eapi/v1/openInterest")
    assert dict(oi.url.params) == {"underlyingAsset": "BTC", "expiration": "251226"}
    assert not (tmp_path / "logs").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["_state"]  # the weight ledger only, no source folder


def test_probe_reports_a_failed_endpoint_and_goes_on(
    tmp_path: Path, exchange: Callable[[Handler], list[httpx.Request]]
) -> None:
    def one_bad(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"code": -1}) if req.url.path == "/fapi/v1/symbolAdlRisk" else healthy(req)

    exchange(one_bad)
    out = io.StringIO()
    with httpx.Client(headers={"User-Agent": cli.USER_AGENT}) as client:
        assert cli.probe(cli.make_fetcher(tmp_path, client), out) == cli.EXIT_FAILED
    rows = [json.loads(line) for line in out.getvalue().splitlines()]
    failed = [r for r in rows if "error" in r]
    assert [r["endpoint"] for r in failed] == ["adl_risk"]
    assert len([r for r in rows if r.get("status") == 200]) == len(cli.PROBE)  # the others and option_oi


def test_probe_ends_at_once_on_418(tmp_path: Path, exchange: Callable[[Handler], list[httpx.Request]]) -> None:
    def banned(req: httpx.Request) -> httpx.Response:
        return httpx.Response(418) if req.url.path == "/fapi/v1/premiumIndex" else healthy(req)

    seen = exchange(banned)
    out = io.StringIO()
    with httpx.Client(headers={"User-Agent": cli.USER_AGENT}) as client:
        assert cli.probe(cli.make_fetcher(tmp_path, client), out) == cli.EXIT_STOPPED
    assert [r.url.path for r in seen] == ["/fapi/v1/time", "/fapi/v1/premiumIndex"]
    assert "stopped" in json.loads(out.getvalue().splitlines()[-1])
    assert store.load_state(tmp_path, STOP_STATE) is not None


def test_configure_logging_writes_json_lines_into_the_day_s_file(tmp_path: Path) -> None:
    fh = cli.configure_logging(tmp_path)
    try:
        structlog.get_logger("d0").info("d0.test_event", job="1m", n=3)
    finally:
        fh.close()
        structlog.reset_defaults()
    day = time.strftime("%Y-%m-%d", time.gmtime())
    assert Path(fh.name) == tmp_path / "logs" / f"d0-{day}.log"
    (event,) = log_events(tmp_path)
    assert (event["event"], event["level"], event["job"], event["n"]) == ("d0.test_event", "info", "1m", 3)
    assert str(event["timestamp"]).startswith(day)
    assert str(event["timestamp"]).endswith("Z")


def test_configure_logging_appends_to_an_existing_file(tmp_path: Path) -> None:
    for n in (1, 2):
        fh = cli.configure_logging(tmp_path)
        try:
            structlog.get_logger("d0").info("d0.test_event", n=n)
        finally:
            fh.close()
            structlog.reset_defaults()
    assert [e["n"] for e in log_events(tmp_path)] == [1, 2]


def test_loop_runs_a_due_job_and_ends_when_it_is_stopped(
    tmp_path: Path, exchange: Callable[[Handler], list[httpx.Request]], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = exchange(healthy)
    store.save_state(tmp_path, STOP_STATE, {"reason": "HTTP 418 in a test"})
    start = 1_764_547_204  # 2025-12-01T00:00:04Z: the 1m job is due one second later
    # A clock that moves one second per reading: whoever reads it first, the loop reaches a second in which the
    # 1m job is due (every minute at :05) and ends there. A clock stuck on one value would spin the loop forever.
    ticks = itertools.count(start)
    monkeypatch.setattr(time, "time", lambda: float(next(ticks)))
    assert cli.main(["--root", str(tmp_path), "--loop"]) == cli.EXIT_STOPPED
    assert seen == []  # the stop file is checked before anything is sent
    stopped = [e for e in log_events(tmp_path) if e["event"] == "d0.hard_stop"]
    assert [e["job"] for e in stopped] == ["1m"]
