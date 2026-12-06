"""T1 design §F.2 (M1 harness): the synthetic market's length-independent mode and its premises.

- `prefix_stable`: a longer market starts with the shorter one (M1b: confirmation x2 shares the x1 market's first
  part); off by default, and the default output is pinned so the ADR-056..062 measurements stay reproducible.
- The resampling draws whole rows (all symbols on the same day), so the base's common market factor is kept: the
  residual SR of M1c has a market to remove (user memo 1 of task t1impl)."""

from __future__ import annotations

import hashlib
from typing import cast

import numpy as np
import pytest

from quant_research.validator.null_pipeline import (
    STRENGTH_ZERO_LIMIT,
    STRENGTH_ZERO_Q,
    WINSOR,
    Alpha,
    NullKind,
    SyntheticSpec,
    bootstrap_blocks,
    clip_and_centre,
    null_inputs,
    parse_null,
    planted_z,
    realizable_z,
    strength_zero,
    strength_zero_valid,
    synthetic_returns,
)

H = 3_600 * 10**9


def _closes() -> np.ndarray:
    rng = np.random.default_rng(123)
    market = rng.normal(0.0, 0.02, 60)
    own = rng.normal(0.0, 0.01, (60, 4))
    rets = market[:, None] * np.array([1.0, 1.2, 0.8, 1.5]) + own
    return 100.0 * np.exp(np.cumsum(rets, axis=0))


def _digest(arr: np.ndarray) -> str:
    """Rounded to 1e-9 before hashing: exp / log1p differ in the last bits between platforms (Windows vs the
    Linux CI), and the pin is about which draws the market is made of, not about libm."""
    rounded = np.round(np.asarray(arr, dtype=np.float64), 9) + 0.0  # + 0.0: -0.0 and 0.0 hash alike
    return hashlib.sha256(np.ascontiguousarray(rounded, dtype="<f8").tobytes()).hexdigest()[:16]


# recorded with the code before the prefix_stable mode was added (2026-12-04; rounded, see _digest)
DEFAULT_DIGESTS = {
    "bootstrap:none": "aba71ad56ef7500f",
    "bootstrap:random": "d333aee51c1c0475",
    "bootstrap:cross": "96143c4ab4d7cea6",
    "bootstrap:slow_reversion": "0a157843d40866c2",
    "signflip:none": "305bf1ad36bacbaa",
    "signflip:random": "a653e4aee7f4d46a",
    "signflip:cross": "1457b91c76aa2a10",
    "signflip:slow_reversion": "8a3e775e3e4890b2",
    "permute:none": "7521f4dadeb0fc63",
    "permute:random": "a5106b7a99b16ab6",
    "permute:cross": "0d87f7e22985984c",
    "permute:slow_reversion": "d0e2b3da8db638ec",
}
STRENGTHS = {"none": 0.0, "random": 0.001, "cross": 0.002, "slow_reversion": 0.1}


@pytest.mark.parametrize("key", sorted(DEFAULT_DIGESTS))
def test_the_default_market_of_a_seed_is_unchanged(key: str) -> None:
    null, alpha = key.split(":")
    spec = SyntheticSpec(
        alpha=cast(Alpha, alpha), strength=STRENGTHS[alpha], block_len=5, null=cast(NullKind, null), hours=40
    )
    assert _digest(synthetic_returns(_closes(), spec, np.random.default_rng(7))) == DEFAULT_DIGESTS[key]


V2_NULLS = ("neutral", "block1", "blocksign")
# recorded when the harness v2 modes were added (2026-12-06, t1impl2 step 1; rounded, see _digest): the default
# (not prefix_stable) draw order that `strength_zero` and `calibrate_strength` use, so M4-0 stays reproducible
V2_DIGESTS = {
    "neutral:cross": "e86a4093fea41249",
    "neutral:none": "d911aa9ea9d74e83",
    "neutral:random": "a7b3e4976aeff4cc",
    "neutral:slow_reversion": "89d09ded57f12d1f",
    "block1:cross": "d0d20d117e855e8e",
    "block1:none": "1257f1c46b81f14c",
    "block1:random": "6b32ecc982beabd4",
    "block1:slow_reversion": "99b0d7e887e48e96",
    "blocksign:cross": "77f3e77facbdfa9f",
    "blocksign:none": "32fae84ad0bc67fb",
    "blocksign:random": "44412337b635bdbb",
    "blocksign:slow_reversion": "d4218e33b0720a7d",
}


