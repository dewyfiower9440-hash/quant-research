"""Backtest runner (Phase 2 step 8): every evaluation goes through the trial ledger (design v2.1 §8) and
leaves a `backtest_run` row with everything needed to reproduce it (§9-5 fidelity, data version, lag
versions, seal epochs, cost settings, environment and code version via the trial).

Refusals are trials too (status `rejected` with the reason): S0 violations, L2 fidelity, path-dependent
rules on the vector engine, possible liquidations the vector engine cannot model, and average holding
below one hour (L2 needed, §9-5). Results carry flags for what is NOT modelled (e.g. funding without data).
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal, cast

import numpy as np
import polars as pl

from quant_research.backtest.composite import NOT_CHARGED, NOT_NETTED, Part, combine_parts, same_days
from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.costs import CostModel, cost_config
from quant_research.backtest.engines import EngineResult, EngineUnsupported, run_event, run_vector
from quant_research.backtest.market import F64, Fidelity, FidelityUnavailable, Targets, prepare
from quant_research.backtest.panel import PRICE_SOURCES, Panel, select_top_liquidity
from quant_research.catalog.store import Catalog
from quant_research.catalog.universe_load import PIT_RULE_V1, UNIVERSE_RULES
from quant_research.research.ledger import Stage, TrialHandle, TrialLedger, TrialOrigin
from quant_research.search.archive import exposure_metrics, probe_vector
from quant_research.search.residual import benchmark_daily, residual_series, sr_of
from quant_research.strategy.canonical import spec_hash
from quant_research.strategy.compile import REFERENCE_SYMBOL, compile_spec, uses_reference
from quant_research.strategy.ops import OPS
from quant_research.strategy.s0 import check
from quant_research.strategy.spec import TIMEFRAME_NS, StrategySpec

Engine = Literal["vector", "event"]
# fimpl (ADR-084 addendum, 2026-12-27): "omit" is the funding-omission DEFECT of a harness arm: the settlements
# stay in the panel and are counted, but none is paid. Never a setting of a real-data run
FundingMode = Literal["settle", "omit"]
HOUR_NS = 3_600 * 10**9
DAY_NS = 86_400 * 10**9


@dataclass(frozen=True, slots=True)
class RunConfig:
    engine: Engine
    fidelity: Fidelity = "L1"
    cost: CostModel = field(default_factory=CostModel)
    capital: float = 10_000.0
    seed: int = 0
    # D4-1 (ADR-077): the table `cost.calibration` names; it shapes the market's per-trade costs and stays out of
    # the experiment key (the key holds its id). Both or neither (`run_backtest` refuses one without the other).
    calibration_table: CostCalibration | None = None
    funding: FundingMode = "settle"  # left out of the experiment key at its default


@dataclass
class RunOutcome:
    trial_id: int
    status: Literal["done", "rejected"]
    reason: str | None
    metrics: dict[str, object]
    result: EngineResult | None


def data_version(files: list[tuple[str, int]]) -> str:
    text = "\n".join(f"{path}:{size}" for path, size in sorted(files))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def spec_datasets(spec: StrategySpec) -> list[str]:
    """Datasets whose lag policies the spec depends on (data operators plus the price data of the engine)."""
    found = {"binance.um.bulk.klines_1m", "binance.um.bulk.mark_klines_1m"}
    text = spec.model_dump_json()
    for name, op in OPS.items():
        if op.kind == "data" and f'"op":"{name}"' in text:
            found.update(op.datasets)
    return sorted(found)


def policy_versions(catalog: Catalog, datasets: list[str]) -> tuple[dict[str, int], dict[str, int]]:
    lags: dict[str, int] = {}
    seals: dict[str, int] = {}
    for d in datasets:
        lag = catalog.conn.execute("select max(version) from lag_policy where dataset_id = ?", (d,)).fetchone()[0]
        seal = catalog.conn.execute("select max(epoch) from seal_policy where dataset_id = ?", (d,)).fetchone()[0]
        if lag is not None:
            lags[d] = int(lag)
        if seal is not None:
            seals[d] = int(seal)
    return lags, seals


def daily_returns(decisions: np.ndarray, equity: F64, capital: float) -> F64:
    """Return per UTC day from the equity at each day's last decision (first day against the capital)."""
    days = decisions // (86_400 * 10**9)
    last = np.r_[np.nonzero(np.diff(days))[0], len(days) - 1]
    closes = equity[last]
    prev = np.r_[capital, closes[:-1]]
    return np.asarray(closes / prev - 1.0, dtype=np.float64)


