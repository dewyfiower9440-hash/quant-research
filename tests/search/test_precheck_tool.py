"""tools/precheck_ingredients.py (ADR-073, t5impl): the example list on the synthetic market, and the refusals."""

from __future__ import annotations

import json
import runpy
import types
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

import pytest

from quant_research.search.campaign_runner import PRECHECK_PRIOR
from quant_research.search.precheck import check_confirmation, list_sha, missing_predictions, parse_list

REPO = Path(__file__).resolve().parents[2]
TOOL = runpy.run_path(str(REPO / "tools" / "precheck_ingredients.py"))
EXAMPLE = REPO / "docs" / "examples" / "t5-precheck-list.example.json"
main = cast(Callable[[Sequence[str]], int], TOOL["main"])


def refusal(capsys: pytest.CaptureFixture[str]) -> str:
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    body = json.loads(lines[-1])
    assert isinstance(body, dict)
    return str(cast(dict[str, object], body)["refused"])


def registered(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Stand in for an ADR-073 addendum: put the list's sha256 into the tool's registered set for this test."""
    shas = frozenset({list_sha(path.read_bytes())})
    tool_main = TOOL["main"]
    assert isinstance(tool_main, types.FunctionType)
    monkeypatch.setitem(tool_main.__globals__, "REGISTERED_LISTS", shas)


T5_R1 = REPO / "docs" / "precheck-lists" / "2026-12-08-t5-r1.json"
T5_R1_SHA = "22fc6b17d5509d82e131bfc75372b6759c3566ec4e2e8ed86106d9137c7dfb2b"


def test_the_only_registered_list_is_t5_r1_and_its_file_is_unchanged() -> None:
    """ADR-073 addendum (task t5reg, 2026-12-08): the first registered list. Its bytes are its identity; a changed
    file is another list and needs a new precheck_id and addendum."""
    from quant_research.search.precheck import plan, planned_trials
    from quant_research.strategy.canonical import spec_hash

    assert TOOL["REGISTERED_LISTS"] == frozenset({T5_R1_SHA})
    raw = T5_R1.read_bytes()
    assert list_sha(raw) == T5_R1_SHA
    plist = parse_list(raw)
    assert plist.precheck_id == "t5-r1" and missing_predictions(plist) == []
    assert [(i.id, i.source, i.axes) for i in plist.ingredients] == [
        ("dv-funding-carry", "derivatives", ("window", "quantile")),
        ("fl-taker-share", "flow", ("quantile",)),  # the window grid steps by one day: no plateau test there
        ("px-momentum", "price", ("lookback", "quantile")),
    ]  # the registered order: sources other than price first
    planned = plan(plist)
    assert planned_trials(plist, planned) == 15 and all(p.missing == () for p in planned)
    assert [spec_hash(p.spec) for p in planned] == [
        "fbf041b9b3b0e0134482347f4aaba63c987eac3909ad30a772450153580cccaf",
        "81be9927f9b7a712d0397ddedfabc5ac208e97c03d50106bd254f9fddd41a3ba",
        "c8b97c9daa981516fb88f5d661c07fabbda2a4662b22bd83f6dcc898e272c24c",
    ]
    assert [c.kind for c in plist.combiners] == ["equal", "inv_vol"] and plist.combiners[1].lookback_days == 60


def test_the_registered_list_passes_the_registration_check_and_needs_its_cost_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The registered list goes past the unregistered refusal into `run_registered`; with an empty data root the
    cost table is missing, so it stops there before any lake read."""
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    assert main(["--list", str(T5_R1)]) == 3
    why = refusal(capsys)
    assert "not registered" not in why and "cost-cal-v1:ecb38effb8f1" in why
    assert not (tmp_path / "data" / "meta").exists()


def test_the_example_list_runs_to_the_end_on_the_synthetic_market(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--list", str(EXAMPLE), "--trial", "--synthetic", "--out", str(tmp_path)]) == 0
    done = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert done["done"] == "example-synthetic" and done["trial"] is True
    record = json.loads((tmp_path / "trial-precheck-example-synthetic.json").read_text(encoding="utf-8"))
    assert record["trial"] is True and record["data"] == "synthetic"
    assert record["list_sha256"] == list_sha(EXAMPLE.read_bytes())
    assert record["trials"][PRECHECK_PRIOR] == 0  # a trial run never joins a prior N
    assert [i["id"] for i in record["ingredients"]] == ["px-mom", "dv-funding", "px-trend"]
    spec_units = sum(i["trials"] for i in record["ingredients"]) + len(record["combinations"])
    assert record["trials"]["spec_units"] == spec_units <= 43
    assert all(set(i["windows"]) == {"w1", "w2"} for i in record["ingredients"])
    report = (tmp_path / "trial-precheck-example-synthetic.md").read_text(encoding="utf-8")
    for heading in (
        "## 1. 재료",
        "## 2. 잔차 일간 손익의 쌍별 상관",
        "## 4. 조합",
        "## 7. trial 회계",
        "## 8. 사전 예측 대비",
    ):
        assert heading in report
    assert "| px-mom | price | w1 |" in report and "비용 후 SR | 잔차 SR" in report  # decision 7: side by side
    assert "시험 실행" in report


def test_the_example_list_is_complete_and_says_it_is_an_example() -> None:
    plist = parse_list(EXAMPLE.read_bytes())
    assert missing_predictions(plist) == []  # the prediction fields of the format are shown filled in
    assert "EXAMPLE" in plist.note and plist.cost_calibration == ""
    assert [c.kind for c in plist.combiners] == ["equal", "inv_vol", "ridge"]


def test_an_unregistered_list_cannot_run_on_the_lake(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--list", str(EXAMPLE)]) == 3
    assert "is not registered" in refusal(capsys)


@pytest.mark.parametrize("flags", [["--trial"], ["--synthetic"]])
def test_a_trial_never_reads_the_lake_and_the_lake_takes_no_trial(
    flags: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--list", str(EXAMPLE), *flags]) == 3
    assert "go together" in refusal(capsys)


def test_a_list_that_cannot_be_read_or_parsed_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--list", str(tmp_path / "missing.json"), "--trial", "--synthetic"]) == 3
    assert "missing.json" in refusal(capsys)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"precheck_id": "x"}), encoding="utf-8")
    assert main(["--list", str(bad), "--trial", "--synthetic"]) == 3
    assert "pre-check list" in refusal(capsys)


def test_a_registered_run_needs_every_prediction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    body = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    del body["predicted_r0"]
    del body["ingredients"][0]["predicted_eligible"]
    path = tmp_path / "list.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    registered(monkeypatch, path)
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    assert main(["--list", str(path)]) == 3
    why = refusal(capsys)
    assert "ingredient px-mom: predicted_eligible" in why and "predicted_r0" in why
    assert not (tmp_path / "data").exists()  # refused before anything is opened or written


def test_a_registered_run_needs_its_cost_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    body = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    path = tmp_path / "list.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    registered(monkeypatch, path)
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    assert main(["--list", str(path)]) == 3  # the example names no table
    assert "cost calibration table" in refusal(capsys)
    body["cost_calibration"] = "cost-cal-v1:000000000000"
    path.write_text(json.dumps(body), encoding="utf-8")
    registered(monkeypatch, path)
    assert main(["--list", str(path)]) == 3  # a named table that is not there
    assert "no table file" in refusal(capsys)
    assert not (tmp_path / "data" / "meta").exists()  # no database was opened


def test_the_synthetic_markets_are_confirmation_panels_and_differ_by_window() -> None:
    build = TOOL["synthetic_confirmation"]
    seeds = cast(dict[str, int], TOOL["SYNTHETIC_SEEDS"])
    w1, bounds1 = build(seeds["w1"])
    w2, bounds2 = build(seeds["w2"])
    check_confirmation(w1, bounds1, "w1")
    check_confirmation(w2, bounds2, "w2")
    assert w1.evaluate_from_ns == bounds1[0]  # the rows before it are warm-up only
    assert w1.frame["close"].to_list() != w2.frame["close"].to_list()
    again, _ = build(seeds["w1"])
    assert again.frame.equals(w1.frame)  # deterministic for a seed


def test_the_tool_reads_the_same_research_windows_as_the_campaign() -> None:
    campaign = runpy.run_path(str(REPO / "tools" / "run_campaign.py"))
    assert TOOL["WINDOWS"] == campaign["WINDOWS"]


def test_a_trial_needs_its_output_folder_and_never_writes_a_record_a_campaign_reads(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review (t5impl): a trial record under the registered name would replace a real record with one that counts
    0 trials, and lower every later pooled N."""
    assert main(["--list", str(EXAMPLE), "--trial", "--synthetic"]) == 3
    assert "--out" in refusal(capsys)
    assert main(["--list", str(EXAMPLE), "--trial", "--synthetic", "--out", str(tmp_path)]) == 0
    assert list(tmp_path.glob("precheck-*.json")) == []  # what tools/run_campaign.py counts
    assert [p.name for p in tmp_path.glob("trial-precheck-*.json")] == ["trial-precheck-example-synthetic.json"]
    campaign = runpy.run_path(str(REPO / "tools" / "run_campaign.py"))
    assert campaign["precheck_prior"](tmp_path) == 0


def test_a_registered_id_belongs_to_one_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    body = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    body["cost_calibration"] = "cost-cal-v1:000000000000"
    path = tmp_path / "list.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    registered(monkeypatch, path)
    run_dir = tmp_path / "data" / "run"
    run_dir.mkdir(parents=True)
    earlier = {"precheck_id": body["precheck_id"], "list_sha256": "0" * 64, "trials": {PRECHECK_PRIOR: 43}}
    (run_dir / f"precheck-{body['precheck_id']}.json").write_text(json.dumps(earlier), encoding="utf-8")
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    assert main(["--list", str(path)]) == 3
    assert "record of another list" in refusal(capsys)
    (run_dir / "precheck-broken.json").write_text("{", encoding="utf-8")
    assert main(["--list", str(path)]) == 1  # an unreadable record: the prior N cannot be counted
    assert "unreadable pre-check file" in refusal(capsys)


def test_a_registered_pre_check_that_has_its_record_is_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Re-review (t5impl): running a finished list again after the lake changed would judge it a second time
    without adding to the pooled N."""
    body = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    body["cost_calibration"] = "cost-cal-v1:000000000000"
    path = tmp_path / "list.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    registered(monkeypatch, path)
    run_dir = tmp_path / "data" / "run"
    run_dir.mkdir(parents=True)
    record = {
        "precheck_id": body["precheck_id"],
        "list_sha256": list_sha(path.read_bytes()),
        "trials": {PRECHECK_PRIOR: 13},
    }
    record_path = run_dir / f"precheck-{body['precheck_id']}.json"
    record_path.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    assert main(["--list", str(path)]) == 3
    assert "already ran" in refusal(capsys)
    assert json.loads(record_path.read_text(encoding="utf-8")) == record  # untouched


# --- t5fix1: the records and the prior N are read under the research lock ---


def _registered_example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    body = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    body["cost_calibration"] = "cost-cal-v1:000000000000"
    path = tmp_path / "list.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    registered(monkeypatch, path)
    run_dir = tmp_path / "data" / "run"
    run_dir.mkdir(parents=True)
    monkeypatch.setenv("DATA_ROOT", str(tmp_path / "data"))
    return path, run_dir


def test_a_held_research_lock_refuses_before_any_record_or_prior_n_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review (t5impl, low): the record check and the prior N were read before the lock, so a campaign or another
    pre-check finishing in between was not counted. Now nothing is read while another process holds the lock."""
    from quant_research.capture.lock import InstanceLock

    path, run_dir = _registered_example(tmp_path, monkeypatch)
    (run_dir / "precheck-broken.json").write_text("{", encoding="utf-8")  # would be exit 1 if it were read
    (run_dir / "campaign-c9.json").write_text("{", encoding="utf-8")
    with InstanceLock(run_dir / "research.lock"):
        assert main(["--list", str(path)]) == 2
    assert "research.lock" in refusal(capsys)
    assert main(["--list", str(path)]) == 1  # without the lock the broken record is read and refused
    assert "unreadable pre-check file" in refusal(capsys)


def test_the_lock_is_released_when_opening_a_database_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from quant_research.capture.lock import InstanceLock
    from quant_research.catalog import store as catalog_store
    from quant_research.validator import process

    path, run_dir = _registered_example(tmp_path, monkeypatch)

    def no_table(_root: Path, _name: str) -> None:
        return None

    monkeypatch.setattr(process, "load_validator_calibration", no_table)

    def broken(_path: Path) -> object:
        raise OSError("disk gone")

    monkeypatch.setattr(catalog_store.Catalog, "open", staticmethod(broken))
    with pytest.raises(OSError, match="disk gone"):
        main(["--list", str(path)])
    with InstanceLock(run_dir / "research.lock"):  # free again: the failed run let it go
        pass


# --- c3fix1 (ADR-080 addendum 2): a registered re-run of a finished list under a new id ---


def test_the_only_registered_re_run_is_t5_r1b_of_the_unchanged_t5_r1_list() -> None:
    """The user's re-evaluation decision (a): t5-r1 again, same registered list and predictions, under the
    settlement fix (funding_rule 2), as a new pre-check id."""
    reruns = cast(dict[str, tuple[str, str, str]], TOOL["REGISTERED_RERUNS"])
    assert set(reruns) == {"t5-r1b"}
    sha, original, reason = reruns["t5-r1b"]
    assert (sha, original) == (T5_R1_SHA, "t5-r1") and "funding_rule 2" in reason
    assert list_sha(T5_R1.read_bytes()) == T5_R1_SHA  # the list file itself is not changed


def _rerun_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, record_of: str | None) -> tuple[Path, Path, str]:
    """The example list registered, with a registered re-run `<id>-b` of it; `record_of`: write that pre-check's
    record (with this list's sha) first."""
    path, run_dir = _registered_example(tmp_path, monkeypatch)
    plist = parse_list(path.read_bytes())
    sha = list_sha(path.read_bytes())
    new_id = f"{plist.precheck_id}-b"
    tool_main = TOOL["main"]
    assert isinstance(tool_main, types.FunctionType)
    monkeypatch.setitem(
        tool_main.__globals__, "REGISTERED_RERUNS", {new_id: (sha, plist.precheck_id, "test: rule change")}
    )
    if record_of is not None:
        record = {"precheck_id": record_of, "list_sha256": sha, "trials": {PRECHECK_PRIOR: 13}}
        (run_dir / f"precheck-{record_of}.json").write_text(json.dumps(record), encoding="utf-8")
    return path, run_dir, new_id


def test_a_re_run_id_must_be_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, _run_dir, _new_id = _rerun_setup(tmp_path, monkeypatch, record_of=None)
    assert main(["--list", str(path), "--rerun-as", "not-registered"]) == 3
    assert "not registered" in refusal(capsys)


def test_a_re_run_must_name_its_list_and_original_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, _run_dir, new_id = _rerun_setup(tmp_path, monkeypatch, record_of=None)
    tool_main = TOOL["main"]
    assert isinstance(tool_main, types.FunctionType)
    monkeypatch.setitem(tool_main.__globals__, "REGISTERED_RERUNS", {new_id: ("0" * 64, "other", "x")})
    assert main(["--list", str(path), "--rerun-as", new_id]) == 3
    assert "registered for list" in refusal(capsys)


def test_a_re_run_needs_the_record_of_the_pre_check_it_repeats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, _run_dir, new_id = _rerun_setup(tmp_path, monkeypatch, record_of=None)
    assert main(["--list", str(path), "--rerun-as", new_id]) == 3
    assert "needs the record of" in refusal(capsys)


def test_a_re_run_that_has_its_record_is_final_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, run_dir, new_id = _rerun_setup(tmp_path, monkeypatch, record_of=None)
    plist = parse_list(path.read_bytes())
    sha = list_sha(path.read_bytes())
    for pid in (plist.precheck_id, new_id):
        record: dict[str, object] = {"precheck_id": pid, "list_sha256": sha, "trials": {PRECHECK_PRIOR: 13}}
        if pid == new_id:  # a re-run's record names what it repeats (`mark_rerun`), as the real one does
            record["rerun_of"] = plist.precheck_id
        (run_dir / f"precheck-{pid}.json").write_text(json.dumps(record), encoding="utf-8")
    assert main(["--list", str(path), "--rerun-as", new_id]) == 3
    assert "already ran" in refusal(capsys)  # its own record, not "two re-runs" (c3fix2 re-review)


def test_a_re_run_with_its_original_record_passes_the_checks_and_counts_it_in_the_prior_n(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The checks pass and the run goes on to its next requirement (here the cost table, absent in a test folder);
    the original pre-check's 13 trials stay in the prior N of the re-run (the user's decision: nothing is taken
    back out)."""
    from quant_research.search.precheck import prior_precheck_trials

    path, run_dir, new_id = _rerun_setup(tmp_path, monkeypatch, record_of=parse_list(EXAMPLE.read_bytes()).precheck_id)
    assert main(["--list", str(path), "--rerun-as", new_id]) == 3
    assert "no table file" in refusal(capsys)  # past every re-run check
    assert not (run_dir / f"precheck-{new_id}.json").exists()
    states = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(run_dir.glob("precheck-*.json"))]
    assert prior_precheck_trials(states, own_id=new_id) == 13


def test_a_re_run_record_names_the_pre_check_it_repeats() -> None:
    mark = cast(Callable[..., dict[str, object]], TOOL["mark_rerun"])
    record: dict[str, object] = {"precheck_id": "t5-r1b"}
    assert mark(record, ("t5-r1", "ADR-080 addendum 2")) == {
        "precheck_id": "t5-r1b",
        "rerun_of": "t5-r1",
        "rerun_reason": "ADR-080 addendum 2",
    }
    assert mark({"precheck_id": "t5-r1"}, None) == {"precheck_id": "t5-r1"}


def test_a_trial_cannot_be_a_re_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--list", str(EXAMPLE), "--trial", "--synthetic", "--out", str(tmp_path), "--rerun-as", "x"]) == 3
    assert "--rerun-as" in refusal(capsys)


# --- c3fix2: the area evidence of a pre-check never counts a superseded record ---


def test_the_area_evidence_leaves_out_its_own_id_and_every_superseded_record() -> None:
    """A re-run (its record names rerun_of) supersedes the original: the original judged the list with the code
    before funding_rule 2, so the same list is never two batches of one area."""
    area_states = cast(Callable[..., list[dict[str, object]]], TOOL["area_states"])
    original = {"precheck_id": "t5-r1", "trial": False, "area": "A"}
    other = {"precheck_id": "t5-r2", "trial": False, "area": "A"}
    rerun = {"precheck_id": "t5-r1b", "trial": False, "area": "A", "rerun_of": "t5-r1"}
    # the re-run itself running: its own original drops out, the other pre-check stays
    got = area_states([original, other], own_id="t5-r1b", record=rerun)
    assert [s["precheck_id"] for s in got] == ["t5-r2", "t5-r1b"]
    # a later pre-check reading both records: only the re-run of t5-r1 counts
    later = {"precheck_id": "t5-r3", "trial": False, "area": "A"}
    got = area_states([original, other, rerun], own_id="t5-r3", record=later)
    assert [s["precheck_id"] for s in got] == ["t5-r2", "t5-r1b", "t5-r3"]
    # no re-run anywhere: every other record counts (as before)
    got = area_states([original, other], own_id="t5-r3", record=later)
    assert [s["precheck_id"] for s in got] == ["t5-r1", "t5-r2", "t5-r3"]


def test_a_second_re_run_of_the_same_pre_check_is_refused_before_any_trial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """c3fix2 re-review: two re-runs may never supersede one pre-check. A second one is refused at the start (its
    record would otherwise fail only after every trial was spent), from the records on disk and from the table."""
    path, run_dir, first = _rerun_setup(tmp_path, monkeypatch, record_of=parse_list(EXAMPLE.read_bytes()).precheck_id)
    plist = parse_list(path.read_bytes())
    sha = list_sha(path.read_bytes())
    second = f"{plist.precheck_id}-c"
    tool_main = TOOL["main"]
    assert isinstance(tool_main, types.FunctionType)
    table = {first: (sha, plist.precheck_id, "first"), second: (sha, plist.precheck_id, "second")}
    monkeypatch.setitem(tool_main.__globals__, "REGISTERED_RERUNS", table)
    # the table alone names two re-runs of one pre-check: refused before anything is read
    assert main(["--list", str(path), "--rerun-as", second]) == 3
    assert "two re-runs" in refusal(capsys)
    # the records: the first re-run already ran, the table now holds only the second
    monkeypatch.setitem(tool_main.__globals__, "REGISTERED_RERUNS", {second: table[second]})
    record = {"precheck_id": first, "list_sha256": sha, "trials": {PRECHECK_PRIOR: 13}, "rerun_of": plist.precheck_id}
    (run_dir / f"precheck-{first}.json").write_text(json.dumps(record), encoding="utf-8")
    assert main(["--list", str(path), "--rerun-as", second]) == 3
    assert "two re-runs" in refusal(capsys)
    assert not (tmp_path / "data" / "meta").exists()  # no database opened: no trial was started
