"""S1 screening proxy (design v2.1 §8, ADR-023): cheap information-coefficient statistics of a candidate's
signal and positions against forward returns, computed on the point-in-time panel. Pure (no I/O).

- Label: per symbol, `exec_open[k + h] / exec_open[k] - 1`. `exec_open` is the first 1m open at
  `decision + latency`, i.e. the first possible fill AFTER the decision, so the label never overlaps the
  information the features saw. There is no label within h decisions of the panel end.
- IC: cross-sectional Spearman of signal vs label per decision (members only, at least
  `min_cross_section` names, non-constant), averaged over decisions; significance by a Newey-West HAC t
  with h lags (labels of consecutive decisions overlap by h - 1 bars).
- Event return (the event-style proxy; it works for every family): per decision, the mean of
  `position * label` over the names with a long (+1) or short (-1) condition; `event_mean_net` subtracts
  one round trip per position. Funding is not in the label: flagged `funding_not_modelled`.

These numbers rank candidates for S2; they are NOT evidence of an edge (costs uncalibrated, ADR-021)."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import cast

import numpy as np
import numpy.typing as npt
import polars as pl

from quant_research.backtest.market import NAME_CAP, YEAR_NS
from quant_research.backtest.panel import Panel, select_top_liquidity
from quant_research.backtest.run import data_version
from quant_research.research.features import FeatureEvalRecord
from quant_research.strategy.canonical import expand
from quant_research.strategy.compile import compile_spec, evaluate, order
from quant_research.strategy.spec import TIMEFRAME_NS, Node, StrategySpec

F64 = npt.NDArray[np.float64]


class RoundTrips(Mapping[str, float]):
    """A read-only, hashable copy of per-symbol round-trip costs (S1Config stays a frozen, hashable value)."""

    __slots__ = ("_items",)

    def __init__(self, costs: Mapping[str, float]) -> None:
        self._items: tuple[tuple[str, float], ...] = tuple(sorted((str(s), float(c)) for s, c in costs.items()))

    def __getitem__(self, key: str) -> float:
        for s, c in self._items:
            if s == key:
                return c
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(s for s, _ in self._items)

    def __len__(self) -> int:
        return len(self._items)

    def __hash__(self) -> int:
        return hash(self._items)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Mapping) and dict(self.items()) == dict(cast(Mapping[str, float], other).items())

    def __repr__(self) -> str:
        return f"RoundTrips({dict(self._items)!r})"


@dataclass(frozen=True, slots=True)
class S1Config:
    horizon_bars: int = 24
    round_trip_cost: float = 0.0016  # S0Context prior: 2 x taker 0.05% + 2 x 3 bps half-spread
    min_cross_section: int = 3
    # D4-1 (ADR-077 decision 9): per-symbol round-trip costs (2 x (fee + calibrated half spread)); a symbol left
    # out pays `round_trip_cost`. None = the scalar prior for every symbol (the S1 of before).
    round_trip_by_symbol: Mapping[str, float] | None = None

    def __post_init__(self) -> None:
        bad = {s: c for s, c in (self.round_trip_by_symbol or {}).items() if not (math.isfinite(c) and c >= 0)}
        if bad:
            raise ValueError(f"round_trip_by_symbol must be finite and >= 0, got {bad}")
        if self.round_trip_by_symbol is not None:  # frozen copy: the caller's dict may change after the check
            object.__setattr__(self, "round_trip_by_symbol", RoundTrips(self.round_trip_by_symbol))
        if self.horizon_bars < 1:
            raise ValueError(f"horizon_bars must be >= 1, got {self.horizon_bars}")
        if not (math.isfinite(self.round_trip_cost) and self.round_trip_cost >= 0):
            raise ValueError(f"round_trip_cost must be finite and >= 0, got {self.round_trip_cost}")
        if self.min_cross_section < 2:
            raise ValueError(f"min_cross_section must be >= 2, got {self.min_cross_section}")


MIN_S1_SAMPLES = 30  # v2.2 B1 (ADR-046): events and IC decisions an S1 score needs; also the shrinkage scale


@dataclass(frozen=True, slots=True)
class S1Result:
    horizon_bars: int
    ic_mean: float | None
    ic_hac_t: float | None
    ic_samples: int  # decisions with a defined IC
    event_mean: float | None
    event_mean_net: float | None
    event_hac_t: float | None
    event_samples: int  # decisions with at least one position
    flags: tuple[str, ...]
    # ADR-070 decision 1: the expected mean gross exposure of the point (see `exposure_proxy`); None = not computed
    # (an S1 trial recorded before the proxy existed)
    exposure_proxy: float | None = None

    def score(self) -> float:
        """Ranking key for S2 promotion: HAC t of the net event return, shrunk by n / (n + 30) for n events; fewer
        than MIN_S1_SAMPLES events or IC decisions, or an undefined t -> -inf (v2.2 B1: 3 events reached t = 35)."""
        n = self.event_samples
        if self.event_hac_t is None or n < MIN_S1_SAMPLES or self.ic_samples < MIN_S1_SAMPLES:
            return -math.inf
        return self.event_hac_t * n / (n + MIN_S1_SAMPLES)

    @classmethod
    def from_metrics(cls, m: Mapping[str, object]) -> S1Result:
        """The result of a finished S1 trial (resume: reused instead of evaluated again)."""

        def opt(key: str) -> float | None:
            v = m.get(key)
            return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None

        def count(key: str) -> int:
            v = m.get(key)
            return int(v) if isinstance(v, int | float) and not isinstance(v, bool) else 0

        flags = m.get("flags")
        return cls(
            count("horizon_bars"),
            opt("ic_mean"),
            opt("ic_hac_t"),
            count("ic_samples"),
            opt("event_mean"),
            opt("event_mean_net"),
            opt("event_hac_t"),
            count("event_samples"),
            tuple(str(f) for f in cast(list[object], flags)) if isinstance(flags, list) else (),
            opt("exposure_proxy"),
        )

    def metrics(self) -> dict[str, object]:
        return {
            "horizon_bars": self.horizon_bars,
            "ic_mean": self.ic_mean,
            "ic_hac_t": self.ic_hac_t,
            "ic_samples": self.ic_samples,
            "event_mean": self.event_mean,
            "event_mean_net": self.event_mean_net,
            "event_hac_t": self.event_hac_t,
            "event_samples": self.event_samples,
            "flags": list(self.flags),
            "score": self.score(),
            "exposure_proxy": self.exposure_proxy,
        }


def exposure_proxy(spec: StrategySpec, gross_per_decision: Sequence[float]) -> float | None:
    """ADR-070 decision 1: the S1 stand-in for S2's mean gross exposure: the expected gross of every evaluated
    decision (0 without a position), each capped at the leverage, averaged over ALL decisions (= the share of
    decisions with a position x their expected gross). None when there is no decision."""
    if not gross_per_decision:
        return None
    lev = spec.sizing.max_leverage
    return sum(min(g, lev) for g in gross_per_decision) / len(gross_per_decision)


def expected_weight(spec: StrategySpec, sigma_ann: pl.Expr) -> pl.Expr:
    """The weight S2's sizing rule (`backtest.market.prepare`) gives one name with a position: `equal` lev / n,
    `equal_capped` min(lev / n, NAME_CAP), `vol_target` min(target / sigma_ann, lev) / n (no volatility estimate yet:
    no position, as in `prepare`). Since ADR-087 decision 3 `prepare` gives `equal` / `equal_capped` a weight only
    with a finite volatility estimate > 0; this proxy does not check that and is an upper bound there too.
    `portfolio_vol_target` scales the signalled names by the book's correlation, which S1 does not estimate:
    its per-name cap NAME_CAP, an upper bound (ADR-070 (d) measures the proxy against S2's real exposure)."""
    lev, n = spec.sizing.max_leverage, spec.universe.n
    method = spec.sizing.method
    if method == "equal":
        return pl.lit(lev / n)
    if method == "equal_capped":
        return pl.lit(min(lev / n, NAME_CAP))
    if method == "portfolio_vol_target":
        return pl.lit(NAME_CAP)
    size = pl.min_horizontal(pl.lit(spec.sizing.target_ann_vol) / sigma_ann, pl.lit(lev)) / n
    return pl.when(sigma_ann.is_finite() & (sigma_ann > 0)).then(size).otherwise(0.0)


def _gross_per_decision(
    spec: StrategySpec, full: pl.DataFrame, rows: pl.DataFrame, held: pl.DataFrame | None = None
) -> list[float]:
    """Per evaluated decision of `rows` (the S1 rows: member, after warm-up), the expected gross S2 would hold: only
    the names S2 can trade count (the daily top-n by liquidity for `pit_top_liquidity`, the listed symbols for
    `fixed`), each with `expected_weight`; long and short at once is no position (as S2's desire). `held` is the
    panel's own frame object (the rows of `full` in the panel's order): the selection reads only which
    (symbol, decision) pairs are chosen, which does not depend on the row order, and `select_top_liquidity` keeps
    one result per frame object, so every candidate of a batch shares it (perf1)."""
    tf = TIMEFRAME_NS[spec.timeframe]
    sigma = (
        full.sort(["symbol", "decision_ns"])
        .with_columns((pl.col("close") / pl.col("close").shift(1).over("symbol")).log().alias("_lr"))
        .with_columns(
            (
                pl.col("_lr").rolling_std(spec.sizing.vol_window, min_samples=spec.sizing.vol_window).over("symbol")
                * math.sqrt(YEAR_NS / tf)
            ).alias("_sigma_ann")
        )
        .select("symbol", "decision_ns", "_sigma_ann")
    )
    tradable = rows
    if spec.universe.selector == "pit_top_liquidity":
        chosen = select_top_liquidity(full if held is None else held, spec.universe.n).filter(pl.col("selected"))
        tradable = rows.join(chosen.select("symbol", "decision_ns"), on=["symbol", "decision_ns"], how="semi")
    elif spec.universe.selector == "fixed":
        tradable = rows.filter(pl.col("symbol").is_in(list(spec.universe.symbols)))
    pos = (pl.col("long").cast(pl.Int8) - pl.col("short").cast(pl.Int8)).fill_null(0)
    weighted = (
        tradable.join(sigma, on=["symbol", "decision_ns"], how="left")
        .with_columns(pl.when(pos != 0).then(expected_weight(spec, pl.col("_sigma_ann"))).otherwise(0.0).alias("_w"))
        .group_by("decision_ns")
        .agg(pl.col("_w").fill_null(0.0).sum())
    )
    every = rows.select("decision_ns").unique().join(weighted, on="decision_ns", how="left")
    return [float(w) if w is not None else 0.0 for w in every["_w"].to_list()]


def hac_t(x: F64, lags: int) -> float | None:
    """Newey-West (Bartlett) t statistic of the mean of x; None if undefined (< 2 samples, no variance)."""
    if lags < 0:
        raise ValueError(f"lags must be >= 0, got {lags}")
    t = int(x.shape[0])
    if t < 2 or bool(np.all(x == x[0])):  # a constant series has no variance (rounding would fake one)
        return None
    m = float(np.dot(x, np.ones(t))) / t
    d = x - m
    s = float(np.dot(d, d)) / t
    for lag in range(1, min(lags, t - 1) + 1):
        s += 2.0 * (1.0 - lag / (lags + 1)) * float(np.dot(d[lag:], d[:-lag])) / t
    if not s > 1e-300:
        return None
    return m / math.sqrt(s / t)


def forward_labels(frame: pl.DataFrame, horizon_bars: int) -> pl.DataFrame:
    """symbol, decision_ns, label (h-decision forward return from the first fill after the decision)."""
    nxt = pl.col("exec_open").shift(-horizon_bars).over("symbol")
    return (
        order(frame.select("symbol", "decision_ns", "exec_open"))
        .with_columns((nxt / pl.col("exec_open") - 1.0).alias("label"))
        .select("symbol", "decision_ns", "label")
    )


def _finite(col: str) -> pl.Expr:
    return pl.col(col).is_not_null() & pl.col(col).is_finite()


def ic_by_decision(frame: pl.DataFrame, *, min_cross_section: int) -> pl.DataFrame:
    """decision_ns, ic: Spearman(signal, label) per decision over rows where both are finite."""
    valid = frame.filter(_finite("signal") & _finite("label"))
    per = (
        valid.group_by("decision_ns")
        .agg(
            pl.len().alias("n"),
            pl.col("signal").n_unique().alias("distinct"),
            pl.col("label").n_unique().alias("distinct_label"),
            pl.corr("signal", "label", method="spearman").alias("ic"),
        )
        .filter(
            (pl.col("n") >= min_cross_section)
            & (pl.col("distinct") > 1)
            & (pl.col("distinct_label") > 1)
            & _finite("ic")
        )
        .sort("decision_ns")
    )
    return per.select("decision_ns", pl.col("ic").cast(pl.Float64))


def _series(df: pl.DataFrame, col: str) -> F64:
    return np.asarray(df[col].cast(pl.Float64).to_numpy(), dtype=np.float64)


# Costs are ADR-021 priors and funding cash flows are never part of the S1 label.
S1_FLAGS = ("cost_uncalibrated", "funding_not_modelled")


def _ic_stats(joined: pl.DataFrame, cfg: S1Config) -> tuple[float | None, float | None, int]:
    ic = ic_by_decision(joined, min_cross_section=cfg.min_cross_section)
    if ic.height == 0:
        return None, None, 0
    x = _series(ic, "ic")
    return float(np.dot(x, np.ones(x.shape[0]))) / x.shape[0], hac_t(x, cfg.horizon_bars), ic.height


def evaluate_s1(spec: StrategySpec, panel: Panel, cfg: S1Config) -> S1Result:
    full = order(panel.frame)
    compiled = compile_spec(spec, full).frame
    labels = forward_labels(full, cfg.horizon_bars)
    rows = (
        compiled.join(labels, on=["symbol", "decision_ns"])
        .join(full.select("symbol", "decision_ns", "member"), on=["symbol", "decision_ns"])
        .filter(pl.col("member"))
    )
    if panel.evaluate_from_ns is not None:
        rows = rows.filter(pl.col("decision_ns") >= panel.evaluate_from_ns)
    ic_mean, ic_t, ic_n = _ic_stats(rows.select("decision_ns", "signal", "label"), cfg)
    pos = pl.col("long").cast(pl.Int8) - pl.col("short").cast(pl.Int8)
    # labelled or not: S2 trades them all
    proxy = exposure_proxy(spec, _gross_per_decision(spec, full, rows, panel.frame))
    gross = pl.col("pos").cast(pl.Float64) * pl.col("label")
    held = rows.filter(_finite("label")).with_columns(pos.alias("pos")).filter(pl.col("pos") != 0)
    if cfg.round_trip_by_symbol is None:  # the scalar prior, exactly as before D4-1
        events = held.group_by("decision_ns").agg(gross.mean().alias("r")).sort("decision_ns")
    else:  # each position pays its symbol's round trip; the event return is the mean over positions
        cost = pl.col("symbol").replace_strict(
            dict(cfg.round_trip_by_symbol), default=cfg.round_trip_cost, return_dtype=pl.Float64
        )
        events = (
            held.group_by("decision_ns")
            .agg(gross.mean().alias("g"), (gross - cost).mean().alias("n"))
            .sort("decision_ns")
        )
    if events.height == 0:
        ev_mean = ev_net = ev_t = None
    elif cfg.round_trip_by_symbol is None:
        r = _series(events, "r") - cfg.round_trip_cost
        ev_net = float(np.dot(r, np.ones(r.shape[0]))) / r.shape[0]
        ev_mean = ev_net + cfg.round_trip_cost
        ev_t = hac_t(r, cfg.horizon_bars)
    else:
        r = _series(events, "n")
        g = _series(events, "g")
        ev_net = float(np.dot(r, np.ones(r.shape[0]))) / r.shape[0]
        ev_mean = float(np.dot(g, np.ones(g.shape[0]))) / g.shape[0]
        ev_t = hac_t(r, cfg.horizon_bars)
    return S1Result(cfg.horizon_bars, ic_mean, ic_t, ic_n, ev_mean, ev_net, ev_t, events.height, S1_FLAGS, proxy)


class IcFeatureEvaluator:
    """`research.features.FeatureEvaluator`: IC of a point-in-time feature tree against forward returns."""

    def __init__(self, cfg: S1Config) -> None:
        self.cfg = cfg

    def evaluate(self, feature: Node, horizon_bars: int, panel: Panel) -> FeatureEvalRecord:
        cfg = S1Config(
            horizon_bars, self.cfg.round_trip_cost, self.cfg.min_cross_section, self.cfg.round_trip_by_symbol
        )
        full = order(panel.frame)
        tree = expand(feature, {}, None)
        values = full.select("symbol", "decision_ns", "member").with_columns(evaluate(full, tree).alias("signal"))
        rows = values.join(forward_labels(full, horizon_bars), on=["symbol", "decision_ns"]).filter(pl.col("member"))
        if panel.evaluate_from_ns is not None:
            rows = rows.filter(pl.col("decision_ns") >= panel.evaluate_from_ns)
        ic_mean, ic_t, n = _ic_stats(rows.select("decision_ns", "signal", "label"), cfg)
        return FeatureEvalRecord(feature, horizon_bars, ic_mean, ic_t, n, data_version(panel.files))
