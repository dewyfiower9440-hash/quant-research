"""Validator process (v2.2 B8; design §3.1, §9-2; ADR-040/041/042): research submits, the validator judges.

Research writes a `validation_request` (its S3 trial) into research.db's outbox (`submit_candidate`; one request per
spec per epoch). The validator process reads the outbox read-only and, per request, in isolation:

1. checks it can be judged at all: the experiment and spec exist, the request's rule is the epoch's rule, a query is
   left (k = rule.k). Otherwise it is recorded `refused` before ANY holdout read and never retried. Before any
   request is processed, every pending request's holdout universe is resolved (`holdout_top_m`, P14 = B: a cell
   request's top-M from its own S3's fold, a precheck request on all v2 members); a request without a kind, or a cell
   request whose fold names no cell, raises ValidatorError and stops the whole run (nothing registered, nothing read).
2. registers it (spec + rule) in validator.db, logs every holdout read (each dataset the panel provider reads) in
   the hash-chained access log, and evaluates the spec on the historical holdout H_hist [2023-01, 2024-12) with the
   pre-registered rule (base run + cost and lag stresses, `null_pipeline.holdout_evaluation`).
3. a run that fails a precondition (ADR-042) is refused without spending a query; otherwise the forward holdout
   H_fwd [2026-07, 2026-11) is run and, for an LLM-origin trial, must have a positive SR (ADR-041: the model may know
   2023-2024 markets; Random/TPE trials only report it). The verdict spends one query and leaves one ack bit.

A request whose processing raises after registration stays `registered`; a later run judges it again (same seed,
same holdout, the same verdict) only under an approval that names it in `retry_registered` (the query gate below:
judging it reads the holdout again). The queue goes on with the next request. The holdout evaluations are trials of
the VALIDATOR's own ledger, never of research.db. Holdout panels come from an injected provider (validator role)."""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

import numpy as np
import structlog

from quant_research.backtest.cost_calibration import CostCalibration, from_json
from quant_research.backtest.panel import Panel
from quant_research.backtest.panel_store import DEFAULT_DATASETS, Window
from quant_research.backtest.run import run_backtest, spec_datasets, unblob
from quant_research.catalog.epochs import EPOCH2_WINDOWS, HOLDOUT_UNTIL_NS, RESEARCH_UNTIL_NS
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.research.store import ResearchStore
from quant_research.search.campaign import TOP_MS, Cell, candidate_trials
from quant_research.search.pipeline import spec_panel_datasets
from quant_research.strategy.canonical import spec_hash as canonical_spec_hash
from quant_research.strategy.spec import StrategySpec
from quant_research.validator.lifecycle import LifecycleLedger, reconcile_passes, record_pass
from quant_research.validator.null_pipeline import holdout_evaluation, validator_run_config
from quant_research.validator.store import Submission, ValidatorError, ValidatorStore
from quant_research.validator.verdict import DecisionRule, sharpe

log = structlog.get_logger(__name__)
H_HIST = next(Window(w.from_ns, w.to_ns) for w in EPOCH2_WINDOWS if w.role == "holdout_hist")
H_FWD = Window(RESEARCH_UNTIL_NS, HOLDOUT_UNTIL_NS)
EPOCH = 2
HoldoutRole = Literal["hist", "fwd"]
# (spec, holdout, latency_ns, top_m) -> panel; top_m None = every member of the holdout universe (P14 = B)
HoldoutProvider = Callable[[StrategySpec, HoldoutRole, int, int | None], Panel]
# research migration 0005: what a request is, stated at submission ('cell': the own S3 of a campaign cell)
RequestKind = Literal["cell", "precheck"]
REQUEST_KINDS: tuple[RequestKind, ...] = ("cell", "precheck")
# ADR-077 decision 6 (addendum 2): the one cost table the validator judges with. A new table takes a commit and an
# ADR-077 addendum; tools/run_validator.py refuses to run when it cannot load exactly this table.
VALIDATOR_CALIBRATION = "cost-cal-v1:ecb38effb8f1"


def load_validator_calibration(data_root: Path, version_id: str = VALIDATOR_CALIBRATION) -> CostCalibration:
    """The table `version_id` names, from run/cost-calibration/ (the file name of tools/calibrate_costs.py). A missing
    file, a damaged one (sha256 not matching its content) or one holding another table is refused."""
    path = data_root / "run" / "cost-calibration" / f"{version_id.replace(':', '-')}.json"
    try:  # every way a bad file fails becomes the tool's one-line refusal (review finding 1)
        table = from_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ValidatorError(f"cost calibration {version_id}: no table file {path}") from e
    except (OSError, ValueError, LookupError, TypeError, AttributeError, ArithmeticError, RecursionError) as e:
        raise ValidatorError(f"cost calibration {version_id}: {path.name} refused ({e!r})") from e
    if table.version_id != version_id:
        raise ValidatorError(f"cost calibration {version_id}: {path.name} holds {table.version_id}")
    return table


