"""srcloop2 steps 5 and 6 (ADR-094 addendum 1): the harness plants the market shape under another column's name and
another frame (transform, direction) with source 5's defaults leaving every market of before as it was, and
`source_recovery` measures a card with source 5's own judgments."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import numpy as np
import polars as pl
import pytest
from search_fixtures import T0, D, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.search.source_cards import CardList, load, parse
from quant_research.strategy.compile import compile_spec
from quant_research.strategy.spec import StrategySpec
from quant_research.strategy.templates import build
from quant_research.validator import source5_recovery as s5
from quant_research.validator import source_recovery as sr
from quant_research.validator.funnel_power import CARD_SEEDS, REGISTERED_SEEDS, trial_seed_problem
from quant_research.validator.null_pipeline import (
    DEFAULT_MARKET_COLUMN,
    DEFAULT_MARKET_FRAME,
    PLANT_WARMUP,
    MarketFrame,
    Plant,
    PlantInputs,
    SyntheticSpec,
    calibrate_plant,
    null_plant_inputs,
    null_stable_supply,
    plant_oracle_pnl,
    plant_tilts,
    plant_zero,
    synthetic_panel,
    synthetic_returns,
)

REPO = Path(__file__).resolve().parents[2]
CARDS = load(REPO / "docs" / "source-cards" / "2026-12-30-cards-r1.json")
EMPTY = np.zeros((0, 0))
NAMES = [f"G{k}USDT" for k in range(4)]


def _null(symbols: int = 12, bars: int = 300, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    market = rng.normal(0.0, 0.02, bars)
    betas = np.linspace(0.3, 2.0, symbols)
    return market[:, None] * betas + rng.normal(0.0, 0.01, (bars, symbols))


def _tilt(rets: np.ndarray, series: np.ndarray, frame: MarketFrame | None = None) -> np.ndarray:
    inputs = PlantInputs(EMPTY, EMPTY, series) if frame is None else PlantInputs(EMPTY, EMPTY, series, frame)
    return plant_tilts(["stable_beta"], rets, inputs=inputs)["stable_beta"]


# ---- the frame of the planted shape


def test_the_default_frame_is_source_fives_and_gives_the_tilt_of_before() -> None:
    assert DEFAULT_MARKET_FRAME == ("delta", 1) and DEFAULT_MARKET_COLUMN == "stable_usd"
    rets, series = _null(), null_stable_supply(301, seed=5, timeframe_ns=D)
    assert np.array_equal(_tilt(rets, series), _tilt(rets, series, ("delta", 1)))
    assert PlantInputs(EMPTY, EMPTY, series).frame == DEFAULT_MARKET_FRAME
    assert SyntheticSpec().market_frame == DEFAULT_MARKET_FRAME and SyntheticSpec().market_column == "stable_usd"


def test_direction_minus_one_is_the_mirror_of_the_same_tilt() -> None:
    rets, series = _null(), null_stable_supply(301, seed=5, timeframe_ns=D)
    up, down = _tilt(rets, series, ("delta", 1)), _tilt(rets, series, ("delta", -1))
    assert np.abs(up).sum() > 0 and np.allclose(down, -up, atol=1e-12)


def test_the_level_transform_reads_the_series_mean_and_stays_causal() -> None:
    """A series whose 7-row mean stands above the mean of its last 55 such means favours the highest betas (+1)."""
    rng = np.random.default_rng(2)
    market = rng.normal(0.0, 0.02, 200)
    rets = market[:, None] * np.array([0.5, 1.0, 2.0]) + rng.normal(0.0, 1e-4, (200, 3))
    rising = 100.0 + np.arange(201, dtype=np.float64)  # every level above its own past
    warm = PLANT_WARMUP["stable_beta"]
    high = _tilt(rets, rising, ("level", 1))
    assert not high[:warm].any() and np.all(high[warm + 5 :, 2] == 0.5) and np.all(high[warm + 5 :, 0] == -0.5)
    assert np.allclose(_tilt(rets, rising, ("level", -1)), -high, atol=1e-12)
    # a straight line has a constant change: the delta transform names no side where the level transform does
    assert not _tilt(rets, rising, ("delta", 1))[warm + 5 :].any()
    k = 150
    moved = rising.copy()
    moved[k:] -= np.arange(1, moved.shape[0] - k + 1, dtype=np.float64) * 30.0
    after = _tilt(rets, moved, ("level", 1))
    assert np.array_equal(after[: k + 1], high[: k + 1]) and not np.array_equal(after[k + 1 :], high[k + 1 :])


def test_the_draws_and_fits_carry_the_frame() -> None:
    drawn = null_plant_inputs(4, 80, seed=3, timeframe_ns=D, prefix_stable=True, market_frame=("level", -1))
    assert drawn.frame == ("level", -1)
    assert null_plant_inputs(4, 80, seed=3, timeframe_ns=D, prefix_stable=True).frame == DEFAULT_MARKET_FRAME
    closes = 100.0 * np.exp(np.cumsum(_null(6, 400, seed=7), axis=0))
    common: dict[str, Any] = {
        "days": 200,
        "seed": 11,
        "block_len": 5,
        "null": "neutral",
        "prefix_stable": True,
        "timeframe_ns": D,
    }
    plain = calibrate_plant("stable_beta", 2.0, closes, draws=3, iters=6, **common)
    same = calibrate_plant("stable_beta", 2.0, closes, draws=3, iters=6, market_frame=("delta", 1), **common)
    level = calibrate_plant("stable_beta", 2.0, closes, draws=3, iters=6, market_frame=("level", -1), **common)
    assert plain == same and level > 0 and level != plain
    z_plain = plant_zero("stable_beta", closes, draws=4, **common)
    z_level = plant_zero("stable_beta", closes, draws=4, market_frame=("level", -1), **common)
    assert z_plain.mean != z_level.mean


# ---- the synthetic panel


def _base(days: int = 150) -> Panel:
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + (days - 2) * D, cfg), NAMES, walk_klines(NAMES, days, seed=4), cfg)
    return Panel(frame, settlements(None, None), [("lake/src.parquet", 1)], cfg)


def test_the_panel_shows_the_series_under_the_cards_column_and_tags_the_market() -> None:
    base = _base()
    old = synthetic_panel(base, SyntheticSpec(null="neutral", market_inputs=True, prefix_stable=True), seed=3)
    new = synthetic_panel(
        base,
        SyntheticSpec(null="neutral", market_inputs=True, prefix_stable=True, market_column="fng"),
        seed=3,
    )
    assert "stable_usd" in old.frame.columns and "fng" not in old.frame.columns
    assert "fng" in new.frame.columns and "stable_usd" not in new.frame.columns
    assert new.frame["fng"].to_list() == old.frame["stable_usd"].to_list()
    assert new.frame.drop("fng").equals(old.frame.drop("stable_usd"))  # the same market otherwise
    old_tag, new_tag = old.files[0][0], new.files[0][0]
    assert ":mc[" not in old_tag and ":mf[" not in old_tag and new_tag == old_tag + ":mc[fng]"


def test_a_planted_market_of_another_frame_is_another_market_with_its_own_tag() -> None:
    base = _base()
    plants = (Plant("stable_beta", 0.01),)
    spec = SyntheticSpec(null="neutral", market_inputs=True, prefix_stable=True, plants=plants)
    plain = synthetic_panel(base, spec, seed=3)
    level = synthetic_panel(base, replace(spec, market_frame=("level", -1)), seed=3)
    assert plain.frame["close"].to_list() != level.frame["close"].to_list()
    assert level.files[0][0] == plain.files[0][0] + ":mf[level,-1]"
    assert level.frame["stable_usd"].to_list() == plain.frame["stable_usd"].to_list()  # the series itself is the same


# ---- the card spec


def test_a_draft_spec_reads_the_card_and_the_family_it_names() -> None:
    fng, dfund, onchain = (sr.draft_spec(CARDS, c) for c in ("fng", "dfund", "onchain"))
    assert (fng.family, fng.column, fng.frame, fng.seeds) == ("fng_beta", "fng", ("delta", 1), (101, 102))
    assert (dfund.family, dfund.column, dfund.frame) == ("dfund_beta", "deribit_funding_btc", ("level", -1))
    assert (onchain.family, onchain.column, onchain.frame) == ("onchain_beta", "cm_addr_btc", ("delta", 1))
    assert fng.arm == s5.SPEC.arm if s5.SPEC is not None else False  # the rule in force, as source 5's
    assert sr.seeds_of(dfund) == {"signal": 103, "neutral": 103, "bootstrap": 104}


@pytest.mark.parametrize(("card", "why"), [("dvol", "is blocked"), ("um_flow", "is blocked"), ("nope", "no card")])
def test_a_card_that_cannot_be_measured_is_refused(card: str, why: str) -> None:
    with pytest.raises(sr.CardSpecError, match=why):
        sr.draft_spec(CARDS, card)


def test_a_card_that_disagrees_with_the_code_is_refused() -> None:
    body = json.loads((REPO / "docs" / "source-cards" / "2026-12-30-cards-r1.json").read_text(encoding="utf-8"))
    body["cards"][1]["direction"] = 1  # the code says -1
    wrong: CardList = parse(json.dumps(body))
    with pytest.raises(sr.CardSpecError, match="disagrees"):
        sr.draft_spec(wrong, "dfund")


DIGESTS = {
    "fng": "0aa4241a24d57463cf6fe1f3043e36bc1aef2feba5e24968dba6772ebcac76ec",
    "dfund": "96ee771bed7e8c1c4baabc9fa0a233052a85a2dd9ed6c2d2ad9249fcfa60bb95",
    "onchain": "a26d0f61da4c0dfeadf7180274af2679f3ff8fea354156e73f2b46225e166a91",
}


def test_the_fixed_specs_are_what_the_card_list_gives_and_their_digests_are_pinned() -> None:
    """srcloop2b: nothing is chosen at the fixing; a card or family edit that moves a spec fails here."""
    assert list(sr.SPECS) == ["fng", "dfund", "onchain"]
    for card, spec in sr.SPECS.items():
        assert spec is not None and spec == sr.draft_spec(CARDS, card)
        assert sr.digest(spec) == DIGESTS[card] and sr.registration_problems(card) == []
    assert [s.seeds for s in sr.SPECS.values() if s is not None] == [(101, 102), (103, 104), (105, 106)]
    assert len(set(DIGESTS.values())) == 3 and s5.digest(s5.SPEC) not in DIGESTS.values() if s5.SPEC else False


def test_the_card_seeds_are_closed_to_trials_and_other_cards_have_no_measurement() -> None:
    assert "no measurement" in sr.registration_problems("dvol")[0]
    assert frozenset(range(101, 113)) == CARD_SEEDS <= REGISTERED_SEEDS
    assert all(trial_seed_problem(s, trial=True) for s in CARD_SEEDS) and trial_seed_problem(9, trial=True) is None
    assert not REGISTERED_SEEDS & set(range(93, 101))  # the ADR-084 failure path's seeds are not taken


def test_the_settings_are_source_fives_with_the_cards_own_parts_and_leave_its_digest_alone() -> None:
    assert s5.SPEC is not None
    before = s5.digest(s5.SPEC)
    specs = [sr.draft_spec(CARDS, c) for c in ("fng", "dfund", "onchain")]
    digests = [sr.digest(s) for s in specs]
    assert len({*digests, before}) == 4 and s5.digest(s5.SPEC) == before
    mine, theirs = sr.settings(specs[1]), s5.settings(s5.SPEC)
    assert set(mine) == set(theirs) | {"card"}
    same = ("arm", "stage1", "conditions", "nulls", "judged", "judgment", "validator_rule")
    assert all(mine[k] == theirs[k] for k in same)
    assert mine["family"] == "dfund_beta" and mine["cell"] == "dfund_beta@1d|top100|w2"
    assert mine["seeds"] == {"bootstrap": 104, "neutral": 103, "signal": 103}
    planting = mine["planting"]
    assert isinstance(planting, dict)
    assert (planting["column"], planting["transform"], planting["direction"]) == ("deribit_funding_btc", "level", -1)
    assert sr.state_dir("fng") == "source-fng" and sr.trial_dir("fng") == "source-trial-fng"


def test_the_oracle_of_source_fives_frame_is_source_fives_oracle() -> None:
    closes = 100.0 * np.exp(np.cumsum(_null(8, 260, seed=9), axis=0))
    series = null_stable_supply(closes.shape[0], seed=4, timeframe_ns=D)
    mine = sr.oracle_tail(closes, series, 120, DEFAULT_MARKET_FRAME)
    assert np.array_equal(mine, s5.stable_oracle_tail(closes, series, 120)) and mine.shape[0] == 120
    other = sr.oracle_tail(closes, series, 120, ("level", -1))
    assert other.shape == mine.shape and not np.array_equal(other, mine)
    with pytest.raises(ValueError, match="the series has shape"):
        sr.oracle_tail(closes, series[:-1], 120, DEFAULT_MARKET_FRAME)


def test_a_planted_frame_pays_its_own_oracle_and_not_the_mirror() -> None:
    rets = _null(12, 400, seed=3)
    series = null_stable_supply(401, seed=6, timeframe_ns=D)
    frame: MarketFrame = ("level", -1)
    tilt = _tilt(rets, series, frame)
    planted = rets + 0.01 * 2.0 * tilt
    own = plant_oracle_pnl("stable_beta", planted, inputs=PlantInputs(EMPTY, EMPTY, series, frame))
    mirror = plant_oracle_pnl("stable_beta", planted, inputs=PlantInputs(EMPTY, EMPTY, series, ("level", 1)))
    assert own.mean() > 0 > mirror.mean()


def test_the_judgment_is_source_fives_on_the_cards_digest() -> None:
    spec = sr.draft_spec(CARDS, "fng")
    rows = [{"key": s5.signal_key("z4", 0), "trial": True, "settings_digest": sr.digest(spec)}]
    assert any("trial" in p for p in sr.report_problems(rows, spec, sr.digest(spec)))
    with pytest.raises(ValueError, match="cannot be judged"):
        sr.judgment(rows, spec, sr.digest(spec))


# ---- review (srcloop2): the family finds the frame the harness plants, and a wrong frame is refused


def _spread(family: str, params: dict[str, float], panel: Panel) -> float:
    """Mean next-bar return of the family's longs minus its shorts on a synthetic daily panel (no costs)."""
    body = build(family, params, n=12).model_dump(mode="json")
    body["timeframe"] = "1d"
    out = compile_spec(StrategySpec.model_validate(body), panel.frame).frame
    out = out.join(panel.frame.select("symbol", "decision_ns", "close"), on=["symbol", "decision_ns"])
    out = out.sort("symbol", "decision_ns").with_columns(
        (pl.col("close").shift(-1).over("symbol") / pl.col("close") - 1.0).alias("fwd")
    )
    longs = out.filter(pl.col("long") & pl.col("fwd").is_not_null())["fwd"]
    shorts = out.filter(pl.col("short") & pl.col("fwd").is_not_null())["fwd"]
    assert longs.len() > 200 and shorts.len() > 200  # the family trades: not a vacuous spread
    return float(cast(float, longs.mean())) - float(cast(float, shorts.mean()))


