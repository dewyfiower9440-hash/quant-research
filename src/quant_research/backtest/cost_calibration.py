"""D4-1 cost calibration (ADR-077): per-symbol half spreads from the T0 one-second quotes, pure functions.

The table (`CostCalibration`) holds, from the J research blocks:
- `symbol_level`: a symbol's median hourly half spread (hours with >= `MIN_SAMPLES` valid samples only);
- `cells`: the median over hours of (symbol, UTC hour, volatility bucket) and of (symbol, UTC hour), kept only
  with >= `MIN_HOURS` hours (ADR-077 decision 1);
- `vol_edges`: a symbol's tercile edges of its hourly volatility (daily units), so a decision's `sigma_daily`
  picks the bucket;
- `adv_edges` / `adv_levels`: ADV decile edges and the median level per decile, for symbols without quotes;
- `month_level`: optional per-symbol, per-month levels for the older research windows (bar estimators times
  the J-block ratio, decision 2); a month level keeps the J-block hour / volatility shape (cell / level);
- `impact_k`: per-symbol impact k (decision 3; empty = the prior).
`lookup` walks cell -> hour -> symbol -> ADV decile and returns NaN when nothing applies, which
`CostModel.rate` reads as "use the prior". The id is the sha256 of the content (`cost-cal-v1:<12 hex>`)."""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np
import polars as pl
from numpy.typing import NDArray

F64 = NDArray[np.float64]
I64 = NDArray[np.int64]

HOUR_NS = 3_600 * 10**9
MIN_SAMPLES = 3_240  # one-second samples per hour: 90 % of the hour (ADR-077 decision 1)
MIN_HOURS = 10  # valid hours a cell needs
VERSION = "cost-cal-v1"
MIN_ESTIMATOR_RHO = 0.5  # decision 2: a bar estimator is used only with Spearman >= 0.5 against the quotes


def sample_half_spreads(bid: F64, ask: F64) -> F64:
    """(ask - bid) / (2 * mid) per sample; NaN for a non-positive bid or a crossed book."""
    bid = np.asarray(bid, dtype=np.float64)
    ask = np.asarray(ask, dtype=np.float64)
    out = np.full(bid.shape, np.nan)
    ok = (bid > 0) & (ask >= bid)
    out[ok] = (ask[ok] - bid[ok]) / (ask[ok] + bid[ok])
    return out


@dataclass(frozen=True, slots=True)
class HourStat:
    symbol: str
    hour_start_ns: int
    median: float
    samples: int


def hourly_half_spreads(symbols: Sequence[str], event_ns: I64, bid: F64, ask: F64) -> list[HourStat]:
    """Median half spread per (symbol, UTC hour) over the valid samples; hours with fewer than `MIN_SAMPLES`
    valid samples are left out (collector gaps, ADR-077 decision 1)."""
    if len(symbols) == 0:
        raise ValueError("no quote samples")
    frame = pl.DataFrame(
        {
            "symbol": list(symbols),
            "hour": np.asarray(event_ns, dtype=np.int64) // HOUR_NS * HOUR_NS,
            "hs": sample_half_spreads(bid, ask),
        }
    )
    grouped = (
        frame.filter(pl.col("hs").is_not_nan())
        .group_by("symbol", "hour")
        .agg(pl.col("hs").median().alias("median"), pl.len().alias("n"))
        .filter(pl.col("n") >= MIN_SAMPLES)
        .sort("symbol", "hour")
    )
    return [HourStat(str(s), int(h), float(m), int(n)) for s, h, m, n in grouped.iter_rows()]


