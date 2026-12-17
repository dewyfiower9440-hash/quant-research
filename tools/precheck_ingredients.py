"""ADR-073 (T5): the ingredient pre-check and the combination gate.

    uv run python tools/precheck_ingredients.py --list <list.json>                      (a registered list)
    uv run python tools/precheck_ingredients.py --list <list.json> --trial --synthetic --out DIR

The list (format: `search.precheck.PrecheckList`, example `docs/examples/t5-precheck-list.example.json`) names the
ingredients (registered points with their plateau axes and information source), the combiners and every number.
Each ingredient and its neighbours are evaluated on the confirmation split of both research windows (never a
selection split, never the holdout; the panels come through `PointInTime` in the research role), with the
calibrated taker costs of the table the list names. Qualified ingredients from different sources whose residual
returns are not correlated above the limit form one combination per combiner; the judged one must pass the
registered stage-1 bar at a pooled N that includes this pre-check's own trials. Nothing is submitted to the
validator: the report names the S3 trial a submission would use.

A list runs on the real lake only when its sha256 is in `REGISTERED_LISTS` (registered by an ADR-073 addendum, with
every prediction filled in). Any other list runs only with `--trial --synthetic`: a small synthetic market,
temporary databases, the prior costs, and a record that never joins a prior N.

Writes `precheck-<id>.json` (the record, in `run/` of the data root) and `precheck-<id>.md` (the report); a trial
writes `trial-precheck-<id>.json` / `.md` into `--out`, a name no campaign reads.
The record's trials join the prior N of every later campaign (`tools/run_campaign.py`).
Exit codes: 0 done, 3 refused (unregistered list, missing prediction, missing cost table, unfinished data tier, a
read outside the research windows, the trial cap), 2 another research process holds run/research.lock, 1 an
unreadable state file (a campaign's or a pre-check's: the prior N would lose its trials)."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from quant_research.backtest.panel import Panel
    from quant_research.search.precheck import PrecheckList

# sha256 of the list files that may run on real data (ADR-073: "the list and the predictions are registered by a
# separate addendum before the run"). t5-r1: docs/precheck-lists/2026-12-08-t5-r1.json, "ADR-073 보강: 재료 목록
# `t5-r1` 등록 (2026-12-08, task `t5reg`)" in docs/decisions.md.
REGISTERED_LISTS: frozenset[str] = frozenset({"22fc6b17d5509d82e131bfc75372b6759c3566ec4e2e8ed86106d9137c7dfb2b"})
# c3fix1 (ADR-080 addendum 2): registered re-runs of a finished pre-check under a new id: new id -> (the list's
# sha256, the id it repeats, why). The list file and its predictions stay as registered; the re-run is new trials
# (its own record, the original's trials stay in the prior N). One run per id: its record makes it final.
REGISTERED_RERUNS: dict[str, tuple[str, str, str]] = {
    "t5-r1b": (
        "22fc6b17d5509d82e131bfc75372b6759c3566ec4e2e8ed86106d9137c7dfb2b",
        "t5-r1",
        "ADR-080 addendum 2: t5-r1 again under funding_rule 2 (the settlement fix), same list and predictions",
    ),
}
Rerun = tuple[str, str]  # (the pre-check id it repeats, the reason)
ENV_ID = "ENV-2026.11.09"
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}  # the research windows of seal epoch 2
MINUTE_NS = 60 * 10**9
HOUR_NS = 60 * MINUTE_NS
DAY_NS = 24 * HOUR_NS
SYNTHETIC_T0 = 1_767_225_600 * 10**9  # 2026-01-01: a label only, the synthetic market reads no lake
SYNTHETIC_DAYS = 40
SYNTHETIC_CONFIRMATION_DAYS = 14
SYNTHETIC_WARMUP_DAYS = 10
# outside the registered seeds 56..90 (73 / 74 are E2's, ADR-083): `--trial --synthetic` only
SYNTHETIC_SEEDS = {"w1": 1073, "w2": 1074}


def month_ns(y: int, m: int) -> int:
    return int(datetime(y, m, 1, tzinfo=UTC).timestamp()) * 10**9


def refuse(why: str, code: int = 3) -> int:
    print(json.dumps({"refused": why}))
    return code


def synthetic_confirmation(seed: int) -> tuple[Panel, tuple[int, int]]:
    """(confirmation panel, its bounds) of a six-symbol random-walk market with funding and premium data: what a
    `--trial --synthetic` run evaluates instead of the lake. Deterministic for a seed."""
    import numpy as np
    import polars as pl

    from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements, slice_panel

    rng = np.random.default_rng(seed)
    names = [f"T{k}USDT" for k in range(6)]
    n = SYNTHETIC_DAYS * 1_440
    stamps = SYNTHETIC_T0 + np.arange(n) * MINUTE_NS
    frames: list[pl.DataFrame] = []
    for k, name in enumerate(names):
        price = 100.0 * np.exp(np.cumsum(0.0004 * rng.standard_normal(n) + 0.00001 * (k - 2)))
        frames.append(
            pl.DataFrame(
                {
                    "symbol": [name] * n,
                    "event_ns": stamps,
                    "open": price,
                    "high": price * 1.0005,
                    "low": price * 0.9995,
                    "close": price,
                    "volume": np.full(n, 10.0),
                    "quote_volume": np.full(n, 1_000.0 * (k + 1)),
                    "available_ns": stamps + 2 * MINUTE_NS,
                }
            )
        )
    klines = pl.concat(frames)
    level = 0.0002 * rng.standard_normal(klines.height)
    premium = klines.select("symbol", "event_ns", "available_ns").with_columns(
        pl.Series("open", level), pl.Series("high", level), pl.Series("low", level), pl.Series("close", level)
    )
    times = [SYNTHETIC_T0 + k * 8 * HOUR_NS for k in range(SYNTHETIC_DAYS * 3)]
    rates = [
        0.0001 * (k + 1) * (1.0 + 0.3 * float(np.sin(j / 5.0))) for k, _ in enumerate(names) for j in range(len(times))
    ]
    funding = pl.DataFrame(
        {
            "symbol": [s for s in names for _ in times],
            "event_ns": [t for _ in names for t in times],
            "last_funding_rate": rates,
            "funding_interval_hours": [8 for _ in names for _ in times],
            "available_ns": [t for _ in names for t in times],
        }
    )
    config = PanelConfig(HOUR_NS)
    grid = decision_grid(SYNTHETIC_T0, SYNTHETIC_T0 + (SYNTHETIC_DAYS * 24 - 2) * HOUR_NS, config)
    frame = assemble(grid, names, klines, config, premium=premium, funding=funding)
    full = Panel(frame, settlements(funding, None), [(f"synthetic/precheck-{seed}", 1)], config)
    end = SYNTHETIC_T0 + (SYNTHETIC_DAYS - 1) * DAY_NS
    start = end - SYNTHETIC_CONFIRMATION_DAYS * DAY_NS
    panel = slice_panel(full, start, end - HOUR_NS, warmup_ns=SYNTHETIC_WARMUP_DAYS * DAY_NS)
    return panel, (start, end)


def write_outputs(out_dir: Path, record: Mapping[str, object]) -> tuple[Path, Path]:
    from quant_research.adapters.jobhost import write_json
    from quant_research.search.precheck import render_report

    out_dir.mkdir(parents=True, exist_ok=True)
    # a trial record never has a name the campaign tool counts (`precheck-*.json`): it could not replace a real one
    prefix = "trial-precheck" if record.get("trial") is True else "precheck"
    state_path = out_dir / f"{prefix}-{record['precheck_id']}.json"
    report_path = state_path.with_suffix(".md")
    write_json(state_path, record)
    report_path.write_bytes(render_report(record).encode("utf-8"))
    return state_path, report_path


def run_synthetic(plist: PrecheckList, sha: str, out_dir: Path) -> int:
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog
    from quant_research.research.ledger import TrialLedger
    from quant_research.research.store import ResearchStore
    from quant_research.search.precheck import Env, PrecheckError, run_precheck
    from quant_research.strategy.spec import StrategySpec

    markets = {w: synthetic_confirmation(seed) for w, seed in SYNTHETIC_SEEDS.items()}

    def panels(window: str, _spec: StrategySpec) -> Panel:
        return markets[window][0]

    with tempfile.TemporaryDirectory(prefix="precheck-") as tmp:
        catalog = Catalog.open(Path(tmp) / "catalog.db")
        research = ResearchStore.open(Path(tmp) / "research.db")
        try:
            bootstrap(catalog)
            ledger = TrialLedger(research, env_id=ENV_ID, code_sha="synthetic")
            bounds = {w: b for w, (_p, b) in markets.items()}
            env = Env(panels, bounds, catalog, ledger, None, require_funding=plist.space_version >= 3)
            record = run_precheck(env, plist, prior_n=0, trial=True)
        except PrecheckError as e:
            return refuse(str(e))
        finally:
            research.close()
            catalog.close()
    record["list_sha256"] = sha
    record["data"] = "synthetic"
    state_path, report_path = write_outputs(out_dir, record)
    print(json.dumps({"done": plist.precheck_id, "trial": True, "state": str(state_path), "report": str(report_path)}))
    return 0


def campaign_prior(run_dir: Path) -> int:
    """The S3 runs every campaign judged on the two confirmation splits (`run/campaign-*.json`): the part of the
    prior N that `tools/run_campaign.py` counts for a campaign. Raises ValueError on an unreadable file."""
    from quant_research.search.campaign import CampaignState
    from quant_research.search.campaign_runner import earlier_histories, judged_s3_counts

    states: list[CampaignState] = []
    for path in sorted(run_dir.glob("campaign-*.json")):
        try:
            states.append(CampaignState.from_json(json.loads(path.read_text(encoding="utf-8"))["state"]))
        except (KeyError, ValueError, TypeError, OSError) as e:
            raise ValueError(f"unreadable campaign file {path.name}: {type(e).__name__}: {e}") from e
    return sum(judged_s3_counts(earlier_histories(states, "")).values())


def unready(root: Path) -> frozenset[str]:
    """Datasets of a tier whose download is not finished (`run/data-queue-state.json`): research does not read them."""
    from quant_research.bulk.tiers import parse_state, unready_datasets

    path = root / "run" / "data-queue-state.json"
    if not path.exists():
        return frozenset()
    raw = cast(Mapping[str, Mapping[str, object]], json.loads(path.read_text(encoding="utf-8")))
    return unready_datasets({str(k): parse_state(str(k), v) for k, v in raw.items()})


def area_states(
    states: Sequence[Mapping[str, object]], *, own_id: str, record: Mapping[str, object]
) -> list[Mapping[str, object]]:
    """The records a pre-check's area evidence counts: every other record, then its own (c3fix2): a record a re-run
    supersedes (`search.precheck.superseded_by`, this run included) is left out, so one list is never two batches of
    one area. The superseded record's trials stay in the prior N (only the batch count changes)."""
    from quant_research.search.precheck import superseded_by

    gone = superseded_by([*states, record])
    others = [s for s in states if s.get("precheck_id") != own_id and s.get("precheck_id") not in gone]
    return [*others, record]