@dataclass(frozen=True, slots=True)
class Request:
    request_id: int
    trial_id: int
    spec_hash: str
    experiment_key: str
    in_sample_sr: float
    rule_hash: str
    llm_origin: bool
    kind: RequestKind | None  # None: a row written before research migration 0005 (refused, never guessed)
    fold: str | None  # the submitted trial's fold
    universe: str | None = None  # the universe its trial searched on (`searched_universe`); None = unknown


def holdout_top_m(req: Request) -> int | None:
    """P14 = B (ADR-081 addendum): the holdout universe of a request. A cell request is judged on its cell's top-M,
    read from its own S3's fold `<run id>:<cell key>:<pull>` only (top 30 -> 30; top 100 -> None, all v2 members,
    which are at most 100); a precheck request on all members. A request without a kind, or a cell request whose fold
    names no cell, raises: the run stops rather than judging it on the whole universe."""
    if req.kind is None:
        raise ValidatorError(f"request {req.request_id}: no request kind (written before research migration 0005)")
    if req.kind == "precheck":
        return None
    fold = req.fold or ""
    run_id, _, rest = fold.partition(":")
    key, _, pull = rest.rpartition(":")
    try:
        if not run_id or not key or not pull.isdigit():
            raise ValueError(f"not <run id>:<cell key>:<pull>: {fold!r}")
        cell = Cell.parse(key)
        if cell.top_m not in TOP_MS:
            raise ValueError(f"top {cell.top_m} is no cell's top-M {TOP_MS}")
    except ValueError as e:
        raise ValidatorError(f"request {req.request_id}: cell request fold {req.fold!r} names no cell ({e})") from e
    return None if cell.top_m == max(TOP_MS) else cell.top_m


def has_request_kind(research_ro: sqlite3.Connection) -> bool:
    """Whether the outbox has research migration 0005's `validation_request.kind` column."""
    return any(str(r[1]) == "kind" for r in research_ro.execute("pragma table_info(validation_request)"))


@dataclass(frozen=True, slots=True)
class Outcome:
    request_id: int
    status: Literal["judged", "refused", "error"]  # error: not judged; if registered, it stays so
    passed: bool | None  # None unless judged


VALIDATOR_UNIVERSE = "v3"  # univ3b (ADR-096): the one universe `tools/run_validator.py` builds its holdout panels on


def submit_problem(universe: str) -> str | None:
    """Why the candidates of a search on `universe` are not sent to the outbox, or None. The validator judges on
    one universe and a request does not name its own: a candidate found on other members would be judged on members
    it was not found on and spend a query. The campaign tick and `tools/submit_candidates.py` both ask this."""
    if universe == VALIDATOR_UNIVERSE:
        return None
    return (
        f"universe {universe}: the validator judges on {VALIDATOR_UNIVERSE} members only, candidates are not submitted"
    )


def submit_candidate(
    research: ResearchStore, trial_id: int, *, rule: DecisionRule, kind: RequestKind, now_ns: int
) -> int:
    """Research side: put one finished S3 trial into the outbox (its SR on the confirmation split is the in-sample SR
    the rule shrinks). Refuses anything else, a trial already submitted and a spec already submitted (the same
    strategy found in another cell would spend a second query on the same holdout run). `kind` (research migration
    0005) states what the request is: a campaign cell's own S3 ('cell') or anything else ('precheck')."""
    if kind not in REQUEST_KINDS:
        raise ValidatorError(f"request kind {kind!r} is not one of {REQUEST_KINDS}")
    row = research.conn.execute(
        "select stage, status, experiment_key, spec_hash, metrics_json from trial where trial_id = ?", (trial_id,)
    ).fetchone()
    if row is None or str(row[0]) != "S3" or str(row[1]) != "done":
        raise ValidatorError(f"trial {trial_id} is not a finished S3 trial")
    if research.conn.execute("select 1 from validation_request where trial_id = ?", (trial_id,)).fetchone():
        raise ValidatorError(f"trial {trial_id} is already submitted")
    if research.conn.execute("select 1 from validation_request where spec_hash = ?", (str(row[3]),)).fetchone():
        raise ValidatorError(f"spec {row[3]} of trial {trial_id} is already submitted in this epoch")
    metrics = json.loads(str(row[4]))
    sr = metrics.get("sr_daily")
    if not isinstance(sr, int | float) or not math.isfinite(float(sr)):
        raise ValidatorError(f"trial {trial_id} has no in-sample SR")
    cur = research.conn.execute(
        "insert into validation_request(trial_id, spec_hash, experiment_key, in_sample_sr, rule_hash, created_ns, "
        "kind) values (?,?,?,?,?,?,?)",
        (trial_id, str(row[3]), str(row[2]), float(sr), rule.hash(), now_ns, kind),
    )
    return int(cur.lastrowid or 0)