@pytest.mark.parametrize("key", sorted(V2_DIGESTS))
def test_the_default_v2_market_of_a_seed_is_pinned(key: str) -> None:
    null, alpha = key.split(":")
    spec = SyntheticSpec(
        alpha=cast(Alpha, alpha), strength=STRENGTHS[alpha], block_len=5, null=cast(NullKind, null), hours=40
    )
    assert _digest(synthetic_returns(_closes(), spec, np.random.default_rng(7))) == V2_DIGESTS[key]


def _tailed_closes() -> np.ndarray:
    """`_closes` with one +448 % bar (the size of the base's largest centred cell, ADR-071): a sign flip of it is
    only exact after the symmetric clip."""
    logp = np.log(_closes())
    rets = np.diff(logp, axis=0)
    rets[10, 2] = np.log1p(4.478)
    return np.exp(np.vstack([logp[:1], logp[:1] + np.cumsum(rets, axis=0)]))


def _clipped_base(closes: np.ndarray) -> np.ndarray:
    simple = np.expm1(np.diff(np.log(closes), axis=0))
    return clip_and_centre(simple - simple.mean(axis=0))


def test_clip_and_centre_leaves_every_column_centred_inside_the_clip() -> None:
    """One clipped +448 % cell shifts its column's mean (in a 59-row base the recentred cell sat at 1.048), so the
    clip and the centring repeat until both hold."""
    simple = np.expm1(np.diff(np.log(_tailed_closes()), axis=0))
    centred = simple - simple.mean(axis=0)
    once = np.clip(centred, -WINSOR, WINSOR)
    assert float(np.max(np.abs(once - once.mean(axis=0)))) > WINSOR  # precondition: one round is not enough
    base = clip_and_centre(centred)
    assert np.allclose(base.mean(axis=0), 0.0, atol=1e-12)
    assert float(np.max(np.abs(base))) <= WINSOR
    small = np.array([[0.01, -0.02], [-0.01, 0.02]])
    assert np.array_equal(clip_and_centre(small), small)  # nothing to clip: unchanged
    with pytest.raises(ValueError, match="converge"):
        clip_and_centre(np.array([[5.0], [5.0], [-1.0]]), rounds=1)


def _row_signs(out: np.ndarray, base: np.ndarray) -> np.ndarray:
    """Per output row, the sign that maps a base row onto it (all symbols together); fails if there is none."""
    simple = np.expm1(out)
    signs = np.empty(simple.shape[0])
    for k, row in enumerate(simple):
        hits = [s for s in (1.0, -1.0) for b in base if np.allclose(row, s * b, rtol=0.0, atol=1e-12)]
        assert hits, f"row {k} is no signed base row"
        signs[k] = hits[0]
    return signs


@pytest.mark.parametrize("null", V2_NULLS)
@pytest.mark.parametrize("prefix_stable", [False, True])
def test_a_v2_null_row_is_a_whole_clipped_base_row_with_one_sign(null: str, prefix_stable: bool) -> None:
    """ADR-071 decision 1: rows are drawn whole (the common factor stays) from the clipped and re-centred base,
    and any sign is common to all symbols of the row; the -0.99 floor never acts."""
    closes = _tailed_closes()
    spec = SyntheticSpec(block_len=5, null=cast(NullKind, null), hours=80, prefix_stable=prefix_stable)
    out = synthetic_returns(closes, spec, np.random.default_rng(4))
    base = _clipped_base(closes)
    assert np.allclose(base.mean(axis=0), 0.0, atol=1e-15) and float(np.max(np.abs(base))) <= WINSOR
    signs = _row_signs(out, base)
    assert float(np.max(np.abs(np.expm1(out)))) <= WINSOR
    if null == "block1":
        assert np.all(signs == 1.0)  # block1 has no sign
    else:
        assert np.any(signs == -1.0) and np.any(signs == 1.0)


