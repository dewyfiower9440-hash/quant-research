"""Composition root: `python -m quant_research.d0.cli --once <job>` (one scheduled run), `--loop` (in-process
schedule), `--probe` (one call per endpoint, prints a summary, writes no data).

Exit codes: 0 done or skipped, 2 failed (a refused --root included), 3 stopped by HTTP 418 (stop file), 4 another
run holds the lock.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import time
from pathlib import Path
from typing import TextIO, cast

import httpx
import structlog

from quant_research.d0 import store
from quant_research.d0.jobs import JOBS, RUNNERS, STALE_LOCK_S, JobName, KeyFiles, Run, option_pairs
from quant_research.d0.keys import DEFAULT_COINALYZE_ENV, DEFAULT_UPBIT_ENV, KeyMissingError
from quant_research.d0.net import (
    CallFailedError,
    CycleSkippedError,
    D0Error,
    Fetcher,
    Guard,
    HardStopError,
    SystemClock,
)
from quant_research.paths import default_data_root

DEFAULT_ROOT = default_data_root() / "d0"
USER_AGENT = "d0-collector/0.1"
EXIT_OK, EXIT_FAILED, EXIT_STOPPED, EXIT_LOCKED = 0, 2, 3, 4


def configure_logging(root: Path) -> TextIO:
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    fh = (logs / f"d0-{time.strftime('%Y-%m-%d', time.gmtime())}.log").open("a", encoding="utf-8")
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        logger_factory=structlog.PrintLoggerFactory(fh),
    )
    return fh


def make_fetcher(root: Path, client: httpx.Client) -> Fetcher:
    clock = SystemClock()
    return Fetcher(client=client, guard=Guard(root, clock), clock=clock)


# Slot length of the scheduled jobs (due_jobs, the qr-d0-* tasks): a gap record covers whole slots (fundfix 8-b)
JOB_PERIOD_S: dict[JobName, int] = {
    "1m": 60,
    "upbit-sec": 300,
    "1h": 3_600,
    "1d": 86_400,
    "ext": 3_600,
    "binance-contract-ls": 3_600,
    "binance-klines-1m": 3_600,  # the backfill has no slot: a run of it that did not happen is not a gap
    "binance-mark-klines-1m": 3_600,  # tradepath3a
    "binance-funding-settled": 3_600,  # tradepath3a
}
LAST_RUN = "last-run-{job}"  # state: the start of the job's last attempt (run, failure or lock skip)


def _gap(root: Path, job: JobName, start_ns: int | None, end_ns: int, cause: str) -> None:
    """Record a collection gap; a write problem is logged and never changes the job's exit code."""
    try:
        store.record_gap(root, job, start_ns=start_ns, end_ns=end_ns, cause=cause)
    except OSError as e:
        structlog.get_logger("d0").warning("d0.gap_unrecorded", job=job, detail=str(e))


def _attempt(root: Path, job: JobName, now_ns: int, *, check_missed: bool) -> None:
    """Note this attempt; with `check_missed`, first record the slots since the last attempt that nobody tried (a
    reboot, a stopped scheduler). Unscheduled jobs (no period) record nothing."""
    period = JOB_PERIOD_S.get(job)
    if period is None:
        return
    name = LAST_RUN.format(job=job)
    try:
        if check_missed:
            last = (store.load_state(root, name) or {}).get("at_ns")
            # one missed slot puts this attempt ~2 periods after the last one, +- start jitter: judge at 1.5
            if isinstance(last, int) and now_ns - last > 3 * period * 10**9 // 2:
                _gap(root, job, last + period * 10**9, now_ns, "unknown:missed slots (no attempt in between)")
        store.save_state(root, name, {"at_ns": now_ns})
    except (OSError, store.StoreError) as e:
        structlog.get_logger("d0").warning("d0.gap_unrecorded", job=job, detail=str(e))


def _slot_gap(root: Path, job: JobName, now_ns: int, cause: str) -> None:
    period = JOB_PERIOD_S.get(job)
    if period is not None:
        _gap(root, job, now_ns, now_ns + period * 10**9, cause)