@dataclass(frozen=True, slots=True)
class CandidateSubmission:
    submitted: list[dict[str, int]]  # {"trial_id", "request_id"}
    skipped: dict[str, str]  # trial id -> why (already submitted, same spec, not a finished S3)


def submit_campaign_candidates(
    research: ResearchStore, history: Sequence[Mapping[str, object]], *, rule: DecisionRule, now_ns: int
) -> CandidateSubmission:
    """v2.3 step 9: every candidate of a campaign history into the outbox; refusals are reported, not raised (the
    campaign tick runs this each time, so the candidates of earlier ticks come back as 'already submitted')."""

    submitted: list[dict[str, int]] = []
    skipped: dict[str, str] = {}
    for trial in candidate_trials(history):
        try:
            submitted.append(
                {
                    "trial_id": trial,
                    "request_id": submit_candidate(research, trial, rule=rule, kind="cell", now_ns=now_ns),
                }
            )
        except ValidatorError as e:
            skipped[str(trial)] = str(e)
    return CandidateSubmission(submitted, skipped)


def pending_requests(research_ro: sqlite3.Connection, store: ValidatorStore) -> list[Request]:
    """Outbox requests not judged or refused yet (new ones and ones left `registered` by a crash), oldest first."""
    done = {
        int(r[0]) for r in store.conn.execute("select request_id from submission where status in ('judged', 'refused')")
    }
    rows = research_ro.execute(
        "select v.request_id, v.trial_id, v.spec_hash, v.experiment_key, v.in_sample_sr, v.rule_hash, t.model_id, "
        "v.kind, t.fold, e.config_json from validation_request v join trial t on t.trial_id = v.trial_id "
        "left join experiment e on e.experiment_key = v.experiment_key order by v.request_id"
    ).fetchall()
    return [
        Request(
            int(r[0]),
            int(r[1]),
            str(r[2]),
            str(r[3]),
            float(r[4]),
            str(r[5]),
            r[6] is not None,
            next((k for k in REQUEST_KINDS if k == r[7]), None),
            None if r[8] is None else str(r[8]),
            searched_universe(None if r[9] is None else str(r[9])),
        )
        for r in rows
        if int(r[0]) not in done
    ]


def searched_universe(config_json: str | None) -> str | None:
    """The universe a request's trial ran on, read from its experiment's config (`backtest/run.py` writes
    `universe` for every rule but v1, whose key it must not move). None = the config is missing or unreadable, or
    names something that is no string: never guessed."""
    if config_json is None:
        return None
    try:
        config = json.loads(config_json)
    except (ValueError, RecursionError):  # nested too deep is unreadable too (security audit, univ3b)
        return None
    if not isinstance(config, dict):
        return None
    named = cast(dict[str, object], config).get("universe", "v1")
    # a rule's name is a few letters: anything longer is not a name, and is never echoed into a message
    return named if isinstance(named, str) and len(named) <= 16 else None


def request_universe_problem(req: Request, universe: str) -> str | None:
    """Why a request is not judged on `universe`, or None (univ3b, ADR-096): the validator builds its holdout panel
    on one universe, and a strategy found on other members would be judged on members it was not found on."""
    if req.universe == universe:
        return None
    found = "an unreadable experiment config" if req.universe is None else f"universe {req.universe}"
    return (
        f"request {req.request_id} (trial {req.trial_id}) was searched on {found}, the validator judges on {universe}"
    )


# ADR-084 code bundle A (P1a): the query gate. The user's approval file (`<data root>/run/validator-approval.json`;
# the tool never writes or removes it) names the pending requests it lets through, in submission order, each with
# its spec hash, and the rule they are judged under. Bound to (request id, spec hash) pairs, it is used up by the
# run it allows: once a request is judged or refused the pending list is another one. A request an earlier run left
# `registered` (its judging failed after the holdout was read) is judged again only when the approval says so.
APPROVAL_FILE = "validator-approval.json"
APPROVAL_KEYS = ("rule_hash", "requests", "decision", "approved_by", "approved_at")
APPROVAL_MAX_BYTES = 64 * 1024
ApprovedRequest = tuple[int, str]  # (request id, the submitted trial's spec hash)
_HASH64 = re.compile(r"[0-9a-f]{64}")  # the shape of a rule hash (validator.store keeps the same pattern private)
_ECHO = 64  # characters of an approval file's own content a refusal repeats


