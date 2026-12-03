"""Counterfactual replay of one measurement batch (self-review; diagnosis B 2026-11-27 as a tool).

    uv run python tools/brain_replay.py --setup C:/dev/qr-data/run/funnel-power-2.setup.json \
        --base C:/dev/audit-tmp/oracle-check/base_close.parquet --alpha slow_reversion --z 6 --rep 0 \
        --family mean_reversion --space-version 4 --n-rule cell --seed 57 [--sample 20] --out replay.json

Re-runs the batch exactly as tools/measure_funnel_power.py does (same seed, strength, start N), on a TEMPORARY
catalog and research.db, then re-evaluates the S1 pool on both confirmation splits with the event engine
(stage 'reference'). Writes one JSON file. Never touches research.db, the run folder's state files or holdout data.
Heavy: about 1-3 min per batch on a laptop. Do not run it while a measurement or campaign is running.
Only for COMPLETED measurements: it reproduces markets of the given seed.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
import zlib
from collections.abc import Mapping
from pathlib import Path
from typing import cast

DAY_NS = 86_400 * 10**9
WARMUP_DAYS = 90
SHAPES = {"w2": (330, 149), "w1": (700, 305)}
BLOCK_DAYS = 5


def seed_of(*parts: object) -> int:
    return zlib.crc32("|".join(str(p) for p in parts).encode("utf-8")) % (2**31)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--setup", required=True)
    ap.add_argument("--base", required=True, help="parquet with symbol, decision_ns, close (the measurement's base)")
    ap.add_argument("--alpha", required=True)
    ap.add_argument("--z", type=float, required=True)
    ap.add_argument("--rep", type=int, required=True)
    ap.add_argument("--family", required=True)
    ap.add_argument("--space-version", type=int, required=True)
    ap.add_argument("--n-rule", choices=("raw", "cell"), required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--sample", type=int, default=None)
    ap.add_argument("--min-exposure", type=float, default=0.05)
    ap.add_argument(
        "--bar", type=float, default=None, help="pooled bar; default: the batch's own (0 if it stopped early)"
    )
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    import numpy as np
    import polars as pl

    from quant_research.backtest.panel import Panel, PanelConfig, slice_panel
    from quant_research.backtest.run import RunConfig, run_backtest, unblob
    from quant_research.brain.replay import PoolCandidate, replay
    from quant_research.catalog.bootstrap import bootstrap
    from quant_research.catalog.store import Catalog
    from quant_research.research.ledger import TrialLedger
    from quant_research.research.store import ResearchStore
    from quant_research.search.bandit import BanditPrior, FamilyBandit
    from quant_research.search.campaign import CampaignState, Cell
    from quant_research.search.campaign_runner import CampaignConfig, run_campaign
    from quant_research.search.pipeline import point_from_json
    from quant_research.strategy.space import build_point, space_of
    from quant_research.validator.null_pipeline import SyntheticSpec, parse_alpha, synthetic_panel

    setup = cast(dict[str, object], json.loads(Path(a.setup).read_text(encoding="utf-8")))
    frame = pl.read_parquet(a.base)
    empty = pl.DataFrame(schema={"symbol": pl.String, "event_ns": pl.Int64, "rate": pl.Float64, "mark": pl.Float64})
    base = Panel(frame, empty, [], PanelConfig(DAY_NS))
    strengths = cast(Mapping[str, float], setup.get("strengths", {}))
    strength = 0.0 if a.alpha == "none" else float(strengths[f"{a.alpha}:{a.z:g}"])
    start_n = {str(k): int(v) for k, v in cast(Mapping[str, int], setup["start_n"]).items()}
    start_pairs = frozenset(str(x) for x in cast(list[str], setup.get("start_pairs", [])))
    seed = seed_of(a.seed, a.alpha, a.z, a.rep)
    warm = WARMUP_DAYS * DAY_NS

    def spec_of(days: int) -> SyntheticSpec:
        return SyntheticSpec(alpha=parse_alpha(a.alpha), strength=strength, block_len=BLOCK_DAYS, hours=days + 1)

    def market(panel: Panel, sel_days: int) -> tuple[Panel, Panel]:
        grid = sorted(set(panel.frame["decision_ns"].to_list()))
        t0 = int(grid[0]) + warm
        s1 = t0 + sel_days * DAY_NS
        return slice_panel(panel, t0, s1 - DAY_NS, warmup_ns=warm), slice_panel(
            panel, s1, int(grid[-1]) - DAY_NS, warmup_ns=warm
        )

    markets: dict[str, tuple[Panel, Panel]] = {}
    for i, (w, (sel, conf)) in enumerate(SHAPES.items()):
        full = synthetic_panel(base, spec_of(WARMUP_DAYS + sel + conf), seed=seed + i, inputs=True)
        markets[w] = market(full, sel)
        del full

    config = CampaignConfig(
        seed=a.seed, s1_count=60, top_k=5, promote_rate=0.05, s3_top=1, s3_random_rate=0.0,
        space_version=a.space_version, n_rule=a.n_rule, max_batches=1,
    )  # fmt: skip
    work = Path(tempfile.mkdtemp(prefix="brain-replay-"))
    cat = Catalog.open(work / "c.db")
    bootstrap(cat)
    store = ResearchStore.open(work / "r.db")
    try:
        ledger = TrialLedger(store, env_id="ENV-2026.11.09", code_sha="brain-replay")
        cell = Cell(a.family, "1d", 100, "w2")
        state = CampaignState.new(f"replay-{a.alpha}-{a.z:g}-{a.rep}-{a.family}", [cell], max_pulls=1)
        run_campaign(
            state,
            FamilyBandit(tuple(c.key for c in state.all_cells()), BanditPrior(min_pulls=0.0)),
            ledger=ledger, catalog=cat, panels=lambda c: markets[c.window], config=config,
            gate=lambda: (True, ""), stop=lambda: False, persist=lambda _s, _b: None,
            prior_s3=start_n, prior_pairs=start_pairs,
        )  # fmt: skip
        h = state.history[0]
        summary = cast(Mapping[str, object], h["summary"])
        rows = store.conn.execute("select stage, fold, metrics_json from trial order by trial_id").fetchall()
        pool: dict[str, PoolCandidate] = {}
        chosen: set[str] = set()
        s2: set[str] = set()
        for stage, fold, mj in rows:
            m: dict[str, object] = cast(dict[str, object], json.loads(mj)) if mj else {}
            if "point" not in m:
                continue
            k = json.dumps(m["point"], sort_keys=True)
            if stage == "S1":
                sc = m.get("score")
                pool.setdefault(k, PoolCandidate(k, float(sc) if isinstance(sc, int | float) else None, False, False))
            elif stage == "S2":
                s2.add(k)
            elif stage == "S3" and fold and not str(fold).endswith(":x"):
                chosen.add(k)
        cands = [PoolCandidate(c.key, c.s1_score, c.key in chosen, c.key in s2) for c in pool.values()]
        cfg = RunConfig(engine="event", seed=seed)

        def pnl(tid: int) -> np.ndarray:
            r = store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (tid,)).fetchone()
            return unblob(bytes(r[0])) if r and r[0] is not None else np.zeros(0)

        counter = {"j": 0}

        def evaluate(key: str) -> dict[str, float | None]:
            pt = point_from_json(json.loads(key))
            spec = build_point(space_of(pt.family), pt)
            res: dict[str, float | None] = {}
            vecs: dict[str, np.ndarray] = {}
            counter["j"] += 1
            for name, panel in (
                ("selection", markets["w2"][0]),
                ("own", markets["w2"][1]),
                ("cross", markets["w1"][1]),
            ):
                o = run_backtest(
                    spec,
                    panel,
                    cat,
                    ledger,
                    cfg,
                    stage="reference",
                    fold=f"replay:{counter['j']}:{name}",
                    tags={"replay": 1},
                )
                met = cast(Mapping[str, object], o.metrics or {})
                sr = met.get("sr_daily") if o.status == "done" else None
                res[f"{name}_sr"] = float(sr) if isinstance(sr, int | float) else None
                if name == "selection":
                    ge = met.get("gross_exposure")
                    res["selection_exposure"] = float(ge) if isinstance(ge, int | float) else None
                vecs[name] = pnl(o.trial_id) if o.status == "done" else np.zeros(0)
            joined = np.concatenate([vecs["own"], vecs["cross"]])
            sd = float(np.std(joined, ddof=1)) if len(joined) > 1 else 0.0
            res["pooled_sr"] = float(np.mean(joined)) / sd if sd > 0 else None
            return res

        bar = a.bar if a.bar is not None else float(cast(float, summary.get("pooled_threshold") or 0.0))
        result = replay(cands, evaluate, sample=a.sample, seed=a.seed, bar=bar, min_exposure=a.min_exposure)
        out = {"key": [a.alpha, a.z, a.rep, a.family], "cause": h["cause"], "bar": bar, "result": result.__repr__()}
        out["result_fields"] = {f: getattr(result, f) for f in result.__dataclass_fields__}
        Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
        print(json.dumps(out["result_fields"]))
    finally:
        store.close()
        cat.close()
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
