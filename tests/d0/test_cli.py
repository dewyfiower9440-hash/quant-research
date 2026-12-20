"""The command line of the D0 collector: a refused root, and the exit code of each way a run can end.
No network: a refused root returns before any client exists, the runs use a mock transport."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from quant_research.d0 import cli, store
from quant_research.d0.jobs import RUNNERS, JobName, Run
from quant_research.d0.net import CallFailedError, CycleSkippedError, Fetcher, Guard, SystemClock


def fetcher(root: Path) -> tuple[Fetcher, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def refuse(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(500)

    clock = SystemClock()
    return Fetcher(
        client=httpx.Client(transport=httpx.MockTransport(refuse)), guard=Guard(root, clock), clock=clock
    ), seen


def with_job(monkeypatch: pytest.MonkeyPatch, job: JobName, body: Callable[[Run], object]) -> None:
    monkeypatch.setitem(RUNNERS, job, body)


@pytest.mark.parametrize("mode", [["--once", "1m"], ["--loop"], ["--probe"]])
def test_a_root_inside_the_repository_ends_with_exit_2_and_one_line(
    mode: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    repo = store.repo_root()
    before = {p.name for p in repo.iterdir()}
    assert cli.main(["--root", str(repo / "d0-out"), *mode]) == cli.EXIT_FAILED == 2
    err = capsys.readouterr().err
    assert err.startswith("d0: ")
    assert "git work tree" in err
    assert err.count("\n") == 1  # one line, no traceback
    assert not (repo / "d0-out").exists()  # nothing was created: no root, no logs folder, no state
    # other test workers may drop their own files here meanwhile (.coverage.<host>.<pid>.* under xdist + cov)
    created = {p.name for p in repo.iterdir()} - before
    assert not {name for name in created if not name.startswith(".coverage")}


def test_a_root_inside_raw_ends_with_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--root", str(tmp_path / "raw" / "d0"), "--once", "1d"]) == cli.EXIT_FAILED
    assert "'raw' directory" in capsys.readouterr().err
    assert not (tmp_path / "raw").exists()


def test_the_default_root_is_outside_every_repository() -> None:
    assert cli.DEFAULT_ROOT.name == "d0"  # <data root>/d0, the data root as paths.default_data_root at import
    assert store.repo_root() not in (cli.DEFAULT_ROOT, *cli.DEFAULT_ROOT.parents)


def test_a_finished_run_exits_0(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[JobName] = []
    with_job(monkeypatch, "1m", lambda run: ran.append(run.job))
    f, seen = fetcher(tmp_path)
    assert cli.run_once(tmp_path, "1m", f) == cli.EXIT_OK == 0
    assert ran == ["1m"]
    assert seen == []
    assert not (tmp_path / "_state" / "locks" / "1m.lock").exists()  # the lock is released


def test_a_skipped_cycle_exits_0(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def skip(run: Run) -> None:
        raise CycleSkippedError("cooldown")

    with_job(monkeypatch, "1h", skip)
    assert cli.run_once(tmp_path, "1h", fetcher(tmp_path)[0]) == cli.EXIT_OK


@pytest.mark.parametrize(
    "error", [CallFailedError("503 after retries"), store.StoreError("bad state"), OSError("disk"), ValueError("shape")]
)
def test_a_failed_run_exits_2_and_releases_the_lock(
    error: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(run: Run) -> None:
        raise error

    with_job(monkeypatch, "1d", fail)
    assert cli.run_once(tmp_path, "1d", fetcher(tmp_path)[0]) == cli.EXIT_FAILED == 2
    assert not (tmp_path / "_state" / "locks" / "1d.lock").exists()


def test_an_unexpected_error_is_not_swallowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def bug(run: Run) -> None:
        raise KeyError("a programming error")

    with_job(monkeypatch, "1m", bug)
    with pytest.raises(KeyError):
        cli.run_once(tmp_path, "1m", fetcher(tmp_path)[0])


def test_exit_codes_are_the_documented_ones() -> None:
    assert (cli.EXIT_OK, cli.EXIT_FAILED, cli.EXIT_STOPPED, cli.EXIT_LOCKED) == (0, 2, 3, 4)