def summary(decisions: np.ndarray, res: EngineResult, capital: float, timeframe_ns: int) -> dict[str, object]:
    daily = daily_returns(decisions, res.equity, capital)
    sd = float(np.std(daily, ddof=1)) if len(daily) > 1 else math.nan
    sr_day = float(np.mean(daily)) / sd if sd > 0 else math.nan
    peak = np.maximum.accumulate(res.equity)
    holding_h = (res.position_bars / res.entries) * timeframe_ns / HOUR_NS if res.entries else math.nan
    return {
        "final_equity": float(res.equity[-1]),
        "total_return": float(res.equity[-1] / capital - 1.0),
        "days": len(daily),
        "sr_daily": sr_day,  # period units (DSR inputs stay in period units, §8)
        "sr_annualised": sr_day * math.sqrt(365) if not math.isnan(sr_day) else math.nan,
        "max_drawdown": float(np.max(1.0 - res.equity / peak)),
        "costs": res.costs,
        "funding": res.funding,
        "trades": res.trades,
        "turnover": res.traded_notional / capital,
        "entries": res.entries,
        "avg_holding_hours": holding_h,
        "liquidations": res.liquidations,
        "stops": res.stops,
        "worst_case_total_return": float((res.equity[-1] - float(np.sum(res.gap_loss))) / capital - 1.0),
    }


def _blob(values: F64) -> bytes:
    return zlib.compress(np.asarray(values, dtype="<f8").tobytes())


def unblob(data: bytes) -> F64:
    return np.frombuffer(zlib.decompress(data), dtype="<f8").astype(np.float64)


def run_backtest(
    spec: StrategySpec,
    panel: Panel,
    catalog: Catalog,
    ledger: TrialLedger,
    config: RunConfig,
    *,
    stage: Stage = "smoke",
    fold: str | None = None,
    origin: TrialOrigin | None = None,
    tags: Mapping[str, object] | None = None,
) -> RunOutcome:
    """One trial per call. `tags` are stored with the trial metrics (e.g. the S1 -> S2 promotion kind)."""
    check_calibration(config)
    problem = funding_mode_problem(panel, config)
    if problem is not None:  # before anything is registered: a wrong setting is no trial
        raise ValueError(problem)
    h, run_config = experiment_config(spec, panel, catalog, config)
    frame = panel.frame
    key = ledger.register_experiment(h, spec.model_dump_json(), run_config)
    with ledger.evaluate(key, h, stage, fold=fold, origin=origin) as trial:
        out = _evaluate(spec, panel, frame, catalog, ledger, config, trial, run_config)
        if tags:
            trial.metrics.update(tags)
            out.metrics.update(tags)
        return out


def check_calibration(config: RunConfig) -> None:
    """The experiment key holds `cost.calibration`, the market uses `calibration_table`: they must name the same
    table, or both be absent (a table without its id would change costs under an uncalibrated key)."""
    table, wanted = config.calibration_table, config.cost.calibration
    if table is None and wanted:
        raise ValueError(f"cost calibration {wanted!r} is named but no calibration table was given")
    if table is not None and table.version_id != wanted:
        raise ValueError(f"calibration table {table.version_id} does not match the cost's calibration {wanted!r}")


def experiment_config(
    spec: StrategySpec, panel: Panel, catalog: Catalog, config: RunConfig
) -> tuple[str, dict[str, object]]:
    """(spec hash, configuration) that identify an experiment (design §10 experiment key)."""
    h = spec_hash(spec)
    lags, seals = policy_versions(catalog, spec_datasets(spec))
    frame = panel.frame
    decisions = sorted(set(frame["decision_ns"].to_list()))
    run_config: dict[str, object] = {
        "data_version": data_version(panel.files),
        "lag_versions": lags,
        "seal_epochs": seals,
        "engine": config.engine,
        "fidelity": config.fidelity,
        "cost": cost_config(config.cost),  # D4-1: an uncalibrated cost keeps its pre-calibration key
        "capital": config.capital,
        "seed": config.seed,
        "panel": {
            "timeframe_ns": panel.config.timeframe_ns,
            "decision_delay_ns": panel.config.decision_delay_ns,
            "latency_ns": panel.config.latency_ns,
        },
        "window": [decisions[0], decisions[-1]] if decisions else [],
        "symbols": sorted(set(frame["symbol"].to_list())),
        "evaluate_from_ns": panel.evaluate_from_ns,
    }
    if real_settlements(panel):  # ADR-080: settled by the minute's price; the synthetic markets keep their old key
        run_config["funding_rule"] = FUNDING_RULE
    if config.funding != "settle":  # the defect arm is another experiment; the default keeps every old key
        run_config["funding"] = config.funding
    if real_panel(panel):  # ADR-087: dead bars are not tradable and are closed; a rule-less panel keeps its key
        run_config["tradable_rule"] = TRADABLE_RULE
    # c3reg e2: a panel of rule v2 is another experiment than the same setting under v1 (its member flags differ);
    # v1 (c1 / c2) and rule-less (synthetic) panels keep the key they had
    if panel.universe not in (None, PIT_RULE_V1):
        names = {rule: name for name, rule in UNIVERSE_RULES.items()}
        if panel.universe not in names:
            raise ValueError(f"panel universe {panel.universe!r} is not a registered rule {sorted(names)}")
        run_config["universe"] = names[panel.universe]
    return h, run_config