def test_the_family_of_a_card_earns_on_the_frame_the_harness_plants_and_loses_on_its_mirror() -> None:
    names = [f"H{k:02d}USDT" for k in range(12)]
    cfg = PanelConfig(D)
    frame = assemble(decision_grid(T0, T0 + 58 * D, cfg), names, walk_klines(names, 60, seed=4), cfg)
    base = Panel(frame, settlements(None, None), [("lake/src-family.parquet", 1)], cfg)
    params = {"level": 7.0, "z_window": 55.0, "beta_window": 60.0, "quantile": 0.8}
    spec = SyntheticSpec(
        null="neutral",
        hours=501,
        prefix_stable=True,
        market_inputs=True,
        market_column="deribit_funding_btc",
        plants=(Plant("stable_beta", 0.01),),
    )
    planted = synthetic_panel(base, replace(spec, market_frame=("level", -1)), seed=5)
    mirror = synthetic_panel(base, replace(spec, market_frame=("level", 1)), seed=5)
    bare = synthetic_panel(base, replace(spec, plants=()), seed=5)
    own, against, none = (_spread("dfund_beta", params, p) for p in (planted, mirror, bare))
    assert own > 0.002 and against < -0.002 and abs(none) < 0.002  # the tilt adds +-0.01 x up to 0.5 a bar


