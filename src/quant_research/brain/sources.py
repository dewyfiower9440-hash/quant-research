"""Information sources of the direction change (ADR-072 decision 4(b), ADR-082 addenda 1 and 2). Pure, stdlib only.

A source groups the families by the data their signal reads. A source is closed when all its testable families are
closed (`brain.decisions.source_states`); three sources closed in a row ask for a human review. The sets here are
NOT the ADR-073 `Source` names of `search/precheck.py` (T5 / A2 ingredients): each classification serves its own
rule.

The sets are not part of a campaign's identity (a changed set must not refuse c3's resume); the tools pick one by
space version (`SOURCES_BY_SPACE`), and the pre-registration check (ADR-084 decision 6, C4) compares a
registration's digest with the code's.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class InfoSourceSet:
    """`groups`: source -> its families (template families, regime suffix removed); `incomplete`: families that
    cannot become an R0 candidate in the campaign (left out of their source's closing; a source of only such
    families is left out of the run); `partial`: families tested on some cells only (reported, counted as testable);
    `source_doc`: the decision text that fixes the set."""

    groups: Mapping[str, tuple[str, ...]]
    incomplete: Mapping[str, str]
    partial: Mapping[str, str]
    source_doc: str

    def __post_init__(self) -> None:
        seen: dict[str, str] = {}
        for source, families in self.groups.items():
            for family in families:
                if family in seen:
                    raise ValueError(f"family {family!r} is in two sources: {seen[family]!r} and {source!r}")
                seen[family] = source
        for kind, marked in (("incomplete", self.incomplete), ("partial", self.partial)):
            if stray := sorted(set(marked) - set(seen)):
                raise ValueError(f"{kind} families outside every source: {stray}")

    def source_of(self, family: str) -> str | None:
        for source, families in self.groups.items():
            if family in families:
                return source
        return None

    def coverage_problems(self, families: Iterable[str]) -> list[str]:
        """Why the families of a space are not each in exactly one source (none: every family is; a family in
        two sources is refused when the set is made)."""
        return [f"family {f!r} belongs to no information source" for f in families if self.source_of(f) is None]

    def digest(self) -> str:
        """sha256 of the sorted JSON of the groups, incomplete and partial families (the content that decides a
        closing; the order of the groups and the wording of `source_doc` do not change it)."""
        body = {
            "groups": {s: sorted(f) for s, f in sorted(self.groups.items())},
            "incomplete": dict(sorted(self.incomplete.items())),
            "partial": dict(sorted(self.partial.items())),
        }
        text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ADR-082 addendum 1 (2026-12-12, task sourcedef) and addendum 2 (task spotmiss): c3's space v5. A record: c3 is
# closed (ADR-082 addendum 4); the values are those of the c3 daily check (working/c3watch/c3watch.py)
C3_SOURCES = InfoSourceSet(
    groups={
        "price_volume": (
            "trend",
            "mean_reversion",
            "momentum",
            "volatility",
            "xs_reversal",
            "low_vol",
            "liquidity",
            "breakout",
        ),
        "perp_spot_gap": ("funding_basis", "funding_carry", "premium_basis", "spot_basis"),
        "positioning": ("oi_positioning",),
        "order_flow": ("taker_flow",),
    },
    incomplete={
        "spot_basis": "incomplete: w2 spot coverage < 0.8 (data_missing), w1 cells no_cross",
        "taker_flow": "incomplete (0.530 / 0.526 incl. warm-up, the missing_inputs rule): w1 confirmation taker_ls "
        "< 0.8 -> w2 cells no_cross",
    },
    partial={"oi_positioning": "w2 cells only (w1 selection has no metrics)"},
    source_doc="docs/decisions.md ADR-082 addendum 1 (decision 1) and addendum 2 (decision 3), addendum 3",
)

# ADR-084 decision 6 (C4) and ADR-082 addendum 3: v6's sources (1-3 + the stablecoin source 5, without spot_basis /
# taker_flow) are set by the v6 registration, after the source-5 measurement. Until then no v6 direction is judged
V6_SOURCES: InfoSourceSet | None = None

# the set a campaign of each space version closes by (a tool constant, never in the campaign identity)
SOURCES_BY_SPACE: Mapping[int, InfoSourceSet | None] = {5: C3_SOURCES, 6: V6_SOURCES}