# ADR-080 and its addendum: the price of the settlement's own minute, mark, else index, else last (1 = the
# exact-time mark join, F-027). Defined before any trial used 2, so the addendum keeps the number.
FUNDING_RULE = 2


def evaluation_rules(universe: str = "v1") -> str:
    """The backtest evaluation rule values a real panel's experiment key carries, as one sorted `name=value` string
    (c3fix1, ADR-080 addendum 2): the absence ledger's rule version, so a rule change reopens its entries. Add a
    rule here when the key gains one (`test_the_evaluation_rules_name_every_rule_value_of_a_real_panels_key`).
    `universe` (c3reg): the campaign's universe version; v1 adds nothing (the entries written so far keep their
    version), another version is named like the key's `universe`, so v1 and v2 entries never stand for each other."""
    if universe not in UNIVERSE_RULES:
        raise ValueError(f"universe {universe!r} is not one of {sorted(UNIVERSE_RULES)}")
    rules: dict[str, object] = {"funding_rule": FUNDING_RULE, "tradable_rule": TRADABLE_RULE}
    if universe != "v1":
        rules["universe"] = universe
    return ",".join(f"{k}={v}" for k, v in sorted(rules.items()))


# ADR-087: on a real panel a bar that traded nothing is not tradable and a position held there is closed at the
# carried price (1 = the rule before: every observed, complete bar trades)
TRADABLE_RULE = 2


def real_panel(panel: Panel) -> bool:
    """Whether the panel is real data for ADR-087 (addendum 1): it names a registered universe rule
    (`load_universe_panel`). The synthetic markets name none, so their results and keys stay what they were."""
    return panel.universe in UNIVERSE_RULES.values()


def real_settlements(panel: Panel) -> bool:
    """Whether the panel's settlements come from real data: `load_panel` names each one's price source
    (`settlement_prices`); the synthetic markets (`settlements`) have no source column. Not judged by whether a
    mark exists, so a panel whose price lake is missing keeps its key and is flagged (review finding)."""
    return panel.funding.height > 0 and "price_source" in panel.funding.columns


def _evaluate(
    spec: StrategySpec,
    panel: Panel,
    frame: pl.DataFrame,
    catalog: Catalog,
    ledger: TrialLedger,
    config: RunConfig,
    trial: TrialHandle,
    run_config: dict[str, object],
) -> RunOutcome:
    violations = check(spec)
    if violations:
        trial.reject("S0: " + "; ".join(violations))
        return RunOutcome(trial.trial_id, "rejected", trial.rejected_reason, {}, None)
    if spec.components:  # ADR-073: one trial, the ingredients simulated inside it
        return _evaluate_combination(spec, panel, ledger, config, trial, run_config)
    try:
        sim = simulate(spec, panel, config)
    except Refused as e:
        trial.reject(str(e))
        return RunOutcome(trial.trial_id, "rejected", trial.rejected_reason, {}, None)
    res, decisions, frame = sim.res, sim.decisions, sim.frame
    metrics = _metrics(spec, sim, config)
    # ADR-057 (T1-3): the residual against the equal-weight market of the universe (the engine's eligibility)
    eligible = "selected" if spec.universe.selector == "pit_top_liquidity" and "selected" in frame.columns else "member"
    market_frame = frame
    if spec.universe.selector == "fixed":
        market_frame = frame.filter(pl.col("symbol").is_in(list(spec.universe.symbols)))
    daily = daily_returns(decisions, res.equity, config.capital)
    resid, beta = residual_series(daily, benchmark_daily(market_frame, decisions, eligible))
    resid_sr = sr_of(resid)
    metrics["sr_residual_daily"] = math.nan if resid_sr is None else resid_sr
    metrics["beta"] = beta
    trial.metrics = metrics
    _record_run(ledger, trial.trial_id, config, run_config, res, decisions, resid)
    late = late_refusal(res, metrics)
    if late is not None:
        trial.reject(late)
    status: Literal["done", "rejected"] = "rejected" if trial.rejected_reason else "done"
    return RunOutcome(trial.trial_id, status, trial.rejected_reason, metrics, res)


