"""perf1: `limit_polars_threads` makes the thread limit real. Polars sizes its pool when it is imported, so a tool
that sets POLARS_MAX_THREADS afterwards changes nothing; the helper starts the program again with the variable set.
Each case runs a small program in a child process and reads what it printed."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROGRAM = """
import os
import sys
from pathlib import Path

import polars as pl

from quant_research.adapters.jobhost import limit_polars_threads

with Path(sys.argv[1]).open("a", encoding="utf-8") as starts:
    starts.write("start\\n")
said = limit_polars_threads(2, program=__file__ if sys.argv[2] == "own" else sys.argv[2])
print(pl.thread_pool_size(), os.environ.get("POLARS_MAX_THREADS"), said, sys.argv[3:])
sys.exit(7)
"""
# the CPUs this process may run on: Polars sizes its pool by them, not by the machine's count (review of perf1:
# under `taskset -c 0-2` the pool is 3 on an 8-thread machine)
CORES = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
many_cores = pytest.mark.skipif(CORES <= 2, reason="a pool of two threads or fewer never exceeds the limit")


def run_program(tmp_path: Path, env_value: str | None, program: str = "own") -> tuple[list[str], int]:
    """What the program printed (pool size, the variable, the helper's answer, the arguments) and its start count."""
    script = tmp_path / "program.py"
    script.write_text(PROGRAM, encoding="utf-8")
    starts = tmp_path / "starts.txt"
    env = {k: v for k, v in os.environ.items() if k != "POLARS_MAX_THREADS"}
    if env_value is not None:
        env["POLARS_MAX_THREADS"] = env_value
    done = subprocess.run(  # noqa: S603 - the interpreter running this test, a script written above
        [sys.executable, str(script), str(starts), program, "--flag", "two words"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 7, done.stderr  # the program's own exit status, also after a restart
    return done.stdout.strip().split(" ", 3), len(starts.read_text(encoding="utf-8").splitlines())


@many_cores
def test_a_program_started_without_the_variable_ends_up_with_the_limited_pool(tmp_path: Path) -> None:
    said, starts = run_program(tmp_path, None)
    assert said == ["2", "2", "True", "['--flag', 'two words']"]  # the arguments survive the restart
    assert starts == 2  # restarted once, and only once


@pytest.mark.parametrize("value", ["1", "3"])
def test_an_inherited_variable_is_respected_and_nothing_restarts(tmp_path: Path, value: str) -> None:
    said, starts = run_program(tmp_path, value)
    assert said[:3] == [value, value, "True"]
    assert starts == 1


@many_cores
def test_a_caller_that_is_not_the_running_program_is_never_restarted(tmp_path: Path) -> None:
    """A test that calls a tool's `main` in its own process must not have that process replaced."""
    said, starts = run_program(tmp_path, None, program=str(tmp_path / "another_tool.py"))
    assert said[:3] == [str(CORES), "None", "False"]
    assert starts == 1


def test_a_pool_already_within_the_limit_needs_no_restart(tmp_path: Path) -> None:
    script = tmp_path / "small.py"
    script.write_text(
        "import polars as pl\n"
        "from quant_research.adapters.jobhost import limit_polars_threads\n"
        "print(limit_polars_threads(pl.thread_pool_size(), program=__file__))\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "POLARS_MAX_THREADS"}
    done = subprocess.run(  # noqa: S603 - the interpreter running this test, a script written above
        [sys.executable, str(script)], env=env, capture_output=True, text=True, timeout=120, check=True
    )
    assert done.stdout.split() == ["True"]
