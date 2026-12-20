"""Storage: atomic gzip part files, daily compaction, JSON state, single-run locks.

Layout under the D0 root (never under qr-data/raw):
    <root>/<source>/YYYY-MM-DD.jsonl.gz          daily file (multi-member gzip), written by `compact_day`
    <root>/<source>/_parts/YYYY-MM-DD/<ns>.jsonl.gz   one part per run, written atomically
    <root>/_state/*.json                          cursors, cooldowns, the 418 stop file
    <root>/_state/locks/<job>.lock                one running instance per job

Each part starts with a header line (same keys as quant_research/capture/segment.py's header plus
`part_id` and `job`); every record carries recv_ns, offset_ms, clock_suspect (segment.py) plus
exchange_ts_ms and collector_version, which the D0 brief asks for on every record.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import sys
import time
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import cast

FORMAT_VERSION = 2  # matches quant_research.capture.segment.FORMAT_VERSION (offset always recorded)
COLLECTOR_VERSION = "d0-0.2.0"  # 0.1.0: the collector outside the repository (C:/dev/auto/code-d0), git_sha null

type Json = bool | int | float | str | list[Json] | dict[str, Json] | None


class StoreError(RuntimeError):
    """A storage invariant was violated (bad root, unreadable state)."""


class LockedError(RuntimeError):
    """Another run of the same job holds the lock."""


BUILD_SHA_FILE = "_build_sha.txt"  # written into the D0 environment by the install procedure (docs/d0.md)
_SHA = re.compile(r"[0-9a-f]{40}")


def repo_root() -> Path:
    """The checkout this module sits in when it runs from a working tree (`src/quant_research/d0/store.py`).
    In a copied install (the D0 environment) this is a folder of the environment without a `.git`."""
    return Path(__file__).resolve().parents[3]


def as_sha(text: str) -> str | None:
    """A commit id as 40 lower-case hex digits, or None for anything else (an empty or NUL-filled file, a tag)."""
    value = text.strip().lower()
    return value if _SHA.fullmatch(value) else None


def build_sha(prefix: Path) -> str | None:
    """The commit an environment was installed from: `<prefix>/_build_sha.txt`. None when the file is missing,
    unreadable or not a commit id. The whole file is the commit id (white space around it and a UTF-8 byte order
    mark, which Windows tools add, are dropped); `tools/register_d0_task.ps1` judges the file by the same rule."""
    try:
        return as_sha((prefix / BUILD_SHA_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError):
        return None


def git_sha(repo: Path) -> str | None:
    """HEAD of `repo` without spawning git (.git/HEAD -> ref file or packed-refs), None when it cannot be read.

    The same reading as `capture.run.git_sha` (not imported: that module is the whole T0 collector), except that
    a missing or broken checkout gives None instead of raising: a header field must not stop a collection run.
    """
    own = shared = repo / ".git"
    try:
        if own.is_file():  # a linked work tree: `gitdir: <its folder>`, whose `commondir` names the shared one
            pointer = own.read_text(encoding="utf-8").strip()
            if not pointer.startswith("gitdir: "):
                return None
            own = shared = repo / pointer[8:]
            common = own / "commondir"
            if common.exists():
                shared = own / common.read_text(encoding="utf-8").strip()
        head = (own / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return as_sha(head)
        ref = head[5:]
        for base in dict.fromkeys((own, shared)):
            ref_file = base / ref
            if ref_file.exists():
                return as_sha(ref_file.read_text(encoding="utf-8"))
        packed = shared / "packed-refs"
        for line in packed.read_text(encoding="utf-8").splitlines() if packed.exists() else []:
            sha, _, name = line.partition(" ")
            if name == ref:
                return as_sha(sha)
    except (OSError, ValueError):  # ValueError: text that is not UTF-8, or a pointer with a NUL in its path
        return None
    return None


def resolve_sha(prefix: Path, repo: Path) -> str | None:
    """The commit of the running code: the environment's build file first (a copied install has no checkout and
    its code does not follow the working tree), then the checkout's `.git`; None when neither names a commit."""
    return build_sha(prefix) or git_sha(repo)


@cache
def checkout_sha() -> str | None:
    """The commit this process runs (read once per process: a run writes many parts)."""
    return resolve_sha(Path(sys.prefix), repo_root())


def check_root(root: Path) -> Path:
    """Refuse any root inside a `raw` directory (D0 output must never land under qr-data/raw) and any root inside
    a git work tree (data is never written into a repository, this one included)."""
    resolved = root.resolve()
    if any(part.lower() == "raw" for part in resolved.parts):
        raise StoreError(f"D0 root {resolved} is inside a 'raw' directory; refusing to write there")
    for folder in (resolved, *resolved.parents):
        if (folder / ".git").exists():
            raise StoreError(f"D0 root {resolved} is inside the git work tree {folder}; refusing to write there")
    return resolved


