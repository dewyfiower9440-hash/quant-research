"""Shared job-CLI helpers: status files are atomic, logs are timestamped, memory sampling works on Windows and Linux."""

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from quant_research.adapters.jobhost import Log, memory_sample, proc_memory, write_json


def test_write_json_replaces_the_file_atomically(tmp_path: Path) -> None:
    target = tmp_path / "progress.json"
    write_json(target, {"state": "running"})
    write_json(target, {"state": "done", "n": 2})
    assert json.loads(target.read_text(encoding="utf-8")) == {"state": "done", "n": 2}
    assert [p.name for p in tmp_path.iterdir()] == ["progress.json"]  # no temporary left behind


def test_log_appends_timestamped_lines(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "logs" / "job.log"
    log = Log(path)
    log("START a")
    log("END b")
    log.close()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [line.split(" ", 1)[1] for line in lines] == ["START a", "END b"]
    assert lines[0][:4].isdigit() and "+00:00" in lines[0]
    assert "START a" in capsys.readouterr().out


def test_log_escapes_characters_the_console_cannot_encode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp949", errors="strict")  # the Korean Windows console
    monkeypatch.setattr(sys, "stdout", console)
    path = tmp_path / "job.log"
    log = Log(path)
    log("[fundingRate 629/632] 币安人生USDT months=10")  # a listed symbol with CJK characters
    log.close()
    console.flush()
    assert "币安人生USDT" in path.read_text(encoding="utf-8")  # the file keeps the real name
    assert "\\u5e01" in raw.getvalue().decode("cp949")  # the console gets an escape, not a crash


def test_memory_sample_reports_this_process() -> None:
    mem = memory_sample()
    assert set(mem) == {"available_ram", "private", "working_set", "peak_working_set"}
    assert mem["available_ram"] > 0 and mem["private"] > 0
    assert mem["peak_working_set"] >= mem["working_set"] > 0


GROWTH = (
    "from quant_research.adapters.jobhost import memory_sample\n"
    "before = memory_sample()['private']\n"
    "block = bytearray(64 * 2**20)  # zero-filled: the pages are touched, so they count\n"
    "after = memory_sample()['private']\n"
    "print(after - before)\n"
    "del block\n"
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc exists on Linux only")
def test_memory_sample_private_grows_with_an_allocation() -> None:
    """In a child process of its own: inside a long-lived test worker the allocator hands memory that earlier tests
    freed back to the kernel in the background, and `private` fell by 3 to 17 MB between the two samples (the
    gate failed three times at 31.6 to 41.9 MB of growth; `docs/failures.md`). A fresh process has nothing to
    give back."""
    said = subprocess.run(  # noqa: S603 - this interpreter with a fixed script
        [sys.executable, "-c", GROWTH], capture_output=True, text=True, timeout=60, check=True
    )
    assert int(said.stdout) >= 48 * 2**20


MEMINFO = "MemTotal:        8000000 kB\nMemFree:          100000 kB\nMemAvailable:    5000000 kB\n"
STATUS = "Name:\tpython\nVmHWM:\t  300000 kB\nVmRSS:\t  250000 kB\nRssAnon:\t  200000 kB\nVmSwap:\t    1000 kB\n"


def test_proc_memory_reads_the_kernel_fields_in_bytes() -> None:
    assert proc_memory(MEMINFO, STATUS) == {
        "available_ram": 5_000_000 * 1024,
        "private": 201_000 * 1024,
        "working_set": 250_000 * 1024,
        "peak_working_set": 300_000 * 1024,
    }


LOWER = (
    "import os\n"
    "from quant_research.adapters.jobhost import lower_priority\n"
    "before = os.nice(0)\n"
    "print(lower_priority(), os.nice(0) - before)\n"
)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX nice; Windows sets BelowNormal through the Win32 API")
def test_lower_priority_raises_the_niceness_of_its_own_process_only() -> None:
    """Long research jobs leave the CPU to the collectors (Windows: BelowNormal; POSIX: nice +10). It runs in a
    child process: a test must not lower the priority of the test runner."""
    said = subprocess.run(  # noqa: S603 - this interpreter with a fixed script
        [sys.executable, "-c", LOWER], capture_output=True, text=True, timeout=60, check=True
    )
    assert said.stdout.split() == ["True", "10"]


def test_proc_memory_names_a_missing_field() -> None:
    with pytest.raises(OSError, match="RssAnon"):
        proc_memory(MEMINFO, STATUS.replace("RssAnon", "Other"))
