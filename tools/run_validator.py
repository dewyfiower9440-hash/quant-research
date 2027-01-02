"""v2.2 B8 (validator side): judge the pending validation requests on the sealed holdouts.

    uv run python tools/run_validator.py

Reads research.db read-only (the outbox), writes only validator.db (submissions, access log, budget, verdicts,
acks) and validator-trials.db (its own trial ledger of the holdout runs). Holdout panels are built through the
panel store in the VALIDATOR role: H_hist [2023-01, 2024-12) and H_fwd [2026-07, 2026-11), each with the same
feature warm-up research gives (up to 1,200 bars of earlier rows, from 2020-01 at the earliest), the universe = the
point-in-time members of rule v3 (ADR-096; a top-30 cell's request: their top 30 by the previous month's quote volume,
P14 = B; exit 3 when a request names no universe or was searched on another universe than v3), the spec's
timeframe, and the stressed latencies the rule needs. `--check-universe` checks the catalog's v3 rows only. The
query budget is the rule's k. Holds run/validator.lock (one validator at a time). Prints one line per request with
its ack bit (null when there is no verdict) - exactly what research can read; refusal reasons stay in validator.db.

Query gate (ADR-084 code bundle A): pending requests are judged only when the user's approval file
`<data root>/run/validator-approval.json` names exactly them (`requests`: request id and spec hash, in submission
order), the current rule hash, and in `retry_registered` exactly the requests an earlier run left registered (judging
those reads the holdout again); otherwise exit 3 before validator.db is created or its content changed (an existing
one is only read, read-only). The requests are compared again when the judging starts: a request submitted after the
gate stops the run (exit 3), nothing registered. An approval is used up by its run: after a run judged some of the
requests, the rest need a new approval. With no pending request the run ends with exit 0 and writes no
validator.db.
`--approval-template` prints the frame of the file (requests, rule hash, retry_registered, empty decision fields) and
writes nothing; the tool never writes or removes the approval file. `--check-calibration` needs no approval. A run
logs the event `validator.approval` and prints the approval file's sha256 and the approved ids in its last line."""

from __future__ import annotations

