"""HTTP adapter with the D0 guard rails: stop file (418), per-venue cooldown (429), header-based skipping,
Upbit Remaining-Req pacing, bounded retries for transient errors. No API keys of its own: a keyed job (data
expansion 2: the Upbit wallet, Coinalyze) passes its auth header per call, and every error text is redacted."""

from __future__ import annotations

import json
import os
import random
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn, Protocol, cast

import httpx
import structlog

from quant_research.d0 import store
from quant_research.d0.budget import (
    BINANCE_IP_WEIGHT_LIMIT_1M,
    D0_WEIGHT_CAP_1M,
    ENDPOINTS,
    SKIP_ABOVE_USED_RATIO,
    Decision,
    Venue,
    backoff_s,
    classify,
    parse_remaining_req,
    upbit_wait_s,
    used_weight_1m,
)
from quant_research.d0.keys import Secret, redact

log = structlog.get_logger(__name__)

BASE: dict[str, str] = {
    "fapi": "https://fapi.binance.com",
    "eapi": "https://eapi.binance.com",
    "upbit": "https://api.upbit.com",
    "bithumb": "https://api.bithumb.com",
    "coinalyze": "https://api.coinalyze.net",
    "deribit": "https://www.deribit.com",
}
_UPBIT_ERROR_NAME = re.compile(r"[a-z_]{1,64}")
BODY_REDACT_CHARS = 4096  # head of an error body that is redacted before it is cut to 200 characters


def _upbit_error_name(r: httpx.Response) -> str:
    """`: <name>` of an Upbit error answer (`{"error": {"name": "no_authorization_ip", ...}}`), only when the name
    is a plain lower-case identifier; nothing else of the body is kept."""
    try:
        body: object = r.json()
    except ValueError:
        return ""
    error = cast(dict[str, object], body).get("error") if isinstance(body, dict) else None
    name = cast(dict[str, object], error).get("name") if isinstance(error, dict) else None
    return f": {name}" if isinstance(name, str) and _UPBIT_ERROR_NAME.fullmatch(name) else ""


STOP_STATE = "STOP-418"
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_RETRIES = 2
EXIT_STOPPED = 3  # same code as cli.EXIT_STOPPED
LEDGER_LOCK_TRIES = 300  # x 10 ms
LEDGER_LOCK_STALE_S = 5.0


class Clock(Protocol):
    def now_ns(self) -> int: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now_ns(self) -> int:
        return time.time_ns()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class D0Error(RuntimeError):
    """Base error of the D0 collector."""


class HardStopError(D0Error):
    """HTTP 418 seen now or earlier (stop file present): every job stops until a person removes the file."""


class CycleSkippedError(D0Error):
    """This cycle stops early (cooldown, header over 60 %, or a 429 just now). Not a failure."""


class CallFailedError(D0Error):
    """A call failed after its bounded retries (or with a non-retryable 4xx). `transient` is True for the first
    kind (transport errors, 5xx: the venue or the network is in trouble) and False for an answer that will not
    change by asking again (a 4xx, a body that is not JSON)."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


@dataclass(frozen=True, slots=True)
class Response:
    endpoint: str
    status: int
    body: store.Json
    headers: Mapping[str, str]
    recv_ns: int
    sent_ns: int
    size: int


class CycleSkippedAfterError(CycleSkippedError):
    """The response is good but the IP's used weight is over 60 %: keep this response, send nothing more."""

    def __init__(self, reason: str, response: Response) -> None:
        super().__init__(reason)
        self.response = response


def base_for(path: str, venue: Venue = "binance") -> str:
    """The host of an endpoint: every venue but Binance by venue, Binance by path (`/fapi/` and `/futures/data/` on
    the futures host, `/eapi/` on the options host)."""
    if venue != "binance":
        return BASE[venue]
    if path.startswith(("/fapi/", "/futures/")):
        return BASE["fapi"]
    if path.startswith("/eapi/"):
        return BASE["eapi"]
    raise ValueError(f"no Binance host for {path!r}")


