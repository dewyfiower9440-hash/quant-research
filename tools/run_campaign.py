"""v2.2 B7/B9 + v2.3: the autonomous research campaign (design delta D8, ADR-047, ADR-049) on the real lake.

    uv run python tools/run_campaign.py --run-id c2 --space-version 3 [--grid preregistered|cli]
        [--timeframes 4h 1d] [--top-m 100] [--windows w2] [--families ...] [--max-batches N] [--max-hours H]
        [--s1-count 60] [--top-k 5] [--polars-threads 2] [--log-file F] [--report F]

Cells = family x timeframe x top-M x research window (seal epoch 2). `--grid preregistered` (default) starts with
group G1 and opens rounds (ADR-049): when every cell is retired, data_missing cells whose data has arrived (catalog
research coverage) reopen and the next group is added; `--grid cli` runs only the --timeframes/--top-m/--windows
grid (still reopening). `--space-version 2` (default, campaign c1): the v2 spaces and the groups G1..G4.
`--space-version 3` (campaign c2, ADR-051..055): the capped spaces, funding required, and the round order G1', G2',
`combo`, `ridge`, 1h, top 30, then the regime-gated families; a state file never resumes under the other version.
`--space-version 5` (c3, ADR-061) keeps the v3 rules and round order. c3prep (2026-12-10): `--selection-sr`
(default residual, ADR-078; c1 / c2 resume with `--selection-sr raw`), `--stage1-rule r0|r1|r2` (default r0) and
`--selection-rule funnel|f1b` (default funnel; f1b needs v5 and `--selection-sr raw`, ADR-079).
`--cross-span confirmation|evaluation` (ADR-085 C1, default confirmation; not registered for any run): the cross S3
on the other window's confirmation split or on its whole evaluation span; the report's pooled days are then per
cell window. A state file never resumes under the other span.
`--ridge-alphas`, `--model-terms`, `--model-choice-n s3|candidates` (ADR-085 A3, not registered for any run): the
ridge cell's alphas and features, and whether the points a ridge batch compared count into N; each is part of the
campaign identity when set.
Panels come from the panel store (B3), built on first use and reused (one panel
in memory at a time). State + bandit are saved after every batch and round to qr-data/run/campaign-<run>.json, so
a rerun with the same --run-id resumes where it stopped (the replayed batch reuses its trials). The S3 null N
counts the S3 runs of the other campaign files on the same splits. Stops: a round with nothing to open
(waiting_data), --max-batches / --max-hours, the research gate (memory, disk; exit 3) or the file
qr-data/run/STOP-campaign. The time budget is checked between batches: a tick that has to build a panel first can
run far past --max-hours (c2's first tick: 8 and 21 minutes for the two 1d top-100 windows, built in the batch).
At the end of a tick new candidates go to the validator outbox, and it writes the report (--report, default
docs/measurements/campaign-<run>.md) and the data request queue qr-data/run/data-queue.json.
Exit codes: 0 waiting_data, exhausted or budget, 3 stopped by the gate or the stop file, 2 another research process
holds run/research.lock, 1 error (unreadable state files, a resume with other settings)."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

ENV_ID = "ENV-2026.11.09"
WINDOWS = {"w1": ((2020, 1), (2023, 1)), "w2": ((2024, 12), (2026, 7))}
TIMEFRAME_S = {"1h": 3_600, "4h": 14_400, "1d": 86_400}


def precheck_prior(run_dir: Path) -> int:
    """ADR-073 decision 3: the trials of the T5 pre-checks that ran (`run/precheck-*.json`), which join the pooled
    N of every campaign. Raises `PrecheckError` on a file it cannot read (the N would silently drop its trials)."""
    from quant_research.search.precheck import load_states, prior_precheck_trials

    return prior_precheck_trials(load_states(run_dir))


def month_ns(y: int, m: int) -> int:
    return int(datetime(y, m, 1, tzinfo=UTC).timestamp()) * 10**9


def lower_priority() -> bool:
    """Below-normal priority (Windows BelowNormal, POSIX nice +10): the collector keeps its share of the CPU."""
    from quant_research.adapters.jobhost import lower_priority as lower

    return lower()


def run_id(text: str) -> str:
    """The run id names files under qr-data/run and docs/measurements: letters, digits, '-' and '_' only."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", text):
        raise argparse.ArgumentTypeError(f"run id must be 1-40 of [A-Za-z0-9_-], got {text!r}")
    return text


HOLDOUT_DAYS = 700  # H_hist, the holdout the harness's z refers to (tools/measure_funnel_power.py)
MAX_UNDETERMINED_SHARE = 0.3  # ADR-072 decision 3
MIN_ABSENCE_POWER = 0.8  # ADR-072 decision 3


def parse_recovery(text: str | None) -> tuple[int, int] | None:
    """`found/planted` of the harness's z 4 recovery (ADR-072 decision 3), e.g. `30/258`."""
    if text is None:
        return None
    try:
        found, planted = (int(part) for part in text.split("/"))
    except ValueError as e:
        raise ValueError(f"--harness-recovery must be found/planted, got {text!r}") from e
    if not 0 < found <= planted:  # 0 found: a Wilson lower bound of 0, no power to state
        raise ValueError(f"--harness-recovery: 0 < found <= planted, got {text!r}")
    return found, planted


def md(value: object) -> str:
    """A Markdown table cell: cell keys contain '|'."""
    return str(value).replace("|", "\\|")


def resumable(saved: Mapping[str, object], given: Mapping[str, object], first_group: Sequence[str]) -> bool:
    """A resume must keep what defines the batches (max_pulls, config) and the grid mode. A preregistered campaign
    may resume after families were added (they enter through the groups, ADR-049), so its saved grid only has to lie
    inside the current group G1; a state saved before grid modes existed (c1) counts as a cli grid that equals G1."""
    if any(saved.get(k) != given.get(k) for k in ("max_pulls", "config", "cost")):  # cost: absent = the priors
        return False
    mode = saved.get("grid_mode", "cli")
    keys = set(first_group)
    saved_grid = {str(k) for k in cast(Sequence[object], saved.get("grid", []))}
    if given["grid_mode"] == "cli":
        return mode == "cli" and saved.get("grid") == given["grid"]
    return (mode == "preregistered" or "grid_mode" not in saved) and saved_grid <= keys


def resume_hint(saved: Mapping[str, object], given: Mapping[str, object]) -> str | None:
    """What to add to resume a campaign whose saved config identity differs only by the selection SR: c1 / c2 ran
    with the raw selection, the tool's default is residual since c3prep (ADR-078)."""
    if saved == given:
        return None
    if {**saved, "selection_sr": "residual"} == given and "selection_sr" not in saved:
        return "this campaign selected by the raw SR: resume it with --selection-sr raw"
    if "harness_recovery" not in saved and "harness_recovery" in given:  # P1a: the shape of c3's state file
        return (  # true of any run saved without it, so the c3 remark is an aside (review of 2026-12-17)
            "this run started before harness_recovery entered the campaign identity, so it cannot resume with "
            "--harness-recovery: a run that needs the recovery gets a new run id (if this is c3: c3 is closed, "
            "ADR-082 addendum 4)"
        )
    if saved.get("cross_span") != given.get("cross_span"):  # ADR-085 C1: absent = the confirmation split
        was = saved.get("cross_span", "confirmation")
        return (
            f"this campaign's cross S3 runs on the other window's {was} span: resume it with --cross-span {was} "
            "(ADR-085 C1: the other span is another judgment and gets a new run id)"
        )
    return None


