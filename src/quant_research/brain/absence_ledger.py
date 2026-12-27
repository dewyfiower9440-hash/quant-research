"""Ledger of the evidence of absence (metacognition, design v3.1 section 7; brain review section 2.6 item 2).

Every "nothing found" conclusion on a hypothesis, family, dataset or cell is written down with what was tested,
the power behind it (`power_statement`), the minimum detectable effect, the date, and the versions of data,
harness and search space it holds for. When one of those versions changes the entry is due for reopening: an
absence is only evidence for the world it was measured in.

`parse` / `to_json` are the boundary; `load` / `save` are the only I/O (one JSON file the caller names).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path
from typing import Literal, cast

from quant_research.brain.decisions import AreaEvidence, ExhaustRule, area_state
from quant_research.brain.power_statement import AggregatePower, PowerStatement, aggregate_power, z_to_daily_sr

# "combination" (ADR-073 decision 6): a T5 area = set of information sources x combiner
ScopeKind = Literal["hypothesis", "family", "dataset", "cell", "combination"]
# ADR-072 decision 3: `exhausted` = the area's budget is spent with no R0 candidate; NOT an absence conclusion (its
# power is stated as [per-batch lower bound, independent upper bound]); `absent` = an absence with power
EntryStatus = Literal["absent", "reopened", "exhausted"]
_SCOPES: tuple[ScopeKind, ...] = ("hypothesis", "family", "dataset", "cell", "combination")
_STATUSES: tuple[EntryStatus, ...] = ("absent", "reopened", "exhausted")
_HOLDING: tuple[EntryStatus, ...] = ("absent", "exhausted")  # the statuses a version change reopens


class LedgerError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Versions:
    """What the conclusion holds for. `data` maps dataset id -> version / content hash."""

    data: Mapping[str, str]
    harness: str  # funnel power harness / calibration set version the power came from
    space: str  # search space version
    # c3fix1 (ADR-080 addendum 2): the backtest evaluation rules the conclusion was judged under (the rule values of
    # the experiment key, `backtest.run.evaluation_rules`, e.g. "funding_rule=2,tradable_rule=2"); "" = judged before
    # any recorded rule. A change reopens the entry like a data change.
    rules: str = ""


@dataclass(frozen=True, slots=True)
class Entry:
    id: str  # e.g. "A-0001"
    scope: str  # H-001, family name, dataset id or cell key
    scope_kind: ScopeKind
    tested: str  # what was searched: cells, windows, batches
    batches: int
    power: float  # requested power the statement guarantees (Wilson lower bound)
    min_detectable_z: float
    min_detectable_daily_sr: float | None
    recorded: date
    versions: Versions
    status: EntryStatus = "absent"
    reopen_reason: str = ""
    # ADR-072 decisions 3 and 5 (None on entries recorded before them): the batches spent on the area, the upper
    # bound of the same-market correlation used for K_eff, and the power interval of the K batches
    k_batches: int | None = None
    rho_rep_upper: float | None = None
    power_lower: float | None = None
    power_upper: float | None = None


def exhausted_entry(
    entry_id: str,
    scope: str,
    *,
    scope_kind: ScopeKind,
    tested: str,
    k_batches: int,
    strength_z: float,
    holdout_days: int,
    power: AggregatePower,
    recorded: date,
    versions: Versions,
) -> Entry:
    """ADR-072 decision 3: an area whose budget is spent with no R0 candidate (and few enough undetermined batches).
    `power` and `min_detectable_z` hold the per-batch lower bound at `strength_z`; the entry always carries the
    [lower, independent upper] interval, so it is never read as an absence."""
    if not 0.0 < power.lower < 1.0:
        raise LedgerError(f"{scope}: the per-batch lower bound must be in (0, 1), got {power.lower}")
    return Entry(
        id=entry_id,
        scope=scope,
        scope_kind=scope_kind,
        tested=tested,
        batches=k_batches,
        power=power.lower,
        min_detectable_z=strength_z,
        min_detectable_daily_sr=z_to_daily_sr(strength_z, holdout_days),
        recorded=recorded,
        versions=versions,
        status="exhausted",
        k_batches=k_batches,
        rho_rep_upper=power.rho,
        power_lower=power.lower,
        power_upper=power.independent_upper,
    )


def entry_from_statement(
    entry_id: str,
    st: PowerStatement,
    *,
    scope_kind: ScopeKind,
    tested: str,
    batches: int,
    recorded: date,
    versions: Versions,
) -> Entry:
    """Only an `absent_with_power` statement becomes an entry: "found" is no absence and "undetermined" is no
    evidence (it stays a do-not-know state and is never used to close anything)."""
    if st.verdict != "absent_with_power" or st.min_detectable_z is None:
        raise LedgerError(f"{st.scope}: only an absence with power is recorded (verdict {st.verdict})")
    return Entry(
        id=entry_id,
        scope=st.scope,
        scope_kind=scope_kind,
        tested=tested,
        batches=batches,
        power=st.power,
        min_detectable_z=st.min_detectable_z,
        min_detectable_daily_sr=st.min_detectable_daily_sr,
        recorded=recorded,
        versions=versions,
    )


def reopen_reasons(e: Entry, current: Versions) -> list[str]:
    """Why the entry no longer holds (empty = it still holds). Only datasets the entry used are compared."""
    out: list[str] = []
    for ds, ver in sorted(e.versions.data.items()):
        now = current.data.get(ds)
        if now is None:
            out.append(f"data {ds}: no longer available")
        elif now != ver:
            out.append(f"data {ds}: {ver} -> {now}")
    if current.harness != e.versions.harness:
        out.append(f"harness: {e.versions.harness} -> {current.harness}")
    if current.space != e.versions.space:
        out.append(f"space: {e.versions.space} -> {current.space}")
    if current.rules != e.versions.rules:  # c3fix1: a changed evaluation rule (e.g. funding_rule) reopens
        out.append(f"rules: {e.versions.rules} -> {current.rules}")
    return out


def area_versions(
    datasets: Sequence[str],
    *,
    coverage: Mapping[str, str],
    lags: Mapping[str, int],
    seals: Mapping[str, int],
    harness: str,
    space: str,
    rules: str = "",
) -> Versions:
    """The versions an area's conclusion holds for (ADR-072 decision 6, c3 to-do (1)): for every dataset the area
    reads, its research coverage (`count:max_fetched_ns`, `catalog.coverage`) with its lag-policy version and seal
    epoch. A dataset without coverage is "none": its arrival is a data change too. `rules`: the backtest evaluation
    rules (c3fix1, `backtest.run.evaluation_rules`; this module stays pure, so the caller passes them)."""
    return Versions(
        {
            ds: f"{coverage.get(ds, 'none')}|lag{lags.get(ds, 'none')}|seal{seals.get(ds, 'none')}"
            for ds in sorted(set(datasets))
        },
        harness,
        space,
        rules,
    )


def due_for_reopening(ledger: Sequence[Entry], current: Versions) -> list[tuple[Entry, list[str]]]:
    return [(e, r) for e in ledger if e.status in _HOLDING and (r := reopen_reasons(e, current))]


def reopen(ledger: Sequence[Entry], current: Versions) -> list[Entry]:
    """New ledger: entries whose versions changed are marked `reopened` with the reason (nothing is deleted)."""
    out: list[Entry] = []
    for e in ledger:
        r = reopen_reasons(e, current) if e.status in _HOLDING else []
        out.append(replace(e, status="reopened", reopen_reason="; ".join(r)) if r else e)
    return out


def reopen_for_new_budget(ledger: Sequence[Entry], budget: str) -> list[Entry]:
    """ADR-072 decision 6: a new N budget the user registers reopens every `exhausted` entry and nothing else (an
    absence with power reopens only on a version change)."""
    if not budget.strip():
        raise LedgerError("a new budget needs its registration (ADR or settings hash) as the reason")
    return [
        replace(e, status="reopened", reopen_reason=f"new N budget: {budget}") if e.status == "exhausted" else e
        for e in ledger
    ]


def exhausted(ledger: Sequence[Entry], scope: str) -> list[Entry]:
    """Exhausted entries that still stand for a scope (not absences: see `standing`)."""
    return [e for e in ledger if e.scope == scope and e.status == "exhausted"]


def record_exhausted(
    ledger: Sequence[Entry],
    areas: Mapping[str, AreaEvidence],
    rule: ExhaustRule,
    *,
    strength_z: float,
    holdout_days: int,
    tested: str,
    recorded: date,
    versions: Versions,
    scope_kind: ScopeKind = "family",
    versions_by_area: Mapping[str, Versions] | None = None,
) -> list[Entry]:
    """ADR-072 decision 3 at the end of a campaign tick: every area that `area_state` calls `exhausted` gets one
    entry (id `X-nnnn`), unless one already stands for it. `scope_kind`: what the areas are (a campaign's are
    families; ADR-073 decision 6: a T5 pre-check's are combinations).
    An area without a per-batch power (`p_lower` None) is not recorded: an exhausted entry always carries its power
    interval. Nothing else is written (an absence with power needs a usable rho bound,
    `ExhaustRule.rho_bound_usable`).
    An entry that stands for an area which is no longer exhausted (its budget grew with the measured N growth, or
    it produced an R0 candidate) is marked `reopened` with the reason first: the ledger never says "exhausted" of
    an area the campaign still runs.
    `versions_by_area` (c3prep, ADR-072 decision 6): each area's own versions (`area_versions(...)`, the datasets it
    reads); an area missing from it, or no mapping, uses `versions`. An `exhausted` entry of this campaign
    (same `tested`) whose area is in `versions_by_area` and whose versions changed is reopened with
    `reopen_reasons` before the tick records, so a data change reopens it and the area is recorded again only if it
    is spent again; an area this tick has no versions for keeps its entry. Entries of other campaigns
    are never touched here."""

    def versions_of(area: str) -> Versions:
        return versions if versions_by_area is None else versions_by_area.get(area, versions)

    known = versions_by_area or {}
    out: list[Entry] = []
    for e in ledger:
        if (
            e.status == "exhausted"
            and e.tested == tested
            and e.scope in known  # only an area whose current versions this tick knows
            and (moved := reopen_reasons(e, known[e.scope]))
        ):
            out.append(replace(e, status="reopened", reopen_reason="; ".join(moved)))
            continue
        mine = e.status == "exhausted" and e.tested == tested and e.versions == versions_of(e.scope)
        evidence = areas.get(e.scope) if mine else None
        state, why = ("exhausted", "") if evidence is None else area_state(evidence, rule)
        out.append(e if state == "exhausted" else replace(e, status="reopened", reopen_reason=f"{state}: {why}"))
    taken = {e.id for e in out}
    for name, evidence in sorted(areas.items()):
        standing_here = any(e.tested == tested and e.versions == versions_of(name) for e in exhausted(out, name))
        if evidence.p_lower is None or standing_here or area_state(evidence, rule)[0] != "exhausted":
            continue
        n = len(out) + 1
        while f"X-{n:04d}" in taken:
            n += 1
        entry = exhausted_entry(
            f"X-{n:04d}",
            name,
            scope_kind=scope_kind,
            tested=tested,
            k_batches=evidence.batches,
            strength_z=strength_z,
            holdout_days=holdout_days,
            power=aggregate_power(evidence.p_lower, evidence.batches, evidence.rho_upper),
            recorded=recorded,
            versions=versions_of(name),
        )
        out.append(entry)
        taken.add(entry.id)
    return out


def standing(ledger: Sequence[Entry], scope: str) -> list[Entry]:
    """Absence entries that still stand for a scope (query)."""
    return [e for e in ledger if e.scope == scope and e.status == "absent"]


@dataclass(frozen=True, slots=True)
class LedgerDiff:
    added: tuple[Entry, ...]
    reopened: tuple[Entry, ...]
    removed: tuple[str, ...]  # ids that disappeared (should not happen: the ledger only grows)


def diff(before: Sequence[Entry], after: Sequence[Entry]) -> LedgerDiff:
    b = {e.id: e for e in before}
    a = {e.id: e for e in after}
    return LedgerDiff(
        added=tuple(a[i] for i in sorted(set(a) - set(b))),
        reopened=tuple(a[i] for i in sorted(set(a) & set(b)) if a[i].status == "reopened" and b[i].status in _HOLDING),
        removed=tuple(sorted(set(b) - set(a))),
    )


def to_json(ledger: Sequence[Entry]) -> str:
    rows: list[dict[str, object]] = []
    for e in ledger:
        d = asdict(e)
        d["recorded"] = e.recorded.isoformat()
        d["versions"] = {
            "data": dict(e.versions.data),
            "harness": e.versions.harness,
            "space": e.versions.space,
            "rules": e.versions.rules,
        }
        rows.append(d)
    return json.dumps(rows, ensure_ascii=False, indent=1, sort_keys=True)


def _str(raw: Mapping[str, object], key: str) -> str:
    v = raw.get(key)
    if not isinstance(v, str):
        raise LedgerError(f"{key} must be a string")
    return v


def _num(raw: Mapping[str, object], key: str, *, optional: bool = False) -> float | None:
    v = raw.get(key)
    if v is None and optional:
        return None
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise LedgerError(f"{key} must be a number")
    return float(v)


def parse(raw: Mapping[str, object]) -> Entry:
    scope_kind = _str(raw, "scope_kind")
    status = _str(raw, "status")
    if scope_kind not in _SCOPES:
        raise LedgerError(f"bad scope_kind {scope_kind!r}")
    if status not in _STATUSES:
        raise LedgerError(f"bad status {status!r}")
    power = _num(raw, "power")
    mdz = _num(raw, "min_detectable_z")
    batches = raw.get("batches")
    if power is None or not 0.0 < power < 1.0:
        raise LedgerError("power must be in (0, 1)")
    if mdz is None:
        raise LedgerError("min_detectable_z is required")
    if isinstance(batches, bool) or not isinstance(batches, int) or batches < 0:
        raise LedgerError("batches must be a non-negative int")
    v = raw.get("versions")
    if not isinstance(v, dict):
        raise LedgerError("versions must be an object")
    vv = cast(dict[str, object], v)
    data = vv.get("data")
    if not isinstance(data, dict):
        raise LedgerError("versions.data must be an object")
    data_map: dict[str, str] = {}
    for k, ver in cast(dict[object, object], data).items():
        if not isinstance(k, str) or not isinstance(ver, str):
            raise LedgerError("versions.data must map strings to strings")
        data_map[k] = ver
    try:
        recorded = date.fromisoformat(_str(raw, "recorded"))
    except ValueError as e:
        raise LedgerError(f"recorded is not an ISO date: {raw.get('recorded')!r}") from e
    return Entry(
        id=_str(raw, "id"),
        scope=_str(raw, "scope"),
        scope_kind=scope_kind,
        tested=_str(raw, "tested"),
        batches=batches,
        power=power,
        min_detectable_z=mdz,
        min_detectable_daily_sr=_num(raw, "min_detectable_daily_sr", optional=True),
        recorded=recorded,
        # an entry written before the rules field (c3fix1) has none: judged before any recorded rule
        versions=Versions(data_map, _str(vv, "harness"), _str(vv, "space"), _str(vv, "rules") if "rules" in vv else ""),
        status=status,
        reopen_reason=_str(raw, "reopen_reason"),
        k_batches=_count(raw, "k_batches"),
        rho_rep_upper=_num(raw, "rho_rep_upper", optional=True),
        power_lower=_num(raw, "power_lower", optional=True),
        power_upper=_num(raw, "power_upper", optional=True),
    )


def _count(raw: Mapping[str, object], key: str) -> int | None:
    v = raw.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise LedgerError(f"{key} must be a non-negative int")
    return v


def from_json(text: str) -> list[Entry]:
    raw = json.loads(text)
    if not isinstance(raw, list):
        raise LedgerError("ledger must be a JSON list")
    items = [parse(cast(Mapping[str, object], r)) for r in cast(list[object], raw) if isinstance(r, dict)]
    if len(items) != len(cast(list[object], raw)):
        raise LedgerError("every ledger item must be an object")
    ids = [e.id for e in items]
    if len(set(ids)) != len(ids):
        raise LedgerError("duplicate entry ids")
    return items


def load(path: Path) -> list[Entry]:
    return from_json(path.read_text(encoding="utf-8")) if path.exists() else []


def save(ledger: Sequence[Entry], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_json(ledger), encoding="utf-8")