def test_the_neutral_sign_flip_is_exact_so_the_oracles_turn_exactly() -> None:
    """ADR-071 [fact]: with the -0.99 floor alone, the same path with opposite signs gave cross z -0.69 / -0.41.
    After the symmetric clip the opposite-sign market is a neutral market too and every oracle z turns exactly."""
    closes = _tailed_closes()
    spec = SyntheticSpec(block_len=5, null="neutral", hours=200)
    out = synthetic_returns(closes, spec, np.random.default_rng(9))
    flipped = np.log1p(-np.expm1(out))  # the same path, every row's sign reversed
    assert float(np.max(np.abs(np.expm1(flipped)))) <= WINSOR  # still inside the clip: a valid neutral market
    for alpha in ("cross", "none"):  # pnl linear in the returns: the z turns
        a, b = realizable_z(cast(Alpha, alpha), out), realizable_z(cast(Alpha, alpha), flipped)
        assert a == pytest.approx(-b, abs=1e-9) and abs(a) > 1e-6
    for alpha in ("slow_reversion", "mechanism"):  # a product of two returns: a global flip leaves it as it was
        a, b = realizable_z(cast(Alpha, alpha), out), realizable_z(cast(Alpha, alpha), flipped)
        assert a == pytest.approx(b, abs=1e-9)
    # the old order: a +448 % cell flipped is cut at -0.99, so the opposite-sign market is another market
    assert np.log1p(np.maximum(-4.478, -0.99)) != -np.log1p(4.478)


def test_neutral_draws_one_sign_per_row_and_blocksign_one_per_path_block() -> None:
    """ADR-074 decision 3 (iv): the block-aligned sign follows the bootstrap's own blocks (the old signflip used
    fixed 5-row groups); neutral draws a sign per row. Same streams as `synthetic_returns` with prefix_stable."""
    closes = _tailed_closes()
    base = _clipped_base(closes)
    hours = 120
    for null in ("neutral", "blocksign"):
        spec = SyntheticSpec(block_len=5, null=cast(NullKind, null), hours=hours, prefix_stable=True)
        out = synthetic_returns(closes, spec, np.random.default_rng(11))
        path_rng, sign_rng, _ = (
            np.random.default_rng(int(s)) for s in np.random.default_rng(11).integers(0, 2**63 - 1, size=3)
        )
        idx, starts = bootstrap_blocks(base.shape[0], hours - 1, 5, path_rng, stable=True)
        signs = _row_signs(out, base)
        assert np.allclose(np.abs(np.expm1(out)), np.abs(base[idx]), atol=1e-12)  # the documented path
        if null == "blocksign":
            block = np.cumsum(starts) - 1
            for b in range(int(starts.sum())):  # one sign per block
                assert len(set(signs[block == b].tolist())) == 1
            expected = np.where(sign_rng.random(int(starts.sum())) < 0.5, -1.0, 1.0)[block]
        else:
            expected = np.where(sign_rng.random(hours - 1) < 0.5, -1.0, 1.0)
        nonzero = np.any(np.abs(base[idx]) > 1e-12, axis=1)
        assert np.array_equal(signs[nonzero], expected[nonzero])
        assert int(starts.sum()) > 5  # precondition: several blocks


