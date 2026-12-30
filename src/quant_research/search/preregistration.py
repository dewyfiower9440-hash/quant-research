"""The pre-registration check (ADR-084 decision 6 and addendum 1; powerplan P4b-1). Pure: rules on a parsed
registration, coverage rows and a previous campaign's history; `tools/preregistration_check.py` reads the files.

Items: C1 input coverage (family x window x split x top-M x timeframe, warm-up included, threshold 0.8 =
`pipeline.MIN_INPUT_COVERAGE`; a row without cached shards holds), C2 the previous campaign's data_missing /
no_cross / infeasible cells only (performance causes are never output, ADR-084 addendum 1), C3 untestable cells
excluded before the run (own split short = data_missing, the other window's confirmation split short = no_cross;
partly testable families marked), C4 the information source digest = the code constant, C5 the power statement's
fields present (their numbers are the measurements' and the review's), C6 identity, seeds and reserved arguments,
A2 at most two bundles with their content hash, A3 at most three ridge settings, C7 the output holds only
whitelisted keys and no candidate cell of the previous campaign.

Every item is `pass`, `hold` or `fail`; the check passes (exit 0) only when every item passes, else exit 3.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from typing import Literal, cast

import polars as pl
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from quant_research.backtest.panel import Panel
from quant_research.brain.sources import InfoSourceSet
from quant_research.search.campaign import WINDOWS, Cell, is_prefixed, recorded_reason
from quant_research.search.campaign_runner import FUNDING_DATASET, RIDGE_SPACE_FAMILY, CampaignConfig
from quant_research.search.pipeline import DATA_COLUMNS, MIN_INPUT_COVERAGE
from quant_research.search.prefixed import MAX_BUNDLES, PrefixedBundle, registered
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.templates import MODEL_FAMILIES, REQUIRED_DATA, base_family
from quant_research.validator.funnel_power import registered_seed_problem

Status = Literal["pass", "hold", "fail"]
MIN_COVERAGE = MIN_INPUT_COVERAGE
# C5 (ADR-084 decision 6): cells, N per source (ADR-082 decision 4), the pooled bar, the adopted funnel's recovery
# per strength z, the null gate's power
POWER_FIELDS = ("cells", "n_per_source", "pooled_bar", "recovery_by_z", "null_gate_power")
# C6: the arguments the closing and direction rules read (ADR-072 decisions 1-3, P1a): a registration names them
RESERVED_ARGUMENTS = ("n_cap", "family_budget", "harness_recovery")
REPORTED_CAUSES = ("data_missing", "no_cross", "infeasible")  # C2, ADR-084 addendum 1
MAX_RIDGE_SETTINGS = 3  # ADR-085 A3
# C7: every key the output may hold (pinned by a test); no SR, no metric
OUTPUT_KEYS = frozenset(
    {
        "registration",
        "result",
        "checks",
        "check",
        "status",
        "problems",
        "rows",
        "family",
        "window",
        "split",
        "top_m",
        "timeframe",
        "inputs",
        "dataset",
        "coverage",
        "note",
        "causes",
        "cause",
        "count",
        "cells",
        "excluded",
        "cell",
        "reason",
        "partial",
    }
)
SPLITS = ("selection", "confirmation")
EVALUATION = "evaluation"  # ADR-085 C1: a window's whole evaluation span, the cross S3's panel under that span


class BundleRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    sha256: str


class RidgeSetting(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    alphas: tuple[float, ...] = Field(min_length=1)
    terms: tuple[str, ...] | None = None
    choice_n: Literal["s3", "candidates"] = "s3"


class Registration(BaseModel):
    """A registration document's machine part (`docs/examples/preregistration.example.json`)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    registration_id: str = Field(min_length=1)
    families: tuple[str, ...] = Field(min_length=1)
    timeframes: tuple[str, ...] = Field(min_length=1)
    top_ms: tuple[int, ...] = Field(min_length=1)
    windows: tuple[str, ...] = Field(min_length=1)
    campaign: dict[str, JsonValue]  # CampaignConfig's keyword arguments
    identity_sha256: str
    reserved_seeds: tuple[int, ...] = ()
    info_source_digest: str
    excluded_cells: tuple[str, ...] = ()
    previous_campaign: str = Field(min_length=1)
    prefixed: tuple[BundleRef, ...] = ()
    ridge_settings: tuple[RidgeSetting, ...] = ()
    power: dict[str, JsonValue]