def run_once(root: Path, job: JobName, fetcher: Fetcher, keys: KeyFiles | None = None) -> int:
    log = structlog.get_logger("d0")
    t0 = time.perf_counter()
    now_ns = fetcher.clock.now_ns()
    try:
        fetcher.guard.check_stop()
        with store.job_lock(root, job, now_ns=now_ns, stale_after_s=STALE_LOCK_S[job]):
            _attempt(root, job, now_ns, check_missed=True)
            run = Run(root=root, fetcher=fetcher, job=job, keys=keys or KeyFiles())
            try:
                RUNNERS[job](run)
            finally:
                log.info(
                    "d0.run_done",
                    job=job,
                    parts=run.parts,
                    weight=fetcher.weight_used,
                    ip_used_1m=fetcher.ip_used_last,
                    ip_used_1m_max=fetcher.ip_used_max,
                    calls=fetcher.calls,
                    offset_ms=run.offset_ms,
                    duration_ms=round((time.perf_counter() - t0) * 1000),
                )
    except store.LockedError as e:
        log.info("d0.locked", job=job, detail=str(e))
        _slot_gap(root, job, now_ns, "unknown:slot skipped (job lock held)")
        _attempt(root, job, now_ns, check_missed=False)
        return EXIT_LOCKED
    except HardStopError as e:
        log.error("d0.hard_stop", job=job, detail=str(e))
        _slot_gap(root, job, now_ns, "unknown:stopped (418 stop state)")
        # the stop check runs before the lock: the span before it (a reboot) is still judged (re-review)
        _attempt(root, job, now_ns, check_missed=True)
        return EXIT_STOPPED
    except CycleSkippedError as e:
        log.warning("d0.skipped", job=job, detail=str(e))
        # cooldowns, the weight ledger and the 60 % / 120 caps all skip a cycle: keep the reason, shortened
        _slot_gap(root, job, now_ns, f"unknown:cycle skipped ({' '.join(str(e).split())[:120]})")
        _attempt(root, job, now_ns, check_missed=False)
        return EXIT_OK
    except KeyMissingError as e:  # a keyed job without its key file / variable: skipped, never a failure
        log.warning("d0.key_missing", job=job, detail=str(e))
        return EXIT_OK
    except (CallFailedError, store.StoreError, OSError, ValueError) as e:  # ValueError: malformed exchange data
        log.exception("d0.failed", job=job, detail=str(e))
        _slot_gap(root, job, now_ns, f"unknown:run failed ({type(e).__name__})")
        # a failure before the lock (stop check, lock folder) never reached _attempt: note it here, otherwise the
        # next run records the same slots again as 'missed slots' (overlapping gaps; fundfix review). The span
        # before it is judged here (a reboot, then a failing first tick; re-review): [last + period, now) only
        # touches this slot's gap [now, now + period). Inside the lock _attempt already saved now: no second gap.
        _attempt(root, job, now_ns, check_missed=True)
        return EXIT_FAILED
    return EXIT_OK


def due_jobs(t_s: int) -> list[JobName]:
    """Schedule of `--loop` (UTC): 1m every minute at :05 s, upbit-sec every 5 min at :30 s, 1h at hh:07:15,
    1d at 00:17:15, ext at hh:22:15 (data expansion 2: bithumb-wallet, upbit-wallet, deribit-rv and the Coinalyze
    series by their own rhythm, jobs.ext_due), binance-contract-ls at hh:37:15. Matches the scheduled tasks
    (tools/register_d0_task.ps1). The kline jobs of tradepath2a (binance-klines-1m at hh:01:20,
    binance-klines-backfill at hh:06:40 every 10 minutes) and of tradepath3a (binance-mark-klines-1m at hh:05:20,
    binance-funding-settled at hh:11:20) are NOT here: they run by their systemd timers only,
    because the loop runs its jobs one after another and a backfill of up to 540 s would keep 1m from running."""
    tm = time.gmtime(t_s)
    due: list[JobName] = []
    if tm.tm_sec == 5:
        due.append("1m")
    if tm.tm_sec == 30 and tm.tm_min % 5 == 0:
        due.append("upbit-sec")
    if tm.tm_sec == 15 and tm.tm_min == 7:
        due.append("1h")
    if tm.tm_sec == 15 and tm.tm_min == 17 and tm.tm_hour == 0:
        due.append("1d")
    if tm.tm_sec == 15 and tm.tm_min == 22:
        due.append("ext")
    if tm.tm_sec == 15 and tm.tm_min == 37:
        due.append("binance-contract-ls")
    return due


def jobs_due_between(last_s: int, now_s: int) -> list[JobName]:
    """Jobs due in the seconds (last_s, now_s], each once, in JOBS order. A long run (upbit-sec backfill takes
    ~2 min) no longer makes the loop miss a 1h / 1d slot: the missed slot runs as soon as the loop is back."""
    due: set[JobName] = set()
    for t in range(last_s + 1, now_s + 1):
        due.update(due_jobs(t))
    return [j for j in JOBS if j in due]


