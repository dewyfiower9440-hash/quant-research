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

from quant_research.validator.null_pipeline import Alpha, NullKind, SyntheticSpec, null_inputs, synthetic_returns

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