import argparse
import json
import sqlite3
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
    ap.add_argument(
        "--check-universe",
        action="store_true",
        help="check the catalog's v3 rows only (the pinned past, the last load's record), print them, judge nothing",
    )
    ap.add_argument(
        "--approval-template",
        action="store_true",
        help="print the approval frame of the pending requests (ids, rule hash); write nothing, judge nothing",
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
    from quant_research.catalog import universe_v3
    from quant_research.catalog.store import Catalog
    from quant_research.catalog.universe_load import PIT_RULE_V3, rule_rows, v3_load_problem
    from quant_research.config import load_settings
    from quant_research.data.access import PointInTime
    from quant_research.log import configure_logging
    from quant_research.research.ledger import TrialLedger
    from quant_research.research.store import ResearchStore
    from quant_research.search.campaign_runner import MAX_WARMUP_BARS
    from quant_research.search.pipeline import spec_panel_datasets
    from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec
    from quant_research.validator.process import (
        APPROVAL_FILE,
        EPOCH,
        H_FWD,
        H_HIST,
        VALIDATOR_CALIBRATION,
        VALIDATOR_UNIVERSE,
        ApprovalFile,
        ApprovalMismatch,
        HoldoutRole,
        UniverseMoved,
        approval_problem,
        approval_template,
        approved_pairs,
        gate_requests,
        gate_universe_problems,
        has_request_kind,
        load_validator_calibration,
        process_pending,
        read_approval,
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

    # univ3b (ADR-096): the holdout universe is rule v3 (v2 without the time after a contract stopped trading). The
    # run stops unless the catalog's v3 rows are the rule's: their past (every holdout day) is held to the digest
    # pinned in the code, the tail to the last load's record (no fall-back to v2 or v1), so the logged sha names the
    # rows used. Not stored in validator.db: no schema change, the rule hash is unchanged
    def refuse(why: str) -> int:  # before validator.db is created or written: nothing registered or read
        catalog.close()
        lock.__exit__(None, None, None)
        print(json.dumps({"refused": why}))
        return 3

    if (stale := v3_load_problem(catalog, root)) is not None:
        return refuse(stale)
    have = rule_rows(catalog, PIT_RULE_V3)
    universe = {
        "universe": VALIDATOR_UNIVERSE,
        "rule": PIT_RULE_V3,
        "exclusions_sha256": universe_v3.EXCLUSIONS_SHA256_V3,
        "past_rows_sha256": universe_v3.V3_PAST_SHA256,
    }
    if a.check_universe:  # the check alone: no research.db, no validator.db
        catalog.close()
        lock.__exit__(None, None, None)
        print(json.dumps(universe | {"rows": len(have)}))
        return 0
    research_ro = open_readonly(root / "meta" / "research.db")
    if not has_request_kind(research_ro):  # P14 = B: without the kind no request can name its holdout universe
        research_ro.close()
        return refuse("research.db has no validation_request.kind: apply research migration 0005 first")
    # ADR-084 code bundle A (P1a): the query gate. Pending requests are judged only under the user's approval file,
    # bound to their (request id, spec hash) pairs in submission order and to the current rule hash
    # (`approval_problem`). validator.db is only READ here (read-only connection, and only when the file exists; a
    # WAL database may get its -shm / -wal side files): a refusal changes nothing in validator.db's content and
    # creates no validator.db. With no pending request the run ends here, validator.db not written, so a request that
    # arrives later waits for the next run and its approval. StepM is not part of the gate (ADR-082 decision 3)
    rule = DecisionRule()
    validator_db = root / "meta" / "validator.db"
    validator_ro: sqlite3.Connection | None = None
    budget_row: tuple[int, int] | None = None
    bound_rule: str | None = None
    try:
        if validator_db.exists():
            validator_ro = open_readonly(validator_db)
            row = validator_ro.execute(
                "select k, used, rule_hash from query_budget where epoch = ?", (EPOCH,)
            ).fetchone()
            if row is not None:
                budget_row = (int(row[0]), int(row[1]))
                bound_rule = None if row[2] is None else str(row[2])
            validator_ro.execute("select request_id, status from submission limit 1").fetchone()
    except sqlite3.Error as e:
        if validator_ro is not None:
            validator_ro.close()
        research_ro.close()
        empty = validator_db.stat().st_size == 0
        what = (
            "it is empty (0 bytes): a file that was never filled has no backup, the user removes it"
            if empty
            else "restore it from a backup"
        )
        return refuse(
            f"validator.db exists and cannot be read for the query gate ({type(e).__name__}: {e}): check "
            f"{validator_db.as_posix()} ({what}; this tool never replaces or removes the file)"
        )
    try:
        pending = gate_requests(research_ro, validator_ro)
        # univ3b (ADR-096): a request searched on other members than v3's is refused here, before the approval
        # frame and the approval: every such request is named, validator.db is not created
        elsewhere = gate_universe_problems(research_ro, pending, VALIDATOR_UNIVERSE)
    except sqlite3.Error as e:
        research_ro.close()
        return refuse(f"the pending requests cannot be read for the query gate: {type(e).__name__}: {e}")
    finally:
        if validator_ro is not None:
            validator_ro.close()
    if elsewhere:
        research_ro.close()
        return refuse("; ".join(elsewhere))
    if a.approval_template:  # what an approval of the pending requests must name; nothing is written
        research_ro.close()
        catalog.close()
        lock.__exit__(None, None, None)
        print(json.dumps(approval_template(pending, rule.hash())))
        return 0
    log.info("validator.universe", **universe, rows=len(have))
    if not pending:  # nothing to judge: validator.db is not created and not opened for writing
        research_ro.close()
        # the empty run no longer passes `ensure_budget`: a budget bound to another rule or k (a rule change without
        # the re-binding) is still refused here, read-only, as it was before the gate (re-review of 2026-12-17)
        if budget_row is not None and budget_row[0] != rule.k:
            return refuse(f"epoch {EPOCH} budget is pre-registered as k={budget_row[0]}, not {rule.k}")
        if bound_rule is not None and bound_rule != rule.hash():
            return refuse(
                f"epoch {EPOCH} budget is pre-registered under rule {bound_rule[:64]}, not {rule.hash()}: an untouched "
                "budget is re-bound with tools/rebind_validator_rule.py (user-run)"
            )
        catalog.close()
        lock.__exit__(None, None, None)
        k, used = (rule.k, 0) if budget_row is None else budget_row
        print(json.dumps({"processed": 0, "epoch": EPOCH, "k": k, "used": used} | universe))
        return 0
    problem: str | None = None
    approval: ApprovalFile | None = None
    try:
        approval = read_approval(root / "run" / APPROVAL_FILE)
    except ValidatorError as e:
        problem = str(e)
    if problem is None:
        body = None if approval is None else approval.body
        problem = approval_problem(body, pending, rule.hash(), now=datetime.now(UTC))
    if problem is not None or approval is None:
        research_ro.close()
        return refuse(problem or f"no approval: run/{APPROVAL_FILE}")
    approved = approved_pairs(pending)
    # which approval let this run through (no holdout information; kept in the log, not in validator.db)
    used_approval = {"approval_sha256": approval.sha256, "approved_requests": [rid for rid, _ in approved]}
    log.info(
        "validator.approval",
        sha256=approval.sha256,
        request_ids=[rid for rid, _ in approved],
        approved_by=approval.body["approved_by"],
        approved_at=approval.body["approved_at"],
        decision=approval.body["decision"],
    )
    store = ValidatorStore.open(root / "meta" / "validator.db")
    trials = ResearchStore.open(root / "meta" / "validator-trials.db")
    panels = PanelStore(root / "cache" / "panels")
    pit = PointInTime(catalog, role="validator")
    cache: dict[tuple[str, str, int, tuple[str, ...], int | None], Panel] = {}

    def holdout(spec: StrategySpec, role: HoldoutRole, latency_ns: int, top_m: int | None) -> Panel:
        # v2.3: metrics / spot for the families that read them; ADR-073: for a combination, of every ingredient.
        # P14 = B: a top-30 cell's holdout is the v3 top 30 by the previous month's quote volume (research's
        # top_m_by_month through load_universe_panel); None = every v3 member
        datasets = spec_panel_datasets(spec)
        key = (spec.timeframe, role, latency_ns, datasets, top_m)
        if key not in cache:
            cache.clear()  # one holdout panel in memory at a time (the research side's rule)
            target = H_HIST if role == "hist" else H_FWD
            tf = TIMEFRAME_NS[spec.timeframe]
            start = max(EARLIEST_NS, month_floor(target.first_ns - MAX_WARMUP_BARS * tf))  # research's warm-up
            window = Window(start, target.end_ns)
            # security audit (univ3b, M2): the start check ran once, the rows are read again here, possibly hours
            # later: rows that moved since build no panel and stop the whole run (`UniverseMoved`, exit 3)
            if (moved := v3_load_problem(catalog, root)) is not None:
                raise UniverseMoved(f"the v3 rows changed during the run: {moved}")
            members = load_universe_panel(
                pit,
                root,
                panels,
                window,
                PanelConfig(tf, latency_ns=latency_ns),
                top_m=top_m,
                rule=PIT_RULE_V3,
                datasets=datasets,
            )
            if members.missing:  # holdout-side information: the validator's log, not stdout (ack bits only)
                log.warning("validator.members_without_klines", holdout=role, members=len(members.missing))
            cache[key] = slice_panel(
                members.panel, target.first_ns, target.end_ns - tf, warmup_ns=target.first_ns - window.first_ns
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
                rule=rule,
                approved=approved,
                calibration=calibration,
                universe=VALIDATOR_UNIVERSE,
            )
        except ApprovalMismatch as e:  # the run stops at a request; what it judged before is in validator.db
            for o in e.outcomes:
                print(json.dumps({"request_id": o.request_id, "ack": o.passed, "retry": o.status == "error"}))
            judged = sum(o.status == "judged" for o in e.outcomes)
            earlier = (
                f" ({judged} earlier request(s) of this run were judged before the stop, {len(e.outcomes)} "
                "processed: their ack lines are above)"
                if e.outcomes
                else ""
            )
            print(json.dumps({"refused": str(e) + earlier}))
            return 3
        except ValidatorError as e:  # a request that names no holdout universe, or was searched on another one
            print(json.dumps({"refused": str(e)}))
            return 3
        k, used = store.budget(EPOCH)
    finally:
        research_ro.close()
        trials.close()
        store.close()
        catalog.close()
        lock.__exit__(None, None, None)
    # the ack bit only (null: no verdict). "retry": the request failed and is still pending; one that was
    # registered is judged again only under a new approval naming it in retry_registered (no automatic retry)
    for o in outcomes:
        print(json.dumps({"request_id": o.request_id, "ack": o.passed, "retry": o.status == "error"}))
    summary = {"processed": len(outcomes), "epoch": EPOCH, "k": k, "used": used}
    print(json.dumps(summary | universe | used_approval))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
