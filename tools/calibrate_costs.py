"""D4-1 (ADR-077): build the cost calibration table from research-window data only. Dry run unless --write.

    uv run python tools/calibrate_costs.py                       # dry run: compute, print the summary, write nothing
    uv run python tools/calibrate_costs.py --write               # also the table JSON + report (new files only)
    uv run python tools/calibrate_costs.py --impact-table        # also the before / after re-pricing table

Every read goes through the research guard (`PointInTime`, role research):
- half spreads and hourly volatility from the T0 one-second quotes of the joint-calendar research blocks so far
  (decision 1);
- ADV per symbol from the bulk 1m klines of the last research month before the blocks;
- the bar estimators (Corwin-Schultz, Abdi-Ranaldo) on the 1m klines of the same blocks, accepted with Spearman
  >= 0.5 against the quotes (decision 2); when accepted, month levels for the older research windows;
- impact k from the bulk book depth of the latest research months when their coverage is >= 80 % (decision 3),
  else "D4-1b" and the prior k.
Output goes under qr-data/run/cost-calibration/ only (never overwritten). --impact-table re-prices the finished
S3 trials of research.db (opened read-only; no trial, no verdict: decision 7)."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import numpy as np
import polars as pl

BOOK = "binance.um.book_ticker_1s"
KLINES = "binance.um.bulk.klines_1m"
DEPTH = "binance.um.bulk.book_depth"
DAY_NS = 86_400 * 10**9
HOUR_NS = 3_600 * 10**9
DEPTH_MONTHS = 3  # the latest research months whose book depth fits k
DEPTH_COVERAGE = 0.8  # decision 3: below this, impact goes to D4-1b
ORDER_FRACTIONS = (0.0001, 0.001, 0.01)  # order sizes as fractions of ADV (decision 3)
PRIOR_HALF = 0.0003
FEE = 0.0005


def _utc(ns: int) -> str:
    return datetime.fromtimestamp(ns // 10**9, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _month(ns: int) -> str:
    return datetime.fromtimestamp(ns // 10**9, tz=UTC).strftime("%Y-%m")


def _month_bounds(month: str) -> tuple[int, int]:
    y, m = (int(x) for x in month.split("-"))
    lo = int(datetime(y, m, 1, tzinfo=UTC).timestamp()) * 10**9
    hi = int(datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=UTC).timestamp()) * 10**9
    return lo, hi


def _months(lo: int, hi: int) -> list[str]:
    out: list[str] = []
    m = _month(lo)
    while _month_bounds(m)[0] < hi:
        out.append(m)
        m = _month(_month_bounds(m)[1])
    return out


def main() -> int:
    from quant_research.backtest import cost_calibration as cc
    from quant_research.backtest.run import unblob
    from quant_research.catalog.store import Catalog
    from quant_research.config import load_settings
    from quant_research.data.access import PointInTime
    from quant_research.data.lake import load_bulk

    root = load_settings().data_root
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="write the table and the report (new files only)")
    ap.add_argument("--impact-table", action="store_true", help="also re-price the finished S3 trials")
    ap.add_argument("--catalog", type=Path, default=root / "meta" / "catalog.db")
    ap.add_argument("--research-db", type=Path, default=root / "meta" / "research.db")
    ap.add_argument("--out-dir", type=Path, default=root / "run" / "cost-calibration")
    ap.add_argument("--now-ns", type=int, default=None, help="end of the quote span (default: now - 2 h)")
    ap.add_argument("--history-months", type=int, default=None, help="at most this many older months (timing)")
    ap.add_argument("--no-history", action="store_true", help="skip the older research windows")
    a = ap.parse_args()
    now = a.now_ns if a.now_ns is not None else time.time_ns() - 2 * HOUR_NS
    started = time.monotonic()
    catalog = Catalog(sqlite3.connect(f"file:{a.catalog.as_posix()}?mode=ro", uri=True))
    pit = PointInTime(catalog)

    def guarded_bulk(dataset: str, symbol: str, lo: int, hi: int) -> pl.DataFrame:
        """One symbol's bulk rows of [lo, hi), read only when the span is one research window."""
        read = load_bulk(root, dataset, [symbol], _months(lo, hi))
        if read.frame.height == 0:
            return read.frame
        pit.check_span(dataset, lo, hi - 1)
        ev = pl.col("event_ns").cast(pl.Int64)
        return pit.rows_visible(read.frame.filter((ev >= lo) & (ev < hi)), dataset)

    try:
        # 1. quotes of the research blocks so far (day by day: about 4 million rows a day)
        spans = [(lo, min(hi, now)) for lo, hi in catalog.research_windows(BOOK) if lo < now]
        stats: list[cc.HourStat] = []
        vols: dict[tuple[str, int], float] = {}
        days = 0
        for lo, hi in spans:
            day = lo
            while day < hi:
                end = min((day // DAY_NS + 1) * DAY_NS, hi)
                q = pit.load_events(root, BOOK, day, end - 1, columns=["bid_price", "ask_price"])
                if q.height:
                    sym = [str(s) for s in q["symbol"].to_list()]
                    t = q["event_ns"].cast(pl.Int64).to_numpy()
                    bid, ask = q["bid_price"].to_numpy(), q["ask_price"].to_numpy()
                    stats += cc.hourly_half_spreads(sym, t, bid, ask)
                    vols |= cc.hourly_mid_vol(sym, t, bid, ask)
                    days += 1
                day = end
        if not stats:
            raise SystemExit("no valid quote hours in the research blocks: nothing to calibrate")
        quoted = sorted({s.symbol for s in stats})

        # 2. ADV: the last research month of the 1m klines before the first block
        first_block = spans[0][0]
        before = [w for w in catalog.research_windows(KLINES) if w[1] <= first_block]
        adv_month = _month(before[-1][1] - 1)
        adv: dict[str, float] = {}
        adv_tried: set[str] = set()

        def add_adv(symbols: Sequence[str]) -> None:
            """Median daily quote volume of the ADV month, once per symbol (the quoted, the book-depth and the
            re-priced runs' symbols all use the same month)."""
            for s in symbols:
                if s in adv_tried:
                    continue
                adv_tried.add(s)
                k = guarded_bulk(KLINES, s, *_month_bounds(adv_month))
                if k.height:
                    daily = k.group_by((pl.col("event_ns").cast(pl.Int64) // DAY_NS).alias("d")).agg(
                        pl.col("quote_volume").sum()
                    )
                    adv[s] = float(cast(float, daily["quote_volume"].median()))

        add_adv(quoted)

        # 3. bar estimators on the blocks' 1m klines, against the measured levels
        def hourly_bars(frame: pl.DataFrame) -> tuple[list[float], list[float], list[float]]:
            bars = (
                frame.sort("event_ns")
                .group_by((pl.col("event_ns").cast(pl.Int64) // HOUR_NS).alias("h"), maintain_order=True)
                .agg(pl.col("high").max(), pl.col("low").min(), pl.col("close").last(), pl.len().alias("n"))
                .filter(pl.col("n") >= 50)
                .sort("h")
            )
            return bars["high"].to_list(), bars["low"].to_list(), bars["close"].to_list()

        cs_j: dict[str, float] = {}
        ar_j: dict[str, float] = {}
        for s in quoted:
            frames = [guarded_bulk(KLINES, s, lo, hi) for lo, hi in spans]
            frame = (
                pl.concat([f for f in frames if f.height], how="diagonal_relaxed")
                if any(f.height for f in frames)
                else pl.DataFrame()
            )
            if frame.height:
                cs, ar = cc.bar_half_spreads(*hourly_bars(frame))
                cs_j[s], ar_j[s] = cs, ar
        table0 = cc.build_calibration(stats, vols, adv=adv, impact_k={})
        checks: dict[str, cc.EstimatorCheck | None] = {}
        for name, est in (("corwin_schultz", cs_j), ("abdi_ranaldo", ar_j)):
            finite = {s: v for s, v in est.items() if math.isfinite(v)}
            common = set(finite) & set(table0.symbol_level)
            checks[name] = cc.estimator_check(table0.symbol_level, finite, seed=77) if len(common) >= 3 else None
        accepted = sorted(((c.rho, n) for n, c in checks.items() if c is not None and c.accepted), reverse=True)
        chosen = accepted[0][1] if accepted else None

        # 4. older research windows: month levels from the chosen estimator
        month_level: dict[str, dict[str, float]] = {}
        ratio = math.nan
        history_months: list[str] = []
        if chosen is not None and not a.no_history:
            for lo, hi in catalog.research_windows(KLINES):
                if hi <= first_block:
                    history_months += [m for m in _months(lo, hi) if _month_bounds(m)[1] <= hi]
            if a.history_months is not None:
                history_months = history_months[-a.history_months :]
            history: dict[str, dict[str, float]] = {}
            adv_hist: dict[str, dict[str, float]] = {}
            for m in history_months:
                folder = root / "lake" / KLINES / m
                symbols = sorted({p.name.split(f"-{m}-")[0] for p in folder.glob("*.parquet")})
                for s in symbols:
                    frame = guarded_bulk(KLINES, s, *_month_bounds(m))
                    if frame.height < 24 * 60:
                        continue
                    cs, ar = cc.bar_half_spreads(*hourly_bars(frame))
                    est = cs if chosen == "corwin_schultz" else ar
                    daily = frame.group_by((pl.col("event_ns").cast(pl.Int64) // DAY_NS).alias("d")).agg(
                        pl.col("quote_volume").sum()
                    )
                    if math.isfinite(est):
                        history.setdefault(s, {})[m] = est
                        adv_hist.setdefault(s, {})[m] = float(cast(float, daily["quote_volume"].median()))
            estimates = cs_j if chosen == "corwin_schultz" else ar_j
            month_level, ratio = cc.month_levels(table0.symbol_level, estimates, adv, history, adv_hist)

        # 5. impact k from book depth (latest research months), or D4-1b
        depth_months = [m for m in _months(*before[-1]) if _month_bounds(m)[1] <= before[-1][1]][-DEPTH_MONTHS:]
        depth_symbols = sorted(
            {p.name.split(f"-{m}-")[0] for m in depth_months for p in (root / "lake" / DEPTH / m).glob("*.parquet")}
        )
        present = sum(
            1 for s in depth_symbols for m in depth_months if any((root / "lake" / DEPTH / m).glob(f"{s}-{m}-*"))
        )
        coverage = present / (len(depth_symbols) * len(depth_months)) if depth_symbols and depth_months else 0.0
        impact_k: dict[str, float] = {}
        impact_points: list[tuple[float, float, float]] = []  # (ADV, x = Y sigma sqrt(Q / ADV), observed move)
        if coverage >= DEPTH_COVERAGE:
            add_adv(depth_symbols)
            for s in depth_symbols:
                if s not in adv:
                    continue
                for m in depth_months:
                    lo, hi = _month_bounds(m)
                    book = guarded_bulk(DEPTH, s, lo, hi)
                    kl = guarded_bulk(KLINES, s, lo, hi)
                    if book.height == 0 or kl.height == 0:
                        continue
                    closes = (
                        kl.sort("event_ns")
                        .group_by((pl.col("event_ns").cast(pl.Int64) // DAY_NS).alias("d"), maintain_order=True)
                        .agg(pl.col("close").last())["close"]
                        .to_numpy()
                    )
                    if closes.shape[0] < 10:
                        continue
                    sigma = float(np.std(np.diff(np.log(closes)), ddof=1))
                    asks = (
                        book.filter(pl.col("percentage") > 0)
                        .with_columns((pl.col("event_ns").cast(pl.Int64) // HOUR_NS).alias("h"))
                        .sort("event_ns")
                    )
                    first = asks.group_by("h").agg(pl.col("event_ns").min().alias("first"))
                    snaps = asks.join(first, on="h").filter(pl.col("event_ns") == pl.col("first"))
                    for _h, snap in snaps.group_by("h"):
                        snap = snap.sort("percentage")
                        pcts = snap["percentage"].to_numpy()
                        notional = snap["notional"].to_numpy()
                        for f in ORDER_FRACTIONS:
                            move = cc.depth_move(pcts, notional, q=f * adv[s])
                            if math.isfinite(move) and sigma > 0:
                                impact_points.append((adv[s], 0.7 * sigma * math.sqrt(f), move))
            if impact_points:  # decision 3: least squares per ADV decile, every symbol with an ADV gets its decile's k
                k_edges, k_by_decile = cc.fit_impact_k_by_adv_decile(impact_points)
                impact_k = cc.assign_impact_k(adv, k_edges, k_by_decile)

        table = cc.build_calibration(stats, vols, adv=adv, impact_k=impact_k, month_level=month_level)
        steps: dict[str, int] = {}
        for st in stats:
            name = table.steps(
                st.symbol, st.hour_start_ns, sigma_daily=vols.get((st.symbol, st.hour_start_ns)), adv=None
            )
            steps[name] = steps.get(name, 0) + 1
        summary: dict[str, object] = {
            "version_id": table.version_id,
            "quote_span": [[_utc(lo), _utc(hi)] for lo, hi in spans],
            "quote_days_read": days,
            "valid_hours": len(stats),
            "symbols_quoted": len(quoted),
            "symbols_with_level": len(table.symbol_level),
            "cells": len(table.cells),
            "lookup_steps_on_quoted_hours": steps,
            "adv_month": adv_month,
            "symbols_with_adv": len(adv),
            "estimators": {
                n: None
                if c is None
                else {"rho": c.rho, "ci90": [c.ci_low, c.ci_high], "n": c.n, "accepted": c.accepted}
                for n, c in checks.items()
            },
            "estimator_bars_in_blocks": {"corwin_schultz": len(cs_j), "abdi_ranaldo": len(ar_j)},
            "chosen_estimator": chosen,
            "history_months": [history_months[0], history_months[-1]] if history_months else [],
            "symbols_with_month_levels": len(month_level),
            "j_ratio_measured_over_estimated": ratio,
            "depth_months": depth_months,
            "depth_coverage": coverage,
            "impact": "fitted" if coverage >= DEPTH_COVERAGE else "D4-1b (coverage below 80 %)",
            "symbols_with_impact_k": len(impact_k),
            "impact_k_median": float(np.median(list(impact_k.values()))) if impact_k else None,
            "level_median_bp": float(np.median(list(table.symbol_level.values()))) * 1e4
            if table.symbol_level
            else None,
            "seconds": round(time.monotonic() - started, 1),
        }

        # 6. re-pricing table (decision 7): finished S3 trials, read-only, no new trial
        repriced: list[dict[str, object]] = []
        if a.impact_table:
            rdb = sqlite3.connect(f"file:{a.research_db.as_posix()}?mode=ro", uri=True)
            try:
                rows = rdb.execute(
                    "select t.trial_id, t.metrics_json, e.config_json, b.pnl_daily from trial t "
                    "join backtest_run b using (trial_id) join experiment e using (experiment_key) "
                    "where t.stage = 'S3' and t.status = 'done' order by t.trial_id"
                ).fetchall()
            finally:
                rdb.close()
            parsed = [(int(tid), json.loads(str(mj)), json.loads(str(cj)), bytes(blob)) for tid, mj, cj, blob in rows]
            add_adv(sorted({str(s) for _, _, c, _ in parsed for s in cast(Sequence[str], c.get("symbols", []))}))
            for trial_id, metrics, config, blob in parsed:
                costs, capital = metrics.get("costs"), float(config.get("capital", 10_000.0))
                symbols = [str(s) for s in cast(Sequence[str], config.get("symbols", []))]
                window = cast(Sequence[int], config.get("window", []))
                if not isinstance(costs, int | float) or not symbols or len(window) != 2:
                    continue
                mid = (int(window[0]) + int(window[1])) // 2
                # equal weight over the run's symbols (per-symbol turnover is not recorded): the symbol's level
                # at the window's middle (month level, J-block level or ADV decile; ADV of the ADV month)
                levels = [table.level(s, mid, adv=adv.get(s)) for s in symbols]
                rates = [FEE + (v if math.isfinite(v) else PRIOR_HALF) for v in levels]
                ratio_t = float(np.mean(rates)) / (FEE + PRIOR_HALF)
                pnl = unblob(blob)
                frac = float(costs) / capital
                gross_sr = cc.repriced_sr(pnl, costs_fraction=frac, ratio=0.0)
                now_sr = cc.repriced_sr(pnl, costs_fraction=frac, ratio=1.0)
                repriced.append(
                    {
                        "trial_id": int(trial_id),
                        "sr_gross": gross_sr,
                        "sr_now": now_sr,
                        "sr_calibrated": cc.repriced_sr(pnl, costs_fraction=frac, ratio=ratio_t),
                        "sr_x0.5": cc.repriced_sr(pnl, costs_fraction=frac, ratio=0.5 * ratio_t),
                        "sr_x2": cc.repriced_sr(pnl, costs_fraction=frac, ratio=2 * ratio_t),
                        "cost_ratio": ratio_t,
                        "breakeven": cc.breakeven_multiple(pnl, costs_fraction=frac),
                    }
                )
            summary["repriced_trials"] = len(repriced)
            summary["repriced_cost_ratio_median"] = (
                float(np.median([cast(float, r["cost_ratio"]) for r in repriced])) if repriced else None
            )
            breakevens = [cast(float, r["breakeven"]) for r in repriced if r["breakeven"] is not None]
            summary["repriced_breakeven_median"] = float(np.median(breakevens)) if breakevens else None
            summary["repricing_note"] = (
                "equal weight over a run's symbols (no per-symbol turnover); ADV of the ADV month"
            )
    finally:
        catalog.close()

    report = _report(summary, repriced)
    print(json.dumps(summary, indent=1, default=str))
    if a.write:
        a.out_dir.mkdir(parents=True, exist_ok=True)
        stem = table.version_id.replace(":", "-")
        targets = [a.out_dir / f"{stem}.json", a.out_dir / f"{stem}.md"]
        if any(p.exists() for p in targets):
            raise SystemExit(f"{targets[0].name} exists: a table is never overwritten (same content, same id)")
        targets[0].write_bytes(cc.to_json(table).encode("utf-8"))
        targets[1].write_bytes(report.encode("utf-8"))
        print(json.dumps({"written": [str(p) for p in targets]}), file=sys.stderr)
    return 0


def _report(summary: Mapping[str, object], repriced: Sequence[Mapping[str, object]]) -> str:
    lines = [f"# 비용 보정표 {summary['version_id']} (D4-1, ADR-077)", "", "| 항목 | 값 |", "|---|---|"]
    lines += [f"| {k} | {json.dumps(v, default=str, ensure_ascii=False)} |" for k, v in summary.items()]
    if repriced:
        lines += [
            "",
            "## 적용 전후 (재가격 근사, trial 아님, 판정 아님)",
            "",
            "| trial | SR 비용 전 | SR 지금 | SR 보정 | 보정 x0.5 | 보정 x2 | 비용률 비 | 손익분기 배수 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for r in repriced:
            cells = [r["trial_id"], r["sr_gross"], r["sr_now"], r["sr_calibrated"], r["sr_x0.5"], r["sr_x2"]]
            cells += [r["cost_ratio"], r["breakeven"]]
            lines.append("| " + " | ".join(f"{c:.4f}" if isinstance(c, float) else str(c) for c in cells) + " |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
