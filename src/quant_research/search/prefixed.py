"""ADR-085 A2 (powerplan P4a): pre-fixed composite tests. Pure: definitions and checks, nothing is evaluated here.

A bundle is ONE test: signals of different information sources (the `Source` names of ADR-073), combined under
weights fixed before any result (`Combiner(kind="fixed")`, or the equal rule), on one timeframe, one top-M
universe and one research window. Unlike the T5 pre-check (ADR-073, `search/precheck.py`, not changed) there is
no ingredient eligibility step, no correlation gate and no choice among combiners; that missing control is why
at most MAX_BUNDLES bundles may be registered, why another ingredient or weight is another spec (another trial),
and why every choice needs the line of a document written before the c3 results (`source_doc`; ADR-085
decision 5).

In a campaign a bundle is ONE cell of family `a2.<id>`, in its window (`bundle_cells`): its batch runs the one
spec `bundle_spec(bundle)` as the own S3 on that window's confirmation split and, when that S3 is positive and
exposed, as the cross S3 on the other window; then the cell retires and no cause moves it to another cell
(`campaign_runner.run_prefixed_batch`). N grows by at most 2, counted exactly like a funnel batch: the own S3
when it has an SR, the cross S3 when it ran. A campaign names the bundles it runs in `CampaignConfig.prefixed`.

REGISTERED_BUNDLES is empty: nothing is registered by this plan. The registration (ingredients, sources, weights,
window, timeframe and their pre-c3 documents) is the user's, in its own document.

The source rules are those of `precheck._source_problem`, written again from the same public pieces:
`search/precheck.py` imports `campaign_runner`, which imports this module, so importing the pre-check here would be
a cycle. `tests/search/test_prefixed.py` holds the copied names and rules to the pre-check's."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from quant_research.backtest.run import spec_datasets
from quant_research.search.campaign import PREFIXED_PREFIX, TIMEFRAMES, TOP_MS, WINDOWS, Cell, is_prefixed
from quant_research.strategy.ops import KLINES, MARK, OPS, TAKER_BUY_QUOTE
from quant_research.strategy.s0 import check
from quant_research.strategy.spec import Combiner, StrategySpec, combination

MAX_BUNDLES = 2  # ADR-085 decision 2 (A2): at most two bundles in v6
BUNDLE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")  # the id form of a pre-check's ingredients
BUNDLE_COMBINERS = ("fixed", "equal")  # weights fixed before any result; a fitted rule is the T5 path's
# copies of `search.precheck` (see the module text): the ADR-073 sources and the columns its source rules read
Source = Literal["price", "derivatives", "liquidation", "flow", "cross_exchange", "event", "onchain"]
SOURCES: tuple[Source, ...] = ("price", "derivatives", "liquidation", "flow", "cross_exchange", "event", "onchain")
BASE_DATASETS = frozenset({KLINES, MARK})
PRICE_COLUMNS = frozenset({"open", "high", "low", "close", "volume", "quote_volume", "atr", "mark_close"})
FLOW_COLUMNS = frozenset({TAKER_BUY_QUOTE, "taker_ls"})


@dataclass(frozen=True, slots=True)
class PrefixedBundle:
    """One pre-fixed composite test. `sources[i]` is the information source of `components[i]`; `window` is the one
    research window whose confirmation split is the bundle's own S3 (the other window carries the cross S3 only);
    `source_doc` names the document line, written before the c3 results, that fixes the ingredients and the weights."""

    id: str
    components: tuple[StrategySpec, ...]
    sources: tuple[Source, ...]
    combiner: Combiner
    timeframe: str
    top_m: int
    window: str
    source_doc: str


def data_columns(spec: StrategySpec) -> frozenset[str]:
    """The panel columns the spec's data operators read (as `precheck.data_columns`)."""
    text = spec.model_dump_json()
    return frozenset(
        op.column for name, op in OPS.items() if op.kind == "data" and op.column and f'"op":"{name}"' in text
    )


def source_problem(source: str, spec: StrategySpec) -> str | None:
    """Why the spec cannot be of this source (the rules of `precheck._source_problem`): price reads price columns
    of the price datasets only, derivatives reads another dataset, flow reads a flow column. The other sources are
    what the bundle states."""
    extra = set(spec_datasets(spec)) - BASE_DATASETS
    columns = data_columns(spec)
    if source == "price" and (extra or columns - PRICE_COLUMNS):
        return f"source price, but the spec reads {sorted(extra or columns - PRICE_COLUMNS)}"
    if source == "derivatives" and not extra:
        return "source derivatives, but the spec reads prices only"
    if source == "flow" and not columns & FLOW_COLUMNS:
        return f"source flow, but the spec reads no flow column ({sorted(FLOW_COLUMNS)})"
    return None


def family_of(bundle_id: str) -> str:
    """The cell family of a bundle: `a2.<id>`."""
    return PREFIXED_PREFIX + bundle_id