def _hour_of_day(ts_ns: int) -> int:
    return int(ts_ns // HOUR_NS) % 24


def _month(ts_ns: int) -> str:
    return datetime.fromtimestamp(ts_ns // 10**9, tz=UTC).strftime("%Y-%m")


def _shaped(base: float, cell: float, level: float) -> float:
    """`base` times the J-block shape cell / level (shape 1 when the level is 0)."""
    return base * cell / level if level > 0 else base


def bucket_of(value: float, edges: tuple[float, float]) -> int:
    """0 (calm), 1, 2 (volatile) by the two tercile edges."""
    return 0 if value <= edges[0] else 1 if value <= edges[1] else 2


@dataclass(frozen=True, slots=True)
class CostCalibration:
    symbol_level: Mapping[str, float]
    cells: Mapping[str, float]  # "SYM|h|b" and "SYM|h"
    vol_edges: Mapping[str, tuple[float, float]]
    adv_edges: tuple[float, ...]
    adv_levels: tuple[float, ...]
    month_level: Mapping[str, Mapping[str, float]] = field(default_factory=dict[str, Mapping[str, float]])
    impact_k: Mapping[str, float] = field(default_factory=dict[str, float])

    def __post_init__(self) -> None:
        """Every stored number is finite: a NaN would make `lookup` and `calibration_arrays` disagree (NaN is the
        "no estimate" marker only as an output) and JSON lets it through."""
        values: list[float] = [
            *self.symbol_level.values(),
            *self.cells.values(),
            *(x for e in self.vol_edges.values() for x in e),
            *self.adv_edges,
            *self.adv_levels,
            *(x for m in self.month_level.values() for x in m.values()),
            *self.impact_k.values(),
        ]
        if not all(math.isfinite(v) for v in values):
            raise ValueError("a calibration table holds only finite numbers (NaN / inf found)")

    def content(self) -> dict[str, object]:
        return {
            "version": VERSION,
            "symbol_level": dict(sorted(self.symbol_level.items())),
            "cells": dict(sorted(self.cells.items())),
            "vol_edges": {k: list(v) for k, v in sorted(self.vol_edges.items())},
            "adv_edges": list(self.adv_edges),
            "adv_levels": list(self.adv_levels),
            "month_level": {k: dict(sorted(v.items())) for k, v in sorted(self.month_level.items())},
            "impact_k": dict(sorted(self.impact_k.items())),
        }

    @property
    def sha256(self) -> str:
        body = json.dumps(self.content(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    @property
    def version_id(self) -> str:
        return f"{VERSION}:{self.sha256[:12]}"

    def _resolve(self, symbol: str, ts_ns: int, sigma_daily: float | None, adv: float | None) -> tuple[float, str]:
        hour = _hour_of_day(ts_ns)
        level = self.symbol_level.get(symbol)
        month = self.month_level.get(symbol, {}).get(_month(ts_ns))
        if level is not None:
            prefix = "month_" if month is not None else ""
            base = month if month is not None else level
            edges = self.vol_edges.get(symbol)
            if edges is not None and sigma_daily is not None and math.isfinite(sigma_daily):
                cell = self.cells.get(f"{symbol}|{hour}|{bucket_of(sigma_daily, edges)}")
                if cell is not None:
                    return _shaped(base, cell, level), prefix + "symbol_hour_vol"
            cell = self.cells.get(f"{symbol}|{hour}")
            if cell is not None:
                return _shaped(base, cell, level), prefix + "symbol_hour"
            return base, prefix + "symbol"
        if month is not None:  # no J-block quotes: the bar-estimator month level (ADR-077 decisions 1-2)
            return month, "month_symbol"
        if adv is not None and math.isfinite(adv) and adv > 0 and self.adv_levels:
            decile = int(np.searchsorted(np.asarray(self.adv_edges), adv, side="right"))
            return self.adv_levels[min(decile, len(self.adv_levels) - 1)], "adv_decile"
        return math.nan, "prior"

    def level(self, symbol: str, ts_ns: int, *, adv: float | None) -> float:
        """A symbol's level at `ts_ns` without the hour / volatility shape (re-pricing a whole run): its month
        level, else its J-block level, else its ADV decile; NaN = the prior."""
        month = self.month_level.get(symbol, {}).get(_month(ts_ns))
        if month is not None:
            return month
        level = self.symbol_level.get(symbol)
        if level is not None:
            return level
        return self._resolve(symbol, ts_ns, None, adv)[0]

    def lookup(self, symbol: str, ts_ns: int, *, sigma_daily: float | None, adv: float | None) -> float:
        """The half spread of a trade of `symbol` decided at `ts_ns`; NaN = no estimate (the cost prior)."""
        return self._resolve(symbol, ts_ns, sigma_daily, adv)[0]

    def steps(self, symbol: str, ts_ns: int, *, sigma_daily: float | None, adv: float | None) -> str:
        """Which fallback level `lookup` used (for the report)."""
        return self._resolve(symbol, ts_ns, sigma_daily, adv)[1]


def scaled(table: CostCalibration, factor: float) -> CostCalibration:
    """`table` with every half spread (symbol levels, cells, ADV decile levels, month levels) and every impact k
    times `factor` (powerplan P4b-3: the table of the harness's cost-underestimate defect arm). The volatility and
    ADV bucket edges are not costs and stay, so every lookup is `factor` times the original's; a lookup the table has
    no estimate for stays NaN (the cost prior, unscaled), and the fee is not in the table. A new content, so a new
    sha256 and id. `factor` must be finite and positive."""
    if not (math.isfinite(factor) and factor > 0):  # NaN fails too
        raise ValueError(f"the scale factor must be finite and positive, got {factor!r}")
    return CostCalibration(
        symbol_level={k: v * factor for k, v in table.symbol_level.items()},
        cells={k: v * factor for k, v in table.cells.items()},
        vol_edges=dict(table.vol_edges),
        adv_edges=table.adv_edges,
        adv_levels=tuple(v * factor for v in table.adv_levels),
        month_level={s: {m: v * factor for m, v in months.items()} for s, months in table.month_level.items()},
        impact_k={k: v * factor for k, v in table.impact_k.items()},
    )


def build_calibration(
    stats: Sequence[HourStat],
    hourly_vol: Mapping[tuple[str, int], float],
    *,
    adv: Mapping[str, float],
    impact_k: Mapping[str, float],
    month_level: Mapping[str, Mapping[str, float]] | None = None,
) -> CostCalibration:
    """The table from the valid hours (`hourly_half_spreads`), each hour's volatility (daily units) and every
    symbol's ADV. A level or cell needs `MIN_HOURS` hours; the ADV deciles come from the symbols with a level."""
    by_symbol: dict[str, list[HourStat]] = defaultdict(list)
    for s in stats:
        by_symbol[s.symbol].append(s)
    levels: dict[str, float] = {}
    cells: dict[str, float] = {}
    edges: dict[str, tuple[float, float]] = {}
    for symbol, hours in sorted(by_symbol.items()):
        if len(hours) < MIN_HOURS:
            continue
        levels[symbol] = float(np.median([h.median for h in hours]))
        vols = [hourly_vol.get((symbol, h.hour_start_ns), math.nan) for h in hours]
        finite = [v for v in vols if math.isfinite(v)]
        cuts = (float(np.quantile(finite, 1 / 3)), float(np.quantile(finite, 2 / 3))) if finite else None
        if cuts is not None:
            edges[symbol] = cuts
        per_hour: dict[int, list[float]] = defaultdict(list)
        per_cell: dict[tuple[int, int], list[float]] = defaultdict(list)
        for h, v in zip(hours, vols, strict=True):
            hod = _hour_of_day(h.hour_start_ns)
            per_hour[hod].append(h.median)
            if cuts is not None and math.isfinite(v):
                per_cell[(hod, bucket_of(v, cuts))].append(h.median)
        for hod, vals in per_hour.items():
            if len(vals) >= MIN_HOURS:
                cells[f"{symbol}|{hod}"] = float(np.median(vals))
        for (hod, b), vals in per_cell.items():
            if len(vals) >= MIN_HOURS:
                cells[f"{symbol}|{hod}|{b}"] = float(np.median(vals))
    measured = sorted((adv[s], lv) for s, lv in levels.items() if s in adv and adv[s] > 0)
    adv_edges: tuple[float, ...] = ()
    adv_levels: tuple[float, ...] = ()
    if measured:
        advs = np.asarray([a for a, _ in measured])
        adv_edges = tuple(float(q) for q in np.quantile(advs, np.arange(1, 10) / 10))
        overall = float(np.median([lv for _, lv in measured]))
        groups: list[list[float]] = [[] for _ in range(10)]
        for a, lv in measured:
            groups[int(np.searchsorted(np.asarray(adv_edges), a, side="right"))].append(lv)
        adv_levels = tuple(float(np.median(g)) if g else overall for g in groups)
    return CostCalibration(
        symbol_level=levels,
        cells=cells,
        vol_edges=edges,
        adv_edges=adv_edges,
        adv_levels=adv_levels,
        month_level={k: dict(v) for k, v in (month_level or {}).items()},
        impact_k=dict(impact_k),
    )


def calibration_arrays(
    table: CostCalibration, symbols: Sequence[str], decisions: I64, sigma_daily: F64, adv: F64
) -> tuple[F64, F64]:
    """The market's (T, N) half spreads and (N,) impact k from the table (NaN = the prior), looked up with each
    decision's UTC time, the symbol's point-in-time daily volatility and ADV. Vectorised per symbol; equals
    `CostCalibration.lookup` cell by cell (pinned by a test)."""
    dec = np.asarray(decisions, dtype=np.int64)
    sig = np.asarray(sigma_daily, dtype=np.float64)
    adv_ = np.asarray(adv, dtype=np.float64)
    hours = (dec // HOUR_NS) % 24
    month_of = np.asarray(dec.astype("datetime64[ns]").astype("datetime64[M]").astype(str))
    half = np.full((len(dec), len(symbols)), np.nan)
    adv_edges = np.asarray(table.adv_edges, dtype=np.float64)
    adv_levels = np.asarray(table.adv_levels, dtype=np.float64)
    for i, s in enumerate(symbols):
        months = table.month_level.get(s, {})
        month = np.asarray([months.get(str(m), math.nan) for m in month_of], dtype=np.float64) if months else None
        level = table.symbol_level.get(s)
        if level is None:
            col = np.full(len(dec), np.nan)
            a = adv_[:, i]
            if len(adv_levels):
                ok = np.isfinite(a) & (a > 0)
                idx = np.minimum(np.searchsorted(adv_edges, np.where(ok, a, 0.0), side="right"), len(adv_levels) - 1)
                col = np.where(ok, adv_levels[idx], np.nan)
            if month is not None:
                col = np.where(np.isfinite(month), month, col)
            half[:, i] = col
            continue
        base = np.full(len(dec), level) if month is None else np.where(np.isfinite(month), month, level)
        by_hour = np.asarray([table.cells.get(f"{s}|{h}", math.nan) for h in range(24)], dtype=np.float64)
        cell = by_hour[hours]
        edges = table.vol_edges.get(s)
        if edges is not None:
            by_cell = np.asarray(
                [[table.cells.get(f"{s}|{h}|{b}", math.nan) for b in range(3)] for h in range(24)], dtype=np.float64
            )
            x = sig[:, i]
            finite = np.isfinite(x)
            bucket = np.where(x <= edges[0], 0, np.where(x <= edges[1], 1, 2))
            vol_cell = np.where(finite, by_cell[hours, bucket], np.nan)
            cell = np.where(np.isfinite(vol_cell), vol_cell, cell)
        shaped = base * cell / level if level > 0 else base
        half[:, i] = np.where(np.isfinite(cell), shaped, base)
    k = np.asarray([table.impact_k.get(s, math.nan) for s in symbols], dtype=np.float64)
    return half, k


def to_json(table: CostCalibration) -> str:
    return json.dumps(
        {"version_id": table.version_id, "sha256": table.sha256, "content": table.content()}, indent=1, sort_keys=True
    )


def from_json(text: str) -> CostCalibration:
    """Parse a table file; its sha256 must match its content (a hand-edited or damaged table is refused)."""
    raw = json.loads(text)
    c = raw["content"]
    if c.get("version") != VERSION:
        raise ValueError(f"unknown calibration version {c.get('version')!r}")
    table = CostCalibration(
        symbol_level={str(k): float(v) for k, v in c["symbol_level"].items()},
        cells={str(k): float(v) for k, v in c["cells"].items()},
        vol_edges={str(k): (float(v[0]), float(v[1])) for k, v in c["vol_edges"].items()},
        adv_edges=tuple(float(x) for x in c["adv_edges"]),
        adv_levels=tuple(float(x) for x in c["adv_levels"]),
        month_level={str(k): {str(m): float(x) for m, x in v.items()} for k, v in c["month_level"].items()},
        impact_k={str(k): float(v) for k, v in c["impact_k"].items()},
    )
    if table.sha256 != raw.get("sha256") or table.version_id != raw.get("version_id"):
        raise ValueError(f"calibration table sha256 mismatch: file says {raw.get('sha256')}, content is {table.sha256}")
    return table


def _ranks(x: F64) -> F64:
    order = np.argsort(x, kind="mergesort")
    ranks = np.empty(len(x), dtype=np.float64)
    ranks[order] = np.arange(1, len(x) + 1, dtype=np.float64)
    for v in np.unique(x):  # ties get their average rank
        tie = x == v
        if np.count_nonzero(tie) > 1:
            ranks[tie] = float(np.mean(ranks[tie]))
    return ranks


def spearman(a: Sequence[float], b: Sequence[float]) -> float:
    ra, rb = _ranks(np.asarray(a, dtype=np.float64)), _ranks(np.asarray(b, dtype=np.float64))
    if np.std(ra) == 0 or np.std(rb) == 0:
        return math.nan
    return float(np.corrcoef(ra, rb)[0, 1])


@dataclass(frozen=True, slots=True)
class EstimatorCheck:
    rho: float
    ci_low: float
    ci_high: float
    n: int
    accepted: bool


def estimator_check(
    measured: Mapping[str, float], estimated: Mapping[str, float], *, seed: int, draws: int = 1_000
) -> EstimatorCheck:
    """Spearman rank correlation of a bar estimator with the measured half spreads over the common symbols, with
    a 90 % pairs-bootstrap interval; accepted when rho >= `MIN_ESTIMATOR_RHO` (ADR-077 decision 2)."""
    keys = sorted(set(measured) & set(estimated))
    if len(keys) < 3:
        raise ValueError(f"the estimator check needs at least 3 common symbols, got {len(keys)}")
    m = np.asarray([measured[k] for k in keys], dtype=np.float64)
    e = np.asarray([estimated[k] for k in keys], dtype=np.float64)
    rho = spearman(m.tolist(), e.tolist())
    rng = np.random.default_rng(seed)
    boot: list[float] = []
    for _ in range(draws):
        idx = rng.integers(0, len(keys), len(keys))
        r = spearman(m[idx].tolist(), e[idx].tolist())
        if math.isfinite(r):
            boot.append(r)
    lo, hi = (float(np.quantile(boot, 0.05)), float(np.quantile(boot, 0.95))) if boot else (math.nan, math.nan)
    return EstimatorCheck(rho, lo, hi, len(keys), math.isfinite(rho) and rho >= MIN_ESTIMATOR_RHO)


# --- the pieces the calibration tool computes (tools/calibrate_costs.py) -----------------------------------------

MIN_VOL_MINUTES = 30  # an hour's volatility needs this many minute mids


def hourly_mid_vol(symbols: Sequence[str], event_ns: I64, bid: F64, ask: F64) -> dict[tuple[str, int], float]:
    """Each (symbol, UTC hour)'s volatility in daily units: the std of the log returns between the last mids of
    consecutive minutes, times sqrt(1440); hours with fewer than `MIN_VOL_MINUTES` - 1 returns between
    consecutive minutes are left out."""
    t = np.asarray(event_ns, dtype=np.int64)
    frame = pl.DataFrame(
        {
            "symbol": list(symbols),
            "t": t,
            "mid": (np.asarray(bid, dtype=np.float64) + np.asarray(ask, dtype=np.float64)) / 2,
        }
    ).filter(pl.col("mid").is_finite() & (pl.col("mid") > 0))
    minutes = (
        frame.with_columns((pl.col("t") // HOUR_NS * HOUR_NS).alias("hour"), (pl.col("t") // 60_000_000_000).alias("m"))
        .sort("symbol", "t")
        .group_by("symbol", "hour", "m", maintain_order=True)
        .agg(pl.col("mid").last())
        .sort("symbol", "hour", "m")
    )
    per_hour = (
        minutes.with_columns(
            pl.col("mid").log().diff().over("symbol", "hour").alias("r"),
            pl.col("m").diff().over("symbol", "hour").alias("gap"),
        )
        .with_columns(pl.when(pl.col("gap") == 1).then(pl.col("r")).alias("r"))  # consecutive minutes only
        .group_by("symbol", "hour")
        .agg(pl.col("r").std(ddof=1).alias("sd"), pl.col("r").count().alias("n_r"))
        # the returns of consecutive minutes an hour of MIN_VOL_MINUTES minutes gives at least
        .filter((pl.col("n_r") >= MIN_VOL_MINUTES - 1) & pl.col("sd").is_not_null())
    )
    return {(str(s), int(h)): float(sd) * math.sqrt(1_440) for s, h, sd, _n in per_hour.iter_rows()}


def bar_half_spreads(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]) -> tuple[float, float]:
    """(Corwin-Schultz, Abdi-Ranaldo) half spreads of a symbol from its consecutive hourly bars (the estimators
    return full spreads; the CS value is the mean over bar pairs). NaN when fewer than two bars."""
    from quant_research.backtest.costs import abdi_ranaldo, corwin_schultz

    if len(highs) < 2:
        return math.nan, math.nan
    pairs = [corwin_schultz(highs[i], lows[i], highs[i + 1], lows[i + 1]) for i in range(len(highs) - 1)]
    return float(np.mean(pairs)) / 2, abdi_ranaldo(closes, highs, lows) / 2


def month_levels(
    measured: Mapping[str, float],
    estimated_j: Mapping[str, float],
    adv_j: Mapping[str, float],
    history: Mapping[str, Mapping[str, float]],
    adv_history: Mapping[str, Mapping[str, float]],
) -> tuple[dict[str, dict[str, float]], float]:
    """ADR-077 decision 2: a symbol-month's level = its bar estimate times the J-block ratio measured / estimated
    of its ADV decile (deciles of the J-block symbols' ADV; a decile without symbols takes the overall median
    ratio). Returns the levels and the overall median ratio."""
    ratios = {
        s: measured[s] / estimated_j[s]
        for s in measured
        if s in estimated_j and estimated_j[s] > 0 and math.isfinite(estimated_j[s]) and s in adv_j
    }
    if not ratios:
        return {}, math.nan
    overall = float(np.median(list(ratios.values())))
    advs = np.asarray([adv_j[s] for s in ratios], dtype=np.float64)
    edges = np.quantile(advs, np.arange(1, 10) / 10)
    groups: list[list[float]] = [[] for _ in range(10)]
    for s, r in ratios.items():
        groups[int(np.searchsorted(edges, adv_j[s], side="right"))].append(r)
    by_decile = [float(np.median(g)) if g else overall for g in groups]
    out: dict[str, dict[str, float]] = {}
    for s, months in history.items():
        for month, est in months.items():
            adv = adv_history.get(s, {}).get(month)
            if not (math.isfinite(est) and est > 0) or adv is None or not math.isfinite(adv):
                continue
            ratio = by_decile[int(np.searchsorted(edges, adv, side="right"))]
            out.setdefault(s, {})[month] = est * ratio
    return out, overall


def depth_impact_k(pcts: F64, notional: F64, *, q: float, sigma_daily: float, adv: float, impact_y: float) -> float:
    """ADR-077 decision 3: the k that makes Y * k * sigma * sqrt(Q / ADV) equal the price move an order of `q`
    notional makes through one side of the book (cumulative notional at +-pcts %, linear from 0 at 0 %). NaN when
    the order is beyond the deepest level or an input is not positive."""
    p = np.concatenate([[0.0], np.abs(np.asarray(pcts, dtype=np.float64))])
    n = np.concatenate([[0.0], np.asarray(notional, dtype=np.float64)])
    order = np.argsort(p)
    p, n = p[order], n[order]
    if not (q > 0 and sigma_daily > 0 and adv > 0) or q > n[-1] or np.any(np.diff(n) < 0):
        return math.nan
    move = float(np.interp(q, n, p)) / 100
    return move / (impact_y * sigma_daily * math.sqrt(q / adv))


def repriced_sr(pnl_daily: F64, *, costs_fraction: float, ratio: float) -> float:
    """Decision 7 (re-pricing, not a trial): the daily SR after the run's total cost (a fraction of capital)
    is scaled by `ratio`, the difference spread evenly over the days."""
    pnl = np.asarray(pnl_daily, dtype=np.float64)
    if pnl.shape[0] < 2:
        return math.nan
    adjusted: F64 = np.asarray(pnl - costs_fraction * (ratio - 1.0) / pnl.shape[0], dtype=np.float64)
    sd = float(np.std(adjusted, ddof=1))
    return float(np.mean(adjusted)) / sd if sd > 0 else math.nan


def breakeven_multiple(pnl_daily: F64, *, costs_fraction: float) -> float | None:
    """Decision 7: the cost multiple at which the run's mean daily pnl is zero (same re-pricing as
    `repriced_sr`: 1 + total pnl / total cost); None without costs or when the run loses before costs."""
    pnl = np.asarray(pnl_daily, dtype=np.float64)
    if costs_fraction <= 0 or pnl.shape[0] == 0:
        return None
    multiple = 1.0 + float(np.dot(pnl, np.ones(pnl.shape[0]))) / costs_fraction
    return multiple if multiple > 0 else None


def fit_impact_k_by_adv_decile(
    points: Sequence[tuple[float, float, float]],
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Decision 3: least-squares k of y = k x per ADV decile, from (adv, x = Y sigma sqrt(Q / ADV), y = observed
    move) points; a decile without points takes the overall fit. Returns (9 decile edges, 10 k)."""
    finite = [(a, x, y) for a, x, y in points if math.isfinite(a) and a > 0 and math.isfinite(x) and math.isfinite(y)]
    if not finite:
        raise ValueError("no impact points to fit")
    advs = np.asarray([a for a, _, _ in finite], dtype=np.float64)
    # edges on one ADV per symbol (the distinct ADVs), as the spread deciles: many points must not move them
    edges = np.quantile(np.unique(advs), np.arange(1, 10) / 10)
    xs = np.asarray([x for _, x, _ in finite], dtype=np.float64)
    ys = np.asarray([y for _, _, y in finite], dtype=np.float64)
    overall = float(np.dot(xs, ys) / np.dot(xs, xs))
    decile = np.searchsorted(edges, advs, side="right")
    ks: list[float] = []
    for d in range(10):
        sel = decile == d
        sxx = float(np.dot(xs[sel], xs[sel]))
        ks.append(float(np.dot(xs[sel], ys[sel])) / sxx if sxx > 0 else overall)
    return tuple(float(e) for e in edges), tuple(ks)


def assign_impact_k(adv: Mapping[str, float], edges: Sequence[float], ks: Sequence[float]) -> dict[str, float]:
    """Each symbol with a finite positive ADV gets its decile's k."""
    e = np.asarray(edges, dtype=np.float64)
    return {
        s: float(ks[int(np.searchsorted(e, a, side="right"))]) for s, a in adv.items() if math.isfinite(a) and a > 0
    }


def depth_move(pcts: F64, notional: F64, *, q: float) -> float:
    """The relative price move an order of `q` notional makes through one side of the book (cumulative notional at
    +-pcts %, linear from 0 at 0 %); NaN beyond the deepest level or for a non-monotone curve."""
    p = np.concatenate([[0.0], np.abs(np.asarray(pcts, dtype=np.float64))])
    n = np.concatenate([[0.0], np.asarray(notional, dtype=np.float64)])
    order = np.argsort(p)
    p, n = p[order], n[order]
    if not q > 0 or q > n[-1] or np.any(np.diff(n) < 0):
        return math.nan
    return float(np.interp(q, n, p)) / 100