class Refused(Exception):
    """A spec the engines cannot evaluate on this panel (the trial is closed as rejected with this reason)."""


@dataclass(frozen=True, slots=True)
class Simulation:
    """One spec through the engine on one panel, cut to the evaluated decisions (warm-up rows dropped)."""

    res: EngineResult
    decisions: np.ndarray
    targets: Targets
    frame: pl.DataFrame  # the panel rows of the spec's universe
    funding_known: bool
    funding_input: int = 0  # ADR-080: settlements inside the simulated intervals / the ones paid
    funding_applied: int = 0
    funding_real: bool = False  # the panel's settlements name their price source (real data, `real_settlements`)
    funding_sources: dict[str, int] = field(default_factory=dict[str, int])  # paid settlements by price source
    dead_bars: bool = False  # ADR-087: the real-panel tradable rule applied (`real_panel`)


def funding_mode_problem(panel: Panel, config: RunConfig) -> str | None:
    """Why `config.funding` cannot run on `panel`: an unknown mode, or the omission defect on real settlements (it is
    a harness arm's defect: a real-data run always pays what its panel holds)."""
    mode = cast(object, config.funding)  # boundary: a caller's literal
    if mode not in ("settle", "omit"):
        return f"funding must be 'settle' or 'omit', got {mode!r}"
    if mode == "omit" and real_settlements(panel):
        return "funding 'omit' is a harness defect: it never runs on real settlements"
    return None


def simulate(spec: StrategySpec, panel: Panel, config: RunConfig) -> Simulation:
    """Universe, compile, market and engine for one plain spec (S0 is the caller's). No trial, no ledger."""
    frame = panel.frame
    if TIMEFRAME_NS[spec.timeframe] != panel.config.timeframe_ns:
        raise Refused(
            f"timeframe: the spec is {spec.timeframe} but the panel bars are {panel.config.timeframe_ns // 10**9} s"
        )
    if uses_reference(spec) and REFERENCE_SYMBOL not in set(frame["symbol"].unique().to_list()):
        raise Refused(f"reference: the spec's regime gate reads {REFERENCE_SYMBOL}, which the panel does not hold")
    if spec.universe.selector == "pit_top_liquidity":
        frame = select_top_liquidity(frame, spec.universe.n)
    stateless = spec.exit.time_stop_bars is None and spec.exit.stop_loss_atr is None
    try:
        compiled = compile_spec(spec, frame)
        market, targets = prepare(
            spec,
            compiled,
            frame,
            panel.funding,
            fidelity=config.fidelity,
            config_latency_ns=panel.config.latency_ns,
            calibration=config.calibration_table,
            settle_funding=config.funding == "settle",
            dead_bars=real_panel(panel),
        )
        if config.engine == "vector":
            res = run_vector(
                market,
                targets,
                config.cost,
                capital=config.capital,
                fidelity=config.fidelity,
                n_universe=spec.universe.n,
                stateless=stateless,
                rebalance_bars=spec.execution.rebalance_bars,
                min_trade_weight=spec.execution.min_trade_weight,
            )
        else:
            res = run_event(
                market,
                targets,
                config.cost,
                capital=config.capital,
                fidelity=config.fidelity,
                n_universe=spec.universe.n,
                time_stop_bars=spec.exit.time_stop_bars,
                stop_loss_atr=spec.exit.stop_loss_atr,
                rebalance_bars=spec.execution.rebalance_bars,
                min_trade_weight=spec.execution.min_trade_weight,
            )
    except (FidelityUnavailable, EngineUnsupported) as e:
        raise Refused(str(e)) from e
    decisions = market.decisions
    if panel.evaluate_from_ns is not None:  # warm-up rows: features only, no orders, not in the metrics
        start = int(np.searchsorted(decisions, panel.evaluate_from_ns, side="left"))
        res = replace(res, equity=res.equity[start:], gap_loss=res.gap_loss[start:])
        decisions = decisions[start:]
        targets = Targets(targets.weight[start:], targets.desire[start:])
        if abs(float(res.equity[0]) - config.capital) > 1e-6:
            raise RuntimeError(f"equity moved during warm-up ({float(res.equity[0])} != {config.capital})")
    return Simulation(
        res,
        decisions,
        targets,
        frame,
        market.funding_known,
        funding_input=market.funding_input,
        funding_applied=market.funding_applied,
        funding_real=real_settlements(panel),
        funding_sources=market.funding_sources,
        dead_bars=real_panel(panel),
    )


