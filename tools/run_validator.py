"""v2.2 B8 (validator side): judge the pending validation requests on the sealed holdouts.

    uv run python tools/run_validator.py

Reads research.db read-only (the outbox), writes only validator.db (submissions, access log, budget, verdicts,
acks) and validator-trials.db (its own trial ledger of the holdout runs). Holdout panels are built through the
panel store in the VALIDATOR role: H_hist [2023-01, 2024-12) and H_fwd [2026-07, 2026-11), each with the same
feature warm-up research gives (up to 1,200 bars of earlier rows, from 2020-01 at the earliest), the universe = the
point-in-time members of rule v2 (a top-30 cell's request: their top 30 by the previous month's quote volume, P14 = B;
exit 3 when a request names no universe), the spec's timeframe, and the stressed latencies the rule needs. The
query budget is the rule's k. Holds run/validator.lock (one validator at a time). Prints one line per request with
its ack bit (null when there is no verdict) - exactly what research can read; refusal reasons stay in validator.db."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

EARLIEST_NS = 1_577_836_800 * 10**9  # 2020-01-01: the first month of the lake history


def month_ns(y: int, m: int) -> int:
    return int(datetime(y, m, 1, tzinfo=UTC).timestamp()) * 10**9


def month_floor(ns: int) -> int:
    d = datetime.fromtimestamp(ns // 10**9, UTC)
    return month_ns(d.year, d.month)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--log-file", type=Path, default=None, help="append stdout and stderr here (pythonw has none)")
    ap.add_argument(
        "--check-calibration",
        action="store_true",
        help="load the pinned cost table only, print its id and size, open no database (ADR-077 decision 6)",
    )
    a = ap.parse_args()
    if a.log_file is not None:  # a scheduled run (v2.3 step 9): its output must land somewhere
        a.log_file.parent.mkdir(parents=True, exist_ok=True)
        sink = a.log_file.open("a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = sink
        print(json.dumps({"start": datetime.now(UTC).isoformat(timespec="seconds")}))
    import structlog

    from quant_research.backtest.panel import Panel, PanelConfig, slice_panel
    from quant_research.backtest.panel_store import PanelStore, Window, load_universe_panel
    from quant_research.capture.lock import AlreadyRunningError, InstanceLock
    from quant_research.capture.run import git_sha, repo_root
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import PIT_RULE_V2, rule_rows, v2_membership
    from quant_research.catalog.universe_v2 import EXCLUSIONS_FILE, EXCLUSIONS_SHA256, load_exclusions
    from quant_research.config import load_settings
    from quant_research.data.access import PointInTime
    from quant_research.log import configure_logging
    from quant_research.research.ledger import TrialLedger
    from quant_research.research.store import ResearchStore
    from quant_research.search.campaign_runner import MAX_WARMUP_BARS
    from quant_research.search.pipeline import spec_panel_datasets
    from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec
    from quant_research.validator.process import (
        H_FWD,
        H_HIST,
        VALIDATOR_CALIBRATION,
        HoldoutRole,
        has_request_kind,
        load_validator_calibration,
        process_pending,
    )
    from quant_research.validator.store import ValidatorError, ValidatorStore, open_readonly
    from quant_research.validator.verdict import DecisionRule

    settings = load_settings()
    # ADR-077 decision 6: every validator run costs max(calibrated, prior) with the pinned table; without exactly that
    # table the validator does not run at all (no silent fall-back to the priors), before any lock or database
    try:
        calibration = load_validator_calibration(settings.data_root, VALIDATOR_CALIBRATION)
    except ValidatorError as e:
        print(json.dumps({"refused": str(e)}))
        return 3
    if a.check_calibration:
        print(
            json.dumps(
                {
                    "calibration": calibration.version_id,
                    "symbols": len(calibration.symbol_level),
                    "cells": len(calibration.cells),
                    "impact_k": len(calibration.impact_k),
                }
            )
        )
        return 0
    # logs to stderr (stdout carries the ack bits only); no frame locals: they hold holdout results (review step 9)
    configure_logging(settings.log_level, json=True, show_locals=False)
    log = structlog.get_logger("run_validator")
    root = settings.data_root
    try:
        lock = InstanceLock(root / "run" / "validator.lock").__enter__()
    except AlreadyRunningError as e:
        print(json.dumps({"refused": f"another validator holds run/validator.lock: {e}"}))
        return 2
    catalog = Catalog.open(root / "meta" / "catalog.db")

    # c3reg: the holdout universe is rule v2 (no non-crypto products). The run stops unless the catalog's v2 rows are
    # exactly what today's v1 rows and the frozen list give (no fall-back to v1, no stale v2 after a v1 reload), so
    # the logged sha names the rows used. Not stored in validator.db: no schema change, the rule hash is unchanged
    def refuse(why: str) -> int:  # before validator.db is opened: nothing registered, nothing read
        catalog.close()
        lock.__exit__(None, None, None)
        print(json.dumps({"refused": why}))
        return 3

    have = sorted((iid, a, b) for iid, _, a, b in rule_rows(catalog, PIT_RULE_V2))
    try:  # user item 6 (c3reg): a missing or changed list is a refusal, not a traceback
        frozen = load_exclusions((repo_root() / EXCLUSIONS_FILE).read_bytes(), sha256=EXCLUSIONS_SHA256)
    except (OSError, ValueError) as e:
        return refuse(f"exclusion list {EXCLUSIONS_FILE} refused: {e}")
    if not have or have != v2_membership(catalog, frozen):
        why = "has no" if not have else "holds stale"
        return refuse(f"catalog {why} {PIT_RULE_V2} rows: run tools/universe_v2.py load-catalog")
    research_ro = open_readonly(root / "meta" / "research.db")
    if not has_request_kind(research_ro):  # P14 = B: without the kind no request can name its holdout universe
        research_ro.close()
        return refuse("research.db has no validation_request.kind: apply research migration 0005 first")
    log.info("validator.universe", universe="v2", rule=PIT_RULE_V2, exclusions_sha256=EXCLUSIONS_SHA256, rows=len(have))
    store = ValidatorStore.open(root / "meta" / "validator.db")
    trials = ResearchStore.open(root / "meta" / "validator-trials.db")
    panels = PanelStore(root / "cache" / "panels")
    pit = PointInTime(catalog, role="validator")
    cache: dict[tuple[str, str, int, tuple[str, ...], int | None], Panel] = {}

    def holdout(spec: StrategySpec, role: HoldoutRole, latency_ns: int, top_m: int | None) -> Panel:
        # v2.3: metrics / spot for the families that read them; ADR-073: for a combination, of every ingredient.
        # P14 = B: a top-30 cell's holdout is the v2 top 30 by the previous month's quote volume (research's
        # top_m_by_month through load_universe_panel); None = every v2 member
        datasets = spec_panel_datasets(spec)
        key = (spec.timeframe, role, latency_ns, datasets, top_m)
        if key not in cache:
            cache.clear()  # one holdout panel in memory at a time (the research side's rule)
            target = H_HIST if role == "hist" else H_FWD
            tf = TIMEFRAME_NS[spec.timeframe]
            start = max(EARLIEST_NS, month_floor(target.first_ns - MAX_WARMUP_BARS * tf))  # research's warm-up
            window = Window(start, target.end_ns)
            universe = load_universe_panel(
                pit,
                root,
                panels,
                window,
                PanelConfig(tf, latency_ns=latency_ns),
                top_m=top_m,
                rule=PIT_RULE_V2,
                datasets=datasets,
            )
            if universe.missing:  # holdout-side information: the validator's log, not stdout (ack bits only)
                log.warning("validator.members_without_klines", holdout=role, members=len(universe.missing))
            cache[key] = slice_panel(
                universe.panel, target.first_ns, target.end_ns - tf, warmup_ns=target.first_ns - window.first_ns
            )
        return cache[key]

    try:
        ledger = TrialLedger(trials, env_id="ENV-VALIDATOR", code_sha=git_sha(repo_root()))
        try:
            outcomes = process_pending(
                research_ro,
                store=store,
                ledger=ledger,
                catalog=catalog,
                holdout=holdout,
                rule=DecisionRule(),
                calibration=calibration,
            )
        except ValidatorError as e:  # P14 = B: a request that names no holdout universe stops the run (no full panel)
            print(json.dumps({"refused": str(e)}))
            return 3
        k, used = store.budget(2)
    finally:
        research_ro.close()
        trials.close()
        store.close()
        catalog.close()
        lock.__exit__(None, None, None)
    for o in outcomes:  # the ack bit only (null: no verdict); "error" requests are retried on the next run
        print(json.dumps({"request_id": o.request_id, "ack": o.passed, "retry": o.status == "error"}))
    summary = {"processed": len(outcomes), "epoch": 2, "k": k, "used": used}
    print(json.dumps(summary | {"universe": "v2", "rule": PIT_RULE_V2, "exclusions_sha256": EXCLUSIONS_SHA256}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