def mark_rerun(record: dict[str, object], rerun: Rerun | None) -> dict[str, object]:
    """A re-run's record names the pre-check it repeats and why (c3fix1); a first run's record is unchanged."""
    if rerun is not None:
        record["rerun_of"], record["rerun_reason"] = rerun
    return record


def run_registered(plist: PrecheckList, sha: str, rerun: Rerun | None = None) -> int:
    from quant_research.capture.lock import AlreadyRunningError, InstanceLock
    from quant_research.config import load_settings
    from quant_research.search.precheck import missing_predictions

    if missing := missing_predictions(plist):  # ADR-075: the predictions exist before the first result
        return refuse(f"a registered run needs its predictions: {', '.join(missing)}")
    if not plist.cost_calibration:
        return refuse("a registered run needs the cost calibration table (ADR-073 decision 2b, ADR-077)")
    root = load_settings().data_root
    run_dir = root / "run"
    # One research process at a time (the campaign's lock). The records, the prior N and the data state are read
    # under it (t5fix1): a campaign or another pre-check that finishes in between is then counted.
    lock = InstanceLock(run_dir / "research.lock")
    try:
        lock.__enter__()
    except AlreadyRunningError as e:
        return refuse(f"another research process holds run/research.lock: {e}", 2)
    try:  # from here on every exit, an exception included, releases the lock
        return _run_locked(plist, sha, root, run_dir, rerun)
    finally:
        lock.__exit__(None, None, None)