@dataclass(frozen=True, slots=True)
class Record:
    recv_ns: int
    offset_ms: float | None
    clock_suspect: bool
    exchange_ts_ms: int | None
    payload: Json

    def to_json(self) -> dict[str, Json]:
        return {
            "recv_ns": self.recv_ns,
            "exchange_ts_ms": self.exchange_ts_ms,
            "offset_ms": self.offset_ms,
            "clock_suspect": self.clock_suspect,
            "collector_version": COLLECTOR_VERSION,
            "payload": self.payload,
        }


def _dumps(obj: Mapping[str, Json]) -> bytes:
    return (json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


SHARING_RETRIES = 50  # x 20 ms: on Windows a file another process holds open cannot be replaced or deleted
SHARING_WAIT_S = 0.02


def retry_sharing[T](op: Callable[[], T]) -> T:
    """Run a replace / unlink / read that may hit a Windows sharing violation (PermissionError) while another
    D0 process has the file open for a few ms; bounded, then the last error propagates."""
    for _ in range(SHARING_RETRIES - 1):
        try:
            return op()
        except PermissionError:
            time.sleep(SHARING_WAIT_S)
    return op()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with tmp.open("xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        retry_sharing(lambda: os.replace(tmp, path))
    finally:
        if tmp.exists():
            tmp.unlink()


def utc_day(t_ns: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t_ns // 1_000_000_000))


def write_part(root: Path, source: str, job: str, records: Iterable[Record], *, now_ns: int) -> Path | None:
    """Write one run's records of a source as an atomic gzip part file. None when there is nothing to write."""
    rows = list(records)
    if not rows:
        return None
    part_id = f"{now_ns}-{os.getpid()}"
    header: dict[str, Json] = {
        "header": {
            "format": FORMAT_VERSION,
            "source": source,
            "collector_version": COLLECTOR_VERSION,
            "git_sha": checkout_sha(),
            "created_ns": now_ns,
            "pid": os.getpid(),
            "part_id": part_id,
            "job": job,
        }
    }
    body = b"".join([_dumps(header), *(_dumps(r.to_json()) for r in rows)])
    path = root / source / "_parts" / utc_day(now_ns) / f"{part_id}.jsonl.gz"
    _atomic_write(path, gzip.compress(body, compresslevel=6, mtime=0))
    return path


def _part_ids_in(path: Path) -> set[str]:
    ids: set[str] = set()
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith('{"header"'):
                header = json.loads(line)["header"]
                ids.add(str(header.get("part_id")))
    return ids


def compact_day(root: Path, source: str, day: str) -> int:
    """Concatenate a finished day's parts into <source>/<day>.jsonl.gz (atomic), then delete the parts.

    Idempotent: when the daily file already exists (late parts, or a crash after the replace), parts whose
    part_id is already in it are not appended again. Returns the number of parts appended.
    """
    parts_dir = root / source / "_parts" / day
    if not parts_dir.is_dir():
        return 0
    parts = sorted(p for p in parts_dir.glob("*.jsonl.gz"))
    daily = root / source / f"{day}.jsonl.gz"
    existing = daily.read_bytes() if daily.exists() else b""
    have: set[str] = _part_ids_in(daily) if existing else set[str]()
    fresh = [p for p in parts if p.name.removesuffix(".jsonl.gz") not in have]
    if fresh:
        _atomic_write(daily, existing + b"".join(p.read_bytes() for p in fresh))
    for p in parts:
        p.unlink()
    # A temporary file left by a killed run (the day is finished, so nothing is still writing it)
    for tmp in parts_dir.glob(".*.tmp"):
        tmp.unlink()
    parts_dir.rmdir()
    return len(fresh)


def compact_finished(root: Path, *, today: str) -> int:
    """Compact every source's finished days. A failing (source, day) does not stop the others; the failures
    are raised together at the end so the run still reports failure."""
    n = 0
    failures: list[str] = []
    for source_dir in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_")):
        if source_dir.name == "logs":
            continue
        for day in finished_days(root, source_dir.name, today=today):
            try:
                n += compact_day(root, source_dir.name, day)
            except (OSError, EOFError, ValueError) as e:  # EOFError / ValueError: a truncated daily gzip
                failures.append(f"{source_dir.name}/{day}: {e!r}")
    if failures:
        raise StoreError(f"compaction failed for {len(failures)} source-day(s): {'; '.join(failures)}")
    return n


def finished_days(root: Path, source: str, *, today: str) -> list[str]:
    base = root / source / "_parts"
    if not base.is_dir():
        return []
    return sorted(d.name for d in base.iterdir() if d.is_dir() and d.name < today)


def read_records(path: Path) -> Iterator[dict[str, Json]]:
    """All non-header lines of a part or daily file (used by tests and the port check)."""
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            obj = json.loads(line)
            if isinstance(obj, dict) and "header" not in obj:
                yield obj


# --- JSON state -----------------------------------------------------------------------------------------


def state_path(root: Path, name: str) -> Path:
    return root / "_state" / f"{name}.json"


def load_state(root: Path, name: str) -> dict[str, Json] | None:
    path = state_path(root, name)
    if not path.exists():
        return None
    try:
        obj = json.loads(retry_sharing(lambda: path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None  # cleared between the exists() check and the read
    except (OSError, json.JSONDecodeError) as e:
        raise StoreError(f"state file {path} is unreadable") from e
    if not isinstance(obj, dict):
        raise StoreError(f"state file {path} is not a JSON object")
    return cast(dict[str, Json], obj)


def save_state(root: Path, name: str, obj: Mapping[str, Json]) -> None:
    _atomic_write(state_path(root, name), json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"))


def record_gap(root: Path, job: str, *, start_ns: int | None, end_ns: int, cause: str) -> Path:
    """Append one collection gap of `job` to `<root>/_gaps/d0-<job>.jsonl` in the collectors' line format (the
    fields of T0's `capture.recovery.Gap`: source, start_ns, end_ns, cause[:detail]), so `Catalog.import_gaps`
    loads it into the catalog `gap` table like T0's (fundfix 8-b). D0 never imports capture or catalog."""
    path = root / "_gaps" / f"d0-{job}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"source": f"d0.{job}", "start_ns": start_ns, "end_ns": end_ns, "cause": cause})
    with path.open("ab") as fh:
        fh.write((line + "\n").encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    return path


def clear_state(root: Path, name: str) -> None:
    path = state_path(root, name)
    if path.exists():
        path.unlink()


# --- locks ----------------------------------------------------------------------------------------------


def since_boot_ns() -> int:
    """Time since this boot. Linux: CLOCK_BOOTTIME (suspended time included). Windows: `GetTickCount64`
    (milliseconds since boot, sleep and hibernation included; `time.monotonic` is QueryPerformanceCounter on this
    Python, whose behaviour over hibernation is not documented). A lock older than this was written before the
    boot, so its holder is gone (F-025). After a Fast Startup power-on the count is not reset: the rule then does
    nothing and the stale age alone applies."""
    if sys.platform == "win32":
        import ctypes

        tick = ctypes.windll.kernel32.GetTickCount64
        tick.restype = ctypes.c_ulonglong
        return int(tick()) * 1_000_000
    if sys.platform.startswith("linux"):
        return time.clock_gettime_ns(time.CLOCK_BOOTTIME)  # suspended time included, as GetTickCount64
    return time.monotonic_ns()


@contextmanager
def job_lock(
    root: Path, job: str, *, now_ns: int, stale_after_s: float, uptime_ns: int | None = None
) -> Generator[Path]:
    """Exclusive create of <root>/_state/locks/<job>.lock. A lock older than `stale_after_s` (a crashed run)
    is taken over; a younger one raises LockedError so a second run of the same job does nothing. A lock older
    than the machine's uptime (`uptime_ns`, default this boot's) is taken over too: a reboot killed its holder
    (F-025, 2026-12-09: the 09:07 KST 1h slot was refused by the lock of a run the 08:52 restart killed)."""
    since_boot = since_boot_ns() if uptime_ns is None else uptime_ns
    path = root / "_state" / "locks" / f"{job}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                held_ns = int(retry_sharing(lambda: path.read_text(encoding="utf-8")).split()[0])
            except FileNotFoundError:
                continue  # released meanwhile: try again
            except (OSError, ValueError, IndexError):
                # just created and not written yet, or unreadable: judge by its age on disk, never by 0
                try:
                    held_ns = path.stat().st_mtime_ns
                except FileNotFoundError:
                    continue
            age_ns = now_ns - held_ns
            if age_ns / 1e9 < stale_after_s and age_ns <= since_boot:  # young, and written during this boot
                raise LockedError(f"job {job} is already running (lock {path})") from None
            retry_sharing(lambda: path.unlink(missing_ok=True))
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"{now_ns} {os.getpid()}\n")
        try:
            yield path
        finally:
            retry_sharing(lambda: path.unlink(missing_ok=True))
        return
    raise LockedError(f"job {job}: could not take over a stale lock {path}")