def _metrics(spec: StrategySpec, sim: Simulation, config: RunConfig) -> dict[str, object]:
    metrics = summary(sim.decisions, sim.res, config.capital, TIMEFRAME_NS[spec.timeframe])
    metrics.update(exposure_metrics(sim.targets.weight))  # MAP-Elites descriptors (search.archive)
    metrics["probe"] = probe_vector(sim.targets.weight)
    flags: list[str] = []
    if config.fidelity == "L1" and spec.market == "usdm_futures" and not sim.funding_known:
        flags.append("funding_not_modelled: no funding data loaded (OPS-003/006)")
    if config.fidelity == "L0":
        flags.append("L0: close fills without costs, research upper bound only")
    if config.funding == "omit":  # no "not modelled" wording: that makes a missing-data cause (director.failures)
        flags.append("funding_omitted: research-side defect arm (settlements not paid)")
    if sim.dead_bars:  # ADR-087 decision 2; a panel outside the rule keeps the metrics it had
        metrics["forced_exits"] = sim.res.forced_exits
    metrics["funding_settlements_in"] = sim.funding_input
    metrics["funding_settlements_applied"] = sim.funding_applied
    dropped = sim.funding_input - sim.funding_applied
    if sim.funding_real:  # ADR-080 addendum: real data names the price source of every paid settlement
        for source in PRICE_SOURCES:
            metrics[f"funding_price_{source}"] = sim.funding_sources.get(source, 0)
    # ADR-080; worded without "not_modelled" (no missing_data cause). Dropped = no rate, or no mark, index or last
    # price in the settlement's minute; a real panel that paid none of its settlements says so (review finding)
    if sim.funding_real and dropped and not sim.funding_applied:
        flags.append(
            f"funding_dropped: all {dropped} settlements unpaid (no mark, index or last price in their minutes, "
            "or no rate): check the panel's price lake files"
        )
    elif sim.funding_real and dropped:
        flags.append(
            f"funding_dropped: {dropped} of {sim.funding_input} settlements had no mark, index or last price in "
            "their minute, or no rate"
        )
    flags += sim.res.notes
    metrics["flags"] = flags
    return metrics


def late_refusal(res: EngineResult, metrics: Mapping[str, object]) -> str | None:
    """Refusals known only after the run: an unmodelled liquidation, or a holding time that needs L2."""
    if res.liquidation_unmodelled:
        return "vector engine: a liquidation was possible; evaluate with the event engine"
    holding = metrics["avg_holding_hours"]
    if isinstance(holding, float) and holding < 1.0:
        return f"average holding {holding:.2f} h < 1 h needs L2 fidelity (aggTrades not collected)"
    return None