def pooled_days_by_window(cross_span: str, space_version: int) -> dict[str, int]:
    """The days a cell of each research window pools (report only): its own confirmation split, joined with the
    OTHER window's confirmation split ("confirmation": the same sum for both windows, what every campaign before
    reported) or the other window's whole evaluation span ("evaluation", ADR-085 C1: selection start to end)."""
    from quant_research.backtest.panel_store import Window
    from quant_research.search.campaign_runner import SplitRule, split_bounds

    day = 86_400 * 10**9
    rule = SplitRule.of(space_version)
    confirmation: dict[str, int] = {}
    evaluation: dict[str, int] = {}
    for w, (lo, hi) in WINDOWS.items():
        sel_from, conf_from, end = split_bounds(Window(month_ns(*lo), month_ns(*hi)), rule=rule)
        confirmation[w] = (end - conf_from) // day
        evaluation[w] = (end - sel_from) // day
    cross = evaluation if cross_span == "evaluation" else confirmation
    return {w: confirmation[w] + sum(d for other, d in cross.items() if other != w) for w in sorted(WINDOWS)}


def ridge_choice(config: Any) -> int:
    """ADR-085 A3: how many compared points a ridge batch of this campaign adds to its own N at most (one per
    alpha under `--model-choice-n candidates` with two or more alphas); 0 = the rule adds nothing, and the
    reports say nothing about it."""
    counted = config.model_choice_n == "candidates" and len(config.ridge_alphas) >= 2
    return len(config.ridge_alphas) if counted else 0


def choice_note(k: int) -> str:
    """The report line of the candidates rule (shown only when a ridge batch can add points, `ridge_choice`)."""
    return (
        f"- 후보 규칙(model_choice_n=candidates): 이 N에는 기록된 ridge 배치가 S2에서 겨룬 점의 수가 들어 있고, "
        f"ridge 배치는 자기가 겨룬 점의 수(최대 {k})만큼 더 높은 N에서 판정한다"
    )


def bar_report(
    history: Sequence[Mapping[str, object]],
    prior_s3: Mapping[str, int],
    days_by: Mapping[str, int],
    stage1_rule: str,
    *,
    ridge_choice: int = 0,
) -> dict[str, object]:
    """design v2.3 section 3: the pooled bar and its power at this tick's N (a report; the bar is unchanged). One
    bar when every cell pools the same days (the default span); otherwise one per cell window (ADR-085 C1).
    `ridge_choice` > 0 (ADR-085 A3, the candidates rule): a `choice_note` says what the N holds and that a ridge
    batch is judged that many points higher at most; 0 leaves the report as it was."""
    from quant_research.search.campaign_runner import pooled_power

    out: dict[str, object] = {}
    if len(set(days_by.values())) == 1:
        days = next(iter(days_by.values()))
        n, bar, power = pooled_power(history, prior_s3, days)
        out = {"pooled_n": n, "pooled_days": days, "bar_sr_ann": round(bar, 3)}
        tail: dict[str, object] = {"power": power}
    else:
        by: dict[str, object] = {}
        for w, days in days_by.items():
            n, bar, power = pooled_power(history, prior_s3, days)
            out["pooled_n"] = n  # the same N for every window: only the days differ
            by[w] = {"pooled_days": days, "bar_sr_ann": round(bar, 3), "power": power}
        tail = {"by_cell_window": by}
    if stage1_rule != "r0":  # the report's bar is R0's raw-N bar, not the stage-1 rule's (no verdict)
        out["bar_note"] = f"R0 raw-N bar; the stage-1 rule {stage1_rule} uses its own bar"
    if ridge_choice > 0:
        out["choice_note"] = (
            "model_choice_n=candidates: pooled_n includes the points recorded ridge batches compared at S2; a "
            f"ridge batch is judged at up to {ridge_choice} more (its own compared points)"
        )
    return out | tail


def power_lines(
    history: Sequence[Mapping[str, object]],
    prior_s3: Mapping[str, int],
    days_by: Mapping[str, int],
    *,
    ridge_choice: int = 0,
) -> list[str]:
    """The report's section on the next batch's pooled bar and power: one table when every cell pools the same
    days, one per cell window when they differ (ADR-085 C1: the cross S3 on the other window's evaluation span).
    `ridge_choice` > 0 (ADR-085 A3): one more line under the N line (`choice_note`); 0 = the section of before."""
    from quant_research.search.campaign_runner import pooled_power

    head = ["## 다음 배치의 결합 기준과 검정력 (보고용, 기준선은 바꾸지 않는다)", ""]
    table = ["| 참 연 SR | 통과 확률(iid 근사) |", "|---|---|"]
    note = [choice_note(ridge_choice)] if ridge_choice > 0 else []
    if len(set(days_by.values())) == 1:
        days = next(iter(days_by.values()))
        n, bar, power = pooled_power(history, prior_s3, days)
        return [
            *head,
            f"- 누적 N(두 확인 구간, 다음 배치의 2건 포함): {n}",
            *note,
            f"- 결합 확인 구간: {days}일, 기준: 연 SR {bar:.2f}",
            "",
            *table,
            *(f"| {level:g} | {p:.2f} |" for level, p in power),
        ]
    lines = [*head]
    for i, (w, days) in enumerate(days_by.items()):
        n, bar, power = pooled_power(history, prior_s3, days)
        if i == 0:
            lines += [f"- 누적 N(자기 확인 구간과 교차 구간, 다음 배치의 2건 포함): {n}", *note, ""]
        lines += [
            f"- {w} 셀(자기 확인 구간 + 다른 창의 평가 구간 전체): {days}일, 기준: 연 SR {bar:.2f}",
            "",
            *table,
            *(f"| {level:g} | {p:.2f} |" for level, p in power),
            "",
        ]
    return lines[:-1]


def cause_cell(entry: Mapping[str, object]) -> str:
    """The cause of a history entry as reports show it: a below_bar batch with its sub-reason, `below_bar(no_cross)`
    (P1a; entries saved before the key existed are read from their summary)."""
    from quant_research.search.campaign import recorded_reason

    reason = recorded_reason(entry)
    return str(entry.get("cause")) if reason is None else f"{entry.get('cause')}({reason})"


def round_groups(families: Sequence[str], space_version: int) -> list[list[Any]]:
    """The preregistered round groups: ADR-055's order (model cells, regime gates, infeasible cells out) for every
    v3+ space, ADR-049's G1..G4 for v2 (c1). A v5 campaign got the v2 groups before c3prep."""
    from quant_research.search.campaign import preregistered_groups, preregistered_groups_v3

    return preregistered_groups_v3(families) if space_version >= 3 else preregistered_groups(families)


