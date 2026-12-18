"""S0 static check of a StrategySpec (design v2.1 §7, §9-5). Returns every violation with its reason;
an empty list means the spec may be evaluated. Pure."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from quant_research.search.combine import check_combiner
from quant_research.strategy.canonical import Arg, expanded_trees, spec_hash
from quant_research.strategy.ops import MAX_ABS_CONST, MAX_DEPTH, MAX_NODES, MAX_WINDOW, OPS, lookback
from quant_research.strategy.spec import (
    MAX_COMPONENTS,
    TIMEFRAME_NS,
    Combiner,
    Node,
    StrategySpec,
    combination,
)
from quant_research.strategy.templates import MODEL_FAMILIES

ValueType = Literal["num", "bool"]
MODEL_MAX_DEPTH = 14  # rank(sum tree(mul(w, zscore_xs(value)))) inside an entry comparison
MODEL_MAX_NODES = 512  # three expanded trees (signal, long, short) of a dozen weighted terms
HOUR_NS = 3_600 * 10**9
YEAR_NS = 365 * 86_400 * 10**9
SUPPORTED_MARKETS = {("binance", "usdm_futures")}  # Phase 2 panel; spot / Upbit need OPS-003/006 data


@dataclass(frozen=True, slots=True)
class S0Context:
    capital: float = 10_000.0
    min_notional: float = 100.0  # conservative exchange minimum per order (filters before snapshots unknown)
    round_trip_cost: float = 0.0016  # 2 x taker 0.05% + 2 x 3 bps half-spread prior, fraction of notional
    # Upper bound (always in the market, a round trip every time stop) per year, as a fraction of capital.
    # Initial prior (ADR-021): only pathological churn is refused statically; realized cost is reported per run.
    max_annual_cost: float = 10.0
    # ADR-051: bars of warm-up the research block gives every decision (None: not checked, e.g. v1 / v2 spaces)
    max_warmup_bars: int | None = None


def tree_lookback(arg: Arg) -> int:
    """Bars of history one expression needs (nested windows add up)."""
    if not isinstance(arg, Node) or arg.op not in OPS:
        return 0
    return lookback(arg.op, arg.window, [tree_lookback(a) for a in arg.args])


def warmup_bars(spec: StrategySpec) -> int:
    """Bars of history the spec needs before its first decision: the deepest window chain of its signal and entry
    trees (nested windows add up), or the sizing volatility window if that is longer."""
    if spec.components:  # ADR-073: a combination only runs its ingredients
        return max(warmup_bars(c) for c in spec.components)
    trees = [t for t in expanded_trees(spec).values() if t is not None]
    sizing = spec.sizing.vol_window
    if spec.sizing.method == "portfolio_vol_target":  # ADR-059: then the correlation estimate's bars
        sizing += max(5, sizing // 4)
    return max([sizing, *(tree_lookback(t) for t in trees)])


def _type(arg: Arg) -> ValueType:
    if isinstance(arg, Node) and arg.op in OPS and OPS[arg.op].kind in ("compare", "logic"):
        return "bool"
    return "num"


def _walk(arg: Arg, where: str, depth: int, out: list[str]) -> tuple[int, int]:
    """(max depth, node count) of an expanded tree; structural violations go to `out`."""
    if isinstance(arg, str):
        out.append(f"{where}: unresolved reference {arg!r}")
        return depth, 0
    if not isinstance(arg, Node):
        if not math.isfinite(arg) or abs(arg) > MAX_ABS_CONST:
            out.append(f"{where}: constant {arg!r} outside [-{MAX_ABS_CONST:g}, {MAX_ABS_CONST:g}]")
        return depth, 0
    spec = OPS.get(arg.op)
    if spec is None:
        out.append(f"{where}: unknown operator {arg.op!r}")
        return depth, 1
    if not spec.min_args <= len(arg.args) <= spec.max_args:
        out.append(f"{where}: {arg.op} takes {spec.min_args}..{spec.max_args} arguments, got {len(arg.args)}")
    if spec.window and arg.window is None:
        out.append(f"{where}: {arg.op} needs a window")
    if not spec.window and arg.window is not None:
        out.append(f"{where}: {arg.op} takes no window")
    if arg.window is not None and not 1 <= arg.window <= MAX_WINDOW:
        out.append(f"{where}: window {arg.window} outside [1, {MAX_WINDOW}]")
    want: ValueType = "bool" if spec.kind == "logic" else "num"
    for a in arg.args:
        if not isinstance(a, str) and _type(a) != want:  # unresolved references are reported by _walk
            out.append(f"{where}: {arg.op} expects {want} arguments")
    deepest, nodes = depth, 1
    for a in arg.args:
        d, n = _walk(a, where, depth + 1, out)
        deepest, nodes = max(deepest, d), nodes + n
    return deepest, nodes


def is_combination(spec: StrategySpec) -> bool:
    """ADR-073: a spec that is (or claims to be) a combination of ingredient specs."""
    return spec.family == "t5" or bool(spec.components) or spec.combiner is not None


_COMBINING_FAMILIES = ("t5", "combo", "ridge")  # families whose specs already combine others


def _one_family(spec: StrategySpec) -> bool:
    """ADR-079 decision 3: an F1b combination carries its cell's family, the one family every ingredient has."""
    return (
        spec.family not in _COMBINING_FAMILIES
        and bool(spec.components)
        and all(part.family == spec.family for part in spec.components)
    )