@dataclass(frozen=True, slots=True)
class PendingRequest:
    """What the gate reads of a pending request (no holdout information)."""

    request_id: int
    spec_hash: str  # trial.spec_hash through validation_request.trial_id
    created_ns: int
    registered: bool  # a `registered` submission exists: an earlier run read the holdout for it and did not finish


def gate_requests(research_ro: sqlite3.Connection, validator_ro: sqlite3.Connection | None) -> list[PendingRequest]:
    """The requests `pending_requests` would give, in submission order. `validator_ro` is a connection to
    validator.db the gate only reads (the tool opens it read-only), or None while the file does not exist."""
    status: dict[int, str] = {}
    if validator_ro is not None:
        status = {int(r[0]): str(r[1]) for r in validator_ro.execute("select request_id, status from submission")}
    rows = research_ro.execute(
        "select v.request_id, t.spec_hash, v.created_ns from validation_request v "
        "join trial t on t.trial_id = v.trial_id order by v.request_id"
    ).fetchall()
    return [
        PendingRequest(int(r[0]), str(r[1]), int(r[2]), status.get(int(r[0])) == "registered")
        for r in rows
        if status.get(int(r[0])) not in ("judged", "refused")
    ]


def gate_universe_problems(
    research_ro: sqlite3.Connection, pending: Sequence[PendingRequest], universe: str
) -> list[str]:
    """Every pending request that was not searched on `universe`, named (univ3b, ADR-096): the tool refuses with
    all of them before it asks for an approval, so the user never approves a request the run would stop at.
    `process_pending` compares again on its own read (`request_universe_problem`)."""
    out: list[str] = []
    for p in pending:
        row = research_ro.execute(
            "select e.config_json from validation_request v left join experiment e "
            "on e.experiment_key = v.experiment_key where v.request_id = ?",
            (p.request_id,),
        ).fetchone()
        found = searched_universe(None if row is None or row[0] is None else str(row[0]))
        if found != universe:
            what = "an unreadable experiment config" if found is None else f"universe {found}"
            out.append(f"request {p.request_id} was searched on {what}, the validator judges on {universe}")
    return out


def approved_pairs(pending: Sequence[PendingRequest]) -> list[ApprovedRequest]:
    return [(p.request_id, p.spec_hash) for p in pending]


def approval_template(pending: Sequence[PendingRequest], rule_hash: str) -> dict[str, object]:
    """The frame of an approval of `pending` (`--approval-template`): the user fills in the last three fields."""
    return {
        "rule_hash": rule_hash,
        "requests": [{"request_id": p.request_id, "spec_hash": p.spec_hash} for p in pending],
        "retry_registered": [p.request_id for p in pending if p.registered],
        "decision": "",
        "approved_by": "",
        "approved_at": "",
    }


def _echo(value: object) -> str:
    text = value if isinstance(value, str) else repr(value)
    return text if len(text) <= _ECHO else text[:_ECHO] + "..."


@dataclass(frozen=True, slots=True)
class ApprovalFile:
    body: dict[str, object]
    sha256: str  # of the file's bytes: what a run names as the approval it ran under


def read_approval(path: Path) -> ApprovalFile | None:
    """The user's approval file (None: there is none). Anything that is not a small UTF-8 JSON object raises
    ValidatorError with what to fix; a byte order mark is accepted (Windows editors write one)."""
    where = f"run/{APPROVAL_FILE}"
    if not path.exists():
        return None
    try:
        size = path.stat().st_size
        data = b"" if size > APPROVAL_MAX_BYTES else path.read_bytes()
    except OSError as e:
        raise ValidatorError(f"{where} cannot be read ({type(e).__name__}): it must be a readable file") from e
    if max(size, len(data)) > APPROVAL_MAX_BYTES:
        raise ValidatorError(f"{where} is larger than {APPROVAL_MAX_BYTES} bytes: that is no approval file")
    utf8 = "save the file as UTF-8 (PowerShell 5.1 redirection writes UTF-16)"
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValidatorError(f"{where} is not UTF-8 text: {utf8}") from e
    try:
        loaded = json.loads(text)
    except (ValueError, RecursionError) as e:
        hint = f"; {utf8}" if chr(0) in text else ""
        raise ValidatorError(f"{where} is not JSON ({_echo(str(e))}){hint}") from e
    if not isinstance(loaded, dict):
        raise ValidatorError(f"{where} is not a JSON object")
    return ApprovalFile(cast(dict[str, object], loaded), hashlib.sha256(data).hexdigest())