def parse_alphas(raw: str | None) -> tuple[float, ...] | None:
    """`--ridge-alphas 1,10,100` (ADR-085 A3) as numbers in the order given; None when the option is absent (the
    config's default). ValueError for an empty list or a part that is no number; the config checks the values."""
    if raw is None:
        return None
    parts = [p.strip() for p in raw.split(",")]
    try:
        if not all(parts):
            raise ValueError("an empty part")
        return tuple(float(p) for p in parts)
    except ValueError as e:
        raise ValueError(f"--ridge-alphas must be a comma list of numbers such as 1,10,100, got {raw!r}") from e


def parse_terms(raw: str | None) -> tuple[str, ...] | None:
    """`--model-terms momentum,ret1` (ADR-085 A3) as names; None when the option is absent (all 13 terms).
    ValueError for an empty list; the config checks the names."""
    if raw is None:
        return None
    parts = tuple(p.strip() for p in raw.split(","))
    if not all(parts):
        raise ValueError(f"--model-terms must be a comma list of term names such as momentum,ret1, got {raw!r}")
    return parts


def campaign_config(a: argparse.Namespace) -> Any:
    """The one place the tool builds its `CampaignConfig`. The selection SR defaults to residual (ADR-078, the c3
    default); F1b takes only the raw selection (ADR-079), so with `--selection-rule f1b` the selection SR must be
    named: the residual default is never turned into raw silently. ValueError on a refused combination."""
    from quant_research.search.campaign_runner import CampaignConfig

    alphas, terms = parse_alphas(a.ridge_alphas), parse_terms(a.model_terms)
    ridge: dict[str, Any] = {} if alphas is None else {"ridge_alphas": alphas}  # absent: the config's default
    selection_sr = a.selection_sr
    if selection_sr is None:
        if a.selection_rule == "f1b":
            raise ValueError(
                "--selection-rule f1b takes only the raw selection (ADR-079): name it with --selection-sr raw"
            )
        selection_sr = "residual"
    return CampaignConfig(
        seed=a.seed,
        s1_count=a.s1_count,
        top_k=a.top_k,
        max_batches=a.max_batches,
        space_version=a.space_version,
        n_cap=a.n_cap,
        family_budget=a.family_budget,
        min_s1_exposure=a.min_s1_exposure,
        stage1_rule=a.stage1_rule,
        selection_sr=selection_sr,
        selection_rule=a.selection_rule,
        universe=a.universe,
        harness_recovery=parse_recovery(a.harness_recovery),
        cross_span=a.cross_span,
        model_choice_n=a.model_choice_n,
        model_terms=terms,
        **ridge,
    )


