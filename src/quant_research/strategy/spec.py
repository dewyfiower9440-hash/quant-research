"""StrategySpec v1: JSON AST validated with pydantic (design v2.1 §7). Size and nesting are checked
BEFORE parsing; operator semantics, limits and venue rules are checked by S0 (`strategy/s0.py`)."""

from __future__ import annotations

import json
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quant_research.errors import AppError

MAX_SPEC_BYTES = 64 * 1024
MAX_JSON_NESTING = 64


class SpecError(AppError):
    """A strategy spec that cannot be parsed (size, nesting, schema)."""


class Node(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    op: str
    args: tuple[Node | str | float, ...] = ()  # sub-expression, reference ("signal" / feature name) or constant
    window: int | None = None


class Universe(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    selector: Literal["pit_top_liquidity", "fixed"]
    n: int = Field(ge=1, le=100)
    rebalance: Literal["1d"] = "1d"
    symbols: tuple[str, ...] = ()  # selector "fixed" only


class Entry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    long: Node | None = None
    short: Node | None = None


class Exit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    time_stop_bars: int | None = Field(default=None, ge=1, le=10_000)
    stop_loss_atr: float | None = Field(default=None, gt=0, le=50)


class Sizing(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    # portfolio_vol_target (ADR-059): the names with a signal share the target; its caps are code constants
    # equal_capped (ADR-061): `equal` with the per-name cap of ADR-059; a name of its own, so no hash changes meaning
    method: Literal["vol_target", "equal", "portfolio_vol_target", "equal_capped"]
    target_ann_vol: float = Field(default=0.15, gt=0, le=1)
    max_leverage: float = Field(default=1.0, gt=0, le=10)
    vol_window: int = Field(default=96, ge=2, le=2_000)


class Execution(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    style: Literal["taker", "maker"] = "taker"
    max_participation: float = Field(default=0.01, gt=0, le=0.1)
    # v2.2 B5 (D5): orders only every k bars, and same-side resizes below this weight are skipped (turnover)
    rebalance_bars: int = Field(default=1, ge=1, le=720)
    min_trade_weight: float = Field(default=0.0, ge=0, lt=1)


Family = Literal[
    "trend",
    "mean_reversion",
    "momentum",
    "funding_basis",
    "volatility",  # v1 families (§7)
    "xs_reversal",
    "funding_carry",
    "premium_basis",
    "low_vol",
    "liquidity",
    "breakout",  # v2.2 B6 (D6)
    "oi_positioning",
    "taker_flow",
    "spot_basis",  # v2.3 step 8
    "taker_share",  # t5fix1 (ADR-073 addendum): klines taker buy share, space v5 1d only, not drawn by campaigns
    "stable_beta",  # P4b-2 (ADR-084 decision 3): stablecoin-conditioned beta spread, space v5 1d only, not drawn
    "fng_beta",  # srcloop2 (ADR-094 addendum 1): the market-level frame on other columns, space v5 1d only,
    "dfund_beta",  # not drawn by campaigns
    "onchain_beta",
    "combo",  # v2.4 step 6 (ADR-053): a linear combination of the cross-sectional families' signals
    "ridge",  # v2.4 step 7 (ADR-054): the same terms plus fixed auxiliary features, ridge coefficients
    "t5",  # ADR-073: a combination of ingredient specs (`components`) under a fixed weight rule (`combiner`)
]
Timeframe = Literal["5m", "15m", "1h", "4h", "1d"]
TIMEFRAME_NS: dict[str, int] = {
    "5m": 300 * 10**9,
    "15m": 900 * 10**9,
    "1h": 3_600 * 10**9,
    "4h": 14_400 * 10**9,
    "1d": 86_400 * 10**9,
}


MAX_COMPONENTS = 8  # ADR-073 decision 3: a pre-check lists at most eight ingredients


class Combiner(BaseModel):
    """ADR-073: the weight rule of a combination (`search/combine.py`). A causal rule fixed before any result:
    its numbers are registered, nothing in it is fitted to a window."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["equal", "inv_vol", "ridge", "fixed"]
    lookback_days: int | None = Field(default=None, ge=2, le=2_000)
    alpha: float | None = Field(default=None, gt=0, le=1e6)
    # ADR-085 A2 (kind "fixed" only): the weight of each ingredient, in the order of `components`, fixed before any
    # result. None for every other kind, and then left out of the canonical form (the earlier hashes stay); S0
    # checks count, sign and sum (`search.combine.check_combiner`)
    weights: tuple[float, ...] | None = Field(default=None, max_length=MAX_COMPONENTS)

    @model_validator(mode="after")
    def _weights_are_fixed_only(self) -> Combiner:
        # refused here too, not only by S0: the T5 pre-check reads a list's combiners without their weights
        # (`precheck.PrecheckList`), so a rule combiner carrying weights must not parse at all
        if self.weights is not None and self.kind != "fixed":
            raise ValueError(f"combiner: {self.kind} takes no weights (only fixed does)")
        return self


class StrategySpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    spec_version: Literal[1]
    family: Family
    venue: Literal["binance", "upbit"]
    market: Literal["usdm_futures", "spot"]
    universe: Universe
    timeframe: Timeframe
    features: dict[str, Node] = Field(default_factory=lambda: dict[str, Node]())
    signal: Node | str
    entry: Entry
    exit: Exit = Exit()
    sizing: Sizing
    execution: Execution = Execution()
    # ADR-073 (family t5): the ingredient specs, each run on its own, and the rule that weighs their daily
    # returns. Empty / None for every other spec, and then left out of the canonical form (old hashes stay).
    components: tuple[StrategySpec, ...] = Field(default=(), max_length=MAX_COMPONENTS)
    combiner: Combiner | None = None


COMBINATION_SIGNAL = Node(op="close")  # a combination has no logic of its own: S0 pins this placeholder
COMBINATION_SIZING = Sizing(method="equal")


def combination(components: tuple[StrategySpec, ...], combiner: Combiner, *, family: Family = "t5") -> StrategySpec:
    """The one spec of a combination (ADR-073): the ingredients and the weight rule, nothing else. Venue, market
    and timeframe are the first ingredient's (S0 requires all to agree); the universe is the widest ingredient's
    (the residual benchmark of the combined return). `family` is t5 (ADR-073) or, for an F1b combination of one
    cell's grid points, the ingredients' common family (ADR-079 decision 3; S0 checks it)."""
    if not components:
        raise ValueError("a combination needs at least one ingredient spec to take its market from")
    first = components[0]
    return StrategySpec(
        spec_version=1,
        family=family,
        venue=first.venue,
        market=first.market,
        universe=Universe(selector="pit_top_liquidity", n=max(c.universe.n for c in components)),
        timeframe=first.timeframe,
        signal=COMBINATION_SIGNAL,
        entry=Entry(),
        sizing=COMBINATION_SIZING,
        components=components,
        combiner=combiner,
    )


def _nesting(value: object) -> int:
    deepest = 0
    stack: list[tuple[object, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        deepest = max(deepest, depth)
        if isinstance(item, dict):
            children = list(cast(dict[str, object], item).values())
        elif isinstance(item, list):
            children = cast(list[object], item)
        else:
            continue
        stack.extend((child, depth + 1) for child in children)
    return deepest


def parse_spec(raw: str | bytes) -> StrategySpec:
    """Boundary parser: byte size and JSON nesting first (cheap, before building models), then schema."""
    size = len(raw.encode("utf-8") if isinstance(raw, str) else raw)
    if size > MAX_SPEC_BYTES:
        raise SpecError(f"spec is {size} bytes (limit {MAX_SPEC_BYTES})")
    try:
        body: object = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SpecError(f"spec is not JSON: {e}") from e
    if (depth := _nesting(body)) > MAX_JSON_NESTING:
        raise SpecError(f"spec nesting {depth} exceeds {MAX_JSON_NESTING}")
    try:
        return StrategySpec.model_validate(body)
    except ValueError as e:  # pydantic ValidationError is a ValueError
        raise SpecError(f"spec schema: {e}") from e
