"""migrate M2: the systemd user units that replace the Windows scheduled tasks (deploy/systemd) and the two
scripts that build the job environments and install the units. The units are read as text; the scripts run in
dry-run mode against temporary folders only."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from quant_research.capture.lock import InstanceLock
from quant_research.d0.jobs import JOBS

REPO = Path(__file__).resolve().parents[2]
UNITS = REPO / "deploy" / "systemd"
# the start times of the Windows tasks of tools/register_d0_task.ps1 (local time, KST)
D0_SCHEDULE = {
    "1m": "*-*-* *:*:05",
    "1h": "*-*-* *:07:15",
    "1d": "*-*-* 09:17:15",
    "upbit-sec": "*-*-* *:00/5:30",
    "ext": "*-*-* *:22:15",
    "binance-contract-ls": "*-*-* *:37:15",
    # tradepath2a: no Windows task; the minutes follow `d0.budget.kline_share` (hh:01..04 forward, the rest backfill)
    "binance-klines-1m": "*-*-* *:01:20",
    "binance-klines-backfill": "*-*-* *:06/10:40",
    # tradepath3a: the mark klines' minutes are hh:05, 06, 09, 10, the funding settlements' hh:11..13
    "binance-mark-klines-1m": "*-*-* *:05:20",
    "binance-funding-settled": "*-*-* *:11:20",
}
posix_only = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="bash scripts")


def entries(path: Path) -> list[tuple[str, str, str]]:
    """(section, key, value) of a unit file, in order; repeated keys (ExecStart=) are kept."""
    found: list[tuple[str, str, str]] = []
    section = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        key, sep, value = line.partition("=")
        assert sep, f"{path.name}: not a key=value line: {line!r}"
        found.append((section, key, value))
    return found


def value(path: Path, section: str, key: str) -> str:
    values = [v for s, k, v in entries(path) if (s, k) == (section, key)]
    assert len(values) == 1, f"{path.name}: [{section}] {key} appears {len(values)} times"
    return values[0]


def test_every_d0_timer_keeps_the_start_time_of_its_windows_task() -> None:
    timers = {p.name for p in UNITS.glob("qr-d0-*.timer")}
    assert timers == {f"qr-d0-{job}.timer" for job in D0_SCHEDULE}
    for job, calendar in D0_SCHEDULE.items():
        assert job in JOBS
        timer = UNITS / f"qr-d0-{job}.timer"
        assert value(timer, "Timer", "OnCalendar") == calendar
        assert value(timer, "Timer", "AccuracySec") == "1s"  # the default (1 min) would move a 1m run by a minute
        assert value(timer, "Timer", "Unit") == f"qr-d0@{job}.service"
        assert value(timer, "Install", "WantedBy") == "timers.target"


def test_the_d0_service_runs_the_job_from_the_d0_environment() -> None:
    unit = UNITS / "qr-d0@.service"
    assert value(unit, "Service", "Type") == "oneshot"
    assert value(unit, "Service", "ExecStart") == "%h/dev/qr-d0-env/bin/python -m quant_research.d0.cli --once %i"
    assert value(unit, "Service", "TimeoutStartSec") == "2h"
    assert value(unit, "Service", "SuccessExitStatus") == "4"  # 3 (HTTP 418 stop) stays a failure


def test_the_supervisor_runs_from_the_collector_environment_and_is_restarted() -> None:
    unit = UNITS / "qr-collector-supervisor.service"
    exec_start = value(unit, "Service", "ExecStart")
    assert exec_start.startswith("%h/dev/qr-collector-env/bin/python -m quant_research.capture.run supervisor")
    assert value(unit, "Service", "Restart") == "always"
    assert value(unit, "Install", "WantedBy") == "default.target"


def test_stopping_the_supervisor_goes_through_the_stop_file() -> None:
    """A plain SIGTERM to the whole group would cut the open segments: the stop writes run/STOP (the documented
    operator stop, capture/run.py), waits for the supervisor, and only then signals what is left."""
    unit = UNITS / "qr-collector-supervisor.service"
    stop = value(unit, "Service", "ExecStop")
    assert "%h/dev/qr-data/run/STOP" in stop and "$MAINPID" in stop
    assert value(unit, "Service", "KillMode") == "mixed"
    assert int(value(unit, "Service", "TimeoutStopSec")) >= 60  # supervisor poll 5 s + children's grace 30 s


def test_the_weekly_review_backs_up_first_then_reviews_with_the_registered_share() -> None:
    unit = UNITS / "qr-weekly-review.service"
    runs = [v for s, k, v in entries(unit) if (s, k) == ("Service", "ExecStart")]
    assert [r.split()[1] for r in runs] == ["tools/backup_research_db.py", "tools/brain_weekly_report.py"]
    assert "--direction-share-min 0.3" in runs[1]
    assert value(UNITS / "qr-weekly-review.timer", "Timer", "OnCalendar") == "Mon *-*-* 09:00:00"


@pytest.mark.parametrize("unit", sorted(p.name for p in UNITS.glob("*.service")))
def test_every_service_names_the_data_root_and_carries_no_secret(unit: str) -> None:
    path = UNITS / unit
    assert ("Service", "Environment", "DATA_ROOT=%h/dev/qr-data") in entries(path)
    assert value(path, "Service", "WorkingDirectory") == "%h/dev/auto/code"
    text = path.read_text(encoding="utf-8").lower()
    assert "secret" not in text and "api_key" not in text and "access_key" not in text
    assert "environmentfile" not in text  # keys are read by d0/keys.py from the secrets folder, never by systemd


FAKE_SYSTEMCTL = """#!/bin/sh
# stands in for `systemctl --user list-units ...`: the host's user manager is not part of a test
if [ -n "$FAKE_MANAGER_DOWN" ]; then echo "Failed to connect to bus: No medium found" >&2; exit 1; fi
printf '%s' "$FAKE_ACTIVE_UNITS"
"""


def _run(
    script: str,
    args: list[str],
    home: Path,
    path: str | None = None,
    *,
    active_units: str = "",
    manager_down: bool = False,
) -> subprocess.CompletedProcess[str]:
    fake = home / "fake-bin"
    fake.mkdir(exist_ok=True)
    (fake / "systemctl").write_bytes(FAKE_SYSTEMCTL.encode())
    (fake / "systemctl").chmod(0o755)
    search = os.environ.get("PATH", "") if path is None else path
    env = {"PATH": f"{fake}:{search}", "HOME": str(home), "FAKE_ACTIVE_UNITS": active_units}
    if manager_down:
        env["FAKE_MANAGER_DOWN"] = "1"
    bash = shutil.which("bash")
    assert bash is not None
    return subprocess.run(  # noqa: S603 - bash with a script of this repository
        [bash, str(REPO / "tools" / script), *args], capture_output=True, text=True, env=env, timeout=60, check=False
    )


@posix_only
def test_install_dry_run_lists_every_unit_and_writes_nothing(tmp_path: Path) -> None:
    said = _run("install_systemd_units.sh", ["--data-root", str(tmp_path / "qr-data")], tmp_path)
    assert said.returncode == 0, said.stderr
    target = tmp_path / ".config" / "systemd" / "user"
    listed = {line.split()[1] for line in said.stdout.splitlines() if line.startswith("new ")}
    assert listed == {str(target / p.name) for p in UNITS.glob("qr-*")}
    assert "dry run" in said.stdout
    assert not (tmp_path / ".config").exists() and not (tmp_path / "qr-data").exists()


@posix_only
def test_build_refuses_while_a_collector_holds_its_lock(tmp_path: Path) -> None:
    """The collector's own instance lock (an fcntl lock on run/<role>.lock) held here, as a running ws would."""
    if shutil.which("flock") is None:
        pytest.skip("flock (util-linux) is not on PATH")
    args = ["collector", "--data-root", str(tmp_path / "qr-data")]
    system = "/usr/bin:/bin"  # no uv here: the lock is judged before the tools are looked up
    with InstanceLock(tmp_path / "qr-data" / "run" / "ws.lock"):
        said = _run("build_runtime_env.sh", args, tmp_path, path=system)
    assert said.returncode == 3, said.stdout + said.stderr
    assert "ws" in said.stderr
    free = _run("build_runtime_env.sh", args, tmp_path, path=system)
    assert "refused" not in free.stderr  # released: the dry run goes on (it may still lack uv)