def loop(root: Path, fetcher: Fetcher, keys: KeyFiles | None = None) -> int:
    last = int(time.time())
    while True:
        now = int(time.time())
        if now > last:
            due, last = jobs_due_between(last, now), now
            for job in due:
                if run_once(root, job, fetcher, keys) == EXIT_STOPPED:
                    return EXIT_STOPPED
        time.sleep(0.2)


PROBE: list[tuple[str, dict[str, str | int]]] = [
    ("fapi_time", {}),
    ("premium_index_all", {}),
    ("insurance_balance", {}),
    ("adl_risk", {}),
    ("funding_info", {}),
    ("constituents", {"symbol": "BTCUSDT"}),
    ("option_mark", {}),
    ("upbit_candles_sec", {"market": "KRW-BTC", "count": 200}),
    ("upbit_orderbook_instruments", {"markets": "KRW-BTC,KRW-ETH"}),
    ("deribit_rv", {"currency": "BTC"}),  # keyed endpoints are not probed: --probe reads no key file
]


def probe(fetcher: Fetcher, out: TextIO) -> int:
    """One call per endpoint (option OI once, for the first pair of the mark list). Prints one JSON line each."""
    failed = 0
    pairs: list[tuple[str, str]] = []

    def one(name: str, params: dict[str, str | int]) -> None:
        nonlocal failed, pairs
        try:
            r = fetcher.get(name, params)
        except HardStopError:
            raise
        except D0Error as e:
            failed += 1
            out.write(json.dumps({"endpoint": name, "error": str(e)}, ensure_ascii=False) + "\n")
            return
        raw = json.dumps(r.body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        n = len(r.body) if isinstance(r.body, list | dict) else None
        sample = r.body[0] if isinstance(r.body, list) and r.body else r.body
        if name == "option_mark":
            pairs = option_pairs(r.body)
        row = {
            "endpoint": name,
            "status": r.status,
            "used_weight_1m": r.headers.get("x-mbx-used-weight-1m"),
            "remaining_req": r.headers.get("remaining-req"),
            "bytes": len(raw),
            "gzip_bytes": len(gzip.compress(raw, compresslevel=6, mtime=0)),
            "items": n,
            "rtt_ms": round((r.recv_ns - r.sent_ns) / 1e6, 1),
            "sample": json.dumps(sample, ensure_ascii=False)[:300],
        }
        out.write(json.dumps(row, ensure_ascii=False) + "\n")
        time.sleep(0.3)

    try:
        for name, params in PROBE:
            one(name, params)
        if pairs:
            one("option_oi", {"underlyingAsset": pairs[0][0], "expiration": pairs[0][1]})
    except HardStopError as e:
        out.write(json.dumps({"stopped": str(e)}, ensure_ascii=False) + "\n")
        return EXIT_STOPPED
    out.write(json.dumps({"option_pairs": len(pairs), "weight_used": fetcher.weight_used}) + "\n")
    return EXIT_FAILED if failed else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="d0", description=__doc__)
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", choices=JOBS)
    mode.add_argument("--loop", action="store_true")
    mode.add_argument("--probe", action="store_true", help="one call per endpoint; writes nothing under --root")
    p.add_argument("--upbit-env", type=Path, default=DEFAULT_UPBIT_ENV, help="UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY")
    p.add_argument("--coinalyze-env", type=Path, default=DEFAULT_COINALYZE_ENV, help="COINALYZE_API_KEY")
    args = p.parse_args(argv)
    keys = KeyFiles(upbit=cast(Path, args.upbit_env), coinalyze=cast(Path, args.coinalyze_env))
    try:
        root = store.check_root(cast(Path, args.root))
    except store.StoreError as e:  # a refused root is an operator mistake: one line, no traceback
        sys.stderr.write(f"d0: {e}\n")
        return EXIT_FAILED
    with httpx.Client(headers={"User-Agent": USER_AGENT}) as client:
        if args.probe:
            # Writes no data; the stop file and cooldowns under <root>/_state still apply (and a 418 sets them).
            return probe(make_fetcher(root, client), sys.stdout)
        fh = configure_logging(root)
        try:
            fetcher = make_fetcher(root, client)
            if args.loop:
                return loop(root, fetcher, keys)
            return run_once(root, cast(JobName, args.once), fetcher, keys)
        finally:
            fh.close()


if __name__ == "__main__":
    sys.exit(main())