def _check_combination(spec: StrategySpec, c: S0Context) -> list[str]:
    """ADR-073: a combination is its ingredients and its weight rule, nothing else. Every ingredient passes S0 on
    its own; all share the venue, market and timeframe (one panel); the combination's own fields are pinned."""
    out: list[str] = []
    if spec.family != "t5" and not _one_family(spec):
        out.append(
            f"combination: components and a combiner belong to family t5 or to the one family all ingredients "
            f"share (ADR-079), not {spec.family}"
        )
    if not spec.components:
        out.append("combination: family t5 needs components")
    if not 2 <= len(spec.components) <= MAX_COMPONENTS:
        out.append(f"combination: takes 2..{MAX_COMPONENTS} components, got {len(spec.components)}")
    if spec.combiner is None:
        out.append("combination: needs a combiner")
    else:
        out += check_combiner(
            spec.combiner.kind,
            spec.combiner.lookback_days,
            spec.combiner.alpha,
            weights=spec.combiner.weights,  # ADR-085 A2: a fixed combiner's, one per ingredient
            components=len(spec.components),
        )
    seen: set[str] = set()
    for i, part in enumerate(spec.components):
        if is_combination(part):
            out.append(f"component {i}: a combination of combinations is not allowed")
            continue
        out += [f"component {i}: {v}" for v in check(part, c)]
        for name in ("venue", "market", "timeframe"):
            if getattr(part, name) != getattr(spec, name):
                out.append(f"component {i}: {name} {getattr(part, name)} differs from the combination's")
        h = spec_hash(part)
        if h in seen:
            out.append(f"component {i}: the same ingredient is listed twice")
        seen.add(h)
    if spec.components:
        expected = combination(spec.components, Combiner(kind="equal"), family=spec.family)
        pinned = ("features", "signal", "entry", "exit", "sizing", "execution", "universe")
        if any(getattr(spec, name) != getattr(expected, name) for name in pinned):
            out.append(f"combination: its own {', '.join(pinned)} must be the placeholder of `combination()`")
    return out