def test_block1_draws_every_row_on_its_own() -> None:
    """ADR-074 decision 3 (iii): block length 1 whatever `block_len` says: no two consecutive base rows on purpose
    (a run of consecutive rows only by chance, about 1 / rows per step)."""
    closes = _tailed_closes()
    base = _clipped_base(closes)
    spec = SyntheticSpec(block_len=24, null="block1", hours=400, prefix_stable=True)
    path_rng = np.random.default_rng(int(np.random.default_rng(5).integers(0, 2**63 - 1, size=3)[0]))
    idx, starts = bootstrap_blocks(base.shape[0], 399, 1, path_rng, stable=True)
    assert starts.all()
    out = synthetic_returns(closes, spec, np.random.default_rng(5))
    assert np.allclose(np.expm1(out), base[idx], atol=1e-12)


@pytest.mark.parametrize("null", V2_NULLS)
@pytest.mark.parametrize("alpha", sorted(STRENGTHS))
def test_a_prefix_stable_v2_market_starts_with_the_shorter_one(null: str, alpha: str) -> None:
    def market(hours: int) -> np.ndarray:
        spec = SyntheticSpec(
            alpha=cast(Alpha, alpha),
            strength=STRENGTHS[alpha],
            block_len=5,
            null=cast(NullKind, null),
            hours=hours,
            prefix_stable=True,
        )
        return synthetic_returns(_closes(), spec, np.random.default_rng(7))

    short, long_ = market(30), market(70)
    assert np.array_equal(long_[: short.shape[0]], short)


@pytest.mark.parametrize("null", V2_NULLS)
def test_a_v2_market_keeps_the_common_factor_of_its_base(null: str) -> None:
    """ADR-071: the common factor survives the day-common sign (0.604 in the base table); only the per-symbol sign
    (A4c, rejected) would remove it."""
    base_corr = np.corrcoef(np.diff(np.log(_closes()), axis=0), rowvar=False)
    spec = SyntheticSpec(block_len=5, hours=400, null=cast(NullKind, null), prefix_stable=True)
    synth_corr = np.corrcoef(synthetic_returns(_closes(), spec, np.random.default_rng(3)), rowvar=False)

    def mean_pairwise(corr: object) -> float:
        m = np.asarray(corr, dtype=np.float64)
        n = m.shape[0]
        return (float(np.sum(m)) - float(np.trace(m))) / (n * (n - 1))

    assert mean_pairwise(base_corr) > 0.5
    assert mean_pairwise(synth_corr) == pytest.approx(mean_pairwise(base_corr), abs=0.15)


@pytest.mark.parametrize(
    ("mean", "se", "valid"),
    [
        (0.0, 0.0158, True),  # 4,000 draws: se about 0.0158, the interval is +-0.041
        (0.15, 0.0158, True),  # 0.15 + 2.576 x 0.0158 = 0.1907
        (-0.15, 0.0158, True),
        (0.17, 0.0158, False),  # 0.2107: the upper end is past the limit
        (-0.17, 0.0158, False),
        (0.2, 0.0, True),  # the limit itself, no interval
        (-0.2, 0.0, True),
        (0.2000001, 0.0, False),
        (0.0, 0.2 / STRENGTH_ZERO_Q * (1 - 1e-9), True),  # an interval that just fits
        (0.0, 0.2 / STRENGTH_ZERO_Q * (1 + 1e-9), False),
        (0.0, 0.07, True),  # 200 draws at no bias: +-0.18 fits (the old "2 se" part is gone)
        (0.14, 0.07, False),  # ... but 0.14 there does not: 0.32
        (-0.188, 0.0702, False),  # the registered M4-0 of seed 62
        (0.2001, 0.0743, False),  # the registered M4-0 of seed 65
        (float("nan"), 0.07, False),
        (0.0, float("inf"), False),
        (0.0, -0.1, False),
    ],
)
def test_strength_zero_is_valid_when_the_99_percent_interval_lies_inside_the_limit(
    mean: float, se: float, valid: bool
) -> None:
    """ADR-071 addendum 4 (harness v2.1): valid iff mean -+ 2.576 se lies inside [-0.2, +0.2], both ends included."""
    assert strength_zero_valid(mean, se) is valid


