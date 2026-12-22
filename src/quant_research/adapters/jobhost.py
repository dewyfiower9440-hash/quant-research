"""Host helpers for long-running job CLIs (bulk download, REST backfills): memory sampling via the
Win32 API or /proc, a timestamped log that works under pythonw (no console), atomic JSON status files.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

BELOW_NORMAL_PRIORITY_CLASS = 0x4000
NICE_INCREMENT = 10

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = (
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        )

    class _ProcessMemoryCountersEx(ctypes.Structure):
        _fields_ = (
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        )

    def memory_sample() -> dict[str, int]:
        """Available physical RAM and this process's private / working-set bytes (Win32 API)."""
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError(ctypes.get_last_error(), "GlobalMemoryStatusEx failed")
        counters = _ProcessMemoryCountersEx()
        counters.cb = ctypes.sizeof(_ProcessMemoryCountersEx)
        # GetCurrentProcess returns the pseudo-handle -1 as a 64-bit HANDLE; without explicit
        # restype/argtypes ctypes truncates it to a 32-bit int and the call fails.
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.K32GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
        kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
        if not kernel32.K32GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            raise OSError(ctypes.get_last_error(), "K32GetProcessMemoryInfo failed")
        return {
            "available_ram": int(status.ullAvailPhys),
            "private": int(counters.PrivateUsage),
            "working_set": int(counters.WorkingSetSize),
            "peak_working_set": int(counters.PeakWorkingSetSize),
        }

    def lower_priority() -> bool:
        """BelowNormal process priority (the collector keeps its share of the CPU)."""
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetPriorityClass.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.SetPriorityClass.restype = ctypes.c_int
        return bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS))

else:

    def memory_sample() -> dict[str, int]:
        """The same four keys from /proc (Linux): MemAvailable, RssAnon + VmSwap (private), VmRSS, VmHWM."""
        meminfo = Path("/proc/meminfo").read_text(encoding="ascii")
        status = Path("/proc/self/status").read_text(encoding="ascii")
        return proc_memory(meminfo, status)

    def lower_priority() -> bool:
        """Niceness +10, the POSIX counterpart of BelowNormal (the collector keeps its share of the CPU)."""
        os.nice(NICE_INCREMENT)
        return True


def _kib_fields(text: str) -> dict[str, int]:
    fields: dict[str, int] = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if len(parts) == 2 and parts[1] == "kB" and parts[0].isdigit():
            fields[name.strip()] = int(parts[0]) * 1024
    return fields


def proc_memory(meminfo: str, status: str) -> dict[str, int]:
    """The keys of the Windows sample from the texts of /proc/meminfo and /proc/self/status, in bytes. `private`
    is the anonymous resident memory plus what of it is swapped out: only pages a process has touched. Windows
    PrivateUsage is the commit charge, counted at allocation, so a Linux `private` is lower for the same program
    and the process-memory gates and recorded peaks are not comparable across the two (re-measure thresholds)."""
    mem, own = _kib_fields(meminfo), _kib_fields(status)
    for name, source in (("MemAvailable", mem), ("RssAnon", own), ("VmSwap", own), ("VmRSS", own), ("VmHWM", own)):
        if name not in source:
            raise OSError(f"memory sampling: {name} missing from /proc")
    return {
        "available_ram": mem["MemAvailable"],
        "private": own["RssAnon"] + own["VmSwap"],
        "working_set": own["VmRSS"],
        "peak_working_set": own["VmHWM"],
    }


THREADS_VARIABLE = "POLARS_MAX_THREADS"


def limit_polars_threads(n: int, *, program: str) -> bool:
    """Make a job CLI run with at most `n` Polars threads. Polars sizes its pool once, when it is imported, so a
    tool whose own imports already load it cannot set the variable in `main` (the measurement tools did, with no
    effect: E3 ran on 8 threads). When the variable is unset and the pool is larger than `n`, this sets it and starts
    the same program again with the same arguments (`os.execv`: same process id, same standard streams, the exit
    status is the new run's); the new run finds the variable and goes on. An inherited variable is respected
    whatever its value. Nothing restarts unless `program` (the tool's `__file__`) is the program this interpreter
    is running: a test or another tool that calls the tool's `main` is never replaced. True = the pool is within
    `n` or the caller's variable decides; False = the pool is larger and this was not the running program."""
    if THREADS_VARIABLE in os.environ:
        return True
    import polars as pl  # here, not at module level: the collectors' job CLIs import this module without Polars

    if pl.thread_pool_size() <= n:
        return True
    running = getattr(sys.modules.get("__main__"), "__file__", None)
    if running is None or Path(running).resolve() != Path(program).resolve():
        return False
    os.environ[THREADS_VARIABLE] = str(n)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])  # noqa: S606 - this interpreter, its own arguments


class Log:
    def __init__(self, path: Path | None) -> None:
        self._file: TextIO | None = None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._file = path.open("a", encoding="utf-8")

    def __call__(self, line: str) -> None:
        stamped = f"{datetime.now(UTC).isoformat(timespec='seconds')} {line}"
        if self._file is not None:
            self._file.write(stamped + "\n")
            self._file.flush()
        if sys.stdout is not None:  # pythonw (Task Scheduler) has no console
            # the console (cp949 on this machine) cannot show every symbol name; the file above keeps the real text
            encoding = sys.stdout.encoding or "utf-8"
            print(stamped.encode(encoding, "backslashreplace").decode(encoding), flush=True)

    def close(self) -> None:
        if self._file is not None:
            self._file.close()


def write_json(path: Path, body: Mapping[str, object]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(body, indent=1), encoding="utf-8")
    tmp.replace(path)