@pytest.mark.parametrize("frame", [("mean", 1), ("delta", 0), ("level", 2)])
def test_a_frame_that_is_no_frame_is_refused(frame: tuple[str, int]) -> None:
    with pytest.raises(ValueError, match="market_frame"):
        SyntheticSpec(market_frame=cast(MarketFrame, frame))
    with pytest.raises(ValueError, match="market_frame"):
        _tilt(_null(), null_stable_supply(301, seed=5, timeframe_ns=D), cast(MarketFrame, frame))


def test_a_spec_refuses_an_empty_market_column() -> None:
    with pytest.raises(ValueError, match="market_column"):
        SyntheticSpec(market_column="")


def test_inputs_of_another_frame_than_the_specs_are_refused() -> None:
    closes = 100.0 * np.exp(np.cumsum(_null(6, 200, seed=7), axis=0))
    spec = SyntheticSpec(
        null="neutral",
        block_len=5,
        hours=151,
        prefix_stable=True,
        plants=(Plant("stable_beta", 0.01),),
        market_frame=("level", -1),
    )
    series = null_stable_supply(151, seed=1, timeframe_ns=D)
    right = PlantInputs(EMPTY, EMPTY, series, ("level", -1))
    assert synthetic_returns(closes, spec, np.random.default_rng(1), inputs=right).shape == (150, 6)
    with pytest.raises(ValueError, match="frame"):
        synthetic_returns(closes, spec, np.random.default_rng(1), inputs=PlantInputs(EMPTY, EMPTY, series))


