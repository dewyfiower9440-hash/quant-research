"""Structural hypothesis library (thinking, design v3.1 section 9; T2 of the v2.6 draft, 40 % of the first c3 search
budget by user decision D-30). Pure: schema, validation, loading.

Every hypothesis must name its mechanism ("who has to trade, and why") and at least one falsifier ("what we would
see if it were wrong"), registered before any result. A hypothesis whose data has no research path yet is
`waiting_data` and is never searched. Origin `llm` marks Director-made hypotheses: their candidates keep the extra
H_fwd condition of ADR-022 (kept unchanged).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, cast

Origin = Literal["human", "llm", "literature"]
Status = Literal["draft", "ready", "waiting_data", "testing", "retired"]
_ID = re.compile(r"^H-[0-9]{3}$")


@dataclass(frozen=True, slots=True)
class Hypothesis:
    id: str  # H-001
    title: str
    mechanism: str  # who is forced to trade, when and why
    actors: tuple[str, ...]
    data_needs: tuple[str, ...]  # catalog dataset ids; "planned:<id>" = not in the catalog yet (never matches)
    expression: str  # how it is written as a search cell (family / filter / event definition)
    falsifiers: tuple[str, ...]  # observations that would contradict it, pre-registered
    horizon: str  # expected holding horizon, e.g. "1h-1d"
    origin: Origin
    status: Status
    notes: str = ""


class HypothesisError(ValueError):
    pass


def validate(h: Hypothesis) -> list[str]:
    """Problems of one hypothesis (empty = valid)."""
    p: list[str] = []
    if not _ID.match(h.id):
        p.append(f"{h.id}: id must look like H-001")
    if len(h.mechanism.strip()) < 20:
        p.append(f"{h.id}: mechanism must say who trades and why (>= 20 chars)")
    if not h.falsifiers or any(len(f.strip()) < 10 for f in h.falsifiers):
        p.append(f"{h.id}: at least one falsifier (>= 10 chars each) is required")
    if not h.data_needs:
        p.append(f"{h.id}: data_needs is empty")
    if not h.expression.strip():
        p.append(f"{h.id}: expression is empty")
    if h.status in ("ready", "testing") and h.origin == "llm" and "H_fwd" not in h.notes:
        p.append(f"{h.id}: an llm-origin hypothesis must note the H_fwd condition (ADR-022) before testing")
    return p


def parse(raw: Mapping[str, object]) -> Hypothesis:
    def tup(key: str) -> tuple[str, ...]:
        v = raw.get(key, [])
        if not isinstance(v, list):
            raise HypothesisError(f"{key} must be a list")
        return tuple(str(x) for x in cast(list[object], v))

    origin = str(raw.get("origin", ""))
    status = str(raw.get("status", ""))
    if origin not in ("human", "llm", "literature"):
        raise HypothesisError(f"bad origin {origin!r}")
    if status not in ("draft", "ready", "waiting_data", "testing", "retired"):
        raise HypothesisError(f"bad status {status!r}")
    return Hypothesis(
        id=str(raw.get("id", "")),
        title=str(raw.get("title", "")),
        mechanism=str(raw.get("mechanism", "")),
        actors=tup("actors"),
        data_needs=tup("data_needs"),
        expression=str(raw.get("expression", "")),
        falsifiers=tup("falsifiers"),
        horizon=str(raw.get("horizon", "")),
        origin=origin,
        status=status,
        notes=str(raw.get("notes", "")),
    )


def load_library(path: Path) -> list[Hypothesis]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise HypothesisError("library must be a JSON list")
    items = [parse(cast(Mapping[str, object], r)) for r in cast(list[object], raw)]
    ids = [h.id for h in items]
    dup = {i for i in ids if ids.count(i) > 1}
    problems = [f"duplicate id {i}" for i in sorted(dup)]
    for h in items:
        problems += validate(h)
    if problems:
        raise HypothesisError("; ".join(problems))
    return items


def searchable(library: Sequence[Hypothesis], available: set[str]) -> list[Hypothesis]:
    """Hypotheses that may be searched now: ready/testing and every needed dataset available."""
    return [h for h in library if h.status in ("ready", "testing") and set(h.data_needs) <= available]


def to_json(library: Sequence[Hypothesis]) -> str:
    return json.dumps([asdict(h) for h in library], ensure_ascii=False, indent=1)
