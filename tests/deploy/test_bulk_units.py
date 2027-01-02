"""bulkport (2026-12-31): the systemd user units of the bulk download, the data queue, the external fetch and the
monthly universe file. The units are read as text and held to the tools they start: the tool exists, takes the
options the unit passes, and the exit codes the unit calls an outcome are the ones the tool defines."""

from __future__ import annotations

import re
import runpy
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
UNITS = REPO / "deploy" / "systemd"
JOBS = ("qr-bulk-universe", "qr-bulk-download", "qr-data-queue", "qr-external-fetch")
TREE_CONDITION = (
    "/bin/sh -c '/usr/bin/git -C %h/dev/auto/code diff --quiet HEAD -- src tools pyproject.toml uv.lock; "
    "c=$$?; [ $$c -le 1 ] && exit $$c; exit 255'"
)
ESCAPE = re.compile(r"%%|%h|\$\$")  # what systemd unescapes in these scripts, read from the left in one pass
posix_only = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("git") is None or not Path("/usr/bin/git").exists(), reason="sh and git"
)
LOCK = "%h/dev/qr-data/run/bulk-units.lock"
PYTHON = "%h/dev/auto/code/.venv/bin/python"


def entries(path: Path) -> list[tuple[str, str, str]]:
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


def start(job: str) -> str:
    return value(UNITS / f"{job}.service", "Service", "ExecStart")


def tool_of(job: str) -> Path:
    named = re.findall(r"tools/([a-z_]+\.py)", start(job))
    assert len(named) == 1, f"{job}: the start line names {named}"
    return REPO / "tools" / named[0]


def options(job: str) -> list[str]:
    return re.findall(r"(--[a-z][a-z-]*)", start(job).split("tools/", 1)[1])


@pytest.mark.parametrize("job", JOBS)
def test_a_job_is_a_niced_oneshot_from_the_project_environment(job: str) -> None:
    unit = UNITS / f"{job}.service"
    assert value(unit, "Service", "Type") == "oneshot"
    assert value(unit, "Service", "Nice") == "10"
    assert value(unit, "Service", "WorkingDirectory") == "%h/dev/auto/code"
    assert ("Service", "Environment", "DATA_ROOT=%h/dev/qr-data") in entries(unit)
    assert PYTHON in start(job)
    assert tool_of(job).is_file()


@pytest.mark.parametrize("job", JOBS)
def test_a_job_is_skipped_while_tracked_files_have_uncommitted_changes(job: str) -> None:
    """The units run the working tree's code: a half-edited tool must not be what a timer starts. `git diff
    --quiet HEAD` exits 1 on such a tree, and an ExecCondition exit of 1..254 skips the run without failing it."""
    assert conditions(job)[0] == TREE_CONDITION


def conditions(job: str) -> list[str]:
    return [v for s, k, v in entries(UNITS / f"{job}.service") if (s, k) == ("Service", "ExecCondition")]


def shell_of(condition: str, home: Path) -> str:
    """What /bin/sh receives from systemd: the script between the quotes, "%h" as the home folder, "%%" as "%"
    and "$$" as "$"."""
    prefix = "/bin/sh -c '"
    assert condition.startswith(prefix) and condition.endswith("'")
    script = condition[len(prefix) : -1]
    assert "'" not in script
    # Review: a "%" or "$" that is NOT escaped would run here as the shell's own and be something else under
    # systemd ("%m" is the machine id, "$c" an environment variable): nothing may be left once the escapes are out.
    bare = ESCAPE.sub("", script)
    assert "%" not in bare and "$" not in bare, f"unescaped % or $ in {script!r}"
    plain = {"%h": str(home), "%%": "%", "$$": "$"}
    return ESCAPE.sub(lambda m: plain[m.group(0)], script)


