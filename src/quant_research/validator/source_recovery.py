"""The harness recovery floor of a source card (srcloop2, ADR-094 addendum 1 with ADR-084 decisions 1 and 3): source
5's measurement (`source5_recovery`, registered and untouched) for any family of the market-level frame
(`strategy.templates.MARKET_BETA`). The design numbers, the keys and the judgments are source 5's own functions and
constants; what differs is the card: its family, the panel column the synthetic series is shown as, the frame the
planted shape reads it by, and its two seeds. `tools/measure_source.py` runs it.

What it measures: whether the funnel in force finds a signal of this FRAME and GRID planted in a synthetic market.
The synthetic series is the harness's own (`null_pipeline.null_stable_supply`), shown under the card's column name:
it is not modelled on the real source, and a pass says nothing about the real data.

A card without a fixed direction (both signs are grid points of its family) is planted with direction +1.

`SPECS` holds the fixed spec of each card (srcloop2b): exactly what `draft_spec` gives from the card list, so
nothing is chosen at the fixing. A fixed spec is NOT a registration: a card is registered when the tool pins the
registration document and the card's own setup file (`tools/measure_source.py`), and until then every registered
call exits 3. A trial (seed 9) runs on `draft_spec`: the arm of the rule in force, as source 5's spec."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

import numpy as np

from quant_research.search.source_cards import CardList, SourceCard
from quant_research.strategy.templates import MARKET_BETA
from quant_research.validator import null_pipeline as npl
from quant_research.validator import source5_recovery as s5
from quant_research.validator.null_pipeline import F64, MarketFrame, PlantInputs, plant_oracle_pnl
from quant_research.validator.paired_harness import ArmSpec

ADR = "ADR-094 addendum 1 (source cards) with ADR-084 decisions 1 and 3 (the finding floor of a new source)"
SHAPE: npl.PlantShape = "stable_beta"  # the market shape; the card's frame says how it reads the series
PLANTED_DIRECTION = 1  # of a card whose direction is a grid point


class CardSpecError(ValueError):
    """A card that cannot be measured by this module."""


@dataclass(frozen=True, slots=True)
class CardSpec:
    """One card's measurement: what the harness plants and which family must find it, on which seeds, by which arm."""

    card: str
    family: str
    column: str
    frame: MarketFrame
    seeds: tuple[int, int]  # signal + neutral null, bootstrap null
    arm: ArmSpec

    def as_source5(self) -> s5.Source5Spec:
        """The stage-1 rule and arm as source 5's judgments read them (R0, the arm's own settings)."""
        return s5.Source5Spec(self.arm)


def draft_spec(cards: CardList, card_id: str) -> CardSpec:
    """The spec a trial runs on, read from the card and the code it names: the arm of the rule in force (funnel,
    residual selection, calibrated cost, R0: source 5's), the family's column and transform, the card's direction
    (+1 where the card fixes none) and seeds. Refused for a blocked card, a card of another frame, or a card the
    code disagrees with (`source_cards.problems` is the list-level check; this is the one card's)."""
    found = [c for c in cards.cards if c.id == card_id]
    if not found:
        raise CardSpecError(f"no card {card_id!r} in {cards.id} (cards: {', '.join(c.id for c in cards.cards)})")
    card: SourceCard = found[0]
    if card.status != "open" or card.family is None:
        raise CardSpecError(f"card {card_id!r} is blocked: {card.blocked_reason}")
    frame = MARKET_BETA.get(card.family)
    if card.frame != "market_beta" or frame is None:
        raise CardSpecError(f"card {card_id!r}: only market_beta cards are measured here, got {card.frame}")
    if (frame.column, frame.transform, frame.direction) != (card.columns[0], card.transform, card.direction):
        raise CardSpecError(f"card {card_id!r} disagrees with the family {card.family!r} in the code")
    direction = PLANTED_DIRECTION if frame.direction is None else frame.direction
    arm = ArmSpec("current", "funnel", "residual", "calibrated")
    return CardSpec(card.id, card.family, frame.column, (frame.transform, direction), card.seeds, arm)