def test_the_strength_zero_interval_ends_exactly_on_the_limit_are_valid() -> None:
    """The bound is inclusive on both sides (exact in binary with q = 2: 0.1 + 2 x 0.05 == 0.2)."""
    assert strength_zero_valid(0.1, 0.05, q=2.0) and strength_zero_valid(-0.1, 0.05, q=2.0)
    assert not strength_zero_valid(0.1000001, 0.05, q=2.0) and not strength_zero_valid(-0.1000001, 0.05, q=2.0)
    assert pytest.approx(2.5758293035489004) == STRENGTH_ZERO_Q and STRENGTH_ZERO_LIMIT == 0.2


def test_planted_z_measures_the_oracle_z_of_a_planted_strength() -> None:
    """The calibration check: at strength 0 it is the strength-0 measurement itself; a planted strength raises it."""
    closes = _closes()

    def measure(strength: float, draws: int = 12) -> tuple[float, float]:
        return planted_z(
            "slow_reversion",
            closes,
            strength=strength,
            holdout_hours=60,
            draws=draws,
            seed=3,
            block_len=5,
            null="neutral",
            prefix_stable=True,
        )

    zero = strength_zero("slow_reversion", closes, holdout_hours=60, draws=12, seed=3, block_len=5, prefix_stable=True)
    mean0, se0 = measure(0.0)
    assert (mean0, se0) == (zero.mean, zero.se)
    mean1, se1 = measure(0.6)
    assert mean1 > mean0 + 1.0 and se1 > 0.0
    with pytest.raises(ValueError, match="draws"):
        measure(0.1, draws=1)


def test_strength_zero_reports_the_oracle_mean_and_standard_error_without_planting() -> None:
    closes = _closes()
    r = strength_zero("cross", closes, holdout_hours=60, draws=12, block_len=5, null="neutral", seed=3)
    zs = [
        realizable_z(
            "cross",
            synthetic_returns(
                closes, SyntheticSpec(block_len=5, hours=61, null="neutral"), np.random.default_rng(3 + i)
            ),
        )
        for i in range(12)
    ]
    assert (r.alpha, r.null, r.draws) == ("cross", "neutral", 12)
    assert r.mean == pytest.approx(float(np.mean(zs)))
    assert r.se == pytest.approx(float(np.std(zs, ddof=1)) / np.sqrt(12))
    assert r.valid is strength_zero_valid(r.mean, r.se)
    with pytest.raises(ValueError, match="draws"):
        strength_zero("cross", closes, holdout_hours=60, draws=1)


def test_a_v2_null_name_is_parsed_and_permute_stays_without_a_prefix_stable_mode() -> None:
    for null in V2_NULLS:
        assert parse_null(null) == null
        SyntheticSpec(null=cast(NullKind, null), prefix_stable=True)  # all three have one
    with pytest.raises(ValueError, match="null"):
        parse_null("neutral-v1")


def test_the_default_null_inputs_of_a_seed_are_unchanged() -> None:
    grid = np.arange(40, dtype=np.int64) * H + 10**18
    prem, fund = null_inputs(["A", "B"], grid, H, np.random.default_rng([7, 1]))
    joined = np.concatenate([prem["close"].to_numpy(), fund["last_funding_rate"].to_numpy()])
    assert _digest(joined) == "c1fb07d3abd601cd"


@pytest.mark.parametrize("null", ["bootstrap", "signflip"])
@pytest.mark.parametrize("alpha", sorted(STRENGTHS))
def test_a_prefix_stable_market_starts_with_the_shorter_one(null: str, alpha: str) -> None:
    def market(hours: int) -> np.ndarray:
        spec = SyntheticSpec(
            alpha=cast(Alpha, alpha),
            strength=STRENGTHS[alpha],
            block_len=5,
            null=cast(NullKind, null),
            hours=hours,
            prefix_stable=True,
        )
        return synthetic_returns(_closes(), spec, np.random.default_rng(7))

    short, long_ = market(30), market(70)
    assert np.array_equal(long_[: short.shape[0]], short)