@dataclass
class Guard:
    """Shared state checks; reads and writes only <root>/_state and <root>/alerts.log."""

    root: Path
    clock: Clock

    @property
    def stop_flag(self) -> Path:
        """Second stop marker outside _state, written when the stop file itself could not be written."""
        return self.root / f"{STOP_STATE}.flag"

    def check_stop(self) -> None:
        if self.stop_flag.exists():
            raise HardStopError(f"D0 stopped by an earlier HTTP 418 (remove {self.stop_flag})")
        st = store.load_state(self.root, STOP_STATE)
        if st is not None:
            raise HardStopError(f"D0 stopped by an earlier HTTP 418: {st.get('reason')} (remove {STOP_STATE}.json)")

    def write_stop_flag(self, reason: str) -> None:
        with self.stop_flag.open("w", encoding="utf-8") as fh:
            fh.write(reason + "\n")

    def cooldown_until_ns(self, key: str) -> int:
        """`key` is a venue, or an endpoint's own cooldown key (`upbit-wallet`, budget.Endpoint.cooldown_key)."""
        st = store.load_state(self.root, f"cooldown-{key}")
        until = st.get("until_ns") if st else None
        return until if isinstance(until, int) else 0

    def check_cooldown(self, key: str) -> None:
        until = self.cooldown_until_ns(key)
        if until > self.clock.now_ns():
            raise CycleSkippedError(f"{key} cooldown until {until}")

    def set_cooldown(self, key: str, wait_s: float, reason: str) -> None:
        until = self.clock.now_ns() + int(wait_s * 1e9)
        store.save_state(self.root, f"cooldown-{key}", {"until_ns": until, "reason": reason})

    def hard_stop(self, reason: str) -> None:
        store.save_state(self.root, STOP_STATE, {"at_ns": self.clock.now_ns(), "reason": reason})
        self.alert("critical", reason)

    # --- shared Binance weight ledger: one append-only file per UTC minute, read by every D0 process ----------

    def _ledger(self, minute: int) -> Path:
        return self.root / "_state" / "weight" / f"{minute}.log"

    def minute_weight(self, minute: int) -> int:
        path = self._ledger(minute)
        if not path.exists():
            return 0
        return sum(int(x) for x in path.read_text(encoding="utf-8").split() if x.isdigit())

    def add_weight(self, minute: int, weight: int) -> None:
        path = self._ledger(minute)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{weight}\n")
        for old in path.parent.glob("*.log"):
            stem = old.stem
            if stem.isdigit() and int(stem) < minute - 10:
                try:
                    old.unlink(missing_ok=True)
                except OSError as e:  # another process deleting it at the same time: harmless
                    log.warning("d0.ledger_prune_failed", path=str(old), error=repr(e))

    def reserve(self, minute: int, weight: int, cap: int) -> int | None:
        """Atomically (under a lock file) check the minute's ledger and record `weight` BEFORE the request is
        sent. Returns None when reserved, or the projected total when it would exceed `cap` (nothing recorded).
        Every attempt is counted as sent, whatever its outcome."""
        lock = self.root / "_state" / "weight" / ".lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(LEDGER_LOCK_TRIES):
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    age_s = time.time() - lock.stat().st_mtime
                except FileNotFoundError:
                    continue
                if age_s > LEDGER_LOCK_STALE_S:  # holder died between open and unlink
                    lock.unlink(missing_ok=True)
                else:
                    self.clock.sleep(0.01)
                continue
            os.close(fd)
            try:
                total = self.minute_weight(minute) + weight
                if total > cap:
                    return total
                self.add_weight(minute, weight)
                return None
            finally:
                lock.unlink(missing_ok=True)
        raise CycleSkippedError("weight ledger lock is busy; skipping this cycle")

    def alert(self, severity: str, detail: str) -> None:
        line = json.dumps(
            {"at_ns": self.clock.now_ns(), "severity": severity, "key": "d0", "detail": detail}, ensure_ascii=False
        )
        path = self.root / "alerts.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        log.error("d0.alert", severity=severity, detail=detail)