def check(spec: StrategySpec, ctx: S0Context | None = None) -> list[str]:
    c = ctx or S0Context()
    if is_combination(spec):
        return _check_combination(spec, c)
    out: list[str] = []
    for name, feature in spec.features.items():  # features may not reference features or the signal
        for ref in _refs(feature):
            out.append(f"feature {name}: may not reference {ref!r}")
    if isinstance(spec.signal, str) and spec.signal not in spec.features:
        out.append(f"signal: unresolved reference {spec.signal!r}")
    if "signal" in _refs(spec.signal):
        out.append("signal: may not reference itself")
    trees = expanded_trees(spec)
    # ADR-053: a model family is a pre-registered sum of other families' signals, not a searched structure; its
    # size is fixed by the registered term list, so the complexity limits of searched specs do not apply to it
    model = spec.family in MODEL_FAMILIES
    max_depth, max_nodes = (MODEL_MAX_DEPTH, MODEL_MAX_NODES) if model else (MAX_DEPTH, MAX_NODES)
    total = 0
    for where, tree in trees.items():
        if tree is None:
            continue
        depth, nodes = _walk(tree, where, 1, out)
        total += nodes
        if depth > max_depth:
            out.append(f"{where}: depth {depth} exceeds {max_depth}")
        want: ValueType = "num" if where == "signal" else "bool"
        if _type(tree) != want:
            out.append(f"{where}: must be a {'number' if want == 'num' else 'condition'}")
    if total > max_nodes:
        out.append(f"spec: {total} nodes exceed {max_nodes}")
    if spec.entry.long is None and spec.entry.short is None:
        out.append("entry: needs a long or a short condition")
    # >= : one bar of margin, a shifted operator (ret over w bars) reads w + 1 rows with the current one
    if c.max_warmup_bars is not None and (need := warmup_bars(spec)) >= c.max_warmup_bars:
        out.append(f"infeasible: needs {need} bars of warm-up, the research block gives {c.max_warmup_bars}")
    # venue rules (§7): no short selling on Binance spot or Upbit
    if spec.venue == "upbit" and spec.market != "spot":
        out.append("venue: Upbit has spot markets only")
    if spec.market == "spot" and spec.entry.short is not None:
        out.append("entry: short positions are impossible on spot (Binance spot and Upbit forbid short selling)")
    if (spec.venue, spec.market) not in SUPPORTED_MARKETS:
        out.append(f"venue: {spec.venue} {spec.market} panel is not implemented in Phase 2 (data: OPS-003, OPS-006)")
    # fidelity (§9-5): maker is paper-only; < 1 h holding or > 1 % participation needs L2 (aggTrades, not collected)
    if spec.execution.style == "maker":
        out.append("execution: maker / limit strategies are paper-trading only (no historical order book)")
    if spec.execution.max_participation > 0.01:
        out.append("execution: participation above 1% needs L2 fidelity (aggTrades not collected)")
    bar = TIMEFRAME_NS[spec.timeframe]
    if spec.exit.time_stop_bars is not None and spec.exit.time_stop_bars * bar < HOUR_NS:
        out.append("exit: holding below 1 hour needs L2 fidelity (aggTrades not collected)")
    # universe
    if spec.universe.selector == "fixed" and not spec.universe.symbols:
        out.append("universe: selector 'fixed' needs symbols")
    if spec.universe.selector != "fixed" and spec.universe.symbols:
        out.append("universe: symbols are only allowed with selector 'fixed'")
    # filters and costs (§7)
    per_position = c.capital * spec.sizing.max_leverage / spec.universe.n
    if per_position < c.min_notional:
        out.append(f"sizing: {per_position:.2f} per position is below the minimum notional {c.min_notional:g}")
    if spec.exit.time_stop_bars is not None:
        trips = YEAR_NS / (spec.exit.time_stop_bars * bar)
        annual = trips * c.round_trip_cost * spec.sizing.max_leverage
        if annual > c.max_annual_cost:
            out.append(f"cost: up to {annual:.2f} x capital per year exceeds the cap {c.max_annual_cost:g}")
    return out


def _refs(arg: Arg) -> set[str]:
    if isinstance(arg, str):
        return {arg}
    found: set[str] = set()
    if isinstance(arg, Node):
        for a in arg.args:
            found |= _refs(a)
    return found