def test_prefix_stable_null_inputs_share_their_first_part() -> None:
    short_grid = np.arange(30, dtype=np.int64) * H + 10**18
    long_grid = np.arange(70, dtype=np.int64) * H + 10**18
    a_prem, a_fund = null_inputs(["A", "B"], short_grid, H, np.random.default_rng([7, 1]), prefix_stable=True)
    b_prem, b_fund = null_inputs(["A", "B"], long_grid, H, np.random.default_rng([7, 1]), prefix_stable=True)
    for sym in ("A", "B"):
        a = a_prem.filter(a_prem["symbol"] == sym)["close"].to_numpy()
        b = b_prem.filter(b_prem["symbol"] == sym)["close"].to_numpy()
        assert np.array_equal(b[: a.shape[0]], a)
        fa = a_fund.filter(a_fund["symbol"] == sym)["last_funding_rate"].to_numpy()
        fb = b_fund.filter(b_fund["symbol"] == sym)["last_funding_rate"].to_numpy()
        assert np.array_equal(fb[: fa.shape[0]], fa)


def test_permute_has_no_prefix_stable_mode() -> None:
    with pytest.raises(ValueError, match="prefix_stable"):
        SyntheticSpec(null="permute", prefix_stable=True)


@pytest.mark.parametrize("prefix_stable", [False, True])
def test_the_resampled_market_keeps_the_common_factor_of_its_base(prefix_stable: bool) -> None:
    """User memo 1: whole days are drawn for all symbols, so the co-movement of the base survives (here the base
    has a strong common factor); the equal-weight market a residual removes exists in the synthetic market too."""
    base = np.log(_closes())
    base_corr = np.corrcoef(np.diff(base, axis=0), rowvar=False)
    spec = SyntheticSpec(block_len=5, hours=400, prefix_stable=prefix_stable)
    synth_corr = np.corrcoef(synthetic_returns(_closes(), spec, np.random.default_rng(3)), rowvar=False)

    def mean_pairwise(corr: object) -> float:
        m = np.asarray(corr, dtype=np.float64)
        n = m.shape[0]
        return (float(np.sum(m)) - float(np.trace(m))) / (n * (n - 1))

    assert mean_pairwise(base_corr) > 0.5  # precondition: the base has a market factor
    assert mean_pairwise(synth_corr) == pytest.approx(mean_pairwise(base_corr), abs=0.15)


def test_a_prefix_stable_panel_is_another_data_identity_and_carries_the_mode_to_its_inputs() -> None:
    """Review of step 5: the identity tag keeps a cached S1 of the default market from being reused, and the
    panel passes the mode on to its premium / funding inputs."""
    import polars as pl
    from search_fixtures import DAYS, NAMES, T0, H, walk_klines

    from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
    from quant_research.validator.null_pipeline import synthetic_panel

    cfg = PanelConfig(H)
    frame = assemble(decision_grid(T0, T0 + (DAYS * 24 - 2) * H, cfg), NAMES, walk_klines(NAMES, DAYS, drift=0.0), cfg)
    base = Panel(frame, settlements(None, None), [("lake/rw.parquet", 1)], cfg)
    plain = synthetic_panel(base, SyntheticSpec(block_len=5, hours=60), seed=3, inputs=True)
    stable = synthetic_panel(base, SyntheticSpec(block_len=5, hours=60, prefix_stable=True), seed=3, inputs=True)
    longer = synthetic_panel(base, SyntheticSpec(block_len=5, hours=90, prefix_stable=True), seed=3, inputs=True)
    assert plain.files[0][0] != stable.files[0][0] and stable.files[0][0].endswith(":prefix-stable:inputs")
    assert stable.funding.height > 0  # precondition: the inputs were built
    for sym in NAMES:
        a = stable.funding.filter(pl.col("symbol") == sym).sort("event_ns")["rate"].to_list()
        b = longer.funding.filter(pl.col("symbol") == sym).sort("event_ns")["rate"].to_list()
        assert a and b[: len(a)] == a
