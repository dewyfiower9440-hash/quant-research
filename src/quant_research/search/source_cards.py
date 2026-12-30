"""Source cards (srcloop2, ADR-094 addendum 1): what is fixed about an information source BEFORE any of its data is
compared with returns: the hypothesis and its sign, the columns read, the frame, the family that carries it, the
symbols it covers, the seeds of its harness measurement. The order of a list is the order in which its sources
may open. A card is a document; this module parses it and holds it to the code (`problems`). Nothing here reads
data or runs anything."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from quant_research.errors import AppError
from quant_research.search.pipeline import DATA_COLUMNS
from quant_research.strategy.ops import OPS
from quant_research.strategy.space import SPACES_V5
from quant_research.strategy.templates import MARKET_BETA, REQUIRED_DATA

CARD_SEEDS = frozenset(range(101, 113))  # reserved by ADR-094 addendum 1, decision 3: two a card
Frame = Literal["market_beta", "symbol_tilt"]
Transform = Literal["delta", "level", "rank"]


class SourceCardError(AppError):
    """A card list that cannot be read as one."""


class SourceCard(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    status: Literal["open", "blocked"]
    blocked_reason: str = ""  # why a blocked card cannot open under the unchanged rules
    family: str | None  # the template family that carries the source; None while the card is blocked
    frame: Frame
    dataset: str
    columns: tuple[str, ...] = Field(min_length=1)  # panel columns, the first is the one the family reads
    transform: Transform
    direction: Literal[1, -1] | None  # None: no sign could be fixed, both are grid points (each a trial)
    hypothesis: str = Field(min_length=20)
    references: tuple[str, ...] = ()
    symbols: tuple[str, ...] = ()  # `symbol_tilt` only: the contracts with data, from lake file NAMES
    seeds: tuple[int, int]  # signal + neutral null, bootstrap null


class CardList(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(pattern=r"^cards-r[0-9]+$")
    fixed: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    cards: tuple[SourceCard, ...] = Field(min_length=1)  # the opening order


def parse(text: str) -> CardList:
    try:
        return CardList.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as e:
        raise SourceCardError(f"not a card list: {e}") from e


def load(path: Path) -> CardList:
    return parse(path.read_text(encoding="utf-8"))


def _card_problems(card: SourceCard) -> list[str]:
    out: list[str] = []
    for column in card.columns:
        op = OPS.get(column)
        if op is None or op.kind != "data" or op.datasets != (card.dataset,):
            out.append(f"column {column!r} is no data operator of {card.dataset}")
    if (card.frame == "symbol_tilt") != bool(card.symbols):
        out.append("symbols are listed for a symbol_tilt card and only there")
    if card.status == "blocked":
        if not card.blocked_reason:
            out.append("a blocked card states its reason")
        if card.family is not None:
            out.append("a blocked card has no family")
        return out
    if card.blocked_reason:
        out.append("an open card has no blocked_reason")
    if card.direction is not None and not card.references:
        out.append("a fixed direction names its references")
    if card.family is None:
        return [*out, "an open card names its family"]
    if f"{card.family}@1d/v5" not in SPACES_V5:
        out.append(f"family {card.family!r} has no v5 1d space")
    # a need is named after its column or not (`stablecoin_supply` -> `stable_usd`): compare the columns
    required = {DATA_COLUMNS[need][0] for need in REQUIRED_DATA.get(card.family, ()) if need in DATA_COLUMNS}
    if card.columns[0] not in required:
        out.append(f"family {card.family!r} does not require {card.columns[0]!r}")
    if card.frame == "symbol_tilt":
        # no registry of symbol_tilt families exists yet: an open card of that frame cannot be held to the code
        if card.family in MARKET_BETA:
            out.append(f"family {card.family!r} is a market_beta family, the card says symbol_tilt")
        else:
            out.append("no symbol_tilt family is registered: such a card stays blocked")
    else:
        frame = MARKET_BETA.get(card.family)
        if frame is None:
            out.append(f"family {card.family!r} is no market_beta family")
        elif (frame.column, frame.transform, frame.direction) != (card.columns[0], card.transform, card.direction):
            out.append(
                f"family {card.family!r} reads {frame.column} / {frame.transform} / {frame.direction}, the card says "
                f"{card.columns[0]} / {card.transform} / {card.direction}"
            )
    return out


def problems(cards: CardList) -> list[str]:
    """Everything that keeps the list from being a registered order of sources; empty when it can be one."""
    out: list[str] = []
    ids = [c.id for c in cards.cards]
    out.extend(f"card id {i!r} appears twice" for i in sorted({i for i in ids if ids.count(i) > 1}))
    families = [c.family for c in cards.cards if c.family is not None]
    out.extend(f"family {f!r} carries two cards" for f in sorted({f for f in families if families.count(f) > 1}))
    seeds = [s for c in cards.cards for s in c.seeds]
    out.extend(f"seed {s} is used twice" for s in sorted({s for s in seeds if seeds.count(s) > 1}))
    out.extend(
        f"seed {s} is outside the reserved {min(CARD_SEEDS)}..{max(CARD_SEEDS)}" for s in seeds if s not in CARD_SEEDS
    )
    for card in cards.cards:
        out.extend(f"{card.id}: {why}" for why in _card_problems(card))
    return out