def _run_locked(plist: PrecheckList, sha: str, root: Path, run_dir: Path, rerun: Rerun | None = None) -> int:
    """`run_registered` under the research lock."""
    from quant_research.backtest.panel import PanelConfig
    from quant_research.backtest.panel_store import PanelStore, Window, load_universe_panel
    from quant_research.backtest.run import evaluation_rules, policy_versions
    from quant_research.brain.absence_ledger import area_versions, record_exhausted
    from quant_research.brain.absence_ledger import load as load_ledger
    from quant_research.brain.absence_ledger import save as save_ledger
    from quant_research.brain.decisions import ExhaustRule, area_state
    from quant_research.capture.run import git_sha, repo_root
    from quant_research.catalog.coverage import research_coverage
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import PIT_RULE
    from quant_research.data.access import PointInTime, SealViolationError
    from quant_research.research.ledger import TrialLedger
    from quant_research.research.store import ResearchStore
    from quant_research.search.campaign_runner import SplitRule, split_bounds, split_window
    from quant_research.search.pipeline import spec_panel_datasets
    from quant_research.search.precheck import (
        Env,
        PrecheckError,
        area_evidence,
        load_states,
        prior_precheck_trials,
        run_precheck,
    )
    from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec
    from quant_research.validator.funnel_power import HARNESS_V2, RHO_UPPER_COVERAGE_OK
    from quant_research.validator.process import load_validator_calibration
    from quant_research.validator.store import ValidatorError

    try:
        states = load_states(run_dir)
    except PrecheckError as e:
        return refuse(str(e), 1)
    if rerun is not None and not any(
        s.get("precheck_id") == rerun[0] and s.get("list_sha256") == sha for s in states
    ):  # c3fix1: a re-run repeats a pre-check that ran (on this very list)
        return refuse(f"re-run {plist.precheck_id} needs the record of {rerun[0]} for this list (run/precheck-*.json)")
    if rerun is not None:
        # c3fix2 re-review: a record of another re-run of the same pre-check refuses this one now, before any trial
        # (the area evidence would otherwise raise only after the whole run)
        from quant_research.search.precheck import superseded_by

        try:
            # its own earlier record is left out here: that one is "already ran" below, not a second re-run
            not_mine = [s for s in states if s.get("precheck_id") != plist.precheck_id]
            superseded_by([*not_mine, {"precheck_id": plist.precheck_id, "trial": False, "rerun_of": rerun[0]}])
        except PrecheckError as e:
            return refuse(str(e))
    for earlier in states:
        if earlier.get("precheck_id") != plist.precheck_id:
            continue
        if earlier.get("list_sha256") != sha:  # one id, one registered list
            return refuse(
                f"run/precheck-{plist.precheck_id}.json is the record of another list "
                f"({str(earlier.get('list_sha256'))[:12]}): a changed list needs a new precheck_id"
            )
        # The record is written once, at the end: a pre-check that has one is final. Running it again after the
        # lake changed would judge the same list a second time without adding to the pooled N (only a run that
        # stopped before its record resumes, reusing the trials of the same experiments).
        return refuse(f"pre-check {plist.precheck_id} already ran (run/precheck-{plist.precheck_id}.json): it is final")
    try:
        calibration = load_validator_calibration(root, plist.cost_calibration)
    except ValidatorError as e:
        return refuse(str(e))
    try:
        prior_n = campaign_prior(run_dir) + prior_precheck_trials(states, own_id=plist.precheck_id)
        not_ready = unready(root)
    except (PrecheckError, ValueError, OSError) as e:
        return refuse(str(e), 1)
    split_rule = SplitRule.of(plist.space_version)
    windows = {w: Window(month_ns(*lo), month_ns(*hi)) for w, (lo, hi) in WINDOWS.items()}
    bounds = {w: split_bounds(window, rule=split_rule)[1:] for w, window in windows.items()}
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        research = ResearchStore.open(root / "meta" / "research.db")
    except BaseException:
        catalog.close()
        raise
    try:
        ledger = TrialLedger(research, env_id=ENV_ID, code_sha=git_sha(repo_root()))
        pit = PointInTime(catalog)  # the research role: a span that touches a holdout raises SealViolationError
        store = PanelStore(root / "cache" / "panels")
        loaded: dict[tuple[str, str, tuple[str, ...]], Panel] = {}
        read: set[str] = set()  # every dataset the pre-check read: its ledger entry holds for their versions

        def panels(window: str, spec: StrategySpec) -> Panel:
            datasets = spec_panel_datasets(spec)
            read.update(datasets)
            if blocked := sorted(set(datasets) & not_ready):
                raise PrecheckError(f"data tiers not finished: {blocked} (run/data-queue-state.json)")
            key = (window, spec.timeframe, datasets)
            if key not in loaded:
                loaded.clear()  # one panel in memory at a time
                universe = load_universe_panel(
                    pit,
                    root,
                    store,
                    windows[window],
                    PanelConfig(TIMEFRAME_NS[spec.timeframe]),
                    top_m=plist.top_m,
                    rule=PIT_RULE,
                    datasets=datasets,
                )
                loaded[key] = split_window(universe.panel, windows[window], rule=split_rule)[1]
            return loaded[key]

        env = Env(panels, bounds, catalog, ledger, calibration, require_funding=plist.space_version >= 3)
        try:
            record = run_precheck(env, plist, prior_n=prior_n, trial=False)
        except (PrecheckError, SealViolationError) as e:
            return refuse(str(e))
        record["list_sha256"] = sha
        record["data"] = "lake"
        mark_rerun(record, rerun)
        area = record.get("area")
        if plist.area is not None and isinstance(area, str):  # ADR-072 exhausted rule for the combination's area
            numbers = plist.area
            rule = ExhaustRule(numbers.max_undetermined_share, numbers.min_power, RHO_UPPER_COVERAGE_OK)
            evidence = area_evidence(area_states(states, own_id=plist.precheck_id, record=record), area, numbers)
            state, why = area_state(evidence, rule)
            record["area_state"] = {"state": state, "why": why, "batches": evidence.batches, "budget": evidence.budget}
            ledger_path = run_dir / "absence-ledger.json"
            before = load_ledger(ledger_path)
            # c3 to-do (1), ADR-072 decision 6: the combination area holds for the data it read
            coverage = research_coverage(catalog, {w: (win.first_ns, win.end_ns) for w, win in windows.items()})
            lags, seals = policy_versions(catalog, sorted(read))
            mine = area_versions(
                sorted(read),
                coverage={d: ";".join(f"{w}={coverage[w].get(d, 'none')}" for w in sorted(coverage)) for d in read},
                lags=lags,
                seals=seals,
                harness=f"harness-v{HARNESS_V2}",
                space=f"v{plist.space_version}",
                rules=evaluation_rules(),  # c3fix1: the entry holds for the backtest evaluation rules too
            )
            after = record_exhausted(
                before,
                {area: evidence},
                rule,
                strength_z=numbers.strength_z,
                holdout_days=numbers.holdout_days,
                tested="t5 pre-checks",
                recorded=datetime.now(UTC).date(),
                versions=mine,
                scope_kind="combination",
                versions_by_area={area: mine},
            )
            if after != before:
                save_ledger(after, ledger_path)
        state_path, report_path = write_outputs(run_dir, record)
        print(json.dumps({"done": plist.precheck_id, "state": str(state_path), "report": str(report_path)}))
        return 0
    finally:
        research.close()
        catalog.close()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", dest="list_path", type=Path, required=True, help="the pre-check list (JSON)")
    ap.add_argument("--trial", action="store_true", help="an unregistered run: its record joins no prior N")
    ap.add_argument("--synthetic", action="store_true", help="a small synthetic market instead of the lake")
    ap.add_argument(
        "--out", type=Path, default=None, help="the folder a --trial --synthetic run writes to (required for it)"
    )
    ap.add_argument(
        "--rerun-as",
        default=None,
        help="run a finished registered list again under this new pre-check id (REGISTERED_RERUNS only)",
    )
    a = ap.parse_args(argv)
    from quant_research.search.precheck import PrecheckError, list_sha, parse_list

    try:
        raw = a.list_path.read_bytes()
        plist = parse_list(raw)
    except (OSError, PrecheckError) as e:
        return refuse(f"{a.list_path}: {e}")
    sha = list_sha(raw)
    if a.trial != a.synthetic:
        return refuse("--trial and --synthetic go together: a trial never reads the lake, the lake takes no trial")
    if a.trial and a.rerun_as is not None:
        return refuse("--rerun-as repeats a registered pre-check on the lake: a trial cannot be one")
    if a.trial:
        if a.out is None:
            return refuse("--trial --synthetic needs --out <folder> (a trial writes nowhere by default)")
        return run_synthetic(plist, sha, a.out)
    if sha not in REGISTERED_LISTS:
        return refuse(
            f"list {a.list_path.name} (sha256 {sha[:12]}) is not registered: only --trial --synthetic may run it "
            "(ADR-073: the list and its predictions are registered by an addendum before the run)"
        )
    if a.rerun_as is None:
        return run_registered(plist, sha)
    entry = REGISTERED_RERUNS.get(str(a.rerun_as))
    if entry is None:
        return refuse(f"re-run id {a.rerun_as} is not registered (REGISTERED_RERUNS, by an ADR addendum)")
    list_sha256, original, reason = entry
    if list_sha256 != sha or original != plist.precheck_id:
        return refuse(
            f"re-run {a.rerun_as} is registered for list {list_sha256[:12]} / {original}, "
            f"not {sha[:12]} / {plist.precheck_id}"
        )
    if twins := sorted(k for k, v in REGISTERED_RERUNS.items() if v[1] == original and k != a.rerun_as):
        # c3fix2: one pre-check is superseded by one re-run at most (`search.precheck.superseded_by`)
        return refuse(f"two re-runs of {original} are registered: {a.rerun_as}, {', '.join(twins)}")
    return run_registered(plist.model_copy(update={"precheck_id": str(a.rerun_as)}), sha, (original, reason))


if __name__ == "__main__":
    sys.exit(main())