def _ids(value: object) -> list[int] | None:
    """`value` as a list of request ids; None when it is anything else (a bool is no id)."""
    if not isinstance(value, list):
        return None
    items = cast(list[object], value)
    ids = [i for i in items if isinstance(i, int) and not isinstance(i, bool)]
    return ids if len(ids) == len(items) else None


def _pairs(value: object) -> list[ApprovedRequest] | None:
    """An approval's `requests` as pairs; None unless it is a list of {"request_id": int, "spec_hash": str}."""
    if not isinstance(value, list):
        return None
    out: list[ApprovedRequest] = []
    for item in cast(list[object], value):
        if not isinstance(item, dict):
            return None
        entry = cast(dict[object, object], item)
        rid, spec = entry.get("request_id"), entry.get("spec_hash")
        if set(entry) != {"request_id", "spec_hash"} or not isinstance(spec, str):
            return None
        if not isinstance(rid, int) or isinstance(rid, bool):
            return None
        out.append((rid, spec))
    return out


def pairs_problem(named: Sequence[ApprovedRequest], pending: Sequence[ApprovedRequest]) -> str | None:
    """Why `named` is not exactly `pending` (same requests, same specs, same order): the counts and the first
    difference, never the whole lists."""
    if list(named) == list(pending):
        return None
    counts = f"the approval names {len(named)} request(s), {len(pending)} are pending"
    waiting = {rid for rid, _ in pending}
    gone = [rid for rid, _ in named if rid not in waiting]
    if gone:
        return (
            f"{counts}; request {gone[0]} is not pending: the approval names requests that are no longer pending; "
            "write a new approval for the remaining ones"
        )
    at = next(
        (i for i, (a, b) in enumerate(zip(named, pending, strict=False)) if a != b), min(len(named), len(pending))
    )
    if at >= len(named):
        return f"{counts}; pending request {pending[at][0]} is not named"
    if at >= len(pending):
        return f"{counts}; request {named[at][0]} is named more than once"
    if named[at][0] != pending[at][0]:
        return f"{counts}; position {at + 1} names request {named[at][0]}, the pending one there is {pending[at][0]}"
    return (
        f"{counts}; request {named[at][0]} is approved with spec {_echo(named[at][1])}, "
        f"its submitted spec is {pending[at][1]}"
    )