def v2_catalog_problem(catalog_path: Path) -> str | None:
    """Why a v2 campaign must not start (c3reg review): the catalog has no rule v2 rows, holds rows that today's v1
    rows and the frozen exclusion list no longer give (a v1 reload, a restored backup), or the list is missing or
    changed. The validator refuses the same states; a campaign tick would otherwise record every cell whose panel
    cannot be built as `error` and retire it. None = the rows are what the rule says."""
    from quant_research.capture.run import repo_root
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import PIT_RULE_V2, rule_rows, v2_membership
    from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions

    try:
        frozen = load_exclusions((repo_root() / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
    except (OSError, ValueError) as e:
        return f"exclusion list {EXCLUSIONS_FILE} refused: {e}"
    catalog = Catalog.open(catalog_path)
    try:
        have = sorted((iid, a, b) for iid, _, a, b in rule_rows(catalog, PIT_RULE_V2))
        if not have:
            return f"catalog has no {PIT_RULE_V2} rows: run tools/universe_v2.py load-catalog"
        if have != v2_membership(catalog, frozen):
            return f"catalog holds stale {PIT_RULE_V2} rows: run tools/universe_v2.py load-catalog"
        return None
    finally:
        catalog.close()


def validator_hold(universe: str) -> str | None:
    """Why a campaign's candidates are not sent to the validator outbox, or None (univ3 review, univ3b): the
    validator judges every request on ONE universe (v3 since ADR-096) and a request does not name its own, so a
    candidate found on other members would be judged on members it was not found on and spend a query. The same
    question `tools/submit_candidates.py` asks."""
    from quant_research.validator.process import submit_problem

    return submit_problem(universe)


def window_months() -> list[str]:
    """Every UTC month of the campaign windows (`WINDOWS`; the end month is outside)."""
    months: list[str] = []
    for (y0, m0), (y1, m1) in WINDOWS.values():
        months += [f"{k // 12:04d}-{k % 12 + 1:02d}" for k in range(y0 * 12 + m0 - 1, y1 * 12 + m1 - 1)]
    return sorted(set(months))


def vintage_problem(root: Path) -> str | None:
    """Why a v3 campaign must not start (task `vintage`, ADR-097): the record that pins the file versions research
    reads (`tools/research_vintage.py --write`) cannot be read, a pinned file is gone or has another size (the tool
    compares the bytes), or a fetch-stamped file of a dataset the panels read is not pinned yet inside the campaign
    windows: its values could still move under the campaign. None = every such file is pinned."""
    from quant_research.backtest.panel import MARKET_DATASETS, SYMBOL_DATASETS, lake_symbols
    from quant_research.data.vintage import campaign_problem

    # a market dataset: only the series a panel reads (DefiLlama also holds chains and coins no panel reads, and a
    # series that is no longer fetched could never be pinned); a per-symbol dataset: every symbol
    reads: dict[str, list[str] | None] = {dataset: lake_symbols("", dataset) for dataset in MARKET_DATASETS}
    reads.update(dict.fromkeys(SYMBOL_DATASETS))
    return campaign_problem(root, reads, window_months())


def v3_catalog_problem(root: Path) -> str | None:
    """Why a v3 campaign must not start (univ3): the v3 rows are not the rows the last `tools/universe_v3.py
    load-catalog --apply` recorded under the data root (no record, no rows, rows changed by hand or by a restored
    backup), or the record was written under another exclusion list than the one pinned in code. v3 cannot be
    recomputed here like v2: its days come from the source. None = the rows are what that load wrote."""
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import v3_load_problem

    # univ3b: one check for the campaign, the validator and the paper process (the rule's past is pinned in code)
    catalog = Catalog.open(root / "meta" / "catalog.db")
    try:
        return v3_load_problem(catalog, root)
    finally:
        catalog.close()


def versions_by_area(
    cells: Sequence[Any],
    coverage: Mapping[str, Mapping[str, str]],
    lags: Mapping[str, int],
    seals: Mapping[str, int],
    *,
    harness: str,
    space: str,
    rules: str | None = None,
) -> dict[str, Any]:
    """c3 to-do (1) (ADR-072 decision 6): each closing area's ledger versions, from the datasets its cells read
    (`panel_datasets` of the base family; the model area reads its families' union) and their research coverage in
    every window (`window=count:max_fetched_ns`), lag-policy version and seal epoch; with the backtest evaluation
    rules (c3fix1, ADR-080 addendum 2; default `backtest.run.evaluation_rules()`)."""
    from quant_research.backtest.run import evaluation_rules
    from quant_research.brain.absence_ledger import area_versions

    judged_under = evaluation_rules() if rules is None else rules
    from quant_research.search.campaign_runner import area_of
    from quant_research.search.pipeline import panel_datasets
    from quant_research.strategy.templates import base_family

    reads: dict[str, set[str]] = {}
    for cell in cells:
        reads.setdefault(area_of(cell), set()).update(panel_datasets(base_family(cell.family)))
    every: set[str] = set()
    for ds_set in reads.values():
        every |= ds_set
    per_dataset = {ds: ";".join(f"{w}={coverage[w].get(ds, 'none')}" for w in sorted(coverage)) for ds in sorted(every)}
    return {
        area: area_versions(
            sorted(ds),
            coverage=per_dataset,
            lags=lags,
            seals=seals,
            harness=harness,
            space=space,
            rules=judged_under,
        )
        for area, ds in sorted(reads.items())
    }


RUN_OF_CLOSED = 3  # ADR-072 decision 4(b): sources closed in a row (a human review since ADR-082 addendum 1)
INTERIM_SHARE = 0.5  # ADR-072 decision 4(c), the usage of ADR-082 addendum 3


def closed_at_ns(conn: sqlite3.Connection, run: str, cells: Sequence[str]) -> int | None:
    """When the last trial of these cells finished (folds `<run id>:<cell key>:<pull>`), read from research.db
    (ADR-082 addendum 1 decision 4); None when they have no finished trial."""
    wanted = set(cells)
    times = [t for key, t in finished_by_cell(conn, run).items() if key in wanted]
    return max(times) if times else None


def finished_by_cell(conn: sqlite3.Connection, run: str) -> dict[str, int]:
    """The last finish time per cell key of one run, in one range query over the run's folds: `<run>:` up to
    `<run>;` (';' follows ':'; a run id has no ':' and a cell key neither). Own folds are `<run>:<cell>:<pull>`, cross
    folds `<run>:<cell>:<pull>:x` (`campaign_runner` `fold_x`); both count, like the candidate's own and cross."""
    out: dict[str, int] = {}
    rows = conn.execute(
        "select fold, max(finished_ns) from trial where fold >= ? and fold < ? and finished_ns is not null "
        "group by fold",
        (f"{run}:", f"{run};"),
    ).fetchall()
    for fold, finished in rows:
        parts = str(fold).split(":")
        if len(parts) >= 3 and parts[0] == run and parts[3:] in ([], ["x"]):
            out[parts[1]] = max(out.get(parts[1], int(finished)), int(finished))
    return out


def last_candidate_ns(conn: sqlite3.Connection, history: Sequence[Mapping[str, object]]) -> int | None:
    """When the last R0 candidate's S3 trials (own and cross) finished: the run of closed sources counts from it."""
    ids: list[int] = []
    for h in history:
        summary = h.get("summary")
        if h.get("cause") != "candidate" or not isinstance(summary, Mapping):
            continue
        s = cast(Mapping[str, object], summary)
        ids += [v for v in (s.get("s3_trial_id"), s.get("cross_trial_id")) if isinstance(v, int)]
    if not ids:
        return None
    row = conn.execute(
        f"select max(finished_ns) from trial where trial_id in ({','.join('?' * len(ids))})",  # noqa: S608 - only ?s
        ids,
    ).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def family_states(
    state: Any,
    prior_s3: Mapping[str, int],
    config: Any,
    *,
    groups: Sequence[Sequence[Any]],
    recovery: tuple[int, int] | None,
) -> dict[str, tuple[str, list[str]]]:
    """Each closing area's state (ADR-082 addendum 1 decision 3) and its cell keys: `area_state` (ADR-072 decision
    3, as the absence ledger judges it), or `ended` when the area has no R0 candidate, every preregistered group
    opened and every cell of the area retired with budget left."""
    from quant_research.brain.decisions import AreaEvidence, ExhaustRule, area_state
    from quant_research.brain.power_statement import wilson_interval
    from quant_research.search.campaign import Cell
    from quant_research.search.campaign_runner import area_of, area_use
    from quant_research.validator.funnel_power import RHO_UPPER_COVERAGE_OK

    lower = None if recovery is None else wilson_interval(*recovery)
    rule = ExhaustRule(MAX_UNDETERMINED_SHARE, MIN_ABSENCE_POWER, RHO_UPPER_COVERAGE_OK)
    # the cells the campaign ever made eligible (grid groups and transition targets), not `all_cells()`: that
    # closure also names targets no batch ever queued, which could never retire
    cells = [Cell.parse(k) for k in state.cells]
    all_open = {c.key for g in groups for c in g} <= set(state.cells)
    retired = set(state.retired)
    out: dict[str, tuple[str, list[str]]] = {}
    for u in area_use(state, prior_s3, config):
        evidence = AreaEvidence(
            u.batches,
            u.budget if u.budget is not None else math.inf,
            u.r0_candidates,
            u.undetermined_share,
            None if lower is None else lower[0],
            None,
        )
        st: str = area_state(evidence, rule)[0]
        mine = [c.key for c in cells if area_of(c) == u.area]
        if st == "open" and u.r0_candidates == 0 and all_open and mine and all(k in retired for k in mine):
            st = "ended"
        out[u.area] = (st, mine)
    return out


def direction_report(
    state: Any,
    prior_s3: Mapping[str, int],
    config: Any,
    *,
    groups: Sequence[Sequence[Any]],
    recovery: tuple[int, int] | None,
    conn: sqlite3.Connection,
    n_cap_reached: bool,
) -> dict[str, object]:
    """ADR-072 decision 4 with ADR-082 addendum 1 (user decision 2026-12-19): the direction of this tick. The source
    set is the space version's (`brain.sources.SOURCES_BY_SPACE`, never in the campaign identity); none -> not
    judged. Information barrier (ADR-082): with an R0 candidate only counts are given, no family or source table."""
    from quant_research.brain.decisions import SourceState, budget_usage, closing_order, direction_change, source_states
    from quant_research.brain.sources import SOURCES_BY_SPACE
    from quant_research.search.campaign_runner import pooled_n

    sources = SOURCES_BY_SPACE.get(config.space_version)
    if sources is None:
        return {"direction": "no_source_set", "space_version": config.space_version}
    families = family_states(state, prior_s3, config, groups=groups, recovery=recovery)
    states: dict[str, SourceState] = {f: cast(SourceState, st) for f, (st, _cells) in families.items()}
    verdicts = source_states(states, sources)
    finished = finished_by_cell(conn, state.run_id)  # one query for the run
    closed_at: dict[str, int] = {}
    for source, verdict in verdicts.items():
        if verdict != "closed":
            continue
        testable = [f for f in sources.groups[source] if f not in sources.incomplete]
        times = [finished[k] for f in testable for k in families[f][1] if k in finished]
        closed_at[source] = max(times, default=0)  # no trial at all: the oldest
    candidates = len(state.candidates)
    last = last_candidate_ns(conn, state.history) if candidates else None
    if candidates and last is None:  # a candidate whose trials have no finish time: the run still resets to 0
        last = max(closed_at.values(), default=0)
    start, now = pooled_n([], prior_s3), pooled_n(state.history, prior_s3)
    cap: int | None = config.n_cap
    usage = None if cap is None or cap <= start else budget_usage(now, start_n=start, n_cap=cap)
    decision, why = direction_change(
        closed_at,
        last_candidate_ns=last,
        n_cap_reached=n_cap_reached,
        budget_used=0.0 if usage is None else usage,
        candidates=candidates,
        run_of_closed=RUN_OF_CLOSED,
        interim_share=INTERIM_SHARE,
    )
    run = [s for s in closing_order(closed_at) if last is None or closed_at[s] > last]
    out: dict[str, object] = {
        "direction": decision,
        "run_of_closed": len(run),
        "candidates": candidates,
        "pooled_n": now,
        "start_n": start,
        "n_cap": cap,
        "usage": usage,
    }
    if candidates:
        return out | {"barrier": "an R0 candidate exists: no family or source table (ADR-082)"}
    return out | {
        "reason": why,
        "closed_sources": run,
        "sources": verdicts,
        "families": {f: st for f, (st, _cells) in sorted(families.items())},
        "incomplete": sorted(sources.incomplete),
    }


def direction_tick(
    state: Any,
    prior_s3: Mapping[str, int],
    config: Any,
    *,
    groups: Sequence[Sequence[Any]],
    recovery: tuple[int, int] | None,
    conn: sqlite3.Connection,
    n_cap_reached: bool,
) -> dict[str, object]:
    """`direction_report`, never fatal (like the absence ledger block): a database or state problem is reported in
    the line and the tick still writes its report."""
    try:
        return direction_report(
            state, prior_s3, config, groups=groups, recovery=recovery, conn=conn, n_cap_reached=n_cap_reached
        )
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as e:
        return {"direction": "error", "direction_error": f"{type(e).__name__}: {e}"}


def direction_lines(direction: Mapping[str, object]) -> list[str]:
    """The report's section on the direction change; under the information barrier only the counts."""
    lines = [
        "## 방향 전환 (ADR-072 결정 4, ADR-082 보강 1)",
        "",
        f"- 판정: {direction.get('direction')} (stop은 N 상한만, review는 사람 재검토 신호이고 틱은 계속한다)",
    ]
    if "direction_error" in direction:
        return [*lines, f"- 오류: {md(direction['direction_error'])}"]
    if direction.get("direction") == "no_source_set":
        return [*lines, f"- 공간 v{direction.get('space_version')}의 정보원 집합이 없어 판정하지 않았다"]
    usage = direction.get("usage")
    lines += [
        f"- 사용률 (N - 시작 N) / (상한 - 시작 N): {'-' if not isinstance(usage, float) else f'{usage:.3f}'} "
        f"(N {direction.get('pooled_n')}, 시작 {direction.get('start_n')}, 상한 {direction.get('n_cap')})",
        f"- R0 후보 {direction.get('candidates')}, 연속 닫힘 {direction.get('run_of_closed')} "
        f"(재검토 기준 {RUN_OF_CLOSED})",
    ]
    if "barrier" in direction:
        return [*lines, "- 정보 차단: R0 후보가 있어 계열·정보원 표를 내지 않는다 (ADR-082)"]
    lines += [f"- 이유: {md(direction.get('reason'))}", "", "| 정보원 | 상태 |", "|---|---|"]
    lines += [f"| {s} | {v} |" for s, v in cast(Mapping[str, object], direction.get("sources", {})).items()]
    lines += ["", "| 계열(영역) | 상태 |", "|---|---|"]
    lines += [f"| {f} | {v} |" for f, v in cast(Mapping[str, object], direction.get("families", {})).items()]
    return lines


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True, type=run_id)
    # ADR-049: 'preregistered' starts with group G1 and adds G2..G4 in later rounds; 'cli' runs only the grid below
    ap.add_argument("--grid", choices=("preregistered", "cli"), default="preregistered")
    ap.add_argument("--timeframes", nargs="*", default=["4h", "1d"], choices=sorted(TIMEFRAME_S))
    ap.add_argument("--top-m", nargs="*", type=int, default=[100])
    ap.add_argument("--windows", nargs="*", default=["w2"], choices=sorted(WINDOWS))
    ap.add_argument("--families", nargs="*", default=None)
    ap.add_argument("--max-batches", type=int, default=None)
    ap.add_argument("--max-hours", type=float, default=None)
    ap.add_argument("--max-pulls", type=int, default=3)
    ap.add_argument(
        "--space-version",
        type=int,
        choices=(2, 3, 5),
        default=2,
        help="3: the capped spaces and the 90-day warm-up of ADR-051 (a new run id; c1 was run with 2); "
        "5: the v5 spaces of ADR-061 (c3)",
    )
    # c3prep (c3 to-do (4), (5); ADR-078, ADR-079): the selection SR defaults to residual; the stage-1 and the
    # selection rules keep their defaults (r0, funnel) until the c3 registration chooses (H5)
    ap.add_argument("--selection-sr", choices=("raw", "residual"), default=None, help="default: residual (ADR-078)")
    ap.add_argument("--stage1-rule", choices=("r0", "r1", "r2"), default="r0", help="T1 stage-1 rule (ADR-067)")
    ap.add_argument("--selection-rule", choices=("funnel", "f1b"), default="funnel", help="ADR-079: f1b needs v5")
    # c3reg: the universe rule (v2 = v1 without the non-crypto products); c1 / c2 resume on the v1 default
    ap.add_argument(
        "--universe",
        choices=("v1", "v2", "v3"),
        default="v1",
        help="pit_top100 rule version (c3: v2; v3 = v2 without the contracts that stopped trading, univ3)",
    )
    ap.add_argument("--s1-count", type=int, default=60)
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--report", type=Path, default=None)
    # 4 threads ran c1 into the 2 GB gate (B9); without the flag an inherited POLARS_MAX_THREADS wins, else 2
    ap.add_argument("--polars-threads", type=int, default=None)
    ap.add_argument("--log-file", type=Path, default=None, help="append stdout and stderr here (pythonw has none)")
    # ADR-072 / ADR-070 / ADR-077 (t1impl2): all off by default, so c1 / c2 resume and run as before
    ap.add_argument("--n-cap", type=int, default=None, help="ADR-072: no batch whose pooled N would pass this")
    ap.add_argument("--family-budget", type=float, default=None, help="ADR-072: the area budget factor (1.5)")
    ap.add_argument("--min-s1-exposure", type=float, default=0.0, help="ADR-070: the S1 exposure bar (0.05; 0 off)")
    ap.add_argument("--cost-calibration", default=None, help="ADR-077: the cost table id for S2 / S3 / cross")
    ap.add_argument("--s1-calibrated", action="store_true", help="ADR-077 decision 9: S1 round trips from the table")
    ap.add_argument(
        "--harness-recovery",
        default=None,
        help="ADR-072 decision 3: found/planted at z 4 of the harness at this N (e.g. 30/258); with it, an area "
        "whose budget is spent is written to the absence ledger as exhausted",
    )
    # ADR-085 C1 (powerplan P4a): off by default, so every earlier campaign resumes; not registered for any run yet
    ap.add_argument(
        "--cross-span",
        choices=("confirmation", "evaluation"),
        default="confirmation",
        help="ADR-085 C1: the cross S3 on the other window's confirmation split (default) or its whole evaluation "
        "span (selection start to window end; a new run id)",
    )
    # ADR-085 A3 (powerplan P4a): the ridge cell's settings. Absent = every campaign before (the three alphas of
    # ADR-054, all 13 terms, N from the judged S3 runs); not registered for any run yet
    ap.add_argument(
        "--ridge-alphas",
        default=None,
        help="ADR-085 A3: the alphas whose points compete in a ridge batch, a comma list (default 1,10,100); one "
        "alpha is one test",
    )
    ap.add_argument(
        "--model-choice-n",
        choices=("s3", "candidates"),
        default="s3",
        help="ADR-085 A3: s3 (default) counts the judged S3 runs; candidates also adds the points a ridge batch "
        "compared at S2 (two or more) to N",
    )
    ap.add_argument(
        "--model-terms",
        default=None,
        help="ADR-085 A3: the ridge cell's features, a comma list of its registered terms (default: all 13)",
    )
    return ap


def main() -> int:
    ap = build_parser()
    a = ap.parse_args()
    if a.s1_calibrated and a.cost_calibration is None:
        ap.error("--s1-calibrated reads the table of --cost-calibration")
    try:
        recovery = parse_recovery(a.harness_recovery)
    except ValueError as e:
        ap.error(str(e))
    if a.polars_threads is not None:  # before Polars is imported
        os.environ["POLARS_MAX_THREADS"] = str(a.polars_threads)
    else:
        os.environ.setdefault("POLARS_MAX_THREADS", "2")
    if a.log_file is not None:  # a scheduled run: refusals, gate stops and tracebacks must land somewhere
        a.log_file.parent.mkdir(parents=True, exist_ok=True)
        sink = a.log_file.open("a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = sink
        print(json.dumps({"start": datetime.now(UTC).isoformat(timespec="seconds"), "argv": sys.argv[1:]}))
    lower_priority()
    from quant_research.adapters.jobhost import write_json
    from quant_research.backtest.panel import Panel, PanelConfig
    from quant_research.backtest.panel_store import DEFAULT_DATASETS, PanelStore, Window, load_universe_panel
    from quant_research.backtest.run import evaluation_rules, policy_versions
    from quant_research.brain.absence_ledger import Versions, record_exhausted
    from quant_research.brain.absence_ledger import load as load_ledger
    from quant_research.brain.absence_ledger import save as save_ledger
    from quant_research.brain.decisions import AreaEvidence, ExhaustRule
    from quant_research.brain.power_statement import wilson_interval
    from quant_research.bulk.tiers import parse_state, unready_datasets, usable_datasets, visible_coverage
    from quant_research.capture.lock import AlreadyRunningError, InstanceLock
    from quant_research.capture.run import git_sha, repo_root
    from quant_research.catalog.coverage import research_coverage
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import UNIVERSE_RULES
    from quant_research.config import load_settings
    from quant_research.data.access import PointInTime
    from quant_research.errors import AppError
    from quant_research.research.guard import research_gate
    from quant_research.research.ledger import TrialLedger
    from quant_research.research.store import ResearchStore
    from quant_research.search.bandit import BanditPrior, FamilyBandit
    from quant_research.search.campaign import (
        CampaignState,
        Cell,
        negative_report,
    )
    from quant_research.search.campaign_runner import (
        PRECHECK_PRIOR,
        Rounds,
        SplitRule,
        area_use,
        earlier_histories,
        evaluation_span,
        judged_s3_counts,
        run_campaign,
        split_window,
    )
    from quant_research.search.pipeline import panel_datasets
    from quant_research.strategy.templates import ALL_FAMILIES, base_family
    from quant_research.validator.funnel_power import HARNESS_V2, REPEAT_Z, RHO_UPPER_COVERAGE_OK
    from quant_research.validator.process import (
        ValidatorError,
        load_validator_calibration,
        submit_campaign_candidates,
    )
    from quant_research.validator.verdict import DecisionRule

    root = load_settings().data_root
    families = a.families or list(ALL_FAMILIES)
    unknown = sorted(set(families) - set(ALL_FAMILIES))
    if unknown:
        ap.error(f"unknown families {unknown}")
    state_path = root / "run" / f"campaign-{a.run_id}.json"
    # rewards are validation-split daily SRs (~0.01-0.1): a prior on that scale, no minimum-budget lottery
    prior = BanditPrior(mu0=0.0, k0=1.0, sigma=0.05, gamma=0.98, min_pulls=0.0)
    if a.grid == "preregistered":
        # ADR-055: a v3 campaign follows its own round order (model cells, regime gates); c1 keeps ADR-049's
        groups = round_groups(families, a.space_version)
        grid = groups[0]
    else:
        grid = [Cell(f, tf, m, w) for w in a.windows for tf in a.timeframes for m in a.top_m for f in families]
        groups = [grid]
    try:
        config = campaign_config(a)
    except ValueError as e:
        ap.error(str(e))
    recovery = config.harness_recovery  # one parsed value: the identity's and the absence ledger evidence's
    cost_table = None
    if a.cost_calibration is not None:  # before the lock and any database: a missing table is a refusal
        try:
            cost_table = load_validator_calibration(root, a.cost_calibration)
        except ValidatorError as e:
            print(json.dumps({"refused": str(e)}))
            return 3
    ledger_path = root / "run" / "absence-ledger.json"
    if recovery is not None and config.family_budget is not None:  # an unreadable ledger: refused before any batch
        try:
            load_ledger(ledger_path)
        except (ValueError, OSError) as e:
            print(json.dumps({"refused": f"absence ledger {ledger_path.name}: {type(e).__name__}: {e}"}))
            return 3
    if config.universe in ("v2", "v3"):  # c3reg review: without the rule's rows every cell's panel fails and retires
        why = v2_catalog_problem(root / "meta" / "catalog.db") if config.universe == "v2" else v3_catalog_problem(root)
        if why is None and config.universe == "v3":  # v1 / v2 campaigns are closed: their identity stays as it was
            why = vintage_problem(root)
        if why is not None:
            print(json.dumps({"refused": why}))
            return 3
    split_rule = SplitRule.of(a.space_version)
    settings: dict[str, object] = {
        "grid": [c.key for c in grid],
        "grid_mode": a.grid,
        "max_pulls": a.max_pulls,
        "config": config.identity(),
    }
    if cost_table is not None:  # the costs define the evaluations: a resume must keep them (absent = the priors)
        settings["cost"] = {"calibration": cost_table.version_id, "s1_calibrated": bool(a.s1_calibrated)}
    if state_path.exists():
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        state = CampaignState.from_json(saved["state"])
        given = json.loads(json.dumps(settings))
        if not resumable(state.settings, given, [c.key for c in groups[0]]):
            print(
                json.dumps(
                    {
                        "refused": "resume with other settings",
                        "hint": resume_hint(
                            cast(Mapping[str, object], state.settings.get("config", {})),
                            cast(Mapping[str, object], given.get("config", {})),
                        ),
                        "saved": state.settings,
                        "given": settings,
                    },
                    ensure_ascii=False,
                )
            )
            return 1  # a resumed batch must propose the same points (no new evaluations, no mixed campaign)
        bandit = FamilyBandit.restore(tuple(c.key for c in state.all_cells()), prior, saved["bandit"])
        print(json.dumps({"resumed": a.run_id, "batches_done": len(state.history)}))
    else:
        state = CampaignState.new(a.run_id, grid, max_pulls=a.max_pulls)
        state.settings = json.loads(json.dumps(settings))
        bandit = FamilyBandit(tuple(c.key for c in state.all_cells()), prior)
    store = PanelStore(root / "cache" / "panels")
    gate0 = research_gate(root)
    stop_file = root / "run" / "STOP-campaign"
    deadline = None if a.max_hours is None else time.monotonic() + a.max_hours * 3_600
    loaded: dict[tuple[str, str, int, tuple[str, ...]], tuple[Panel, Panel]] = {}
    spans: dict[tuple[str, str, int, tuple[str, ...]], Panel] = {}  # ADR-085 C1: the cross S3's evaluation span

    def drop_panels() -> None:
        loaded.clear()
        spans.clear()

    # v2.3 step 11: tiers still downloading are not used. The state is read at the start (an unreadable file refuses
    # the tick) and again for every panel and round, because a tier's download may start during a long tick; a read
    # that fails then stops the campaign as a transient failure (inside a batch a plain error would be recorded as
    # a cell error and retire the grid).
    tier_path = root / "run" / "data-queue-state.json"

    def read_unready() -> frozenset[str]:
        raw: Mapping[str, Mapping[str, object]] = (
            cast(Mapping[str, Mapping[str, object]], json.loads(tier_path.read_text(encoding="utf-8")))
            if tier_path.exists()
            else {}
        )
        return unready_datasets({str(k): parse_state(str(k), v) for k, v in raw.items()})

    def unready_now() -> frozenset[str]:
        try:
            return read_unready()
        except (ValueError, AttributeError, TypeError, OSError) as e:
            raise PermissionError(f"unreadable {tier_path.name}: {type(e).__name__}: {e}") from e

    try:
        print(json.dumps({"unready_tiers": sorted(read_unready())}))
    except (ValueError, AttributeError, TypeError, OSError) as e:
        print(json.dumps({"refused": f"unreadable {tier_path.name}: {type(e).__name__}: {e}"}))
        return 1

    try:  # one research process at a time: close_abandoned() below assumes nobody else has running trials
        lock = InstanceLock(root / "run" / "research.lock").__enter__()
    except AlreadyRunningError as e:
        print(json.dumps({"refused": f"another research process holds run/research.lock: {e}"}))
        return 2
    catalog = Catalog.open(root / "meta" / "catalog.db")
    research = ResearchStore.open(root / "meta" / "research.db")
    try:
        ledger = TrialLedger(research, env_id=ENV_ID, code_sha=git_sha(repo_root()))
        ledger.close_abandoned()
        pit = PointInTime(catalog)

        def panel_key(cell: Cell) -> tuple[str, str, int, tuple[str, ...]]:
            # v2.3 step 7: metrics / spot only for the families that read them; step 11: only finished tiers
            datasets = usable_datasets(panel_datasets(base_family(cell.family)), unready_now(), keep=DEFAULT_DATASETS)
            return cell.window, cell.timeframe, cell.top_m, datasets

        def window_panel(
            cell: Cell, key: tuple[str, str, int, tuple[str, ...]], span: str | None
        ) -> tuple[Panel, Window]:
            """The universe panel of the cell's whole research window (the caller cuts it and keeps only the cut)."""
            (y0, m0), (y1, m1) = WINDOWS[cell.window]
            window = Window(month_ns(y0, m0), month_ns(y1, m1))
            t0 = time.monotonic()
            universe = load_universe_panel(
                pit,
                root,
                store,
                window,
                PanelConfig(TIMEFRAME_S[cell.timeframe] * 10**9),
                top_m=cell.top_m,
                rule=UNIVERSE_RULES[config.universe],
                datasets=key[3],
            )
            line: dict[str, object] = {
                "panel": list(key),
                "built": universe.built,
                "reused": universe.reused,
                "missing": list(universe.missing),
                "rows": universe.panel.frame.height,
                "s": round(time.monotonic() - t0, 1),
            }
            print(json.dumps(line if span is None else line | {"span": span}))
            sys.stdout.flush()
            return universe.panel, window

        def panels(cell: Cell) -> tuple[Panel, Panel]:
            key = panel_key(cell)
            if key not in loaded:
                loaded.clear()  # one panel in memory at a time
                spans.clear()
                panel, window = window_panel(cell, key, None)
                loaded[key] = split_window(panel, window, rule=split_rule)
            return loaded[key]

        def cross_panels(cell: Cell) -> Panel:
            """ADR-085 C1 (`--cross-span evaluation`): the whole evaluation span of the cell's window, selection
            start to window end with the window's own first months as warm-up. Called for the OTHER window's cell."""
            key = panel_key(cell)
            if key not in spans:
                loaded.clear()  # one panel in memory at a time, the span included
                spans.clear()
                panel, window = window_panel(cell, key, "evaluation")
                spans[key] = evaluation_span(panel, window, rule=split_rule)
            return spans[key]

        def out_of_time() -> bool:
            return deadline is not None and time.monotonic() > deadline

        def persist(s: CampaignState, b: FamilyBandit) -> None:
            write_json(state_path, {"state": s.to_json(), "bandit": b.snapshot()})
            last = s.history[-1] if s.history else {}
            print(
                json.dumps(
                    {"round": s.round, "batch": len(s.history), "cell": last.get("cell"), "cause": last.get("cause")}
                )
            )
            sys.stdout.flush()

        windows_ns = {w: (month_ns(*lo), month_ns(*hi)) for w, (lo, hi) in WINDOWS.items()}
        rounds = Rounds(
            groups,
            lambda: visible_coverage(research_coverage(catalog, windows_ns), unready_now()),
            on_start=drop_panels,
        )
        # ADR-049 decision 2: the S3 null N of earlier campaigns on the same splits, one history per run id (a copy
        # such as campaign-c1-old.json must not count c1 twice; this run's own file is never counted)
        others: list[CampaignState] = []
        for other in sorted((root / "run").glob("campaign-*.json")):
            try:
                others.append(CampaignState.from_json(json.loads(other.read_text(encoding="utf-8"))["state"]))
            except (KeyError, ValueError, TypeError) as e:
                print(json.dumps({"refused": f"unreadable campaign file {other.name}: {type(e).__name__}: {e}"}))
                return 1  # the S3 null N would silently drop its runs
        prior_s3 = judged_s3_counts(earlier_histories(others, a.run_id))
        try:  # ADR-073 decision 3: the T5 pre-check trials are part of the prior N (bar and N cap)
            prechecked = precheck_prior(root / "run")
        except AppError as e:
            print(json.dumps({"refused": str(e)}))
            return 1
        if prechecked:
            prior_s3 = {**prior_s3, PRECHECK_PRIOR: prechecked}
        print(json.dumps({"prior_s3": prior_s3, "round": state.round}))
        # design v2.3 section 3: the pooled bar and its power at this tick's N (a report; the bar is unchanged).
        # ADR-085 C1: on the evaluation span a cell's pooled days depend on its window, so the report is per window
        days_by = pooled_days_by_window(config.cross_span, a.space_version)
        bars = bar_report(state.history, prior_s3, days_by, config.stage1_rule, ridge_choice=ridge_choice(config))
        print(json.dumps(bars))

        outcome = run_campaign(
            state,
            bandit,
            ledger=ledger,
            catalog=catalog,
            panels=panels,
            cross_panels=cross_panels,  # asked only under --cross-span evaluation
            config=config,
            gate=gate0,
            stop=stop_file.exists,
            persist=persist,
            out_of_time=out_of_time,
            rounds=rounds,
            prior_s3=prior_s3,
            calibration=cost_table,
            s1_calibrated=bool(a.s1_calibrated),
        )
        # ADR-072 decision 3: an area whose budget is spent with no R0 candidate goes to the absence ledger as
        # `exhausted` (with its power interval; needs the harness recovery at this N). Never an absence: the rho
        # bound's coverage is not confirmed (RHO_UPPER_COVERAGE_OK), so `rho_bound_usable` is that constant.
        # v2.3 step 9 (B10): new candidates go to the validator outbox at the end of every tick (research.lock held)
        held = validator_hold(config.universe)
        if held is None:
            sent = submit_campaign_candidates(research, state.history, rule=DecisionRule(), now_ns=time.time_ns())
            print(json.dumps({"validator_submitted": sent.submitted, "validator_skipped": sent.skipped}))
        else:  # the candidates stay in the campaign's history: nothing is lost, nothing is judged on other members
            print(json.dumps({"validator_submitted": 0, "validator_held": held}))
        # After the submission, and never fatal (review): a ledger problem must not cost the tick its report.
        if recovery is not None and config.family_budget is not None:
            found_z4, planted_z4 = recovery
            lower = wilson_interval(found_z4, planted_z4)
            evidence = {
                u.area: AreaEvidence(
                    u.batches,
                    u.budget if u.budget is not None else math.inf,
                    u.r0_candidates,
                    u.undetermined_share,
                    None if lower is None else lower[0],
                    None,
                )
                for u in area_use(state, prior_s3, config)
            }
            try:
                before = load_ledger(ledger_path)
                every_ds = sorted(
                    {d for c in state.all_cells() for d in panel_datasets(base_family(c.family))}
                )  # the datasets whose versions the entries hold for (ADR-072 decision 6, c3 to-do (1))
                lags, seals = policy_versions(catalog, every_ds)
                by_area = versions_by_area(
                    state.all_cells(),
                    visible_coverage(research_coverage(catalog, windows_ns), unready_now()),
                    lags,
                    seals,
                    harness=f"harness-v{HARNESS_V2}",
                    space=f"v{a.space_version}",
                    rules=evaluation_rules(config.universe),
                )
                after = record_exhausted(
                    before,
                    evidence,
                    ExhaustRule(
                        max_undetermined_share=MAX_UNDETERMINED_SHARE,
                        min_power=MIN_ABSENCE_POWER,
                        rho_bound_usable=RHO_UPPER_COVERAGE_OK,
                    ),
                    strength_z=REPEAT_Z,
                    holdout_days=HOLDOUT_DAYS,
                    tested=f"campaign {a.run_id}, space v{a.space_version}, pooled N cap {config.n_cap}",
                    recorded=datetime.now(UTC).date(),
                    # each area holds for the data it read: a data change reopens its entry (ADR-072 decision 6);
                    # `versions` is only the fallback of an area without cells
                    versions=Versions(
                        {}, f"harness-v{HARNESS_V2}", f"v{a.space_version}", rules=evaluation_rules(config.universe)
                    ),
                    versions_by_area=by_area,
                )
                if after != before:
                    save_ledger(after, ledger_path)
                changed = [e for e, b in zip(after, before, strict=False) if e != b]
                print(
                    json.dumps(
                        {
                            "exhausted_recorded": [e.scope for e in after[len(before) :]],
                            "exhausted_reopened": [e.scope for e in changed],
                        }
                    )
                )
            # LedgerError and a JSON error are ValueErrors; the catalog reads of the data versions can raise
            # sqlite3.Error (a locked database): never fatal, the tick's report still gets written
            except (ValueError, OSError, sqlite3.Error) as e:
                print(json.dumps({"exhausted_error": f"{type(e).__name__}: {e}"}))
        # ADR-072 decision 4 / ADR-082 addendum 1: the direction of this tick (review signal, never a stop of its
        # own; research.db only read through the open connection), never fatal
        direction = direction_tick(
            state,
            prior_s3,
            config,
            groups=groups,
            recovery=recovery,
            conn=research.conn,
            n_cap_reached=outcome.status == "n_cap",
        )
        print(json.dumps(direction, ensure_ascii=False))
    finally:
        research.close()
        catalog.close()
        lock.__exit__(None, None, None)
    report = negative_report(state) | {"status": outcome.status, "reason": outcome.reason, "ran": outcome.batches}
    write_json(root / "run" / "data-queue.json", {"run_id": a.run_id, "next_data": report["next_data"]})
    out = a.report or repo_root() / "docs" / "measurements" / f"campaign-{a.run_id}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# 캠페인 {a.run_id} (tools/run_campaign.py)",
        "",
        "> 연구 역할, 봉인 epoch 2 연구 창 안. 측정 기록이며 성과 주장이 아니다. 후보는 validator 판정 전이다.",
        "",
        "| 항목 | 값 |",
        "|---|---|",
        *(f"| {k} | {md(json.dumps(v, ensure_ascii=False))} |" for k, v in report.items()),
        "",
        *power_lines(state.history, prior_s3, days_by, ridge_choice=ridge_choice(config)),
        "",
        *direction_lines(direction),
        "",
        "## 배치",
        "",
        "> best S2의 손익 분해(자본 대비): 순수익 = 가격 손익 - 비용 + 펀딩. 펀딩이 음수면 지급이다.",
        "",
        "| # | 셀 | 원인 | 보상 | best S2 SR | 순수익 | 비용 | 펀딩 | S3 SR | 교차 S3 SR | 결합 SR | 결합 기준 "
        "| S3 trial | 오류 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, h in enumerate(state.history, 1):
        raw = h.get("summary")
        sm: dict[str, object] = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
        lines.append(
            f"| {i} | {md(h['cell'])} | {cause_cell(h)} | {h['reward']} | {sm.get('best_sr_net')} "
            f"| {sm.get('best_total_return')} | {sm.get('best_cost_fraction')} | {sm.get('best_funding_fraction')} "
            f"| {sm.get('s3_sr')} "
            f"| {sm.get('cross_sr')} | {sm.get('pooled_sr')} | {sm.get('pooled_threshold')} "
            f"| {sm.get('s3_trial_id')} | {md(sm.get('error', ''))} |"
        )
    out.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    print(json.dumps({"status": outcome.status, "reason": outcome.reason, "report": str(out)}, ensure_ascii=False))
    return 0 if outcome.status in ("exhausted", "budget", "waiting_data") else 3


if __name__ == "__main__":
    raise SystemExit(main())