def parse_registration(raw: bytes) -> Registration:
    """ValueError naming the registration when the file is no valid registration."""
    try:
        return Registration.model_validate_json(raw)
    except ValidationError as e:
        raise ValueError(f"registration refused: {e.error_count()} problems: {e.errors()[0]['msg']}") from e


@dataclass(frozen=True, slots=True)
class CheckResult:
    check: str
    status: Status
    problems: tuple[str, ...]
    detail: Mapping[str, object] = field(default_factory=lambda: dict[str, object]())


def _result(check: str, problems: Sequence[str], *, hold: Sequence[str] = (), **detail: object) -> CheckResult:
    status: Status = "fail" if problems else "hold" if hold else "pass"
    return CheckResult(check, status, (*problems, *hold), detail)


def grid(reg: Registration) -> list[Cell]:
    """The registration's cells, in a fixed order (window, timeframe, top-M, family)."""
    return [Cell(f, tf, m, w) for w in reg.windows for tf in reg.timeframes for m in reg.top_ms for f in reg.families]


# ----- C6


def campaign_config(campaign: Mapping[str, JsonValue] | Mapping[str, object]) -> CampaignConfig:
    """The registration's campaign config, validated field by field (pydantic over the dataclass; its own checks
    run too); ValueError on an unknown field or a refused value."""
    if unknown := sorted(set(campaign) - {f.name for f in fields(CampaignConfig)}):
        raise ValueError(f"campaign: unknown fields {unknown}")
    try:
        return TypeAdapter(CampaignConfig).validate_python(dict(campaign))
    except ValidationError as e:
        raise ValueError(f"campaign: {e.errors()[0]['msg']}") from e


def identity_digest(identity: Mapping[str, object]) -> str:
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_identity(reg: Registration) -> CheckResult:
    """C6: the campaign config builds, its identity's sha256 is the registered one, it names the reserved
    arguments, and no seed is a registered (56..92, 101..112) or repeated one."""
    problems: list[str] = []
    try:
        config = campaign_config(reg.campaign)
    except ValueError as e:
        return _result("C6", [f"campaign config refused: {e}"])
    identity = config.identity()
    if identity_digest(identity) != reg.identity_sha256:
        problems.append(f"identity sha256 {identity_digest(identity)} differs from the registered one")
    problems += [
        f"the identity does not name the reserved argument {k}" for k in RESERVED_ARGUMENTS if k not in identity
    ]
    seeds = [config.seed, *reg.reserved_seeds]
    problems += [f"campaign seed: {why}" for why in [registered_seed_problem(config.seed)] if why]
    problems += [f"reserved seed: {why}" for s in reg.reserved_seeds if (why := registered_seed_problem(s))]
    if len(set(seeds)) != len(seeds):
        problems.append(f"seeds repeat: campaign {config.seed}, reserved {list(reg.reserved_seeds)}")
    return _result("C6", problems)


# ----- C4, C5


def check_sources(reg: Registration, sources_by_space: Mapping[int, InfoSourceSet | None]) -> CheckResult:
    """C4: the registered digest equals the code's source set of the space version; every family is in a source."""
    version = reg.campaign.get("space_version", 2)
    sources = sources_by_space.get(version) if isinstance(version, int) else None
    if sources is None:
        return _result("C4", [], hold=[f"no information source set in the code for space version {version}"])
    problems = [] if sources.digest() == reg.info_source_digest else ["information source digest differs from the code"]
    # the model cells (one closing area) and pre-fixed bundles belong to no source (ADR-082 addendum 1: c3's set)
    searched = {base_family(f) for f in reg.families if f not in MODEL_FAMILIES and not is_prefixed(f)}
    problems += sources.coverage_problems(sorted(searched))
    return _result("C4", problems)