def approval_problem(
    approval: Mapping[str, object] | None, pending: Sequence[PendingRequest], rule_hash: str, *, now: datetime
) -> str | None:
    """Why the pending requests may not be judged (None: they may). No pending request needs no approval. Otherwise
    the approval must hold every key, name exactly the pending requests with their spec hashes in submission order
    (ADR-082 decision 2, condition 5: count and order) and the current rule hash, name in `retry_registered` exactly
    the requests an earlier run left registered, and say who decided it, on what ground and when (an ISO time with
    an offset, not before the newest named request and not after `now`)."""
    where = f"run/{APPROVAL_FILE}"
    if not pending:
        return None
    if approval is None:
        return (
            f"{len(pending)} pending request(s) and no approval: {where} is the user's to write "
            "(--approval-template prints its frame)"
        )
    missing = [k for k in APPROVAL_KEYS if k not in approval]
    if missing:
        return f"{where} has no {', '.join(missing)}"
    approved_hash = approval["rule_hash"]
    if not isinstance(approved_hash, str) or not _HASH64.fullmatch(approved_hash):
        return f"{where}: rule_hash must be 64 lower-case hex digits, got {_echo(approved_hash)}"
    for key in ("decision", "approved_by", "approved_at"):
        value = approval[key]
        if not isinstance(value, str) or not value.strip():
            return f"{where}: {key} must be a non-empty string"
    named = _pairs(approval["requests"])
    if named is None:
        return f'{where}: requests must be a list of {{"request_id": <integer>, "spec_hash": "<text>"}}'
    retry = _ids(approval.get("retry_registered", []))
    if retry is None:
        return f"{where}: retry_registered must be a list of request ids"
    if approved_hash != rule_hash:
        return f"{where} approves rule {approved_hash}, not the current rule {rule_hash}"
    if (why := pairs_problem(named, approved_pairs(pending))) is not None:
        return f"{where}: {why}"
    registered = [p.request_id for p in pending if p.registered]
    if retry != registered:
        if not registered:
            return f"{where}: retry_registered names {_echo(retry)}, but no pending request is left registered"
        return (
            f"{where}: request(s) {registered} were registered by an earlier run that did not finish judging them; "
            f'judging them reads the holdout again, so the approval must carry "retry_registered": {registered}'
        )
    try:
        at = datetime.fromisoformat(str(approval["approved_at"]))
    except ValueError:
        return f"{where}: approved_at is no ISO 8601 time: {_echo(approval['approved_at'])}"
    if at.tzinfo is None:
        return f"{where}: approved_at needs its offset (such as +09:00): {_echo(approval['approved_at'])}"
    if at > now:
        return f"{where}: approved_at {at.isoformat()} is in the future"
    newest = max(p.created_ns for p in pending)
    if at < datetime.fromtimestamp(newest // 10**9, UTC):
        return f"{where}: approved_at {at.isoformat()} is earlier than the newest request it names was submitted"
    return None


def final_bit(hist_passed: bool, fwd_sr: float | None, *, llm_origin: bool) -> bool:
    """ADR-041: an LLM-origin candidate must also be positive on the forward holdout; others only report it."""
    if not hist_passed:
        return False
    return (fwd_sr is not None and fwd_sr > 0) if llm_origin else True


def finite_detail(value: object) -> object:
    """JSON-safe detail: NaN / inf become null (the verdict_detail column only accepts valid JSON)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): finite_detail(v) for k, v in cast(Mapping[object, object], value).items()}
    if isinstance(value, list | tuple):
        return [finite_detail(v) for v in cast(Sequence[object], value)]
    return value


def _spec(research_ro: sqlite3.Connection, experiment_key: str) -> StrategySpec:
    row = research_ro.execute("select spec_json from experiment where experiment_key = ?", (experiment_key,)).fetchone()
    if row is None:
        raise ValidatorError(f"experiment {experiment_key} is not in research.db")
    return StrategySpec.model_validate_json(str(row[0]))


def _log_reads(
    store: ValidatorStore, submission_id: int, datasets: Sequence[str], window: Window, purpose: str
) -> None:
    for dataset in datasets:
        store.log_access(submission_id, dataset, window.first_ns, window.end_ns, purpose)


def _fwd_sr(
    spec: StrategySpec,
    panel: Panel,
    catalog: Catalog,
    ledger: TrialLedger,
    seed: int,
    calibration: CostCalibration | None = None,
) -> float | None:
    cfg = validator_run_config(seed, calibration)
    fwd = run_backtest(spec, panel, catalog, ledger, cfg, stage="reference", fold="holdout-fwd")
    if fwd.status != "done":
        return None
    row = ledger.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (fwd.trial_id,)).fetchone()
    pnl = unblob(bytes(row[0])) if row is not None else np.zeros(0)
    sr = sharpe(pnl) if pnl.shape[0] >= 3 else math.nan
    return sr if math.isfinite(sr) else None


class ApprovalMismatch(ValidatorError):
    """What is about to be judged is not what the approval names: the whole run stops (never a per-request error).
    `outcomes`: the requests this run had already judged when it stopped (their rows are in validator.db, so the
    tool still prints their acks); empty when the run stopped before any judgment."""

    def __init__(self, why: str, outcomes: Sequence[Outcome] = ()) -> None:
        super().__init__(why)
        self.outcomes: tuple[Outcome, ...] = tuple(outcomes)


class UniverseMoved(ApprovalMismatch):
    """The holdout universe's rows are no longer the ones the run checked at its start (univ3b, security audit
    M2): raised by the tool's holdout provider before a panel is built. Like its parent it stops the whole run and
    is never one request's error; unlike it, the request it stops at IS registered already (with its access-log
    line, although nothing of the holdout was read): no verdict, no query spent, judged again only under an
    approval that names it in `retry_registered`."""


def spec_mismatch(req: Request, approved_spec: str, spec: StrategySpec | None) -> str | None:
    """Why the spec that would be judged for `req` is not the approved one (None: it is). The approval binds
    trial.spec_hash; the judged body comes from `experiment.spec_json` through the request's experiment_key, and
    neither row is immutable, so the canonical hash of the loaded body (`strategy.canonical.spec_hash`, what
    `backtest.run` wrote into the trial) is compared. `spec` None: the body is not loaded (or unreadable, which
    `process_request` refuses on its own); only the request's own hash is compared."""
    if req.spec_hash != approved_spec:
        return (
            f"request {req.request_id}: its spec hash {_echo(req.spec_hash)} is not the approved spec {approved_spec}"
        )
    if spec is None:
        return None
    loaded = canonical_spec_hash(spec)
    if loaded != approved_spec:
        return (
            f"request {req.request_id}: the spec stored for it hashes to {loaded}; that is not the approved spec "
            f"{approved_spec} (experiment {_echo(req.experiment_key)} changed after the approval)"
        )
    return None