def bundle_id_of(family: str) -> str:
    if not is_prefixed(family):
        raise ValueError(f"{family!r} is not the cell family of a pre-fixed bundle ({PREFIXED_PREFIX}<id>)")
    return family.removeprefix(PREFIXED_PREFIX)


def bundle_spec(bundle: PrefixedBundle) -> StrategySpec:
    """The ONE spec of the bundle: a t5 combination of its ingredients under its combiner (ADR-073 form, so the
    validator re-runs it through the existing outbox path)."""
    return combination(bundle.components, bundle.combiner, family="t5")


def bundle_problems(bundle: PrefixedBundle) -> list[str]:
    """Why a bundle may not be registered or run (none: usable)."""
    out: list[str] = []
    if not BUNDLE_ID.fullmatch(bundle.id):
        out.append(f"id {bundle.id!r} must match {BUNDLE_ID.pattern}")
    if not bundle.source_doc.strip():
        out.append("source_doc: name the document line, written before the c3 results, that fixes this bundle")
    if bundle.timeframe not in TIMEFRAMES:
        out.append(f"timeframe must be one of {TIMEFRAMES}, got {bundle.timeframe!r}")
    if bundle.top_m not in TOP_MS:
        out.append(f"top_m must be one of {TOP_MS}, got {bundle.top_m}")
    if bundle.window not in WINDOWS:
        out.append(f"window must be one of {WINDOWS}, got {bundle.window!r}")
    if bundle.combiner.kind not in BUNDLE_COMBINERS:
        out.append(f"combiner: a bundle's weights are fixed before any result ({BUNDLE_COMBINERS}), not a rule")
    if len(bundle.components) < 2:
        return [*out, f"a bundle combines two or more ingredients, got {len(bundle.components)}"]
    if len(bundle.sources) != len(bundle.components):
        return [*out, f"sources: one per ingredient ({len(bundle.components)}), got {len(bundle.sources)}"]
    unknown = [s for s in bundle.sources if s not in SOURCES]
    if unknown:
        out.append(f"sources: unknown {unknown} (known: {', '.join(SOURCES)})")
    if len(set(bundle.sources)) != len(bundle.sources):
        out.append(f"sources: every ingredient needs another information source, got {list(bundle.sources)}")
    for i, (source, spec) in enumerate(zip(bundle.sources, bundle.components, strict=True)):
        if spec.timeframe != bundle.timeframe:
            out.append(f"component {i}: timeframe {spec.timeframe} differs from the bundle's {bundle.timeframe}")
        if (why := source_problem(source, spec)) is not None:
            out.append(f"component {i}: {why}")
    return out + check(bundle_spec(bundle))  # S0: the combiner's numbers (weights) and every ingredient


def check_registry(bundles: Sequence[PrefixedBundle]) -> None:
    """ValueError unless the bundles may be registered together: at most MAX_BUNDLES, one id each, every bundle
    usable. The module runs it on REGISTERED_BUNDLES at import."""
    if len(bundles) > MAX_BUNDLES:
        raise ValueError(
            f"{len(bundles)} pre-fixed bundles: ADR-085 allows at most {MAX_BUNDLES} "
            f"({', '.join(b.id for b in bundles)})"
        )
    ids = [b.id for b in bundles]
    if len(set(ids)) != len(ids):
        raise ValueError(f"pre-fixed bundle ids must differ, got {ids}")
    for bundle in bundles:
        if problems := bundle_problems(bundle):
            raise ValueError(f"pre-fixed bundle {bundle.id!r}: {'; '.join(problems)}")


# Nothing is registered by powerplan P4a. A registration adds its bundles here, with its document.
REGISTERED_BUNDLES: tuple[PrefixedBundle, ...] = ()
check_registry(REGISTERED_BUNDLES)


def registered(bundle_id: str, registry: Sequence[PrefixedBundle] | None = None) -> PrefixedBundle:
    """The registered bundle of this id; ValueError for any other id. `registry`: another list than
    REGISTERED_BUNDLES (tests, a registration's dry run), checked like it."""
    bundles = REGISTERED_BUNDLES if registry is None else tuple(registry)
    if registry is not None:
        check_registry(bundles)
    for bundle in bundles:
        if bundle.id == bundle_id:
            return bundle
    known = ", ".join(b.id for b in bundles) or "none"
    raise ValueError(f"pre-fixed bundle {bundle_id!r} is not registered (registered: {known})")


def bundles_of(ids: Sequence[str], registry: Sequence[PrefixedBundle] | None = None) -> dict[str, PrefixedBundle]:
    """The bundles a campaign names (`CampaignConfig.prefixed`), by id; ValueError when one is not registered."""
    return {bundle_id: registered(bundle_id, registry) for bundle_id in ids}


def bundle_cells(bundle: PrefixedBundle) -> list[Cell]:
    """The bundle's campaign cell: exactly one (its timeframe, top-M and window). One bundle is one test; the other
    window only carries its cross S3."""
    return [Cell(family_of(bundle.id), bundle.timeframe, bundle.top_m, bundle.window)]