def git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(  # noqa: S603 - git on a temporary folder
        ["/usr/bin/git", "-C", str(repo), *identity, *args], check=True, capture_output=True, timeout=60
    )


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A home folder whose dev/auto/code is a committed repository with the paths the condition names."""
    repo = tmp_path / "dev" / "auto" / "code"
    for name in ("src/pkg/a.py", "tools/t.py", "docs/note.md", "pyproject.toml", "uv.lock"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("one\n", encoding="utf-8")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "first")
    return tmp_path


def run_condition(condition: str, home: Path) -> int:
    done = subprocess.run(  # noqa: S603 - the unit file's own condition script, on a temporary folder
        ["/bin/sh", "-c", shell_of(condition, home)], capture_output=True, check=False, timeout=60
    )
    return done.returncode


@posix_only
@pytest.mark.parametrize("edited", ["src/pkg/a.py", "tools/t.py", "pyproject.toml", "uv.lock"])
def test_the_tree_condition_skips_a_run_while_code_has_uncommitted_changes(home: Path, edited: str) -> None:
    """Exit 1 = skipped, not failed (systemd.service: an ExecCondition exit of 1..254)."""
    assert run_condition(TREE_CONDITION, home) == 0
    (home / "dev" / "auto" / "code" / edited).write_text("two\n", encoding="utf-8")
    assert run_condition(TREE_CONDITION, home) == 1


@posix_only
def test_the_tree_condition_lets_a_run_start_while_only_documents_are_edited(home: Path) -> None:
    """Review: a condition on the whole tree skipped the monthly universe run for an edited progress note."""
    repo = home / "dev" / "auto" / "code"
    (repo / "docs" / "note.md").write_text("two\n", encoding="utf-8")
    (repo / "docs" / "new.md").write_text("untracked\n", encoding="utf-8")
    assert run_condition(TREE_CONDITION, home) == 0


@posix_only
def test_the_tree_condition_fails_the_unit_when_git_cannot_answer(tmp_path: Path) -> None:
    """Review: git's own errors (128: no repository, an owner it does not trust) are inside 1..254 and read as a
    quiet skip, for ever. They become 255, which systemd marks as failed."""
    (tmp_path / "dev" / "auto" / "code").mkdir(parents=True)  # a folder that is not a repository
    assert run_condition(TREE_CONDITION, tmp_path) == 255


@posix_only
def test_the_universe_job_is_skipped_once_this_months_file_exists(tmp_path: Path) -> None:
    month_condition = conditions("qr-bulk-universe")[1]
    assert conditions("qr-bulk-universe") == [TREE_CONDITION, month_condition]
    bulk = tmp_path / "dev" / "qr-data" / "bulk"
    assert run_condition(month_condition, tmp_path) == 0  # no folder yet: run
    bulk.mkdir(parents=True)
    (bulk / "universe-20200101.json").write_text("{}", encoding="utf-8")
    assert run_condition(month_condition, tmp_path) == 0  # an older month's file: run
    (bulk / f"universe-{datetime.now(UTC).strftime('%Y%m')}09.json").write_text("{}", encoding="utf-8")
    assert run_condition(month_condition, tmp_path) == 1  # this UTC month's file: skipped, not failed


@pytest.mark.parametrize("job", [j for j in JOBS if j != "qr-bulk-universe"])
def test_the_other_jobs_have_the_tree_condition_only(job: str) -> None:
    assert conditions(job) == [TREE_CONDITION]


@pytest.mark.parametrize("job", JOBS)
def test_every_option_a_unit_passes_is_one_its_tool_declares(job: str) -> None:
    source = tool_of(job).read_text(encoding="utf-8")
    declared = set(re.findall(r'add_argument\(\s*"(--[a-z][a-z-]*)"', source))
    passed = options(job)
    assert set(passed) <= declared, f"{job}: {sorted(set(passed) - declared)} are not options of {tool_of(job).name}"


@pytest.mark.parametrize("job", JOBS)
def test_a_timer_starts_its_job_and_catches_up_after_downtime(job: str) -> None:
    timer = UNITS / f"{job}.timer"
    assert value(timer, "Timer", "Unit") == f"{job}.service"
    assert value(timer, "Timer", "Persistent") == "true"
    assert value(timer, "Install", "WantedBy") == "timers.target"


def test_the_schedules_do_not_share_a_minute() -> None:
    calendars = {job: value(UNITS / f"{job}.timer", "Timer", "OnCalendar") for job in JOBS}
    assert calendars == {
        "qr-bulk-universe": "*-*-03..28 04:30:00",  # retried daily until this month's file exists
        "qr-bulk-download": "*-*-* 05:10:00",
        "qr-data-queue": "*-*-* *:42:00",
        "qr-external-fetch": "*-*-* 06:20:00",
    }


def test_the_two_jobs_behind_the_resource_gate_share_one_lock_and_the_loser_ends_quietly() -> None:
    """`flock -n -E 0`: the run that finds the lock taken exits 0 at once (its timer comes again), so the bulk
    download and the data queue never download at the same time."""
    for job in ("qr-bulk-download", "qr-data-queue"):
        assert f"/usr/bin/flock -n -E 0 {LOCK} {PYTHON} tools/" in start(job)
    for job in ("qr-bulk-universe", "qr-external-fetch"):
        assert "flock" not in start(job)


def test_the_bulk_download_takes_the_newest_universe_file() -> None:
    """A shell picks the file; "$$" is systemd's escape for the shell's "$" (a single "$(" would reach systemd's
    own expansion)."""
    line = start("qr-bulk-download")
    assert line.startswith("/bin/sh -c 'exec /usr/bin/flock ")
    assert '--universe "$$(ls -1 %h/dev/qr-data/bulk/universe-*.json | tail -n 1)"' in line
    assert re.search(r"(?<!\$)\$(?!\$)", line) is None  # no single "$" for systemd to expand
    assert "--log-file %h/dev/qr-data/logs/bulk-download.log" in line


def test_the_outcome_exit_codes_are_the_ones_the_tools_define() -> None:
    """Paused by the resource gate (3) and "already running" (2) are outcomes; an error (1) and failed files (4)
    stay failures. The numbers are read from the tools, not repeated here."""
    download = runpy.run_path(str(REPO / "tools" / "bulk_download.py"), run_name="not_main")
    codes = {download["EXIT_RUNNING"], download["EXIT_PAUSED"]}
    assert {int(v) for v in value(UNITS / "qr-bulk-download.service", "Service", "SuccessExitStatus").split()} == codes
    assert download["EXIT_ERROR"] not in codes and download["EXIT_FAILED_FILES"] not in codes
    assert value(UNITS / "qr-data-queue.service", "Service", "SuccessExitStatus") == "2"
    queue = (REPO / "tools" / "run_data_queue.py").read_text(encoding="utf-8")
    assert set(re.findall(r"^\s+return (\d)$", queue, flags=re.M)) == {"0", "2"}
    for job in ("qr-bulk-universe", "qr-external-fetch"):
        keys = {k for s, k, _ in entries(UNITS / f"{job}.service") if s == "Service"}
        assert "SuccessExitStatus" not in keys  # a failed source or a rate limit must show as a failed unit


def test_the_external_fetch_asks_only_keyless_sources_the_tool_knows() -> None:
    tool = runpy.run_path(str(REPO / "tools" / "fetch_external.py"), run_name="not_main")
    known = {*tool["SOURCES"], *tool["EXPANSION_SOURCES"]}
    asked = start("qr-external-fetch").split("--sources ", 1)[1].split()
    # The first five ask for their whole history on every run and write a new version of a revised month (F-036).
    # They were out from 2026-12-31 and are back since a reader gets the version the vintage record pins (task
    # `vintage`, ADR-097). bybit was out for a day (2027-01-01, F-037) and is back since the fetch reads a day as it
    # arrives. deribit-trades is last: the slow one (about an hour a month).
    whole_history = ["fng", "coinmetrics", "dvol", "deribit-funding", "defillama"]
    assert asked == [*whole_history, "coinbase", "bybit", "deribit-trades"]
    assert set(asked) <= known
    assert "coinalyze" not in asked  # needs a key file: never from this unit
    # after the fetch, the months that are whole and settled are pinned; a changed pinned file fails the unit
    post = value(UNITS / "qr-external-fetch.service", "Service", "ExecStartPost")
    assert post == f"{PYTHON} tools/research_vintage.py --root %h/dev/qr-data --write"
    pin = runpy.run_path(str(REPO / "tools" / "research_vintage.py"), run_name="not_main")
    assert "--write" in str(pin["__doc__"]) and "Exit 0 = nothing wrong, 3 = a problem" in str(pin["__doc__"])
    log = "append:%h/dev/qr-data/logs/external-fetch.log"
    unit = UNITS / "qr-external-fetch.service"
    assert value(unit, "Service", "StandardOutput") == log and value(unit, "Service", "StandardError") == log


def test_the_external_fetch_is_bounded_and_is_the_first_to_go_when_memory_runs_out() -> None:
    """Measured 2026-12-31: one Bybit day of trades took 4,463 MB of 7.7 GB, and the tool has no gate of its own.
    The unit is bounded just above that and killed before any collector; the gated bulk tools carry no such line."""
    unit = UNITS / "qr-external-fetch.service"
    assert value(unit, "Service", "MemoryMax") == "5G"
    assert value(unit, "Service", "MemorySwapMax") == "0"
    assert value(unit, "Service", "OOMScoreAdjust") == "500"


def test_the_data_queue_runs_for_two_hours_at_most_and_the_unit_waits_longer() -> None:
    line = start("qr-data-queue")
    assert "tools/run_data_queue.py --max-hours 2 --log-file %h/dev/qr-data/logs/data-queue.log" in line
    assert value(UNITS / "qr-data-queue.service", "Service", "TimeoutStartSec") == "4h"


def test_the_external_fetch_tool_has_no_default_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Task `vintage` (F-036's second path): called without `--sources` the tool fetched fng, coinmetrics and dvol,
    three sources that ask for their whole history. It now asks for nothing unless it is told what."""
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    import httpx

    def no_network(**_kwargs: object) -> httpx.Client:  # a regressed guard must fail here, not fetch (review)
        raise AssertionError("the tool opened a client without --sources")

    monkeypatch.setattr(httpx, "Client", no_network)
    tool = runpy.run_path(str(REPO / "tools" / "fetch_external.py"), run_name="not_main")
    monkeypatch.setattr(sys, "argv", ["fetch_external.py"])
    with pytest.raises(SystemExit) as stop:
        tool["main"]()
    assert stop.value.code == 2 and "--sources" in capsys.readouterr().err
    assert not any(tmp_path.iterdir())  # refused before anything was created under the data root


def test_the_data_queue_names_the_sources_of_its_external_tier() -> None:
    """The queue's external tier is exactly fng / coinmetrics / dvol (`bulk/tiers.py`): the queue says so itself
    instead of leaning on the fetch tool's default."""
    queue = (REPO / "tools" / "run_data_queue.py").read_text(encoding="utf-8")
    assert '"fetch_external.py"), "--sources", "fng", "coinmetrics", "dvol"]' in queue
    from quant_research.search.campaign import DEFAULT_DATA_TIERS

    external = [t for t in DEFAULT_DATA_TIERS if t.startswith("external")]
    assert external == ["external (alternative.fng_1d, coinmetrics.asset_1d, deribit.dvol_1h)"]