# the fixed specs (srcloop2b; None = no fixed spec). The registration itself is the tool's pins, not this table
_ARM = ArmSpec("current", "funnel", "residual", "calibrated")
SPECS: dict[str, CardSpec | None] = {
    "fng": CardSpec("fng", "fng_beta", "fng", ("delta", 1), (101, 102), _ARM),
    "dfund": CardSpec("dfund", "dfund_beta", "deribit_funding_btc", ("level", -1), (103, 104), _ARM),
    "onchain": CardSpec("onchain", "onchain_beta", "cm_addr_btc", ("delta", 1), (105, 106), _ARM),
}


def registration_problems(card_id: str) -> list[str]:
    if card_id not in SPECS:
        return [f"card {card_id!r} has no measurement here (cards: {', '.join(SPECS)})"]
    if SPECS[card_id] is None:
        return [f"the spec of card {card_id!r} is not set: it is fixed at the card's registration"]
    return []


def state_dir(card_id: str) -> str:
    return f"source-{card_id}"


def trial_dir(card_id: str) -> str:
    return f"source-trial-{card_id}"


def seeds_of(spec: CardSpec) -> dict[str, int]:
    signal, bootstrap = spec.seeds
    return {"signal": signal, "neutral": signal, "bootstrap": bootstrap}


def settings(spec: CardSpec) -> dict[str, object]:
    """What a card's measurement is run and judged by: source 5's settings with the card's family, column, frame and
    seeds in place of its own. Hashed by `digest`."""
    base = s5.settings(spec.as_source5())
    planting: dict[str, object] = dict(cast(Mapping[str, object], base["planting"]))
    harness: dict[str, object] = dict(cast(Mapping[str, object], base["harness"]))
    harness["setup"] = f"{state_dir(spec.card)}.setup.json"
    return base | {
        "adr": ADR,
        "card": spec.card,
        "family": spec.family,
        "cell": str(base["cell"]).replace(s5.FAMILY, spec.family, 1),
        "seeds": dict(sorted(seeds_of(spec).items())),
        "planting": planting | {"column": spec.column, "transform": spec.frame[0], "direction": spec.frame[1]},
        "harness": harness,
        "oracle": str(base["oracle"]).replace("stable_beta oracle", f"{spec.family} oracle", 1),
    }


def digest(spec: CardSpec) -> str:
    body = json.dumps(settings(spec), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def oracle_tail(closes: F64, series: F64, days: int, frame: MarketFrame) -> F64:
    """`source5_recovery.stable_oracle_tail` for a frame: the planted shape's oracle pnl on the live bars of the last
    `days` decisions of a synthetic panel's close matrix, `series` the market's series per grid point. With source
    5's frame it returns exactly what that function returns."""
    if series.shape != (closes.shape[0],):
        raise ValueError(f"the series has shape {series.shape}, the closes {closes.shape[0]} rows")
    rets = np.nan_to_num(np.diff(np.log(closes), axis=0), nan=0.0)
    live = np.flatnonzero(np.any(rets != 0.0, axis=1))
    if live.shape[0] == 0:
        return np.zeros(0, dtype=np.float64)
    last = int(live[-1]) + 1
    dead = rets.shape[0] - last
    seen = np.concatenate([series[2:], np.full(2, series[-1])])[: last + 1]
    empty = np.zeros((0, 0))
    pnl = plant_oracle_pnl(SHAPE, rets[:last], inputs=PlantInputs(empty, empty, seen, frame))
    keep = days - dead
    return np.asarray(pnl[-keep:] if keep > 0 else pnl[:0], dtype=np.float64)


def report_problems(rows: Sequence[Mapping[str, object]], spec: CardSpec, settings_digest: str) -> list[str]:
    """Source 5's row checks (the registered key set is the same design) under this card's digest."""
    return s5.report_problems(rows, spec.as_source5(), settings_digest)


def judgment(
    rows: Sequence[Mapping[str, object]], spec: CardSpec, settings_digest: str, *, check: bool = True
) -> s5.Source5Verdict:
    """Source 5's judgment, unchanged: (a) recovery >= 0.12 of the oracle, (b) Wilson low > 0.01, (c) oracle >=
    0.30 on z4, and both nulls' gates (3 of 888 stage-1 candidates, 1 final pass)."""
    return s5.judgment(rows, spec.as_source5(), settings_digest, check=check)