def check_power(reg: Registration) -> CheckResult:
    """C5: every power statement field is there and not empty (its numbers are the measurements' to give)."""
    missing = [f for f in POWER_FIELDS if reg.power.get(f) in (None, "", [], {})]
    return _result("C5", [], hold=[f"power statement field {f} is missing" for f in missing])


# ----- A2, A3


def bundle_digest(bundle: PrefixedBundle) -> str:
    """sha256 of what defines a pre-fixed bundle: its spec hashes, sources, combiner, timeframe, top-M, window."""
    body = {
        "id": bundle.id,
        "components": [spec_hash(c) for c in bundle.components],
        "sources": list(bundle.sources),
        "combiner": bundle.combiner.model_dump(mode="json"),
        "timeframe": bundle.timeframe,
        "top_m": bundle.top_m,
        "window": bundle.window,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def check_prefixed(reg: Registration, *, registry: Sequence[PrefixedBundle] | None = None) -> CheckResult:
    """A2 (ADR-085): at most two bundles, each registered with this content hash and run by the campaign."""
    problems: list[str] = []
    if len(reg.prefixed) > MAX_BUNDLES:
        problems.append(f"{len(reg.prefixed)} pre-fixed bundles: at most {MAX_BUNDLES}")
        return _result("A2", problems)
    runs = reg.campaign.get("prefixed", [])
    named = {str(x) for x in runs} if isinstance(runs, list) else set[str]()
    for ref in reg.prefixed:
        try:
            bundle = registered(ref.id, registry)
        except ValueError as e:
            problems.append(str(e))
            continue
        if bundle_digest(bundle) != ref.sha256:
            problems.append(f"bundle {ref.id}: content sha256 differs from the registered bundle")
    problems += [
        f"bundle {i} is registered but the campaign does not run it"
        for i in sorted({r.id for r in reg.prefixed} - named)
    ]
    problems += [
        f"the campaign runs bundle {i} the registration does not list"
        for i in sorted(named - {r.id for r in reg.prefixed})
    ]
    return _result("A2", problems)


def _ridge_key(alphas: Iterable[float], terms: Iterable[str] | None, choice_n: str) -> tuple[object, ...]:
    """A ridge setting as compared: alphas in their order (the order of the points), terms as a set."""
    return (tuple(float(a) for a in alphas), None if terms is None else tuple(sorted(terms)), choice_n)


def check_ridge(reg: Registration) -> CheckResult:
    """A3 (ADR-085): at most three registered ridge settings, each with alphas > 0, and the campaign's own
    (ridge_alphas, model_terms, model_choice_n) is one of them whenever the campaign has ridge cells (`ridge` in
    the families) or settings are listed."""
    problems: list[str] = []
    if len(reg.ridge_settings) > MAX_RIDGE_SETTINGS:
        problems.append(f"{len(reg.ridge_settings)} ridge settings: at most {MAX_RIDGE_SETTINGS}")
    problems += [
        f"ridge setting {i}: alphas must be > 0" for i, s in enumerate(reg.ridge_settings) if min(s.alphas) <= 0
    ]
    if RIDGE_SPACE_FAMILY in reg.families or reg.ridge_settings:
        try:
            config = campaign_config(reg.campaign)
        except ValueError as e:
            return _result("A3", [*problems, f"campaign config refused: {e}"])
        own = _ridge_key(config.ridge_alphas, config.model_terms, config.model_choice_n)
        listed = {_ridge_key(s.alphas, s.terms, s.choice_n) for s in reg.ridge_settings}
        if own not in listed:
            problems.append(
                f"the campaign's ridge setting (alphas {list(config.ridge_alphas)}, terms {config.model_terms}, "
                f"choice_n {config.model_choice_n}) is not one of the registered ridge settings"
            )
    return _result("A3", problems)


# ----- C1, C3


@dataclass(frozen=True, slots=True)
class CoverageRow:
    """One C1 row: the input coverage of a family's panel split; `coverage` None = no cached shard (hold)."""

    family: str
    window: str
    split: str
    top_m: int
    timeframe: str
    coverage: Mapping[str, float] | None
    note: str

    @property
    def status(self) -> Status:
        if self.coverage is None:
            return "hold"
        return "pass" if all(v >= MIN_COVERAGE for v in self.coverage.values()) else "fail"

    def to_json(self) -> dict[str, object]:
        inputs = (
            [] if self.coverage is None else [{"dataset": d, "coverage": v} for d, v in sorted(self.coverage.items())]
        )
        return {
            "family": self.family,
            "window": self.window,
            "split": self.split,
            "top_m": self.top_m,
            "timeframe": self.timeframe,
            "status": self.status,
            "inputs": inputs,
            "note": self.note,
        }


def input_coverage(family: str, panel: Panel, *, require_funding: bool) -> dict[str, float]:
    """`pipeline.missing_inputs` as numbers: per dataset the family needs, the share of the panel's member rows
    with a value (the lowest column of a dataset); with `require_funding` (ADR-052) the funding rate too, and 0
    when the split has no settlement (`campaign_runner.missing_data`)."""
    members = panel.frame.filter(pl.col("member"))
    needs = [*REQUIRED_DATA.get(base_family(family), ()), *(("funding",) if require_funding else ())]
    out: dict[str, float] = {}
    for need in needs:
        if need not in DATA_COLUMNS:
            continue
        column, dataset = DATA_COLUMNS[need]
        have = 0 if column not in members.columns else members.height - members[column].null_count()
        share = have / members.height if members.height else 0.0
        out[dataset] = min(out.get(dataset, share), share)
    if require_funding and panel.funding.height == 0:
        out[FUNDING_DATASET] = 0.0
    return out


def check_coverage(rows: Sequence[CoverageRow]) -> CheckResult:
    """C1: the table itself; a row without cached shards holds the check (a short row is C3's to exclude)."""
    hold = sorted(
        {f"no cached panel for {r.family} {r.window} {r.timeframe} top{r.top_m}" for r in rows if r.status == "hold"}
    )
    return _result("C1", [], hold=hold, rows=[r.to_json() for r in rows])


def _other(window: str) -> str:
    return next(w for w in WINDOWS if w != window)


def cross_split(reg: Registration) -> str:
    """The split of the other window a cell's cross S3 reads: its confirmation split, or under ADR-085 C1
    (`cross_span` "evaluation") its whole evaluation span (`campaign_runner.with_cross` / `cross_panels`)."""
    return EVALUATION if reg.campaign.get("cross_span") == "evaluation" else "confirmation"


def untestable(
    rows: Sequence[CoverageRow], cells: Iterable[Cell], *, cross_split: str = "confirmation"
) -> dict[str, str]:
    """C3: cell key -> `data_missing` (its own selection or confirmation split is short), `no_cross` (the other
    window's `cross_split` row is short: the cross S3 never runs) or `hold` (a row is not known)."""
    by = {(r.family, r.window, r.split, r.top_m, r.timeframe): r.status for r in rows}
    out: dict[str, str] = {}
    for cell in cells:
        fam = base_family(cell.family)
        own = [by.get((fam, cell.window, s, cell.top_m, cell.timeframe), "hold") for s in SPLITS]
        cross = by.get((fam, _other(cell.window), cross_split, cell.top_m, cell.timeframe), "hold")
        if "hold" in (*own, cross):
            out[cell.key] = "hold"
        elif "fail" in own:
            out[cell.key] = "data_missing"
        elif cross == "fail":
            out[cell.key] = "no_cross"
    return out


def check_exclusions(reg: Registration, rows: Sequence[CoverageRow]) -> CheckResult:
    """C3: every untestable cell is in the registration's `excluded_cells`; families with testable and untestable
    cells are marked partial."""
    cells = grid(reg)
    found = untestable(rows, cells, cross_split=cross_split(reg))
    hold = [f"coverage of {k} unknown" for k, why in found.items() if why == "hold"]
    declared = set(reg.excluded_cells)
    problems = [f"{k} is {why} but not excluded" for k, why in found.items() if why != "hold" and k not in declared]
    by_family: dict[str, set[bool]] = {}
    for cell in cells:
        if found.get(cell.key) != "hold":
            by_family.setdefault(base_family(cell.family), set()).add(cell.key in found)
    partial = sorted(f for f, kinds in by_family.items() if kinds == {True, False})
    excluded = [{"cell": k, "reason": why} for k, why in found.items() if why != "hold"]
    return _result("C3", problems, hold=hold, excluded=excluded, partial=partial)


# ----- C2


def check_previous(
    history: Sequence[Mapping[str, object]],
    candidates: Sequence[str],
    reg: Registration,
    rows: Sequence[CoverageRow],
) -> CheckResult:
    """C2: the previous campaign's data_missing, no_cross and infeasible cells against this registration. Only
    those three causes are read and output (ADR-084 addendum 1); a previous candidate's cell is never output. A
    cell of the new grid is explained when it is excluded or (data_missing / no_cross) testable now."""
    forbidden = set(candidates)
    keys = {c.key for c in grid(reg)}
    now = untestable(rows, grid(reg), cross_split=cross_split(reg))
    by_cause: dict[str, list[str]] = {c: [] for c in REPORTED_CAUSES}
    for h in history:
        key = str(h.get("cell"))
        cause = "no_cross" if recorded_reason(h) == "no_cross" else str(h.get("cause"))
        if cause in by_cause and key not in forbidden:
            by_cause[cause].append(key)
    problems: list[str] = []
    hold: list[str] = []
    causes: list[dict[str, object]] = []
    for cause, found in by_cause.items():
        mine = sorted(set(found) & keys)
        causes.append({"cause": cause, "count": len(found), "cells": mine})
        for key in mine:
            if key in reg.excluded_cells:
                continue
            if now.get(key) == "hold":
                hold.append(f"{key} was {cause}; its coverage is unknown")
            elif cause == "infeasible" or key in now:
                problems.append(f"{key} was {cause} and is neither excluded nor testable now")
    return _result("C2", problems, hold=hold, causes=causes)


# ----- output, C7


def output(reg: Registration, results: Sequence[CheckResult]) -> dict[str, object]:
    checks = [{"check": r.check, "status": r.status, "problems": list(r.problems), **r.detail} for r in results]
    return {
        "registration": reg.registration_id,
        "result": "pass" if exit_code(results) == 0 else "hold",
        "checks": checks,
    }


def _keys(value: object) -> Iterable[str]:
    if isinstance(value, Mapping):
        for k, v in cast(Mapping[object, object], value).items():
            yield str(k)
            yield from _keys(v)
    elif isinstance(value, list | tuple):
        for v in cast(Sequence[object], value):
            yield from _keys(v)


def check_output(out: Mapping[str, object], *, forbidden: Sequence[str]) -> CheckResult:
    """C7: the output holds only whitelisted keys (no SR, no metric) and no candidate cell of the previous
    campaign (the problem never names that cell)."""
    problems = [f"output key outside the whitelist: {k}" for k in sorted(set(_keys(out)) - OUTPUT_KEYS)]
    text = json.dumps(out, ensure_ascii=False)
    if any(cell in text for cell in forbidden):
        problems.append("a candidate cell of the previous campaign appears in the output")
    return _result("C7", problems)


def exit_code(results: Sequence[CheckResult]) -> int:
    return 0 if results and all(r.status == "pass" for r in results) else 3