@posix_only
def test_a_build_refuses_when_the_user_manager_cannot_be_asked(tmp_path: Path) -> None:
    """From root without the job user's XDG_RUNTIME_DIR the query fails: that is no evidence that no unit runs."""
    for kind in ("collector", "d0"):
        said = _run("build_runtime_env.sh", [kind, "--data-root", str(tmp_path / "qr")], tmp_path, manager_down=True)
        assert said.returncode == 3, said.stdout + said.stderr
        assert "cannot ask the user manager" in said.stderr and "XDG_RUNTIME_DIR" in said.stderr


@posix_only
def test_a_d0_build_refuses_while_a_d0_timer_is_active(tmp_path: Path) -> None:
    active = "qr-d0-1m.timer loaded active waiting quant-research D0 job 1m schedule\n"
    said = _run("build_runtime_env.sh", ["d0", "--data-root", str(tmp_path / "qr")], tmp_path, active_units=active)
    assert said.returncode == 3, said.stdout + said.stderr
    assert "qr-d0-1m.timer" in said.stderr and "systemctl --user stop 'qr-d0-*.timer'" in said.stderr


@posix_only
def test_a_d0_lock_of_a_live_run_holds_and_one_of_a_dead_run_is_named_stale(tmp_path: Path) -> None:
    locks = tmp_path / "qr" / "d0" / "_state" / "locks"
    locks.mkdir(parents=True)
    (locks / "1h.lock").write_bytes(f"1797800000000000000 {os.getpid()}\n".encode())  # this process: alive
    said = _run("build_runtime_env.sh", ["d0", "--data-root", str(tmp_path / "qr")], tmp_path)
    assert said.returncode == 3 and "(1h)" in said.stderr and "stale" not in said.stderr
    (locks / "1h.lock").write_bytes(b"1797800000000000000 99999999\n")  # above any pid_max: no such process
    said = _run("build_runtime_env.sh", ["d0", "--data-root", str(tmp_path / "qr")], tmp_path)
    assert said.returncode == 3 and "stale" in said.stderr and str(locks / "1h.lock") in said.stderr