def process_request(
    req: Request,
    *,
    research_ro: sqlite3.Connection,
    store: ValidatorStore,
    ledger: TrialLedger,
    catalog: Catalog,
    holdout: HoldoutProvider,
    rule: DecisionRule,
    approved_spec: str,
    datasets_read: Sequence[str] = DEFAULT_DATASETS,
    seed: int = 0,
    calibration: CostCalibration | None = None,
) -> Outcome:
    """Check, register, read (logged), judge or refuse one request. `calibration` (D4-1, ADR-077 decision 6):
    the holdout runs cost max(calibrated, prior); None = the priors. `approved_spec` is the spec hash the approval
    names for this request: the body loaded here (the one that is judged) must hash to it, else ApprovalMismatch
    is raised before anything is registered or read for the request."""
    if (why := spec_mismatch(req, approved_spec, None)) is not None:
        raise ApprovalMismatch(why)
    known = store.submission_of(req.request_id)
    placeholder = Submission(
        req.request_id, req.spec_hash, req.rule_hash, req.experiment_key, req.in_sample_sr, (), EPOCH
    )

    def close(why: str) -> Outcome:  # refused before any (new) holdout read, never retried
        if known is None:
            store.record_refused(placeholder, why)
        else:
            store.refuse(known[0], why)
        return Outcome(req.request_id, "refused", None)

    try:
        spec = _spec(research_ro, req.experiment_key)
    except (ValidatorError, ValueError) as e:  # pydantic's ValidationError is a ValueError
        return close(f"unreadable request: {e}")
    if (why := spec_mismatch(req, approved_spec, spec)) is not None:  # THIS body is the one judged below
        raise ApprovalMismatch(why)
    # every dataset the holdout provider reads for this spec is logged: its ops, the default panel, and the panel
    # datasets of its family (tools/run_validator.py builds holdout panels with spec_panel_datasets; review step 9).
    # ADR-073: for a combination, the families of all its ingredients
    datasets = sorted(set(spec_datasets(spec)) | set(datasets_read) | set(spec_panel_datasets(spec)))
    k, used = store.budget(EPOCH)
    if req.rule_hash != rule.hash():
        return close(f"request rule {req.rule_hash} is not the epoch's rule {rule.hash()}")
    if used >= k:  # also for a retried request: it would read and evaluate, then fail in judge() forever
        return close(f"epoch {EPOCH} query budget k={k} is used up")
    top_m = holdout_top_m(req)  # P14 = B; raises (nothing registered) for a request that names no universe
    # a request left `registered` by a crash is evaluated again (same seed, same holdout)
    sid = store.register(replace_datasets(placeholder, datasets)) if known is None else known[0]
    _log_reads(store, sid, datasets, H_HIST, "holdout_hist")
    verdict = holdout_evaluation(
        spec,
        holdout(spec, "hist", 0, top_m),
        catalog,
        ledger,
        rule,
        in_sample_sr=req.in_sample_sr,
        seed=seed,
        panel_at_latency=lambda latency: holdout(spec, "hist", latency, top_m),
        calibration=calibration,
    )
    if verdict.insufficient:  # ADR-042: no verdict, no query spent; research is told nothing either
        store.refuse(sid, "; ".join(verdict.reasons) or "insufficient")
        return Outcome(req.request_id, "refused", None)
    fwd_sr = None
    if verdict.passed:  # a failed H_hist verdict needs no forward read (it cannot change the bit)
        _log_reads(store, sid, datasets, H_FWD, "holdout_fwd")
        fwd_sr = _fwd_sr(spec, holdout(spec, "fwd", 0, top_m), catalog, ledger, seed, calibration)
    passed = final_bit(verdict.passed, fwd_sr, llm_origin=req.llm_origin)
    detail = dict(verdict.detail) | {
        "fwd_sr": fwd_sr,
        "llm_origin": req.llm_origin,
        "hist_passed": verdict.passed,
        "rule_hash": rule.hash(),
    }
    judge_and_record(
        store,
        sid,
        passed,
        cast(dict[str, object], finite_detail(detail)),
        request_id=req.request_id,
        spec_hash=req.spec_hash,
    )
    return Outcome(req.request_id, "judged", passed)


def judge_and_record(
    store: ValidatorStore, sid: int, passed: bool, detail: Mapping[str, object], *, request_id: int, spec_hash: str
) -> None:
    """The verdict, then (tradepath1) the lifecycle row of a PASSED one: Candidate -> Validated, so the paper
    process can find the strategy. Two transactions on purpose: a lifecycle write that fails leaves the verdict (and
    the query it spent) in place, is logged, and `reconcile_passes` finishes it (no row, or only the Candidate row)
    on the next run THAT JUDGES: a run without an approved pending request never opens validator.db, so until then
    the strategy is not visible to the paper process (runbook: docs/operations.md, paper section). A Degraded /
    Suspended strategy whose new pass could not be written is not repaired by the reconcile and needs the user. A
    failed verdict writes nothing to the lifecycle (the outside sees one bit)."""
    store.judge(sid, passed, detail)
    if not passed:
        return
    try:
        record_pass(
            LifecycleLedger(store.conn), spec_hash, request_ref=f"request:{request_id}", verdict_ref=f"verdict:{sid}"
        )
    except Exception:  # the verdict is already written; the next run's reconcile_passes records the state
        log.exception("validator.lifecycle_write_failed", request_id=request_id, repair="next judging run reconciles")