@dataclass
class Fetcher:
    client: httpx.Client
    guard: Guard
    clock: Clock
    jitter: Callable[[], float] = field(default=random.random)
    exit_process: Callable[[int], object] = field(default=os._exit)  # 418 + failed stop-file write
    weight_used: int = 0  # Binance weight of the calls this run actually sent
    calls: dict[str, int] = field(default_factory=dict[str, int])
    stopped: str | None = None  # set on 418 before the stop file is written
    # `X-MBX-USED-WEIGHT-1M` as Binance reported it in this run: the last value and the largest (None: no header)
    ip_used_last: int | None = None
    ip_used_max: int | None = None
    _ip_used: dict[int, int] = field(default_factory=dict[int, int], repr=False)  # last header value per minute

    def _minute(self) -> int:
        return self.clock.now_ns() // 60_000_000_000

    def _precheck(self, endpoint: str, ep_weight: int, venue: Venue, cooldown_key: str) -> None:
        """Before every attempt (first try and retries): in-process stop flag, stop file, venue cooldown, and for
        Binance the minute's projected weight: all D0 processes' sent weight (shared ledger) + this call against
        the 120 cap, and the IP's last `X-MBX-USED-WEIGHT-1M` + this call against 60 % of 2400. A call that would
        cross either skips the cycle."""
        if self.stopped is not None:
            raise HardStopError(self.stopped)
        self.guard.check_stop()
        self.guard.check_cooldown(cooldown_key)
        if venue == "binance":
            # Documented weight 0 is reserved as 1: unmeasured, and insuranceBalance's documented 1 proved to be 40
            w = max(1, ep_weight)
            minute = self._minute()
            ip = self._ip_used.get(minute)
            if ip is not None and ip + w > SKIP_ABOVE_USED_RATIO * BINANCE_IP_WEIGHT_LIMIT_1M:
                raise CycleSkippedError(f"{endpoint}: would bring the IP to {ip + w} this minute")
            over = self.guard.reserve(minute, w, D0_WEIGHT_CAP_1M)  # last check: it records on success
            if over is not None:
                raise CycleSkippedError(f"{endpoint}: would bring D0 to {over}/{D0_WEIGHT_CAP_1M} this minute")

    def _count(self, endpoint: str, ep_weight: int) -> None:
        self.calls[endpoint] = self.calls.get(endpoint, 0) + 1
        self.weight_used += ep_weight

    def _hard_stop(self, reason: str) -> NoReturn:
        self.stopped = reason
        try:
            self.guard.hard_stop(reason)
        except OSError as e:
            log.critical("d0.stop_file_failed", reason=reason, error=repr(e))
            sys.stderr.write(f"D0 HARD STOP: {reason}; stop file not written: {e!r}\n")
            try:  # a second marker outside _state, so the next scheduled run stops too
                self.guard.write_stop_flag(reason)
            except OSError as e2:
                log.critical("d0.stop_flag_failed", error=repr(e2))
            self.exit_process(EXIT_STOPPED)  # end this process now whatever was written
        raise HardStopError(reason)

    def get(
        self,
        endpoint: str,
        params: Mapping[str, str | int] | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        secrets: Sequence[Secret] = (),
    ) -> Response:
        """One call with the guard rails. `headers` (a keyed call's auth header) belong to this call only;
        every error text goes through `keys.redact` with `secrets`, and a keyed call's errors chain nothing (an
        httpx error's request object carries the header). Cooldowns use the endpoint's cooldown key."""
        ep = ENDPOINTS[endpoint]
        url = base_for(ep.path, ep.venue) + ep.path
        # a keyed call is sent once: its header carries a one-time nonce (Upbit answers a reused one with 401
        # `nonce_used`), so a 5xx or transport error fails the call and the next run tries again (review, data-x2)
        retries = 0 if ep.private else MAX_RETRIES
        attempt = 0
        while True:
            self._precheck(endpoint, ep.weight, ep.venue, ep.cooldown_key)
            sent = self.clock.now_ns()
            # A keyed call's error is raised after the `except` block: raised inside it (even `from None`), the
            # httpx error and its request, auth header included, stay reachable as __context__ (security audit).
            r: httpx.Response | None = None
            failure = ""
            try:
                r = self.client.get(url, params=dict(params or {}), headers=dict(headers or {}), timeout=TIMEOUT)
            except httpx.TransportError as e:
                self._count(endpoint, ep.weight)  # the ledger already holds it (reserved before sending)
                if attempt < retries:
                    self.clock.sleep(backoff_s(attempt, jitter=self.jitter()))
                    attempt += 1
                    continue
                failure = f"{endpoint}: transport error after {attempt + 1} tries: {redact(repr(e), secrets)}"
                if not ep.private:
                    raise CallFailedError(failure, transient=True) from e
            except httpx.HTTPError as e:  # DecodingError, TooManyRedirects ...: not transient, not a crash either
                self._count(endpoint, ep.weight)
                failure = f"{endpoint}: {type(e).__name__}: {redact(str(e), secrets)}"
                if not ep.private:
                    raise CallFailedError(failure) from e
            if r is None:
                raise CallFailedError(failure)
            recv = self.clock.now_ns()
            rheaders = {k.lower(): v for k, v in r.headers.items()}
            outcome = classify(r.status_code, rheaders, venue=ep.venue, private=ep.private)
            if outcome.decision is Decision.HARD_STOP:  # before any other write: nothing may get in its way
                self._hard_stop(f"{outcome.reason} on {endpoint}")
            self._count(endpoint, ep.weight)
            used = used_weight_1m(rheaders)
            if used is not None and ep.venue == "binance":
                self._ip_used[self._minute()] = used
                self.ip_used_last = used
                self.ip_used_max = used if self.ip_used_max is None else max(self.ip_used_max, used)
            if outcome.decision is Decision.COOLDOWN:
                reason = outcome.reason + _upbit_error_name(r) if ep.private else outcome.reason
                self.guard.set_cooldown(ep.cooldown_key, outcome.wait_s, reason)
                self.guard.alert("warn", f"{reason} on {endpoint}; {ep.cooldown_key} cooldown {outcome.wait_s:.0f}s")
                raise CycleSkippedError(reason)
            if outcome.decision is Decision.RETRY:
                if attempt >= retries:
                    raise CallFailedError(f"{endpoint}: {outcome.reason} after {attempt + 1} tries", transient=True)
                self.clock.sleep(backoff_s(attempt, jitter=self.jitter()))
                attempt += 1
                continue
            if outcome.decision is Decision.FAIL:
                body = redact(r.text[:BODY_REDACT_CHARS], secrets)[:200]
                raise CallFailedError(f"{endpoint}: {outcome.reason} body={body!r}")
            resp = self._finish(endpoint, ep.venue, r, rheaders, sent=sent, recv=recv)
            if outcome.decision is Decision.SKIP_CYCLE:
                log.warning("d0.cycle_skipped", endpoint=endpoint, reason=outcome.reason)
                raise CycleSkippedAfterError(outcome.reason, resp)
            return resp

    def _finish(
        self, endpoint: str, venue: Venue, r: httpx.Response, headers: Mapping[str, str], *, sent: int, recv: int
    ) -> Response:
        """Parse a good response; on Upbit wait for the next second when the group's budget is below half."""
        try:
            body: store.Json = r.json()
        except ValueError as e:
            raise CallFailedError(f"{endpoint}: response is not JSON") from e
        if venue == "upbit":
            _, remaining = parse_remaining_req(headers.get("remaining-req"))
            wait = upbit_wait_s(remaining, now_s=self.clock.now_ns() / 1e9)
            if wait > 0:
                self.clock.sleep(wait)
        return Response(endpoint, r.status_code, body, headers, recv, sent, len(r.content))