@posix_only
def test_a_d0_build_refuses_a_tree_with_uncommitted_package_files(tmp_path: Path) -> None:
    """A copied install takes the working tree; _build_sha.txt names HEAD: they must be the same code."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not on PATH")
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "uv.lock").write_bytes(b"version = 1\n")
    for args in (["init", "-q"], ["add", "uv.lock"], ["commit", "-qm", "x"]):
        subprocess.run(  # noqa: S603 - git on a temporary folder
            [git, "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@t", *args],
            check=True,
            capture_output=True,
        )
    (project / "src" / "changed.py").write_bytes(b"x = 1\n")
    args = ["d0", "--project", str(project), "--env-dir", str(tmp_path / "env"), "--data-root", str(tmp_path / "qr")]
    said = _run("build_runtime_env.sh", [*args, "--apply"], tmp_path)
    assert said.returncode == 3, said.stdout + said.stderr
    assert "uncommitted" in said.stderr
    assert not (tmp_path / "env").exists() and not (tmp_path / "env.new").exists()


@posix_only
def test_build_dry_run_names_the_kind_of_install_and_builds_nothing(tmp_path: Path) -> None:
    if shutil.which("uv") is None:
        pytest.skip("uv is not on PATH")
    for kind, install in (("collector", "editable"), ("d0", "copied")):
        env_dir = tmp_path / f"qr-{kind}-env"
        args = [kind, "--env-dir", str(env_dir), "--data-root", str(tmp_path / "qr-data")]
        said = _run("build_runtime_env.sh", args, tmp_path)
        assert said.returncode == 0, said.stderr
        assert install in said.stdout and "dry run" in said.stdout
        assert not env_dir.exists() and not Path(f"{env_dir}.new").exists()


# ------------------------------------------------------------------ tradepath1: the paper process as a unit
def test_the_paper_service_runs_from_its_own_environment_and_stops_by_interrupt() -> None:
    unit = UNITS / "qr-paper.service"
    exec_start = value(unit, "Service", "ExecStart")
    assert exec_start == "%h/dev/qr-paper-env/bin/python -m quant_research.paper --interval-minutes 10"
    assert value(unit, "Service", "Restart") == "on-failure"
    assert value(unit, "Service", "KillSignal") == "SIGINT"  # the loop closes its ledger in `finally`
    # the working folder is the repository: a stray module there must not shadow the copied environment
    assert "Environment=PYTHONSAFEPATH=1" in unit.read_text(encoding="utf-8").splitlines()
    assert value(unit, "Install", "WantedBy") == "default.target"


@posix_only
def test_a_paper_build_is_a_copied_install_and_refuses_while_paper_runs(tmp_path: Path) -> None:
    if shutil.which("flock") is None:
        pytest.skip("flock (util-linux) is not on PATH")
    env_dir = tmp_path / "qr-paper-env"
    args = ["paper", "--env-dir", str(env_dir), "--data-root", str(tmp_path / "qr-data")]
    with InstanceLock(tmp_path / "qr-data" / "run" / "paper.lock"):
        held = _run("build_runtime_env.sh", args, tmp_path, path="/usr/bin:/bin")
    assert held.returncode == 3 and "paper" in held.stderr, held.stdout + held.stderr
    active = _run("build_runtime_env.sh", args, tmp_path, active_units="qr-paper.service loaded active running")
    assert active.returncode == 3 and "qr-paper.service" in active.stderr
    if shutil.which("uv") is None:
        pytest.skip("uv is not on PATH")
    said = _run("build_runtime_env.sh", args, tmp_path)
    assert said.returncode == 0, said.stderr
    assert "copied" in said.stdout and "dry run" in said.stdout
    assert not env_dir.exists() and not Path(f"{env_dir}.new").exists()


@posix_only
def test_install_writes_the_paper_marker_only_when_asked(tmp_path: Path) -> None:
    """`run/paper.expected` tells the monitor to watch the paper heartbeat (monitor/observe.py); the Windows task
    script wrote it at registration."""
    root = tmp_path / "qr-data"
    target = tmp_path / "units"
    plain = _run("install_systemd_units.sh", ["--data-root", str(root), "--target", str(target)], tmp_path)
    assert plain.returncode == 0 and "paper.expected" not in plain.stdout
    dry = _run(
        "install_systemd_units.sh", ["--data-root", str(root), "--target", str(target), "--expect-paper"], tmp_path
    )
    assert dry.returncode == 0 and "paper.expected" in dry.stdout and not root.exists()
    done = _run(
        "install_systemd_units.sh",
        ["--data-root", str(root), "--target", str(target), "--expect-paper", "--apply"],
        tmp_path,
    )
    assert done.returncode == 0, done.stderr
    assert (root / "run" / "paper.expected").exists() and (target / "qr-paper.service").exists()