def _evaluate_combination(
    spec: StrategySpec,
    panel: Panel,
    ledger: TrialLedger,
    config: RunConfig,
    trial: TrialHandle,
    run_config: dict[str, object],
) -> RunOutcome:
    """ADR-073: every ingredient through the engine on this panel, their daily returns weighed by the
    combination's rule. One trial (this one); an ingredient that cannot be evaluated refuses the combination."""

    def refuse(why: str) -> RunOutcome:
        trial.reject(why)
        return RunOutcome(trial.trial_id, "rejected", trial.rejected_reason, {}, None)

    if spec.combiner is None:  # S0 refused it already; kept for the type checker
        return refuse("combination: needs a combiner")
    if TIMEFRAME_NS[spec.timeframe] != panel.config.timeframe_ns:
        return refuse(
            f"timeframe: the spec is {spec.timeframe} but the panel bars are {panel.config.timeframe_ns // 10**9} s"
        )
    parts: list[Part] = []
    flags: list[str] = [NOT_NETTED]
    decisions: np.ndarray | None = None
    for i, component in enumerate(spec.components):
        try:
            sim = simulate(component, panel, config)
        except Refused as e:
            return refuse(f"component {i}: {e}")
        metrics = _metrics(component, sim, config)
        late = late_refusal(sim.res, metrics)
        if late is not None:
            return refuse(f"component {i}: {late}")
        daily = daily_returns(sim.decisions, sim.res.equity, config.capital)
        worst = daily_returns(sim.decisions, sim.res.equity - np.cumsum(sim.res.gap_loss), config.capital)
        parts.append(Part(daily, worst, np.unique(sim.decisions // DAY_NS), metrics))
        own = metrics["flags"]
        flags += [f"component {i}: {f}" for f in (cast(list[object], own) if isinstance(own, list) else [])]
        decisions = sim.decisions if decisions is None else decisions
    if decisions is None or not same_days(parts):
        return refuse("combination: the ingredients cover different days on this panel")
    lookback = spec.combiner.lookback_days
    if lookback is not None:
        flags.append(NOT_CHARGED)
        if lookback >= len(parts[0].daily):
            # the rule would never leave equal weights: the same run as the equal-weight spec under another hash
            return refuse(
                f"combination: lookback {lookback} days is not shorter than the {len(parts[0].daily)} evaluated "
                "days, so the rule never applies (use equal weights)"
            )
    combined = combine_parts(parts, spec.combiner, config.capital)
    metrics = combined.metrics
    metrics["flags"] = flags
    for key in ("funding_settlements_in", "funding_settlements_applied"):  # ADR-080: every ingredient's settlements
        metrics[key] = sum(cast(int, p.metrics.get(key, 0)) for p in parts)
    for source in PRICE_SOURCES:  # ADR-080 addendum: the price sources too, on real data only
        key = f"funding_price_{source}"
        if any(key in p.metrics for p in parts):
            metrics[key] = sum(cast(int, p.metrics.get(key, 0)) for p in parts)
    if any("forced_exits" in p.metrics for p in parts):  # ADR-087 decision 2: real panels only, every ingredient's
        metrics["forced_exits"] = sum(cast(int, p.metrics.get("forced_exits", 0)) for p in parts)
    frame = select_top_liquidity(panel.frame, spec.universe.n)
    eligible = "selected" if "selected" in frame.columns else "member"
    resid, beta = residual_series(combined.daily, benchmark_daily(frame, decisions, eligible))
    resid_sr = sr_of(resid)
    metrics["sr_residual_daily"] = math.nan if resid_sr is None else resid_sr
    metrics["beta"] = beta
    trial.metrics = metrics
    _record_daily(
        ledger, trial.trial_id, config, run_config, combined.daily, combined.worst, resid, decisions[0], decisions[-1]
    )
    equity: F64 = np.asarray(config.capital * np.cumprod(1.0 + combined.daily), dtype=np.float64)
    res = EngineResult(equity=equity, notes=list(flags))  # one value per day: the combination has no bar path
    return RunOutcome(trial.trial_id, "done", None, metrics, res)


def _record_run(
    ledger: TrialLedger,
    trial_id: int,
    config: RunConfig,
    run_config: dict[str, object],
    res: EngineResult,
    decisions: np.ndarray,
    resid: F64,
) -> None:
    daily = daily_returns(decisions, res.equity, config.capital)
    worst_equity = res.equity - np.cumsum(res.gap_loss)
    worst = daily_returns(decisions, worst_equity, config.capital)
    _record_daily(ledger, trial_id, config, run_config, daily, worst, resid, decisions[0], decisions[-1])


def _record_daily(
    ledger: TrialLedger,
    trial_id: int,
    config: RunConfig,
    run_config: dict[str, object],
    daily: F64,
    worst: F64,
    resid: F64,
    first_ns: int,
    last_ns: int,
) -> None:
    lo, hi = int(first_ns), int(last_ns)
    ledger.store.conn.execute(
        "insert into backtest_run(trial_id, engine, fidelity, data_version, lag_versions_json, seal_epochs_json, "
        "cost_json, window_from_ns, window_to_ns, pnl_daily, worst_case_pnl_daily, resid_daily, created_ns) "
        "values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            trial_id,
            config.engine,
            config.fidelity,
            str(run_config["data_version"]),
            json.dumps(run_config["lag_versions"], sort_keys=True),
            json.dumps(run_config["seal_epochs"], sort_keys=True),
            json.dumps(run_config["cost"], sort_keys=True),
            int(lo),
            int(hi),
            _blob(daily),
            _blob(worst),
            _blob(resid),
            time.time_ns(),
        ),
    )


def utc(ns: int) -> str:
    return datetime.fromtimestamp(ns / 1e9, UTC).strftime("%Y-%m-%d %H:%MZ")