def test_the_level_gate_is_the_seven_row_mean_against_its_last_fifty_five() -> None:
    """Re-review (srcloop2b): the window lengths are pinned by a reference written without the tilt's code."""
    rng = np.random.default_rng(11)
    market = rng.normal(0.0, 0.02, 260)
    rets = market[:, None] * np.array([0.5, 1.0, 2.0]) + rng.normal(0.0, 1e-4, (260, 3))
    series = 50.0 + np.cumsum(rng.normal(0.0, 1.0, 261))  # a walk: its level changes side many times
    tilt = _tilt(rets, series, ("level", 1))
    means = {j: float(series[j - 6 : j + 1].mean()) for j in range(6, 260)}  # the 7 rows ending at row j
    want = np.zeros(260)
    for k in range(62, 260):  # 55 complete means before row k
        past = [means[j] for j in range(k - 55, k)]
        want[k] = np.sign(means[k - 1] - sum(past) / 55)
    got = np.sign(tilt[:, 2])  # the highest beta is long exactly where the gate is +1
    assert np.array_equal(got[62:], want[62:]) and not got[:62].any()
    assert np.count_nonzero(np.diff(want[62:])) >= 8  # the gate does change side: not a constant series
    # a window one row off, either of them, disagrees somewhere
    for width, back in ((6, 55), (8, 55), (7, 54), (7, 56)):
        other = np.zeros(260)
        for k in range(62, 260):
            m = [float(series[j - width + 1 : j + 1].mean()) for j in range(k - back, k)]
            other[k] = np.sign(m[-1] - sum(m) / back)
        assert not np.array_equal(other[62:], want[62:])