def replace_datasets(s: Submission, datasets: Sequence[str]) -> Submission:
    return Submission(
        s.request_id, s.spec_hash, s.rule_hash, s.experiment_key, s.in_sample_sr, tuple(datasets), s.epoch
    )


def process_pending(
    research_ro: sqlite3.Connection,
    *,
    store: ValidatorStore,
    ledger: TrialLedger,
    catalog: Catalog,
    holdout: HoldoutProvider,
    rule: DecisionRule,
    approved: Sequence[ApprovedRequest],
    datasets_read: Sequence[str] = DEFAULT_DATASETS,
    calibration: CostCalibration | None = None,
    universe: str | None,
) -> list[Outcome]:
    """Every pending request, in order, under the epoch-2 budget k = rule.k (bound to the rule once). One request's
    failure is logged and leaves it registered (judged again only under a new approval that names it in
    `retry_registered`); the queue goes on. P14 = B: the holdout universe of every pending request is resolved first;
    one request that names none (`holdout_top_m`) raises ValidatorError before any request is registered or any
    holdout read (the tool exits 3).

    `approved` (ADR-084 code bundle A) is what the query gate let through: the (request id, spec hash) pairs of the
    approval, in submission order. The outbox is read again here, and a pending list that is not exactly `approved`
    (a request submitted after the gate, one judged meanwhile, another spec) raises ValidatorError before the
    budget row, any registration and any holdout read: nothing is judged that was not approved. A stored spec
    body that does not hash to its approved spec raises ApprovalMismatch the same way (and again, per request,
    just before it is judged).
    `retry_registered` is enforced by the tool's gate (`approval_problem`), not here."""
    wanted = list(approved)
    if (why := pairs_problem(wanted, approved_pairs(gate_requests(research_ro, store.conn)))) is not None:
        raise ValidatorError(f"the pending requests changed after the query gate: {why}")
    pending = pending_requests(research_ro, store)
    if [r.request_id for r in pending] != [rid for rid, _ in wanted]:  # a second read: the list judged is the gate's
        raise ValidatorError("the pending requests changed after the query gate: the outbox moved between two reads")
    # univ3b (ADR-096): `universe` is the one the holdout provider builds its panels on (the tool passes
    # VALIDATOR_UNIVERSE; None = a caller with its own panels, nothing to compare). One request searched on another
    # universe stops the run before the budget row, any registration and any holdout read.
    if universe is not None:
        for r in pending:
            if (why := request_universe_problem(r, universe)) is not None:
                raise ValidatorError(why)
    # N-1: every approved request's stored body must hash to its approved spec before anything is written;
    # process_request compares again on the body it loads just before judging (a long run leaves hours between)
    spec_of = dict(wanted)
    for r in pending:
        try:
            body = _spec(research_ro, r.experiment_key)
        except (ValidatorError, ValueError):  # unreadable: refused by process_request, never judged
            body = None
        if (why := spec_mismatch(r, spec_of[r.request_id], body)) is not None:
            raise ApprovalMismatch(why)
    store.ensure_budget(EPOCH, rule.k, rule_hash=rule.hash())
    for r in pending:
        holdout_top_m(r)
    if filled := reconcile_passes(LifecycleLedger(store.conn)):  # passed verdicts an earlier run left without a state
        log.warning("validator.lifecycle_reconciled", count=len(filled))
    out: list[Outcome] = []
    for r in pending:
        try:
            out.append(
                process_request(
                    r,
                    research_ro=research_ro,
                    store=store,
                    ledger=ledger,
                    catalog=catalog,
                    holdout=holdout,
                    rule=rule,
                    approved_spec=spec_of[r.request_id],
                    datasets_read=datasets_read,
                    calibration=calibration,
                )
            )
        except ApprovalMismatch as stop:  # not a request's failure: the run stops, the request is not judged
            stop.outcomes = tuple(out)  # what was judged before it stays reported
            raise
        except Exception:  # job boundary: one request must not stall the queue; it stays registered (no auto retry)
            log.exception("validator.request_failed", request_id=r.request_id)
            out.append(Outcome(r.request_id, "error", None))
    return out
