"""End-to-end null validation and power harness (Phase 5 step 10; design v2.1 §9-9).

Synthetic markets are built from a real panel's hourly bars: per symbol the log returns are resampled with
a stationary block bootstrap (and optionally shuffled across time), which keeps marginal distributions and
short-range dependence but destroys any predictable structure (the NULL market). Planted alphas add either a
random drift on a random subset of hours (`random`) or a mean-reversion mechanism (`mechanism`: tomorrow's
return leans against today's). One replication runs the reduced search (S0 -> S1 -> S2 -> S3) on the
selection / confirmation splits, then evaluates the best candidate on the synthetic HOLDOUT with the
validator's decision rule including the cost x2/x3 and lag +1/x2 stress re-runs. Over R replications of a
null market the share with >= 1 pass is the end-to-end FWER (ADR-022 target 0.05, R = 100 initial)."""

from __future__ import annotations

import math
import zlib
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Literal, cast, get_args

import numpy as np
import polars as pl
from numpy.typing import NDArray

from quant_research.backtest.cost_calibration import CostCalibration
from quant_research.backtest.costs import CostModel
from quant_research.backtest.panel import (
    MINUTE_NS,
    Panel,
    PanelConfig,
    assemble,
    decision_grid,
    settlements,
    slice_panel,
)
from quant_research.backtest.run import RunConfig, RunOutcome, run_backtest, unblob
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.search.optimizers import RandomSearcher, Searcher, TpeSearcher
from quant_research.search.pipeline import SearchBudget, run_family_search
from quant_research.search.s1 import S1Config
from quant_research.strategy.ops import STABLECOINS
from quant_research.strategy.space import build_point, space_of
from quant_research.strategy.spec import StrategySpec
from quant_research.validator.store import ValidatorStore
from quant_research.validator.verdict import (
    DecisionRule,
    Verdict,
    decide,
    sharpe,
    sr_test,
    stationary_bootstrap_indices,
)

F64 = NDArray[np.float64]
HOUR_NS = 3_600 * 10**9
DAY_NS = 24 * HOUR_NS
Alpha = Literal["none", "random", "mechanism", "cross", "slow_reversion"]
SLOW_BARS = 5  # ADR-056 addendum 2: the bars the slow mean-reversion alpha leans against
CROSS_VOL_BARS = 20  # ADR-056 decision 3 (c): the realised-volatility window of the cross-sectional alpha
NullKind = Literal["bootstrap", "permute", "signflip", "neutral", "block1", "blocksign"]
# ADR-071 decision 1: the modes that clip the centred simple returns symmetrically and centre them again, so a sign
# flip maps the base onto itself (the -0.99 floor of the log conversion alone cut only one tail)
CLIPPED_NULLS: frozenset[NullKind] = frozenset({"neutral", "block1", "blocksign"})
WINSOR = 0.99  # ADR-071 decision 1 (2): the symmetric clip of the centred simple returns
STRENGTH_ZERO_LIMIT = 0.2  # ADR-071 decision 5: |mean oracle z| at strength 0 a valid v2 harness stays within
STRENGTH_ZERO_Q = 2.5758293035489004  # ADR-071 addendum 4: the 99 % interval of that mean must lie inside the limit

# ADR-085 decision 3 (E7): the shapes several of which can be planted in ONE market (`SyntheticSpec.plants`), each
# with the strategy family that can express it:
#   slow_reversion     mean_reversion   each bar leans against the mean of the symbol's last SLOW_BARS bars
#   cross              low_vol          the calmest symbols of the last CROSS_VOL_BARS bars earn, the wildest pay
#   xs_momentum        momentum         the winners of the last XS_MOMENTUM_BARS bars earn, the losers pay
#   xs_short_reversal  xs_reversal      the losers of the last XS_REVERSAL_BARS bars earn, the winners pay
#   funding_tilt       funding_carry    the lowest mean funding rate of the last FUNDING_TILT_BARS decisions earns
#   premium_tilt       premium_basis    the cheapest mean premium of the last PREMIUM_TILT_BARS decisions earns
#   stable_beta        stable_beta      (powerplan P4b-2, ADR-084 decision 3) when the stablecoin supply's change over
#                                       STABLE_DELTA_BARS is above its mean of the last STABLE_Z_BARS changes, the
#                                       symbols with the highest beta to the equal-weight market over STABLE_BETA_BARS
#                                       earn; below it, the lowest beta earns
# The window lengths are constants a registration fixes; they are not part of a panel's data identity.
PlantShape = Literal[
    "slow_reversion", "cross", "xs_momentum", "xs_short_reversal", "funding_tilt", "premium_tilt", "stable_beta"
]
XS_MOMENTUM_BARS = 20
XS_REVERSAL_BARS = 3
FUNDING_TILT_BARS = 3  # the synthetic funding rate forgets fast (AR(1) 0.8 a settlement): a short mean
PREMIUM_TILT_BARS = 1  # the synthetic premium level is slow (AR(1) 0.97 a bar): the last level is the signal
# powerplan P4b-2: the windows of the stable_beta plant (the smaller delta, the z window and the larger beta window of
# the family's grid `stable_beta@1d/v5`)
STABLE_DELTA_BARS = 7
STABLE_Z_BARS = 55
STABLE_BETA_BARS = 60
# the synthetic supply (ADR-084 decision 3: regimes of 20 to 60 days, each with one sign of net issuance): the log
# level moves by sign x STABLE_DRIFT a day plus STABLE_NOISE x a normal draw, from STABLE_START
STABLE_REGIME_DAYS = (20, 60)
STABLE_DRIFT = 0.001
STABLE_NOISE = 0.0005
STABLE_START = 1.0e11
# srcloop2 (ADR-094 addendum 1): how a market shape reads the market-level series. (transform, direction):
# "delta" = its change over STABLE_DELTA_BARS, "level" = its mean over STABLE_DELTA_BARS; +1 = a series above its
# own recent past favours the highest betas, -1 the lowest. The default is source 5's frame: every market of
# before is built exactly as it was
MarketTransform = Literal["delta", "level"]
MarketFrame = tuple[MarketTransform, Literal[1, -1]]
DEFAULT_MARKET_FRAME: MarketFrame = ("delta", 1)
DEFAULT_MARKET_COLUMN = "stable_usd"


def market_frame_problem(frame: object) -> str | None:
    """Why `frame` is no `MarketFrame`, or None (a frame of other values would be read as some other frame)."""
    ok = isinstance(frame, tuple) and len(cast(tuple[object, ...], frame)) == 2
    if ok:
        transform, direction = cast(tuple[object, object], frame)
        ok = transform in ("delta", "level") and type(direction) is int and direction in (1, -1)
    return None if ok else f"market_frame must be ('delta' | 'level', 1 | -1), got {frame!r}"


# the cross-sectional tilts, in the order their additions are summed (the listing order of a spec never matters;
# stable_beta is last, so the sums of the older shapes keep their order)
TILT_SHAPES: tuple[PlantShape, ...] = (
    "cross",
    "xs_momentum",
    "xs_short_reversal",
    "funding_tilt",
    "premium_tilt",
    "stable_beta",
)
# read `PlantInputs`; the market shapes read the market-level series (`PlantInputs.stable`) AND the returns, and need a
# panel with `market_inputs`
INPUT_SHAPES: frozenset[PlantShape] = frozenset({"funding_tilt", "premium_tilt", "stable_beta"})
MARKET_SHAPES: frozenset[PlantShape] = frozenset({"stable_beta"})
PLANT_ORDER: tuple[PlantShape, ...] = (*TILT_SHAPES, "slow_reversion")  # the autoregression is applied last
# the bars a shape needs as history: its tilt is 0 before, and its oracle's pnl starts after them
PLANT_WARMUP: dict[PlantShape, int] = {
    "slow_reversion": SLOW_BARS,
    "cross": CROSS_VOL_BARS,
    "xs_momentum": XS_MOMENTUM_BARS,
    "xs_short_reversal": XS_REVERSAL_BARS,
    "funding_tilt": FUNDING_TILT_BARS,
    "premium_tilt": PREMIUM_TILT_BARS,
    "stable_beta": max(STABLE_DELTA_BARS + STABLE_Z_BARS, STABLE_BETA_BARS),
}


def _known_shape(shape: str) -> None:
    if shape not in get_args(PlantShape):
        raise ValueError(f"unknown plant shape {shape!r}; one of {get_args(PlantShape)}")


@dataclass(frozen=True, slots=True)
class Plant:
    """One planted signal of a market with several (`SyntheticSpec.plants`): its shape and its strength. A
    cross-sectional tilt adds `strength` x its tilt row to a bar's log returns: in a market that is not mixed
    (`plant_corr` 0) that is `strength` x 0.5 for the extreme rank; in a mixed one the row has the same length but
    another direction, so no single symbol's addition is fixed. `slow_reversion`: the coefficient on the mean of
    the last bars. A plant of strength 0 adds nothing itself (in a mixed market it still is one of the tilts the
    common part is made of)."""

    shape: PlantShape
    strength: float

    def __post_init__(self) -> None:
        _known_shape(self.shape)
        if not math.isfinite(self.strength) or self.strength < 0:
            raise ValueError(f"invalid strength {self.strength} for plant {self.shape!r} (finite and >= 0)")


@dataclass(frozen=True, slots=True)
class PlantInputs:
    """What the input-bound shapes read: per grid point (row; a market of T bars has T + 1) and symbol (column)
    the premium level and the funding rate available at it. The tilt of bar k (return row k) reads rows < k only,
    as it reads the returns: the panel's decision that is filled at the start of bar k sees exactly the return
    rows < k and the input rows < k (`synthetic_panel` shows grid row j + 1 at its j-th decision).
    `stable` (powerplan P4b-2): the market-level stablecoin supply per grid point (one value a row, T + 1 rows),
    what a market shape reads; None where no market shape is planted. `frame` (srcloop2): how it is read
    (`MarketFrame`); it must be the frame of the spec the market is planted by."""

    premium: F64
    funding: F64
    stable: F64 | None = None
    frame: MarketFrame = DEFAULT_MARKET_FRAME  # srcloop2: how a market shape reads `stable`


@dataclass(frozen=True, slots=True)
class SyntheticSpec:
    """A synthetic market (ADR-043). Nulls: `bootstrap` = stationary block bootstrap of the base returns;
    `permute` = whole blocks of the base in a random order (structure inside a block kept, its time position
    lost); `signflip` = bootstrap path with each block's returns multiplied by a random sign (all symbols together:
    volatility and co-movement kept, any direction removed). Every null starts from per-symbol demeaned returns.
    Harness v2 (ADR-071, ADR-074) clips those at +-WINSOR and centres them again, then: `neutral` = bootstrap path
    with one random sign per row (bar) common to all symbols (direction removed every bar, clustering and the common
    factor kept); `block1` = rows drawn one at a time (`block_len` ignored: every dependence inside a block removed),
    no sign; `blocksign` = bootstrap path with one common sign per path block (dependence inside a block kept, the
    direction between blocks removed).
    `hours` = length of the output market (None: the base length), so holdouts longer than the base are possible.
    Alphas: `random` adds `strength` to ALL symbols in a random fifth of the hours; `mechanism` makes every symbol
    lean against its previous hour; `cross` (ADR-056) adds `strength x (0.5 - rank)` to each symbol's next bar,
    rank = its place among the symbols by realised volatility of the last CROSS_VOL_BARS bars (0 = calmest), so
    calm symbols earn and wild ones pay, and the additions of a bar sum to zero (no market drift);
    `slow_reversion` (ADR-056 addendum 2) leans each bar against the mean of the symbol's last SLOW_BARS bars, so the
    edge is still there one bar later (on daily bars `mechanism` is gone by then).
    `plants` (ADR-085 decision 3, E7): several signals in one market, instead of `alpha` (never both). Empty = the
    code path of a single alpha, unchanged. The planting order is fixed and does not depend on the listing order:
    every cross-sectional tilt (`TILT_SHAPES`) is read from the NULL returns (the two input shapes from the
    premium / funding inputs of the market's seed) before anything is planted, all are added at once, and
    `slow_reversion` is applied last, on the returns the tilts already moved. A tilt of bar k reads bars < k only.
    `plant_corr` (0 <= c < 1; needs `plants`): the TARGET correlation between the tilt plants' oracle pnl; 0 changes
    nothing. Above 0, with K >= 2 tilt shapes listed (strength 0 included), each shape's tilt row T_s becomes
    sqrt(1 - x) T_s + sqrt(x) U, rescaled to the length of a full rank row, where U is the mean of all the listed
    shapes' tilt rows of that bar rescaled to the same length and x = `mixing_weight(c, K)` (`plant_tilts`). The
    additions still sum to zero a bar. U is made of the same tilts, so a bar's addition stays a combination of the
    listed shapes' unmixed tilt rows and brings in no new observable; the weights of that combination change from
    bar to bar (the rescaling), so the mixed market is NOT an unmixed market of other strengths. What the knob
    changes: every plant also pays along the shared direction, and the plants' oracles (`plant_oracle_pnl`, which
    hold the mixed tilt) hold overlapping positions, so their pnl correlate, and each oracle also earns part of
    what the other plants pay. A strength fitted alone therefore gives a higher z in the mixed market
    (`calibrate_plants_scale` brings the plants back to their targets with one common multiplier).
    `slow_reversion` is not mixed. The correlation that results is measured (`planted_check`), not promised: it
    is c only as far as the unmixed tilts are uncorrelated with each other and the symbols' volatilities alike.
    `market_column` / `market_frame` (srcloop2): the panel column the series is shown under and how a market shape
    reads it; other values than source 5's add the tags `:mc[column]` / `:mf[transform,direction]`.
    `market_inputs` (powerplan P4b-2): the panel also carries the market-level stablecoin supply `stable_usd`
    (`null_stable_supply`, its own random stream [seed, 2]); off, the market is the one it always was. A market shape
    (`MARKET_SHAPES`) can be planted in a panel only with it.
    `settle_funding` (fimpl, ADR-084 addendum 2026-12-27): the panel's funding settlements carry a price (the
    synthetic bar's open at the settlement), so a backtest pays them; off, they carry none and nothing is paid, as
    always. `funding_coupling` (shape, c; needs `settle_funding`): the settlement at grid point k pays, on top of
    the drawn rate, c x 2 x the planted tilt of that shape for the bar the position held from that point earns
    (tilt row k + 1, values in [-c, c]): the names the price tilt favours pay funding on the long side and the names
    it works against on the short side. Only the SETTLEMENTS get the term: the funding input column and what the
    input-bound plants read stay the drawn rates, so the prices and inputs of the market are those of the uncoupled
    one. It follows one tilt shape that reads returns only (no input or market shape), unmixed (`plant_corr` 0), in
    a market without input-bound plants."""

    alpha: Alpha = "none"
    strength: float = 0.0  # per-hour drift (random) or mean-reversion coefficient (mechanism)
    block_len: int = 24  # hours per block
    null: NullKind = "bootstrap"
    hours: int | None = None
    # T1 design §F.2 (M1b): every random stream is drawn step by step from its own generator, so a longer market
    # starts with the shorter one of the same seed. Off by default: the ADR-056..062 markets stay what they were.
    prefix_stable: bool = False
    plants: tuple[Plant, ...] = ()
    plant_corr: float = 0.0
    market_inputs: bool = False
    # srcloop2: the panel column the market-level series is shown as, and how a market shape reads it
    # (`MarketFrame`). The defaults are source 5's: the markets, tags and results of before
    market_column: str = DEFAULT_MARKET_COLUMN
    market_frame: MarketFrame = DEFAULT_MARKET_FRAME
    settle_funding: bool = False
    funding_coupling: tuple[PlantShape, float] | None = None

    def __post_init__(self) -> None:
        if (problem := market_frame_problem(self.market_frame)) is not None:
            raise ValueError(problem)
        if not self.market_column:
            raise ValueError("market_column must name the panel column of the market-level series")
        shapes = [p.shape for p in self.plants]
        if self.funding_coupling is not None:
            problem = funding_coupling_problem(self.funding_coupling, shapes, self.plant_corr, self.settle_funding)
            if problem is not None:
                raise ValueError(problem)
        if len(set(shapes)) != len(shapes):
            raise ValueError(f"a shape is planted more than once: {sorted(shapes)}")
        if self.plants and (self.alpha != "none" or self.strength != 0.0):
            raise ValueError("plants and alpha / strength cannot both be set (a single signal is one plant)")
        if not (math.isfinite(self.plant_corr) and 0.0 <= self.plant_corr < 1.0):
            raise ValueError(f"plant_corr must be in [0, 1), got {self.plant_corr}")
        if self.plant_corr and not self.plants:
            raise ValueError(f"plant_corr {self.plant_corr} has no plants to mix")
        if self.prefix_stable and self.null == "permute":
            raise ValueError("prefix_stable has no permute mode (a permutation depends on the whole length)")
        if self.null not in get_args(NullKind):
            raise ValueError(f"unknown null {self.null!r}; one of {get_args(NullKind)}")
        if self.alpha not in get_args(Alpha):
            raise ValueError(f"unknown alpha {self.alpha!r}; one of {get_args(Alpha)}")
        if not math.isfinite(self.strength) or (self.alpha == "mechanism" and abs(self.strength) >= 1.0):
            raise ValueError(f"invalid strength {self.strength} for alpha {self.alpha!r}")
        if self.block_len < 1:
            raise ValueError(f"block_len must be >= 1, got {self.block_len}")
        if self.hours is not None and self.hours < 2:
            raise ValueError(f"hours must be >= 2, got {self.hours}")


def bootstrap_blocks(
    source: int, length: int, block_len: int, rng: np.random.Generator, *, stable: bool
) -> tuple[NDArray[np.int64], NDArray[np.bool_]]:
    """Stationary bootstrap indices of `length` into a source of `source` rows (geometric blocks, circular) and the
    rows where a block starts (row 0 always). `stable`: drawn step by step (a start and a block test per step), so
    the first k rows do not depend on `length`; otherwise all starts, then all block tests (the pre-M1 order)."""
    idx = np.empty(length, dtype=np.int64)
    new_block = np.empty(length, dtype=np.bool_)
    if stable:
        for t in range(length):
            start = int(rng.integers(0, source))
            new = t == 0 or float(rng.random()) < 1.0 / block_len
            new_block[t] = new
            idx[t] = start if new else (idx[t - 1] + 1) % source
        return idx, new_block
    starts = rng.integers(0, source, size=length)
    new_block[:] = rng.random(length) < 1.0 / block_len
    new_block[0] = True
    for t in range(length):
        idx[t] = starts[t] if new_block[t] else (idx[t - 1] + 1) % source
    return idx, new_block


def _bootstrap_path(source: int, length: int, block_len: int, rng: np.random.Generator) -> NDArray[np.int64]:
    """Stationary bootstrap indices of `length` into a source of `source` rows (geometric blocks, circular)."""
    return bootstrap_blocks(source, length, block_len, rng, stable=False)[0]


def _stable_bootstrap_path(source: int, length: int, block_len: int, rng: np.random.Generator) -> NDArray[np.int64]:
    """`_bootstrap_path` drawn step by step (a start and a block test per step), so the first k indices do not
    depend on `length`."""
    return bootstrap_blocks(source, length, block_len, rng, stable=True)[0]


def _streams(rng: np.random.Generator, n: int) -> list[np.random.Generator]:
    """n generators of their own from a fixed number of draws (independent of any length)."""
    return [np.random.default_rng(int(s)) for s in rng.integers(0, 2**63 - 1, size=n)]


def _permutation_path(source: int, length: int, block_len: int, rng: np.random.Generator) -> NDArray[np.int64]:
    """Whole blocks of the source in random order, passes repeated until `length` rows."""
    blocks = [np.arange(s, min(s + block_len, source), dtype=np.int64) for s in range(0, source, block_len)]
    out: list[NDArray[np.int64]] = []
    n = 0
    while n < length:
        for b in rng.permutation(len(blocks)):
            out.append(blocks[int(b)])
            n += blocks[int(b)].shape[0]
    return np.concatenate(out)[:length]


def parse_alpha(name: str) -> Alpha:
    """An alpha kind from text (state files, CLI); an unknown name is refused."""
    for kind in get_args(Alpha):
        if name == kind:
            return cast(Alpha, kind)
    raise ValueError(f"unknown alpha {name!r}; one of {get_args(Alpha)}")


def parse_null(name: str) -> NullKind:
    """A null kind from text (CLI); an unknown name is refused, never mapped to another null."""
    for kind in get_args(NullKind):
        if name == kind:
            return cast(NullKind, kind)
    raise ValueError(f"unknown null {name!r}; one of {get_args(NullKind)}")


def _calm_tilt(rets: F64) -> F64:
    """Per bar and symbol, 0.5 - rank of the symbol's realised volatility over the CROSS_VOL_BARS bars BEFORE the
    bar (rank 0 = calmest, 1 = wildest, evenly spaced: a row sums to zero). Rows without a full window are 0."""
    t, n = rets.shape
    tilt = np.zeros((t, n))
    if n < 2:
        return tilt
    for k in range(CROSS_VOL_BARS, t):
        vol = rets[k - CROSS_VOL_BARS : k].std(axis=0)
        order = np.argsort(np.argsort(vol, kind="stable"), kind="stable")
        tilt[k] = 0.5 - order / (n - 1)
    return tilt


def _rank_tilt(score: F64) -> F64:
    """Per row, 0.5 - rank of the symbol's score (rank 0 = lowest, 1 = highest, evenly spaced: a row sums to zero).
    A row whose scores are all equal carries no tilt (the first synthetic inputs are 0 for every symbol), and
    neither does a market of one symbol."""
    t, n = score.shape
    if n < 2:
        return np.zeros((t, n))
    order = np.argsort(np.argsort(score, axis=1, kind="stable"), axis=1, kind="stable")
    tilt = np.asarray(0.5 - order / (n - 1), dtype=np.float64)
    tilt[score.max(axis=1) == score.min(axis=1)] = 0.0
    return tilt


def _past_sum(values: F64, bars: int) -> F64:
    """Row k: the sum of rows k - bars .. k - 1 (the rows BEFORE k); rows without a full window are 0."""
    t = values.shape[0]
    out = np.zeros(values.shape)
    if t > bars:
        total = np.vstack([np.zeros((1, values.shape[1])), np.cumsum(values, axis=0)])  # total[j] = rows < j
        out[bars:] = total[bars:t] - total[: t - bars]
    return out


def _stable_beta_tilt(rets: F64, stable: F64, frame: MarketFrame = DEFAULT_MARKET_FRAME) -> F64:
    """Row k: g x beta ranked (the highest gets +0.5), g = the sign of the supply's last STABLE_DELTA_BARS change
    (rows k - 1 and k - 1 - STABLE_DELTA_BARS) against the mean of its last STABLE_Z_BARS changes (the sign of their
    z score), beta = each symbol's beta to the equal-weight mean of the returns rows k - STABLE_BETA_BARS .. k - 1.
    `stable` holds the supply rows < T (row k reads rows < k). g = 0 gives a row of ties: no tilt.
    `frame` (srcloop2): transform "level" reads the series' mean over STABLE_DELTA_BARS rows where "delta" reads
    its change over them; direction -1 turns g around. The default is the tilt of before, bit for bit."""
    if (problem := market_frame_problem(frame)) is not None:
        raise ValueError(problem)
    transform, direction = frame
    t = rets.shape[0]
    gate = np.zeros(t)
    k_delta, k_z = STABLE_DELTA_BARS, STABLE_Z_BARS
    if t > k_delta:
        delta = np.zeros(t)
        if transform == "delta":
            delta[k_delta:] = stable[k_delta:] - stable[:-k_delta]  # the change ending at each row
        else:  # the mean of the k_delta rows ending at each row (complete from row k_delta - 1 on)
            run = np.concatenate([[0.0], np.cumsum(stable)])
            delta[k_delta - 1 :] = (run[k_delta:] - run[:-k_delta]) / k_delta
        total = np.concatenate([[0.0], np.cumsum(delta)])  # total[j] = changes of rows < j
        for k in range(k_delta + k_z, t):  # the changes of rows k - k_z .. k - 1, all complete
            mean = (total[k] - total[k - k_z]) / k_z
            gate[k] = float(np.sign(delta[k - 1] - mean))
    if direction == -1:
        gate = 0.0 - gate
    market = rets.mean(axis=1, keepdims=True)
    bars = STABLE_BETA_BARS
    s_r, s_m = _past_sum(rets, bars), _past_sum(market, bars)
    s_rm, s_mm = _past_sum(rets * market, bars), _past_sum(market * market, bars)
    cov = s_rm - s_r * s_m / bars
    var = s_mm - s_m * s_m / bars
    beta = np.divide(cov, var, out=np.zeros(cov.shape), where=var > 0)
    return 0.0 - _rank_tilt(np.asarray(gate[:, None] * beta, dtype=np.float64))


def _raw_tilt(shape: PlantShape, rets: F64, inputs: PlantInputs | None) -> F64:
    """One shape's tilt per bar and symbol (values in [-0.5, 0.5], a row sums to zero), read from the bars before
    the bar: returns rows < k, input rows < k (the decision that earns bar k is decision k - 1)."""
    t, n = rets.shape
    if shape == "cross":
        return _calm_tilt(rets)
    bars = PLANT_WARMUP[shape]
    if shape == "xs_momentum":  # the highest past return gets +0.5
        tilt = 0.0 - _rank_tilt(_past_sum(rets, bars))
    elif shape == "xs_short_reversal":  # the lowest past return gets +0.5
        tilt = _rank_tilt(_past_sum(rets, bars))
    elif shape in MARKET_SHAPES:  # the side the supply's trend names, by beta to the equal-weight market
        stable = None if inputs is None else inputs.stable
        if stable is None:
            raise ValueError(f"plant {shape!r} needs the market's stablecoin supply (PlantInputs.stable)")
        if stable.ndim != 1 or stable.shape[0] != t + 1:
            raise ValueError(
                f"plant {shape!r}: a supply of shape {stable.shape} is not that of a market of {t} bars ({t + 1} grid"
                " points)"
            )
        frame = DEFAULT_MARKET_FRAME if inputs is None else inputs.frame
        tilt = _stable_beta_tilt(rets, np.asarray(stable[:t], dtype=np.float64), frame)
    elif shape in INPUT_SHAPES:  # the lowest funding / the cheapest premium gets +0.5
        if inputs is None:
            raise ValueError(f"plant {shape!r} needs the market's inputs (premium, funding)")
        seen = inputs.funding if shape == "funding_tilt" else inputs.premium
        if seen.ndim != 2 or seen.shape != (t + 1, n):  # the inputs of exactly this market, not of a longer one
            raise ValueError(
                f"plant {shape!r}: inputs of shape {seen.shape} are not those of a market of {t} bars x {n} symbols"
                f" ({t + 1} grid points)"
            )
        tilt = _rank_tilt(_past_sum(np.asarray(seen[:t], dtype=np.float64), bars))
    else:
        raise ValueError(f"{shape!r} is not a cross-sectional tilt; one of {TILT_SHAPES}")
    tilt[:bars] = 0.0
    return tilt


def _rescaled(rows: F64, norm: float) -> F64:
    """Every non-zero row scaled to the Euclidean length `norm`; a zero row stays zero."""
    length = np.sqrt((rows * rows).sum(axis=1))
    scale = np.divide(norm, length, out=np.zeros(length.shape), where=length > 0)
    return np.asarray(rows * scale[:, None], dtype=np.float64)


def mixing_weight(plant_corr: float, tilts: int) -> float:
    """The weight x of the common part at which `tilts` tilt rows of one length that are uncorrelated with each
    other, each mixed as sqrt(1 - x) T_s + sqrt(x) U (U = their mean, rescaled to that length), have the pairwise
    cosine `plant_corr`. That cosine is (x + a) / (1 + a) with a = 2 sqrt(x (1 - x) / K), because U is made of the
    same tilts; x is the smaller root of (K + r) x^2 - (2 K c + r) x + K c^2 = 0 with r = 4 (1 - c)^2, and x <= c.
    Computed without a cancelling difference: the discriminant b^2 - 4 a c' is r (4 K c (1 - c) + r) exactly (the
    4 K^2 c^2 terms cancel on paper, so they are never formed: next to c = 1 their difference was all rounding),
    and the smaller root is 2 c' / (b + sqrt(D)) (b - sqrt(D) loses every digit next to c = 0)."""
    if not (math.isfinite(plant_corr) and 0.0 <= plant_corr < 1.0):
        raise ValueError(f"plant_corr must be in [0, 1), got {plant_corr}")
    if tilts < 2:
        raise ValueError(f"mixing needs two or more tilts, got {tilts}")
    if plant_corr == 0.0:
        return 0.0
    rest = 4.0 * (1.0 - plant_corr) ** 2
    b = 2.0 * tilts * plant_corr + rest
    discriminant = rest * (4.0 * tilts * plant_corr * (1.0 - plant_corr) + rest)
    return 2.0 * tilts * plant_corr**2 / (b + math.sqrt(discriminant))


def plant_tilts(
    shapes: Sequence[PlantShape], rets: F64, *, inputs: PlantInputs | None = None, plant_corr: float = 0.0
) -> dict[PlantShape, F64]:
    """The tilt (T x N) of every cross-sectional shape in `shapes`, read from `rets` (and `inputs`) causally: row k
    depends on rows < k only. With `plant_corr` > 0 and two or more shapes the tilts are mixed with their common
    part as `SyntheticSpec` describes (a shape has no tilt before its own window is full); the result does not
    depend on the order of `shapes`."""
    if not (math.isfinite(plant_corr) and 0.0 <= plant_corr < 1.0):
        raise ValueError(f"plant_corr must be in [0, 1), got {plant_corr}")
    for shape in shapes:
        _known_shape(shape)
        if shape not in TILT_SHAPES:
            raise ValueError(f"{shape!r} is not a cross-sectional tilt; one of {TILT_SHAPES}")
    return _mixed_tilts(_raw_tilts(shapes, rets, inputs), plant_corr)


def funding_coupling_problem(
    coupling: tuple[PlantShape, float], planted: Sequence[str], plant_corr: float, settled: bool
) -> str | None:
    """Why a market cannot carry the funding coupling `coupling` (`SyntheticSpec.funding_coupling`)."""
    shape, c = coupling
    if not settled:
        return "funding_coupling needs settle_funding (an unpaid settlement couples nothing)"
    if shape not in TILT_SHAPES or shape in INPUT_SHAPES:
        allowed = [s for s in TILT_SHAPES if s not in INPUT_SHAPES]
        return f"funding_coupling follows a tilt shape that reads returns only {allowed}, got {shape!r}"
    if shape not in planted:
        return f"funding_coupling follows the planted tilt of {shape!r}, which is not planted ({sorted(planted)})"
    if any(s in INPUT_SHAPES for s in planted):
        return "funding_coupling cannot share a market with an input-bound plant (funding_tilt, premium_tilt, ...)"
    if plant_corr:
        return f"funding_coupling follows an unmixed tilt: plant_corr must be 0, got {plant_corr}"
    if not (isinstance(cast(object, c), int | float) and math.isfinite(c) and c > 0.0):
        return f"funding_coupling needs a finite positive size, got {c!r}"
    return None


def _raw_tilts(shapes: Collection[PlantShape], rets: F64, inputs: PlantInputs | None) -> dict[PlantShape, F64]:
    """`_raw_tilt` of every tilt shape in `shapes`, in the order of TILT_SHAPES (the order the mixing sums them)."""
    return {s: _raw_tilt(s, rets, inputs) for s in TILT_SHAPES if s in shapes}


def _mixed_tilts(raw: Mapping[PlantShape, F64], plant_corr: float) -> dict[PlantShape, F64]:
    """The tilts of `raw` (in TILT_SHAPES order) mixed with their common part (`plant_tilts`); `raw` itself when
    nothing is mixed. Never writes into `raw`'s arrays (a fit keeps them for all its steps)."""
    if plant_corr == 0.0 or len(raw) < 2:
        return dict(raw)
    shape_of = next(iter(raw.values())).shape
    n = shape_of[1]
    norm = math.sqrt(sum((0.5 - j / (n - 1)) ** 2 for j in range(n))) if n > 1 else 0.0  # of a full rank row
    common = np.zeros(shape_of)
    for tilt in raw.values():
        common += tilt
    unit = _rescaled(common / len(raw), norm)
    x = mixing_weight(plant_corr, len(raw))
    mixed: dict[PlantShape, F64] = {}
    for shape, tilt in raw.items():
        row = _rescaled(math.sqrt(1.0 - x) * tilt + math.sqrt(x) * unit, norm)
        row[~tilt.any(axis=1)] = 0.0
        mixed[shape] = row
    return mixed


def _planted(
    out: F64, spec: SyntheticSpec, inputs: PlantInputs | None, raw: Mapping[PlantShape, F64] | None = None
) -> F64:
    """The null log returns `out` with every plant of `spec` applied in the fixed order: all tilts, read from
    `out` itself (nothing planted yet) and from `inputs`, added at once; then the slow reversion. `raw`: the
    unmixed tilts `_raw_tilts` read from these same null returns and inputs (a fit keeps them per market: they do
    not depend on the strengths), instead of reading them again."""
    return _planted_tilts(out, spec, inputs, raw)[0]


def _planted_tilts(
    out: F64, spec: SyntheticSpec, inputs: PlantInputs | None, raw: Mapping[PlantShape, F64] | None = None
) -> tuple[F64, dict[PlantShape, F64]]:
    """`_planted`, and the tilts it added (per tilt shape, as mixed; before their strengths): what the funding
    coupling of a settled market reads (fimpl), so that it follows the very tilt the prices carry."""
    strengths: dict[PlantShape, float] = {p.shape: float(p.strength) for p in spec.plants}
    shapes: list[PlantShape] = [s for s in TILT_SHAPES if s in strengths]
    if inputs is not None and inputs.stable is not None and inputs.frame != spec.market_frame:
        # the tag and the calibration follow the spec's frame: inputs of another would plant another market
        raise ValueError(f"the inputs' frame {inputs.frame} is not the spec's market_frame {spec.market_frame}")
    tilts: dict[PlantShape, F64] = {}
    if shapes:
        read: dict[PlantShape, F64] = _raw_tilts(shapes, out, inputs) if raw is None else {s: raw[s] for s in shapes}
        tilts = _mixed_tilts(read, spec.plant_corr)
        added = np.zeros(out.shape)
        for shape in shapes:
            added += strengths[shape] * tilts[shape]
        out = out + added
    slow = strengths.get("slow_reversion", 0.0)
    if slow:
        for k in range(SLOW_BARS, out.shape[0]):  # as the single alpha: against the bars as they came out
            out[k] -= slow * out[k - SLOW_BARS : k].mean(axis=0)
    return out, tilts


def realizable_z(alpha: Alpha, rets: F64) -> float:
    """z (mean / sd * sqrt(T)) on `rets` of the best strategy that can actually be TRADED against the planted alpha
    (A3 review: the old formulas assumed independent symbols and an oracle that knows which hours drift).
    random -> long all symbols equally (the drifting hours are not observable); mechanism -> per symbol, fade the
    last hour (position -sign(r_{t-1})), equal weight; none -> the long-all z (a reference)."""
    pnl = oracle_pnl(alpha, rets)
    sd = float(np.std(pnl, ddof=1))
    return float(np.mean(pnl)) / sd * math.sqrt(pnl.shape[0]) if sd > 0 else 0.0


def oracle_pnl(alpha: Alpha, rets: F64) -> F64:
    """The per-bar pnl of the strategy `realizable_z` scores, on log returns `rets` (T x N): equal weight over all
    symbols, before costs, each position taken from the bars already seen. The last row is the last bar of `rets`;
    the first rows a strategy needs as history are dropped (`cross`: CROSS_VOL_BARS, `slow_reversion`: SLOW_BARS,
    `mechanism`: one)."""
    simple = np.expm1(rets)  # the engine's returns (re-review: z on log returns differs)
    if alpha == "cross":  # long the calm, short the wild, by the volatility of the bars already seen
        pnl = (_calm_tilt(simple) * simple)[CROSS_VOL_BARS:].mean(axis=1)
    elif alpha == "mechanism":
        pnl = (-np.sign(simple[:-1]) * simple[1:]).mean(axis=1)
    elif alpha == "slow_reversion":  # fade the sum of the last SLOW_BARS bars
        past = np.cumsum(simple, axis=0)
        window = past[SLOW_BARS - 1 : -1] - np.vstack([np.zeros((1, simple.shape[1])), past[: -SLOW_BARS - 1]])
        pnl = (-np.sign(window) * simple[SLOW_BARS:]).mean(axis=1)
    else:
        pnl = simple.mean(axis=1)
    return np.asarray(pnl, dtype=np.float64)


def plant_oracle_pnl(
    shape: PlantShape,
    rets: F64,
    *,
    inputs: PlantInputs | None = None,
    planted: Sequence[PlantShape] = (),
    plant_corr: float = 0.0,
) -> F64:
    """One plant's oracle in the form of `oracle_pnl` (equal weight over all symbols, before costs, positions from
    the bars already seen; the first PLANT_WARMUP bars dropped), on the market's log returns `rets` (T x N):
    `slow_reversion` and `cross` are `oracle_pnl`'s; every other tilt shape holds its own tilt, read from the
    market's returns (the oracle sees the planted market, not the null one) or from `inputs`.
    In a market mixed with `plant_corr` > 0 the oracle holds the MIXED tilt of its shape, so it needs the market's
    whole list `planted` (and the inputs of any input shape in it); `slow_reversion` is never mixed. With
    `plant_corr` > 0 a list that does not hold `shape` itself is refused: it is not that market's list, and the
    call would score the unmixed tilt without saying so."""
    _known_shape(shape)
    for other in planted:
        _known_shape(other)
    if not (math.isfinite(plant_corr) and 0.0 <= plant_corr < 1.0):
        raise ValueError(f"plant_corr must be in [0, 1), got {plant_corr}")
    if plant_corr and shape not in planted:
        raise ValueError(f"plant_corr {plant_corr}: `planted` must be the market's list and hold {shape!r} itself")
    if shape == "slow_reversion":
        return oracle_pnl("slow_reversion", rets)
    listed: list[PlantShape] = [s for s in TILT_SHAPES if s == shape or s in planted] if plant_corr else [shape]
    if shape == "cross" and len(listed) < 2:
        return oracle_pnl("cross", rets)
    simple = np.expm1(rets)
    tilt = plant_tilts(listed, simple, inputs=inputs, plant_corr=plant_corr)[shape]
    return np.asarray((tilt * simple)[PLANT_WARMUP[shape] :].mean(axis=1), dtype=np.float64)


def plant_oracle_pnls(
    rets: F64,
    planted: Sequence[PlantShape],
    *,
    inputs: PlantInputs | None = None,
    plant_corr: float = 0.0,
) -> dict[PlantShape, F64]:
    """The oracle of EVERY plant of a market at once (`planted` = the market's list): per shape bit for bit
    `plant_oracle_pnl(shape, rets, inputs=inputs, planted=planted, plant_corr=plant_corr)`, but the market's tilts
    are read once for all shapes (`plant_oracle_pnl` reads every listed tilt again for each shape)."""
    return _oracle_pnls(rets, planted, inputs=inputs, plant_corr=plant_corr, kept={})


def _oracle_pnls(
    rets: F64,
    planted: Sequence[PlantShape],
    *,
    inputs: PlantInputs | None,
    plant_corr: float,
    kept: Mapping[PlantShape, F64],
) -> dict[PlantShape, F64]:
    """`plant_oracle_pnls`; `kept`: raw tilts of input shapes already read from these `inputs` (an input shape's
    tilt reads the inputs only, never the returns, so the tilt a fit read from the null market is the oracle's). A
    market shape also reads the returns: its oracle reads them from the planted market, never from `kept`."""
    for shape in planted:
        _known_shape(shape)
    if len(set(planted)) != len(planted):
        raise ValueError(f"a shape is planted more than once: {sorted(planted)}")
    if not (math.isfinite(plant_corr) and 0.0 <= plant_corr < 1.0):
        raise ValueError(f"plant_corr must be in [0, 1), got {plant_corr}")
    out: dict[PlantShape, F64] = {}
    if "slow_reversion" in planted:
        out["slow_reversion"] = oracle_pnl("slow_reversion", rets)
    listed: list[PlantShape] = [s for s in TILT_SHAPES if s in planted]
    if not listed:
        return out
    simple = np.expm1(rets)

    def raw_of(shape: PlantShape) -> F64:
        reads_inputs_only = shape in INPUT_SHAPES and shape not in MARKET_SHAPES
        return kept[shape] if shape in kept and reads_inputs_only else _raw_tilt(shape, simple, inputs)

    if plant_corr and len(listed) >= 2:  # the oracles hold the mixed tilts of the market's whole list
        tilts = _mixed_tilts({s: raw_of(s) for s in listed}, plant_corr)
        for shape in listed:
            out[shape] = np.asarray((tilts[shape] * simple)[PLANT_WARMUP[shape] :].mean(axis=1), dtype=np.float64)
        return out
    for shape in listed:  # each oracle holds its own unmixed tilt (`plant_oracle_pnl` with a list of one)
        if shape == "cross":
            out[shape] = oracle_pnl("cross", rets)
        else:
            out[shape] = np.asarray((raw_of(shape) * simple)[PLANT_WARMUP[shape] :].mean(axis=1), dtype=np.float64)
    return out


def combined_oracle_pnl(pnls: Mapping[PlantShape, F64], weights: Mapping[PlantShape, float]) -> F64:
    """The combined oracle: the plants' oracle pnl added with pre-fixed weights (one per plant, each finite and
    >= 0, summing to 1). The series are aligned on their LAST bar; the longest warm-up decides the first."""
    if not pnls:
        raise ValueError("no plant to combine")
    if set(weights) != set(pnls):
        raise ValueError(f"one weight per plant: plants {sorted(pnls)}, weights {sorted(weights)}")
    values = [float(weights[s]) for s in pnls]
    if not all(math.isfinite(w) and w >= 0 for w in values):
        raise ValueError(f"every weight must be finite and >= 0, got {dict(weights)}")
    if abs(sum(values) - 1.0) > 1e-9:
        raise ValueError(f"the weights must sum to 1, got {sum(values)}")
    bars = min(p.shape[0] for p in pnls.values())
    total = np.zeros(bars)
    for shape in PLANT_ORDER:
        if shape in pnls:
            total += float(weights[shape]) * pnls[shape][pnls[shape].shape[0] - bars :]
    return total


def _z(pnl: F64) -> float:
    """mean / sd x sqrt(T) of a pnl series (0 when it does not vary), as `realizable_z` scores an oracle."""
    sd = float(np.std(pnl, ddof=1)) if pnl.shape[0] > 1 else 0.0
    return float(np.mean(pnl)) / sd * math.sqrt(pnl.shape[0]) if sd > 0 else 0.0


def _bisect_strength(
    mean_z: Callable[[float], float],
    z: float,
    *,
    hi: float,
    widen: bool,
    iters: int,
    label: str,
    limit: float = 1.0,
) -> float:
    """The smallest strength (to `iters` halvings) whose `mean_z` reaches `z`: `hi` is doubled while it is below
    the target and under `limit` (`widen`), then [0, hi] is bisected. A target the bracket does not hold is
    refused."""
    lo = 0.0
    while widen and mean_z(hi) < z and hi < limit:  # widen until the target is bracketed
        hi *= 2
    at_lo, at_hi = mean_z(lo), mean_z(hi)
    if not at_lo < z <= at_hi:
        raise ValueError(f"calibration cannot reach z={z} for {label} (z at {lo}: {at_lo:.2f}, at {hi}: {at_hi:.2f})")
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        if mean_z(mid) < z:
            lo = mid
        else:
            hi = mid
    return hi


def calibrate_strength(
    alpha: Alpha,
    z: float,
    closes: F64,
    *,
    holdout_hours: int,
    draws: int = 8,
    seed: int = 0,
    block_len: int = 24,
    iters: int = 40,
    null: NullKind = "bootstrap",
) -> float:
    """The strength at which the tradable strategy of `realizable_z` reaches `z` on average over `draws` synthetic
    holdouts of `holdout_hours` built with `null` (bisection; ADR-043). The z is the GROSS (before cost) hourly
    z of that strategy (long all / fade the last hour), not a daily net SR. An unreachable target is refused."""
    if alpha == "none" or z <= 0:
        return 0.0

    def mean_z(strength: float) -> float:
        zs = [
            realizable_z(
                alpha,
                synthetic_returns(
                    closes,
                    SyntheticSpec(
                        alpha=alpha, strength=strength, block_len=block_len, hours=holdout_hours + 1, null=null
                    ),
                    np.random.default_rng(seed + i),
                ),
            )
            for i in range(draws)
        ]
        return float(np.mean(zs))

    # per-bar drift (random) or tilt (cross) start at 0.01 and widen; the mechanism's coefficient stays below 1
    mechanism = alpha == "mechanism"
    return _bisect_strength(mean_z, z, hi=0.9 if mechanism else 0.01, widen=not mechanism, iters=iters, label=alpha)


def hourly_closes(panel: Panel) -> tuple[list[str], NDArray[np.int64], F64]:
    """(symbols, decision grid, close matrix T x N) from a panel's as-of bars (NaN where no bar)."""
    frame = panel.frame.select("symbol", "decision_ns", "close").sort(["decision_ns", "symbol"])
    symbols = sorted(set(frame["symbol"].to_list()))
    wide = frame.pivot(on="symbol", index="decision_ns", values="close").sort("decision_ns")
    grid = wide["decision_ns"].to_numpy().astype(np.int64)
    closes = np.column_stack([wide[s].to_numpy().astype(np.float64) for s in symbols])
    return symbols, grid, closes


def synthetic_returns(
    closes: F64, spec: SyntheticSpec, rng: np.random.Generator, *, inputs: PlantInputs | None = None
) -> F64:
    """Block-bootstrapped log returns (T-1 x N) with the planted alpha applied, or every plant of `spec.plants`
    (`inputs`: what the input-bound shapes read; needed only when one is planted, never drawn from `rng`)."""
    return _returns_and_tilts(closes, spec, rng, inputs)[0]


def _returns_and_tilts(
    closes: F64, spec: SyntheticSpec, rng: np.random.Generator, inputs: PlantInputs | None
) -> tuple[F64, dict[PlantShape, F64]]:
    """`synthetic_returns`, and the tilts its plants added (`_planted_tilts`; empty for a single alpha or no plant)."""
    logp = np.log(np.where(np.isnan(closes), np.nan, closes))
    rets = np.diff(logp, axis=0)
    rets = np.nan_to_num(rets, nan=0.0)
    # every null starts from CENTRED SIMPLE returns (the engine trades simple returns): resampling raw returns
    # planted each symbol's drift (A3 review 1), and centring log returns still left a sigma^2/2 arithmetic drift
    # that a high-vs-low volatility long/short harvests (re-review); resampling and the sign flip act on simple
    # returns, converted back to log returns for the price path
    rets = np.expm1(rets)
    rets = rets - rets.mean(axis=0)
    source = rets.shape[0]
    t = source if spec.hours is None else spec.hours - 1
    path_rng, sign_rng, pick_rng = _streams(rng, 3) if spec.prefix_stable else (rng, rng, rng)
    if spec.null in CLIPPED_NULLS:
        out = clipped_null_rows(rets, t, spec, path_rng, sign_rng)
    else:
        if spec.null == "permute":
            idx = _permutation_path(source, t, spec.block_len, rng)
        elif spec.prefix_stable:
            idx = _stable_bootstrap_path(source, t, spec.block_len, path_rng)
        elif spec.hours is None and spec.null == "bootstrap":
            idx = stationary_bootstrap_indices(source, spec.block_len, 1, rng)[0]  # the v2.1 path, unchanged
        else:
            idx = _bootstrap_path(source, t, spec.block_len, rng)
        out = rets[idx].copy()
        if spec.null == "signflip":
            signs = np.where(sign_rng.random(t // spec.block_len + 1) < 0.5, -1.0, 1.0)
            out *= np.repeat(signs, spec.block_len)[:t, None]
    out = np.log1p(np.maximum(out, -0.99))  # back to log returns (a -100 % hour cannot exist)
    if spec.plants:  # several signals (never together with an alpha); the null draws above are the same
        return _planted_tilts(out, spec, inputs)
    if spec.alpha == "random" and spec.strength:
        picks = pick_rng.integers(0, 5, size=t)  # a random fifth of the hours carries a drift
        hours = np.equal(picks, 0)
        out[hours] += spec.strength
    elif spec.alpha == "mechanism" and spec.strength:
        for k in range(1, t):  # tomorrow leans against today: a mean-reversion mechanism
            out[k] -= spec.strength * out[k - 1]
    elif spec.alpha == "slow_reversion" and spec.strength:
        for k in range(SLOW_BARS, t):  # lean against the mean of the last few bars (as they came out, alpha included)
            out[k] -= spec.strength * out[k - SLOW_BARS : k].mean(axis=0)
    elif spec.alpha == "cross" and spec.strength:
        # the tilt is read from the null returns (not from the returns it changes), so its size does not feed back
        out += spec.strength * _calm_tilt(out)
    return out, {}


def clip_and_centre(rets: F64, *, winsor: float = WINSOR, rounds: int = 100) -> F64:
    """Per column: clip at +-`winsor`, centre, and repeat while the centring moved a value past the clip (one
    +448 % cell clipped to 0.99 shifts its column's mean, and the shift moves the clipped value out again). The
    result has mean 0 and every |value| <= `winsor` (up to 1e-12). Not reaching both within `rounds` is refused."""
    base = rets
    for _ in range(rounds):
        base = np.clip(base, -winsor, winsor)
        base = base - base.mean(axis=0)
        if float(np.max(np.abs(base), initial=0.0)) <= winsor + 1e-12:
            return np.clip(base, -winsor, winsor)
    raise ValueError(f"clip at +-{winsor} and centring did not converge in {rounds} rounds")


def clipped_null_rows(
    rets: F64, t: int, spec: SyntheticSpec, path_rng: np.random.Generator, sign_rng: np.random.Generator
) -> F64:
    """The `t` simple-return rows of a harness v2 null (ADR-071 decision 1, ADR-074 decision 3) from the CENTRED
    simple returns `rets`: clip at +-WINSOR, centre again, draw the path, apply the sign. Every value stays inside
    +-WINSOR after any sign, so the log conversion's -0.99 floor never acts and a sign flip is exact. With
    `prefix_stable` the path and the signs come from their own streams and are drawn in order (row by row, block by
    block), so a longer market starts with the shorter one."""
    base = clip_and_centre(rets)
    block_len = 1 if spec.null == "block1" else spec.block_len
    idx, starts = bootstrap_blocks(base.shape[0], t, block_len, path_rng, stable=spec.prefix_stable)
    out = base[idx].copy()
    if spec.null == "neutral":  # one sign per row, common to all symbols
        out *= np.where(sign_rng.random(t) < 0.5, -1.0, 1.0)[:, None]
    elif spec.null == "blocksign":  # one sign per path block, common to all symbols
        signs = np.where(sign_rng.random(int(starts.sum())) < 0.5, -1.0, 1.0)
        out *= signs[np.cumsum(starts) - 1][:, None]
    return out


@dataclass(frozen=True, slots=True)
class StrengthZero:
    """ADR-071 decision 5: the oracle z of `alpha` on `draws` null holdouts with nothing planted."""

    alpha: Alpha
    null: NullKind
    draws: int
    mean: float
    se: float

    @property
    def valid(self) -> bool:
        return strength_zero_valid(self.mean, self.se)


def strength_zero_valid(
    mean: float, se: float, *, limit: float = STRENGTH_ZERO_LIMIT, q: float = STRENGTH_ZERO_Q
) -> bool:
    """A v2 harness is valid only when the interval mean -+ q se of the strength-0 oracle mean lies inside
    [-limit, +limit], both ends included (ADR-071 addendum 4, harness v2.1: q = the 99 % two-sided normal
    quantile). A non-finite value or a negative se is invalid.
    Until addendum 4 the rule was "|mean| <= limit and |mean| <= 2 se": at 200 draws that fails about 5 % of the
    time per alpha with no bias at all, and with more draws it starts to fail on a harmless +0.01."""
    if not (math.isfinite(mean) and math.isfinite(se)) or se < 0:
        return False
    return mean - q * se >= -limit and mean + q * se <= limit


def strength_zero(
    alpha: Alpha,
    closes: F64,
    *,
    holdout_hours: int,
    draws: int = 200,
    seed: int = 0,
    block_len: int = 24,
    null: NullKind = "neutral",
    prefix_stable: bool = False,
) -> StrengthZero:
    """The `realizable_z` of `alpha`'s tradable strategy on `draws` null markets of `holdout_hours` without any
    planted alpha (seeds `seed`..`seed + draws - 1`, as `calibrate_strength` draws its markets): its mean and
    standard error."""
    if draws < 2:
        raise ValueError(f"strength_zero needs >= 2 draws, got {draws}")
    spec = SyntheticSpec(block_len=block_len, hours=holdout_hours + 1, null=null, prefix_stable=prefix_stable)
    zs = np.array(
        [realizable_z(alpha, synthetic_returns(closes, spec, np.random.default_rng(seed + i))) for i in range(draws)]
    )
    return StrengthZero(
        alpha=alpha,
        null=null,
        draws=draws,
        mean=float(zs.mean()),
        se=float(zs.std(ddof=1) / math.sqrt(draws)),
    )


def planted_z(
    alpha: Alpha,
    closes: F64,
    *,
    strength: float,
    holdout_hours: int,
    draws: int,
    seed: int,
    block_len: int,
    null: NullKind,
    prefix_stable: bool,
) -> tuple[float, float]:
    """(mean, standard error) of the oracle z of `alpha` on `draws` markets planted with `strength`, drawn as
    `strength_zero` draws its markets (at strength 0 it is that measurement). The calibration check: a strength
    `calibrate_strength` fitted on a few markets is measured here on many fresh ones."""
    if draws < 2:
        raise ValueError(f"planted_z needs >= 2 draws, got {draws}")
    spec = SyntheticSpec(
        alpha=alpha if strength else "none",
        strength=strength,
        block_len=block_len,
        hours=holdout_hours + 1,
        null=null,
        prefix_stable=prefix_stable,
    )
    zs = np.array(
        [realizable_z(alpha, synthetic_returns(closes, spec, np.random.default_rng(seed + i))) for i in range(draws)]
    )
    return float(zs.mean()), float(zs.std(ddof=1) / math.sqrt(draws))


def annual_sr_to_z(annual_sr: float, days: int) -> float:
    """The z (mean / sd x sqrt(days)) of `days` daily returns whose annualised Sharpe ratio is `annual_sr`, on the
    365-day year of `search.multiplicity` (`periods = 365`): annual 0.5 / 0.75 / 1.0 over 700 days = z 0.69 /
    1.04 / 1.38."""
    if not math.isfinite(annual_sr):
        raise ValueError(f"annual_sr must be finite, got {annual_sr}")
    if days < 1:
        raise ValueError(f"days must be >= 1, got {days}")
    return annual_sr / math.sqrt(365) * math.sqrt(days)


# The brackets of the strength fits, named so that a settings digest can carry them: the first upper bound is
# doubled while the target lies above it and the bound is under the limit; a target still outside is refused.
PLANT_STRENGTH_START = 0.01  # `calibrate_plant`: a plant's strength (as `calibrate_strength` starts a tilt)
PLANT_STRENGTH_LIMIT = 1.0
PLANT_SCALE_START = 1.0  # `calibrate_plants_scale`: the common multiplier of strengths already fitted alone
PLANT_SCALE_LIMIT = 64.0


def _daily_bars(fit: str, timeframe_ns: int) -> None:
    """The fits turn bars into days for the target z (one bar a day): other bars are refused."""
    if timeframe_ns != DAY_NS:
        raise ValueError(
            f"{fit} counts one bar a day for the target z: it needs daily bars (timeframe_ns {DAY_NS}),"
            f" got {timeframe_ns}"
        )


@dataclass(frozen=True, slots=True)
class _Draw:
    """One market of a fit before anything is planted: what does not depend on the strengths being tried."""

    null: F64  # the null log returns of the market's seed; planted on a copy, never changed
    inputs: PlantInputs | None  # only the matrices the planted shapes read (the other is an empty array)
    # the unmixed tilt of every planted tilt shape read from `null` and `inputs` (`_raw_tilts`): what the planting
    # reads at every strength, and for an input shape also its oracle's tilt; read-only arrays
    raw: dict[PlantShape, F64]


def _draw(closes: F64, spec: SyntheticSpec, seed: int, timeframe_ns: int) -> _Draw:
    """Market `seed` of `spec` without its plants: the null returns `synthetic_returns` plants `spec` on (the same
    draws: the spec without plants ends where the planting starts), when a planted shape reads them the inputs of
    the seed as `synthetic_panel` draws them on bars of `timeframe_ns`, and the unmixed tilts of the planted tilt
    shapes read from both (they do not depend on the strengths)."""
    null = synthetic_returns(closes, replace(spec, plants=(), plant_corr=0.0), np.random.default_rng(seed))
    read = {p.shape for p in spec.plants} & INPUT_SHAPES
    inputs: PlantInputs | None = None
    if read:
        full = null_plant_inputs(
            closes.shape[1],
            null.shape[0] + 1,
            seed=seed,
            timeframe_ns=timeframe_ns,
            prefix_stable=spec.prefix_stable,
            market_frame=spec.market_frame,
        )
        unread = np.zeros((0, 0))
        inputs = PlantInputs(
            premium=full.premium if "premium_tilt" in read else unread,
            funding=full.funding if "funding_tilt" in read else unread,
            stable=full.stable if read & MARKET_SHAPES else None,
            frame=full.frame,
        )
    raw = _raw_tilts({p.shape for p in spec.plants}, null, inputs)
    for tilt in raw.values():
        tilt.setflags(write=False)
    return _Draw(null, inputs, raw)


def _oracle_zs(draw: _Draw, spec: SyntheticSpec) -> dict[PlantShape, float]:
    """The oracle z of every plant of `spec` on the market of `draw` planted with `spec` (bit for bit the market
    `synthetic_returns` gives that spec and seed: the same null returns, the same planting)."""
    rets = _planted(draw.null.copy(), spec, draw.inputs, draw.raw)
    planted: set[PlantShape] = {p.shape for p in spec.plants}
    shapes: tuple[PlantShape, ...] = tuple(s for s in PLANT_ORDER if s in planted)
    pnls = _oracle_pnls(rets, shapes, inputs=draw.inputs, plant_corr=spec.plant_corr, kept=draw.raw)
    return {s: _z(pnls[s]) for s in shapes}


def calibrate_plant(
    shape: PlantShape,
    annual_sr: float,
    closes: F64,
    *,
    days: int,
    draws: int,
    seed: int,
    block_len: int,
    null: NullKind,
    prefix_stable: bool,
    timeframe_ns: int,
    iters: int,
    market_frame: MarketFrame = DEFAULT_MARKET_FRAME,
) -> float:
    """The strength at which `shape`, planted ALONE, gives its oracle (`plant_oracle_pnl`, before costs) an annual
    SR of `annual_sr` on average over `draws` markets of `days` daily bars (seeds `seed`..`seed + draws - 1`, the
    inputs of an input shape drawn as `synthetic_panel` draws them on bars of `timeframe_ns`): the target is the z
    of `annual_sr_to_z`, found by the bisection of `calibrate_strength` from PLANT_STRENGTH_START (`iters`
    halvings). A target <= 0 and a target no strength up to PLANT_STRENGTH_LIMIT brackets are refused. The numbers
    of markets and halvings have no default: a z of 0.7 to 1.4 against a spread of about 1 a market needs hundreds
    (the registration's number).
    Memory: every market's null returns are drawn once and kept for the whole fit (days x symbols x 8 bytes a
    draw), for an input shape the one input matrix it reads (as much again), and for a tilt shape its tilt read
    from the null market (as much again); each step plants on a copy. Daily bars only (`timeframe_ns` DAY_NS)."""
    _known_shape(shape)
    if not (math.isfinite(annual_sr) and annual_sr > 0):
        raise ValueError(f"annual_sr must be finite and > 0, got {annual_sr}")
    if draws < 1:
        raise ValueError(f"calibrate_plant needs >= 1 draws, got {draws}")
    _daily_bars("calibrate_plant", timeframe_ns)
    z = annual_sr_to_z(annual_sr, days)
    bare = SyntheticSpec(
        block_len=block_len, hours=days + 1, null=null, prefix_stable=prefix_stable, market_frame=market_frame
    )
    kept = [_draw(closes, replace(bare, plants=(Plant(shape, 0.0),)), seed + i, timeframe_ns) for i in range(draws)]

    def mean_z(strength: float) -> float:
        spec = replace(bare, plants=(Plant(shape, strength),))
        return float(np.array([_oracle_zs(d, spec)[shape] for d in kept]).mean())

    return _bisect_strength(
        mean_z,
        z,
        hi=PLANT_STRENGTH_START,
        widen=True,
        iters=iters,
        label=f"plant {shape}",
        limit=PLANT_STRENGTH_LIMIT,
    )


@dataclass(frozen=True, slots=True)
class PlantsScale:
    """`calibrate_plants_scale`: the common multiplier of the spec's strengths and, at it, every plant's mean oracle
    z beside its target z (the registration reports how far each plant is from its own target)."""

    multiplier: float
    mean_z: dict[PlantShape, float]
    target_z: dict[PlantShape, float]

    def ratios(self) -> dict[PlantShape, float]:
        """mean z / target z per plant; their mean is 1 to the bisection's resolution."""
        return {s: self.mean_z[s] / self.target_z[s] for s in self.target_z}


def calibrate_plants_scale(
    spec: SyntheticSpec,
    targets: Mapping[PlantShape, float],
    closes: F64,
    *,
    draws: int,
    seed: int,
    iters: int,
    timeframe_ns: int,
) -> PlantsScale:
    """ONE multiplier m for all the strengths of `spec.plants`, fitted on markets with ALL the plants together and
    the spec's `plant_corr`: the m at which the mean over the plants of (mean oracle z / target z) is 1, the mean
    oracle z taken over `draws` markets of `spec` with every strength x m (seeds `seed`..`seed + draws - 1`, inputs
    as `synthetic_panel` draws them on bars of `timeframe_ns`), the target z of a plant = `annual_sr_to_z` of its
    annual SR in `targets` over the market's bars (`spec.hours` - 1, one bar a day).
    Why: strengths fitted alone (`calibrate_plant`) are too strong in a mixed market, where every oracle also earns
    part of what the other plants pay, and plants also work on each other without mixing. One multiplier keeps the
    proportions of the strengths; it does NOT bring each plant to its own target (see `PlantsScale.ratios`).
    Bisection as `calibrate_plant`, from PLANT_SCALE_START up to PLANT_SCALE_LIMIT; a mean ratio that no m in that
    range brackets is refused (so is a spec whose strengths are all 0). Memory: a market's null returns, the
    input matrices its plants read and one tilt per tilt plant read from the null market (each days x symbols x 8
    bytes) are kept for the whole fit. Daily bars only (`timeframe_ns` DAY_NS)."""
    if not spec.plants:
        raise ValueError("calibrate_plants_scale: the spec has no plant")
    planted: set[PlantShape] = {p.shape for p in spec.plants}
    shapes: tuple[PlantShape, ...] = tuple(s for s in PLANT_ORDER if s in planted)
    if set(targets) != planted:
        raise ValueError(f"one target per plant: plants {sorted(planted)}, targets {sorted(targets)}")
    for shape in shapes:
        if not (math.isfinite(targets[shape]) and targets[shape] > 0):
            raise ValueError(f"annual_sr must be finite and > 0, got {targets[shape]} for {shape}")
    if draws < 1:
        raise ValueError(f"calibrate_plants_scale needs >= 1 draws, got {draws}")
    if spec.hours is None:
        raise ValueError("calibrate_plants_scale needs the spec's hours (the days of the target z)")
    _daily_bars("calibrate_plants_scale", timeframe_ns)
    target_z: dict[PlantShape, float] = {s: annual_sr_to_z(targets[s], spec.hours - 1) for s in shapes}
    kept = [_draw(closes, spec, seed + i, timeframe_ns) for i in range(draws)]

    def mean_zs(multiplier: float) -> dict[PlantShape, float]:
        scaled = replace(spec, plants=tuple(Plant(p.shape, p.strength * multiplier) for p in spec.plants))
        table = np.array([[zs[s] for s in shapes] for zs in (_oracle_zs(d, scaled) for d in kept)])
        return {s: float(table[:, k].mean()) for k, s in enumerate(shapes)}

    def mean_ratio(multiplier: float) -> float:
        zs = mean_zs(multiplier)
        return float(np.mean([zs[s] / target_z[s] for s in shapes]))

    multiplier = _bisect_strength(
        mean_ratio,
        1.0,
        hi=PLANT_SCALE_START,
        widen=True,
        iters=iters,
        label="the plants' common multiplier (the target is the mean of z / target z)",
        limit=PLANT_SCALE_LIMIT,
    )
    return PlantsScale(multiplier, mean_zs(multiplier), target_z)


PLANT_EACH_STEP = 2.0  # `calibrate_plants_each`: the most a full step moves a strength (and a losing plant's raise)
PLANT_EACH_DAMP = 0.5  # the power a full step is taken to: undamped, plants that work on each other cycle


@dataclass(frozen=True, slots=True)
class EachStep:
    """One evaluation of `calibrate_plants_each`: mean z / target z and strength / start strength per plant."""

    step: int
    ratios: dict[PlantShape, float]
    over_start: dict[PlantShape, float]

    def text(self) -> str:
        cells = ", ".join(f"{s} {self.ratios[s]:.2f} at x{self.over_start[s]:.2f}" for s in self.ratios)
        return f"step {self.step}: {cells}"


class PlantFitError(ValueError):
    """`calibrate_plants_each` found no strengths (cannot reach / did not converge); `trace` is how it went. A
    ValueError as the other fits raise, but its own type: a caller can tell a failed fit from a refused input."""

    def __init__(self, reason: str, trace: Sequence[EachStep]) -> None:
        self.trace: tuple[EachStep, ...] = tuple(trace)
        path = "; ".join(t.text() for t in self.trace)
        super().__init__(f"{reason} (z / target at x the start strength: {path})")


@dataclass(frozen=True, slots=True)
class PlantsEach:
    """`calibrate_plants_each`: every plant's own strength and, at them, its mean oracle z beside its target z;
    `trace` holds every evaluation, the last one the result."""

    strengths: dict[PlantShape, float]
    mean_z: dict[PlantShape, float]
    target_z: dict[PlantShape, float]
    iterations: int
    trace: tuple[EachStep, ...]

    def ratios(self) -> dict[PlantShape, float]:
        """mean z / target z per plant; each within the fit's tolerance of 1."""
        return {s: self.mean_z[s] / self.target_z[s] for s in self.target_z}


def calibrate_plants_each(
    spec: SyntheticSpec,
    targets: Mapping[PlantShape, float],
    closes: F64,
    *,
    draws: int,
    seed: int,
    iters: int,
    tolerance: float,
    timeframe_ns: int,
) -> PlantsEach:
    """EVERY plant's own strength, fitted on markets with ALL the plants of `spec` together and its `plant_corr`:
    the strengths at which each plant's mean oracle z is within `tolerance` (a fraction) of its own target z, the
    means over `draws` markets (seeds `seed`..`seed + draws - 1`, inputs as `synthetic_panel` draws them on bars of
    `timeframe_ns`), a target z = `annual_sr_to_z` of the plant's annual SR in `targets` over `spec.hours` - 1 days.
    Why: `calibrate_plants_scale` moves one multiplier and brings only the MEAN of z / target to 1; when the plants
    work on each other (the slow reversion against the momentum tilt) one plant can sit far below its target, even
    negative, and the others far above (E7's first trial setup, 2026-12-22).
    How: from the spec's strengths (fitted alone), at most `iters` steps on all strengths at once; the full step
    of a plant is target z / mean z, held to [1 / PLANT_EACH_STEP, PLANT_EACH_STEP] (a plant whose mean z is <= 0:
    PLANT_EACH_STEP), and the step taken is the full one to the power PLANT_EACH_DAMP: with full steps two plants
    that work against each other overshoot and cycle between two points although a solution exists.
    Refused as plain ValueError: bad inputs, a strength of 0. Failed as PlantFitError (with the trace of every
    evaluation): a strength that leaves [start / PLANT_SCALE_LIMIT, start x PLANT_SCALE_LIMIT] ("cannot reach":
    above = no strength gives the target, below = the other plants alone already pay this oracle more than its
    target), no solution within `iters` steps ("did not converge"; the strengths after the last step are evaluated
    too). Nothing is returned that is outside the tolerance. Memory as `calibrate_plants_scale`. Daily bars only."""
    if not spec.plants:
        raise ValueError("calibrate_plants_each: the spec has no plant")
    planted: set[PlantShape] = {p.shape for p in spec.plants}
    shapes: tuple[PlantShape, ...] = tuple(s for s in PLANT_ORDER if s in planted)
    if set(targets) != planted:
        raise ValueError(f"one target per plant: plants {sorted(planted)}, targets {sorted(targets)}")
    for shape in shapes:
        if not (math.isfinite(targets[shape]) and targets[shape] > 0):
            raise ValueError(f"annual_sr must be finite and > 0, got {targets[shape]} for {shape}")
    if draws < 1:
        raise ValueError(f"calibrate_plants_each needs >= 1 draws, got {draws}")
    if iters < 1:
        raise ValueError(f"calibrate_plants_each needs >= 1 iters, got {iters}")
    if not (math.isfinite(tolerance) and 0 < tolerance < 1):
        raise ValueError(f"tolerance must be in (0, 1), got {tolerance}")
    if spec.hours is None:
        raise ValueError("calibrate_plants_each needs the spec's hours (the days of the target z)")
    _daily_bars("calibrate_plants_each", timeframe_ns)
    start: dict[PlantShape, float] = {p.shape: p.strength for p in spec.plants}
    for shape in shapes:
        if not start[shape] > 0:
            raise ValueError(f"calibration cannot reach the target of {shape}: its strength is {start[shape]}")
    target_z: dict[PlantShape, float] = {s: annual_sr_to_z(targets[s], spec.hours - 1) for s in shapes}
    kept = [_draw(closes, spec, seed + i, timeframe_ns) for i in range(draws)]

    def mean_zs(strengths: Mapping[PlantShape, float]) -> dict[PlantShape, float]:
        at = replace(spec, plants=tuple(Plant(p.shape, strengths[p.shape]) for p in spec.plants))
        table = np.array([[zs[s] for s in shapes] for zs in (_oracle_zs(d, at) for d in kept)])
        return {s: float(table[:, k].mean()) for k, s in enumerate(shapes)}

    strengths = dict(start)
    trace: list[EachStep] = []
    for step in range(iters + 1):
        zs = mean_zs(strengths)
        ratios: dict[PlantShape, float] = {s: zs[s] / target_z[s] for s in shapes}
        trace.append(EachStep(step, ratios, {s: strengths[s] / start[s] for s in shapes}))
        if all(abs(ratios[s] - 1.0) <= tolerance for s in shapes):
            return PlantsEach(strengths, zs, target_z, step, tuple(trace))
        if step == iters:
            break
        for shape in shapes:
            full = target_z[shape] / zs[shape] if zs[shape] > 0 else PLANT_EACH_STEP
            strengths[shape] *= min(max(full, 1.0 / PLANT_EACH_STEP), PLANT_EACH_STEP) ** PLANT_EACH_DAMP
            if not start[shape] / PLANT_SCALE_LIMIT <= strengths[shape] <= start[shape] * PLANT_SCALE_LIMIT:
                side = "above" if strengths[shape] > start[shape] else "below"
                raise PlantFitError(
                    f"calibration cannot reach z={target_z[shape]:.2f} for {shape} in the mixed market: its strength "
                    f"went {side} {PLANT_SCALE_LIMIT:g} x the strength it started from (mean z {zs[shape]:.2f}; "
                    "below = the other plants alone already pay its oracle more than the target)",
                    trace,
                )
    raise PlantFitError(f"the fit of each plant did not converge in {iters} steps", trace)


@dataclass(frozen=True, slots=True)
class PlantZero:
    """The oracle z of `shape` on `draws` markets with nothing planted: its mean and standard error."""

    shape: PlantShape
    null: NullKind
    draws: int
    mean: float
    se: float

    def interval(self, q: float) -> tuple[float, float]:
        """mean -+ q se (q: a two-sided normal quantile the caller fixes)."""
        return self.mean - q * self.se, self.mean + q * self.se

    def valid(self, *, limit: float, q: float) -> bool:
        """Whether that interval lies inside [-limit, +limit] (`strength_zero_valid`; no default: E7's targets are
        too small for the 0.2 of ADR-071, the registration fixes the limit)."""
        return strength_zero_valid(self.mean, self.se, limit=limit, q=q)


def plant_zero(
    shape: PlantShape,
    closes: F64,
    *,
    days: int,
    draws: int,
    seed: int,
    block_len: int,
    null: NullKind,
    prefix_stable: bool,
    timeframe_ns: int,
    market_frame: MarketFrame = DEFAULT_MARKET_FRAME,
) -> PlantZero:
    """`strength_zero` for a plant shape: the oracle of `shape` on `draws` null markets of `days` bars (seeds
    `seed`..`seed + draws - 1`, as `calibrate_plant` draws them), nothing planted. A market is built, scored and
    dropped before the next one."""
    _known_shape(shape)
    if draws < 2:
        raise ValueError(f"plant_zero needs >= 2 draws, got {draws}")
    spec = SyntheticSpec(
        block_len=block_len,
        hours=days + 1,
        null=null,
        prefix_stable=prefix_stable,
        plants=(Plant(shape, 0.0),),
        market_frame=market_frame,
    )
    zs = np.array([_oracle_zs(_draw(closes, spec, seed + i, timeframe_ns), spec)[shape] for i in range(draws)])
    return PlantZero(shape, null, draws, float(zs.mean()), float(zs.std(ddof=1) / math.sqrt(draws)))


@dataclass(frozen=True, slots=True)
class PlantedCheck:
    """What `planted_check` measured on `draws` markets with every plant of a spec: per plant the mean and standard
    error of its oracle z, the same for the combined oracle, and `corr[a][b]` = the correlation of the oracle pnl of
    `shapes[a]` and `shapes[b]`, averaged over the markets."""

    shapes: tuple[PlantShape, ...]
    draws: int
    mean_z: dict[PlantShape, float]
    se_z: dict[PlantShape, float]
    combined_mean: float
    combined_se: float
    corr: tuple[tuple[float, ...], ...]


def planted_check(
    closes: F64,
    spec: SyntheticSpec,
    *,
    draws: int,
    seed: int,
    weights: Mapping[PlantShape, float],
    timeframe_ns: int,
) -> PlantedCheck:
    """The calibration check of a market with several plants: `draws` markets of `spec` (seeds `seed`..`seed +
    draws - 1`, inputs as `synthetic_panel` draws them on bars of `timeframe_ns`), on each the oracle of every
    plant (`plant_oracle_pnl`, with the spec's mixing), the combined oracle (`combined_oracle_pnl` with `weights`)
    and the pairwise correlation of the oracles' pnl on their common bars. The numbers are for the registration
    document; nothing here judges them."""
    if not spec.plants:
        raise ValueError("planted_check: the spec has no plant")
    if draws < 2:
        raise ValueError(f"planted_check needs >= 2 draws, got {draws}")
    planted: set[PlantShape] = {p.shape for p in spec.plants}
    shapes: tuple[PlantShape, ...] = tuple(s for s in PLANT_ORDER if s in planted)
    if set(weights) != planted:
        raise ValueError(f"one weight per plant: plants {sorted(planted)}, weights {sorted(weights)}")
    rows = closes.shape[0] if spec.hours is None else spec.hours  # decisions = bars + 1
    with_inputs = bool(planted & INPUT_SHAPES)
    zs: list[list[float]] = []
    combined: list[float] = []
    corrs: list[F64] = []
    for i in range(draws):
        given = (
            null_plant_inputs(
                closes.shape[1],
                rows,
                seed=seed + i,
                timeframe_ns=timeframe_ns,
                prefix_stable=spec.prefix_stable,
                market_frame=spec.market_frame,
            )
            if with_inputs
            else None
        )
        rets = synthetic_returns(closes, spec, np.random.default_rng(seed + i), inputs=given)
        every = plant_oracle_pnls(rets, shapes, inputs=given, plant_corr=spec.plant_corr)
        pnls: dict[PlantShape, F64] = {s: every[s] for s in shapes}
        zs.append([_z(pnls[s]) for s in shapes])
        combined.append(_z(combined_oracle_pnl(pnls, weights)))
        bars = min(p.shape[0] for p in pnls.values())
        corrs.append(np.asarray(np.corrcoef(np.vstack([pnls[s][-bars:] for s in shapes])), dtype=np.float64))
    table = np.array(zs)
    both = np.array(combined)
    corr = np.atleast_2d(np.mean(np.stack(corrs), axis=0))
    root = math.sqrt(draws)
    return PlantedCheck(
        shapes=shapes,
        draws=draws,
        mean_z={s: float(table[:, k].mean()) for k, s in enumerate(shapes)},
        se_z={s: float(table[:, k].std(ddof=1) / root) for k, s in enumerate(shapes)},
        combined_mean=float(both.mean()),
        combined_se=float(both.std(ddof=1) / root),
        corr=tuple(tuple(float(v) for v in row) for row in corr),
    )


FUNDING_INTERVAL_HOURS = 8


def null_inputs(
    symbols: Sequence[str],
    grid: NDArray[np.int64],
    timeframe_ns: int,
    rng: np.random.Generator,
    *,
    prefix_stable: bool = False,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """(premium bars, funding settlements) drawn independently of the returns: a slowly moving premium level per
    symbol (AR(1) noise) and an 8-hourly funding rate (its own AR(1) noise). They let a v3 campaign (ADR-052:
    funding required; ADR-053: families that read premium and funding) run on a null market; by construction
    they predict nothing."""
    n = len(grid)
    premium: list[pl.DataFrame] = []
    funding: list[pl.DataFrame] = []
    every = FUNDING_INTERVAL_HOURS * HOUR_NS // timeframe_ns
    # prefix_stable (T1 design §F.2): two streams of its own per symbol, so a longer grid starts the same
    streams = _streams(rng, 2 * len(symbols)) if prefix_stable else [rng] * (2 * len(symbols))
    for j, s in enumerate(symbols):
        shock_rng, noise_rng = streams[2 * j], streams[2 * j + 1]
        shocks = shock_rng.standard_normal(n)
        level = np.zeros(n)
        for k in range(1, n):  # AR(1), half-life about a day of hourly bars
            level[k] = 0.97 * level[k - 1] + 0.00005 * shocks[k]
        premium.append(
            pl.DataFrame(
                {
                    "symbol": [s] * n,
                    "event_ns": grid - timeframe_ns,
                    "open": level,
                    "high": level,
                    "low": level,
                    "close": level,
                    "available_ns": grid,
                }
            )
        )
        at = grid[:: max(1, int(every))]
        rate = np.zeros(len(at))
        noise = noise_rng.standard_normal(len(at))
        for k in range(1, len(at)):
            rate[k] = 0.8 * rate[k - 1] + 0.00005 * noise[k]
        funding.append(
            pl.DataFrame(
                {
                    "symbol": [s] * len(at),
                    "event_ns": at,
                    "last_funding_rate": rate,
                    "funding_interval_hours": [FUNDING_INTERVAL_HOURS] * len(at),
                    "available_ns": at,
                }
            )
        )
    return pl.concat(premium), pl.concat(funding)


def plant_inputs(
    premium: pl.DataFrame, funding: pl.DataFrame, symbols: Sequence[str], grid: NDArray[np.int64]
) -> PlantInputs:
    """The frames of `null_inputs` as the matrices the input shapes read: per time of `grid` (row) and symbol
    (column) the newest premium close and funding rate with `available_ns` <= that time, which is what the
    panel's as-of join shows a decision made then. A time without a value yet is refused."""

    order = pl.DataFrame({"symbol": list(symbols), "_column": np.arange(len(symbols), dtype=np.int64)})

    def seen(frame: pl.DataFrame, column: str, what: str) -> F64:
        # one pass: the rows of the wanted symbols sorted by (column, time), then one slice per symbol
        rows = frame.select("symbol", "available_ns", column).join(order, on="symbol", how="inner")
        rows = rows.sort(["_column", "available_ns"])
        available = rows["available_ns"].to_numpy().astype(np.int64)
        values = rows[column].to_numpy().astype(np.float64)
        ends = np.cumsum(np.bincount(rows["_column"].to_numpy().astype(np.int64), minlength=len(symbols)))
        out = np.empty((len(grid), len(symbols)))
        for j, s in enumerate(symbols):
            first, last = (int(ends[j - 1]) if j else 0), int(ends[j])
            at = np.searchsorted(available[first:last], grid, side="right") - 1
            if first == last or int(at.min(initial=0)) < 0:
                raise ValueError(f"no {what} available at the first decisions of {s}")
            out[:, j] = values[first:last][at]
        return out

    return PlantInputs(
        premium=seen(premium, "close", "premium"), funding=seen(funding, "last_funding_rate", "funding rate")
    )


def null_plant_inputs(
    symbols: int,
    rows: int,
    *,
    seed: int,
    timeframe_ns: int,
    prefix_stable: bool,
    market_frame: MarketFrame = DEFAULT_MARKET_FRAME,
) -> PlantInputs:
    """The input matrices of the market `synthetic_panel(..., seed=seed, inputs=True)` builds for `symbols` symbols
    and `rows` decisions on bars of `timeframe_ns`: the same random stream `[seed, 1]` and the same draws (the
    values of `null_inputs` depend on the number and order of the symbols, not on their names or the grid's
    start)."""
    names = [f"s{j:06d}" for j in range(symbols)]
    grid = np.arange(rows, dtype=np.int64) * timeframe_ns
    premium, funding = null_inputs(
        names, grid, timeframe_ns, np.random.default_rng([seed, 1]), prefix_stable=prefix_stable
    )
    seen = plant_inputs(premium, funding, names, grid)
    # powerplan P4b-2: the market-level supply of the seed (its own stream [seed, 2], prefix stable in any case)
    stable = null_stable_supply(rows, seed=seed, timeframe_ns=timeframe_ns)
    return replace(seen, stable=stable, frame=market_frame)


def _stable_series(rows: int, timeframe_ns: int, seed: int) -> tuple[tuple[tuple[int, int], ...], F64]:
    """The regimes (bars, sign) of the supply and its level on `rows` grid points, drawn from the stream [seed, 2]
    regime by regime (a length in days, a sign, then one normal draw per bar of the regime), so a longer market
    starts with the shorter one. A regime lasts STABLE_REGIME_DAYS[0]..[1] days (uniform, both ends included) in
    bars of `timeframe_ns`; the log level moves by sign x STABLE_DRIFT plus STABLE_NOISE x the draw a day (scaled
    to the bar), from STABLE_START at row 0."""
    if rows < 1:
        raise ValueError(f"the supply needs >= 1 rows, got {rows}")
    if timeframe_ns <= 0 or DAY_NS % timeframe_ns:
        raise ValueError(f"the supply's bars must divide a day, got timeframe_ns {timeframe_ns}")
    per_day = DAY_NS // timeframe_ns
    rng = np.random.default_rng([seed, 2])
    lo, hi = STABLE_REGIME_DAYS
    regimes: list[tuple[int, int]] = []
    steps: list[F64] = []
    covered = 0
    while covered < rows:
        bars = int(rng.integers(lo, hi + 1)) * per_day
        sign = 1 if float(rng.random()) < 0.5 else -1
        noise = rng.standard_normal(bars)
        regimes.append((bars, sign))
        steps.append(sign * STABLE_DRIFT / per_day + STABLE_NOISE / math.sqrt(per_day) * noise)
        covered += bars
    step = np.concatenate(steps)[:rows]
    step[0] = 0.0
    return tuple(regimes), np.asarray(STABLE_START * np.exp(np.cumsum(step)), dtype=np.float64)


def stable_regimes(rows: int, *, seed: int, timeframe_ns: int) -> tuple[tuple[int, int], ...]:
    """The regimes (bars, sign of the net issuance) of `null_stable_supply` with the same arguments; their bars add
    up to `rows` or more (the last one covers the end)."""
    return _stable_series(rows, timeframe_ns, seed)[0]


def null_stable_supply(rows: int, *, seed: int, timeframe_ns: int) -> F64:
    """The synthetic stablecoin supply (powerplan P4b-2, ADR-084 decision 3) on `rows` grid points of bars of
    `timeframe_ns`: what `synthetic_panel(..., market_inputs)` shows as `stable_usd` (or
    `spec.market_column`) at grid row j (one value for
    every symbol) and what a market shape reads. By construction it predicts nothing unless a shape is planted."""
    return _stable_series(rows, timeframe_ns, seed)[1]


def median_quote_volume(base: Panel) -> dict[str, float]:
    """ADR-061 addendum: every symbol's median quote volume per bar of a real panel, for `synthetic_panel`'s
    `quote_volume`. A symbol without a positive median is an error here, before anything is fixed in a setup."""
    medians = base.frame.group_by("symbol").agg(pl.col("quote_volume").median().alias("qv")).sort("symbol")
    out = {str(s): float(v) if v is not None else math.nan for s, v in medians.iter_rows()}
    bad = sorted(s for s, v in out.items() if not (math.isfinite(v) and v > 0))
    if bad:
        raise ValueError(f"no positive median quote volume for {len(bad)} symbols, e.g. {bad[:5]}")
    return out


def synthetic_panel(
    base: Panel,
    spec: SyntheticSpec,
    *,
    seed: int,
    start_price: float = 100.0,
    latency_ns: int | None = None,
    inputs: bool = False,
    quote_volume: Mapping[str, float] | None = None,
) -> Panel:
    """A panel on the SAME decision grid as `base`, rebuilt from synthetic hourly bars (one bar = one hour).
    The same seed gives the same synthetic market at any `latency_ns` (the lag stress re-assembles it).
    `inputs`: also premium bars and funding settlements that are independent of the returns (`null_inputs`), from
    a random stream of their own, so the price market of a seed is the same with and without them.
    `quote_volume` (ADR-061 addendum): every symbol's constant quote volume per bar, e.g. its real median. Without
    it a symbol gets 1,000 x (its position + 1) as it always did; that is hundreds of times below a real market
    and inflates the impact cost of every trade."""
    symbols, grid, closes = hourly_closes(base)
    if quote_volume is not None:
        bad = [s for s in symbols if not (math.isfinite(quote_volume.get(s, math.nan)) and quote_volume[s] > 0)]
        if bad:
            raise ValueError(f"quote_volume needs a positive value for every symbol; missing or invalid: {bad[:5]}")
    # The synthetic decisions are made without a decision delay (cfg below). The base grid carries the base's delay
    # (one minute by default); kept, every synthetic bar became available a minute AFTER the decision that should
    # see it, so a decision saw the bar before the last one and was filled a whole bar later (ADR-056 review).
    grid = grid - (grid % base.config.timeframe_ns)
    if spec.hours is not None:  # a longer (or shorter) market on the base's hourly grid
        grid = int(grid[0]) + np.arange(spec.hours, dtype=np.int64) * base.config.timeframe_ns
    rng = np.random.default_rng(seed)
    tf = base.config.timeframe_ns
    # Only a market with an input-bound plant draws its inputs BEFORE the prices, which then follow them. The
    # inputs' stream [seed, 1] and their draws are those of every other market of the seed: the same values.
    early: tuple[pl.DataFrame, pl.DataFrame] | None = None
    if any(p.shape in INPUT_SHAPES - MARKET_SHAPES for p in spec.plants):
        if not inputs:
            raise ValueError("a funding_tilt / premium_tilt plant needs inputs=True (the panel must carry them)")
        early = null_inputs(symbols, grid, tf, np.random.default_rng([seed, 1]), prefix_stable=spec.prefix_stable)
    market_planted = any(p.shape in MARKET_SHAPES for p in spec.plants)
    if market_planted and not spec.market_inputs:
        raise ValueError("a stable_beta plant needs SyntheticSpec.market_inputs (the panel must carry the supply)")
    # powerplan P4b-2: the market-level supply, from its own stream [seed, 2] (nothing else of the seed moves)
    stable = null_stable_supply(len(grid), seed=seed, timeframe_ns=tf) if spec.market_inputs else None
    given = None if early is None else plant_inputs(early[0], early[1], symbols, grid)
    if market_planted and stable is not None:
        given = (
            PlantInputs(np.zeros((0, 0)), np.zeros((0, 0)), stable, spec.market_frame)
            if given is None
            else replace(given, stable=stable, frame=spec.market_frame)
        )
    if spec.settle_funding and not inputs:
        raise ValueError("settle_funding needs inputs=True (the panel must carry the funding settlements)")
    rets, planted_tilts = _returns_and_tilts(closes, spec, rng, given)
    prices = start_price * np.exp(np.vstack([np.zeros((1, len(symbols))), np.cumsum(rets, axis=0)]))
    frames: list[pl.DataFrame] = []
    for j, s in enumerate(symbols):
        p = prices[:, j]
        nxt = np.append(p[1:], p[-1])
        frames.append(
            pl.DataFrame(
                {
                    "symbol": [s] * len(grid),
                    "event_ns": grid - tf,  # the bar that is complete at the decision
                    "open": p,
                    "high": np.maximum(p, nxt) * 1.0005,
                    "low": np.minimum(p, nxt) * 0.9995,
                    "close": nxt,
                    "volume": np.full(len(grid), 10.0),
                    "quote_volume": np.full(
                        len(grid), 1_000.0 * (j + 1) if quote_volume is None else float(quote_volume[s])
                    ),
                    "available_ns": grid - tf + tf,  # available at the decision
                }
            )
        )
    minutes = pl.concat(frames)
    lat = base.config.latency_ns if latency_ns is None else latency_ns
    cfg = PanelConfig(tf, decision_delay_ns=0, latency_ns=lat)
    decisions = decision_grid(int(grid[0]), int(grid[-1]), cfg)
    if early is not None:
        premium, funding = early
    else:
        premium, funding = (
            null_inputs(symbols, grid, tf, np.random.default_rng([seed, 1]), prefix_stable=spec.prefix_stable)
            if inputs
            else (None, None)
        )
    market = None
    if stable is not None:  # as the per-symbol premium: grid row j is available at grid point j
        supply = pl.DataFrame({"event_ns": grid - tf, "pegged_usd": stable, "available_ns": grid})
        market = {STABLECOINS: supply}
    frame = assemble(decisions, symbols, minutes, cfg, premium=premium, funding=funding, market=market).with_columns(
        # one synthetic bar per hour by construction: every execution interval is complete
        pl.lit(True).alias("complete"),
        pl.lit(tf // MINUTE_NS).alias("exec_minutes"),
    )
    # the synthetic spec is part of the data identity (a reused S1 result must come from the same market)
    tag = f"synthetic:{spec.alpha}:{spec.strength}:{spec.block_len}:{spec.null}:{spec.hours}"
    if spec.plants:  # every plant, sorted by shape (the listing order is not a difference), and the mixing
        listed = ",".join(f"{p.shape}={float(p.strength)!r}" for p in sorted(spec.plants, key=lambda p: p.shape))
        tag += f":plants[{listed}]:corr{float(spec.plant_corr)!r}"
    if spec.prefix_stable:  # another market for the same seed: never the cached result of the default one
        tag += ":prefix-stable"
    if quote_volume is not None:  # another market for the cost model: never the cached result of the old one
        volumes = ",".join(f"{s}={float(quote_volume[s])!r}" for s in symbols)
        tag += f":qv{zlib.crc32(volumes.encode('utf-8')):08x}"
    if spec.market_inputs:  # another panel (one more column): never the cached result of the one without
        tag += ":market"
        if spec.market_column != DEFAULT_MARKET_COLUMN:  # srcloop2: the series under another column's name
            frame = frame.rename({DEFAULT_MARKET_COLUMN: spec.market_column})
            tag += f":mc[{spec.market_column}]"
    if spec.market_frame != DEFAULT_MARKET_FRAME:  # another planted market: never the default frame's result
        tag += f":mf[{spec.market_frame[0]},{spec.market_frame[1]}]"
    paid, mark = funding, None
    if spec.settle_funding:  # fimpl: another market (it pays funding): never the cached result of the unsettled one
        tag += ":settled"
        mark = minutes  # the bar that opens at the settlement: the price the position that pays it was filled at
        if spec.funding_coupling is not None and funding is not None:
            shape, c = spec.funding_coupling
            tag += f":fc[{shape}={float(c)!r}]"
            paid = coupled_funding(funding, planted_tilts[shape], float(c), symbols, grid)
    files = [(tag + (":inputs" if inputs else ""), seed)]
    return Panel(frame, settlements(paid, mark), files, cfg, evaluate_from_ns=base.evaluate_from_ns)


def coupled_funding(
    funding: pl.DataFrame, tilt: F64, c: float, symbols: Sequence[str], grid: NDArray[np.int64]
) -> pl.DataFrame:
    """`funding` (the drawn settlements) with c x 2 x `tilt` added to the rate of every settlement on a grid point k
    that has a tilt row k + 1 (the bar the position held from that point earns; `SyntheticSpec`). Rows keep their
    order; a settlement off the grid, or one without that row (the last points), keeps its drawn rate."""
    at = funding["event_ns"].cast(pl.Int64).to_numpy()
    point = np.searchsorted(grid, at)
    on_grid = (point < len(grid)) & (grid[np.minimum(point, len(grid) - 1)] == at)
    row = point + 1
    has = on_grid & (row < tilt.shape[0])
    col = {s: i for i, s in enumerate(symbols)}
    column = np.array([col[s] for s in funding["symbol"].to_list()], dtype=np.int64)
    add = np.zeros(len(at))
    add[has] = c * 2.0 * tilt[row[has], column[has]]
    rate = funding["last_funding_rate"].cast(pl.Float64).to_numpy() + add
    return funding.with_columns(pl.Series("last_funding_rate", rate, dtype=pl.Float64))


LEAKED_COLUMNS = ("open", "high", "low", "close")


def leak_next_bar(panel: Panel) -> Panel:
    """A planted lookahead (T1 design §F.2-5): every decision sees the NEXT bar's prices, while fills stay where
    they were. A strategy that learns from it earns on its own split and loses it under the validator's lag
    stress. The last bar of a symbol keeps its own prices; the data identity says ":leak"."""
    frame = panel.frame.sort("symbol", "decision_ns").with_columns(
        pl.col(c).shift(-1).over("symbol").fill_null(pl.col(c)) for c in LEAKED_COLUMNS if c in panel.frame.columns
    )
    files = [(f"{name}:leak", seed) for name, seed in panel.files]
    return Panel(frame, panel.funding, files, panel.config, evaluate_from_ns=panel.evaluate_from_ns)


@dataclass(frozen=True, slots=True)
class Splits:
    selection: Panel
    confirmation: Panel
    holdout: Panel
    # the holdout re-assembled at another decision -> order latency (lag stress); None: not rebuildable
    holdout_at_latency: Callable[[int], Panel] | None = None


def split_three(panel: Panel, *, warmup_days: int, sel_days: int, conf_days: int) -> Splits:
    """Three consecutive windows after a warm-up: selection, confirmation, holdout (the rest)."""
    grid = panel.frame["decision_ns"].unique().sort().to_numpy().astype(np.int64)
    t0 = int(grid[0]) + warmup_days * DAY_NS
    s1 = t0 + sel_days * DAY_NS
    c1 = s1 + conf_days * DAY_NS
    last = int(grid[-1]) - HOUR_NS
    if c1 + DAY_NS >= last:
        raise ValueError("panel too short for warm-up + selection + confirmation + holdout")
    warm = warmup_days * DAY_NS
    return Splits(
        slice_panel(panel, t0, s1 - HOUR_NS, warmup_ns=warm),
        slice_panel(panel, s1, c1 - HOUR_NS, warmup_ns=warm),
        slice_panel(panel, c1, last, warmup_ns=warm),
    )


def _pnl(ledger: TrialLedger, out: RunOutcome) -> F64:
    row = ledger.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (out.trial_id,)).fetchone()
    return unblob(bytes(row[0])) if row is not None else np.zeros(0)


def synthetic_splits(
    base: Panel, spec: SyntheticSpec, *, seed: int, warmup_days: int, sel_days: int, conf_days: int
) -> Splits:
    """`split_three` of a synthetic panel, with the holdout rebuildable at any latency (same seed -> same market)."""
    days = {"warmup_days": warmup_days, "sel_days": sel_days, "conf_days": conf_days}
    sp = split_three(synthetic_panel(base, spec, seed=seed), **days)

    def holdout_at(latency_ns: int) -> Panel:
        syn = synthetic_panel(base, spec, seed=seed, latency_ns=latency_ns)
        return split_three(syn, **days).holdout

    return Splits(sp.selection, sp.confirmation, sp.holdout, holdout_at)


def validator_run_config(seed: int, calibration: CostCalibration | None) -> RunConfig:
    """The validator's base run configuration: the priors, or (ADR-077 decision 6) the calibrated costs never
    below the priors."""
    if calibration is None:
        return RunConfig(engine="event", seed=seed)
    cost = CostModel(calibration=calibration.version_id, prior_floor=True)
    return RunConfig(engine="event", seed=seed, cost=cost, calibration_table=calibration)


def holdout_evaluation(
    spec: StrategySpec,
    holdout: Panel,
    catalog: Catalog,
    ledger: TrialLedger,
    rule: DecisionRule,
    *,
    in_sample_sr: float,
    seed: int,
    panel_at_latency: Callable[[int], Panel] | None = None,
    calibration: CostCalibration | None = None,
) -> Verdict:
    """The validator's judgement of one candidate on the synthetic holdout: base run + stress re-runs.
    The lag stresses need the holdout ASSEMBLED at the stressed latency (the execution prices are computed at
    assembly time; changing only the config would re-run the base fills, review finding 2).
    `calibration` (D4-1, ADR-077 decision 6): every run costs max(calibrated, prior); None = the priors."""
    if rule.lag_stresses and panel_at_latency is None:
        raise ValueError("the lag stress needs the holdout rebuilt at the stressed latency (panel_at_latency)")
    base_cfg = validator_run_config(seed, calibration)
    base = run_backtest(spec, holdout, catalog, ledger, base_cfg, stage="reference", fold="holdout")
    pnl = _pnl(ledger, base) if base.status == "done" else np.zeros(0)
    stressed: dict[str, float | None] = {}
    # ADR-076 decision 2: recorded for every stress; since addendum 2 the lag stresses are judged by it (`decide`)
    stressed_p: dict[str, float | None] = {}

    def book(name: str, out: RunOutcome) -> None:
        if out.status != "done":
            stressed[name], stressed_p[name] = None, None
            return
        stress_pnl = _pnl(ledger, out)
        stressed[name] = sharpe(stress_pnl)
        stressed_p[name] = sr_test(stress_pnl, rule).p_value

    for m in rule.cost_multipliers:
        cfg = replace(base_cfg, cost=replace(base_cfg.cost, stress=m))  # = CostModel(stress=m) without a table
        book(
            f"cost x{m:g}",
            run_backtest(spec, holdout, catalog, ledger, cfg, stage="reference", fold=f"holdout-cost{m:g}"),
        )
    for name, lat in stress_latencies(holdout.config.latency_ns, holdout.config.timeframe_ns).items():
        if panel_at_latency is None:  # refused before the base run already; kept for the type checker
            raise ValueError("the lag stress needs the holdout rebuilt at the stressed latency (panel_at_latency)")
        panel_l = panel_at_latency(lat)
        book(name, run_backtest(spec, panel_l, catalog, ledger, base_cfg, stage="reference", fold=f"holdout-{name}"))
    if pnl.shape[0] < 3:
        return incomplete_verdict(rule, status=base.status, reason=base.reason)
    entries = base.metrics.get("entries")
    exposure = base.metrics.get("gross_exposure")
    return decide(
        pnl,
        in_sample_sr,
        rule,
        stressed_sr=stressed,
        stressed_p=stressed_p,
        entries=float(entries) if isinstance(entries, int | float) else None,
        mean_exposure=float(exposure) if isinstance(exposure, int | float) else None,
    )


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """ADR-074 decision 2: one fixed spec on one synthetic holdout, no search (a harness trial, no real data)."""

    status: str
    z: float | None  # mean / sd x sqrt(days) of the daily net pnl; None when the run failed or the pnl is flat
    days: int


def probe_z(
    spec: StrategySpec,
    holdout: Panel,
    catalog: Catalog,
    ledger: TrialLedger,
    *,
    seed: int,
    calibration: CostCalibration | None = None,
) -> ProbeResult:
    """The probe's own z on the holdout, with the validator's run configuration (costs as the harness's `cost`)."""
    cfg = validator_run_config(seed, calibration)
    out = run_backtest(spec, holdout, catalog, ledger, cfg, stage="reference", fold="probe")
    if out.status != "done":
        return ProbeResult(out.status, None, 0)
    pnl = _pnl(ledger, out)
    sr = sharpe(pnl)
    days = int(pnl.shape[0])
    return ProbeResult("done", None if not math.isfinite(sr) else sr * math.sqrt(days), days)


def stress_latencies(latency_ns: int, timeframe_ns: int) -> dict[str, int]:
    """The two lag stresses of the rule: one bar later, and twice the latency but at least two bars (with latency 0
    the old `max(2 * lag, bar)` equalled lag+1, so the second stress was the first one again; B8 review)."""
    return {"lag+1": latency_ns + timeframe_ns, "lagx2": max(2 * latency_ns, 2 * timeframe_ns)}


def incomplete_verdict(rule: DecisionRule, *, status: str, reason: str | None) -> Verdict:
    """A holdout run that did not complete cannot be judged: insufficient (refused, no query spent; ADR-042). It
    carries the rule hash so it can be booked."""
    return Verdict(
        False,
        ("holdout run did not complete",),
        {"status": status, "reason": reason, "rule_hash": rule.hash(), "insufficient": True},
        insufficient=True,
    )


SearcherFactory = Callable[[str, int], Searcher]


def random_factory(family: str, seed: int) -> Searcher:
    return RandomSearcher(space_of(family), seed)


def tpe_factory(family: str, seed: int) -> Searcher:
    return TpeSearcher(space_of(family), seed=seed, n_startup_trials=5)


@dataclass(frozen=True, slots=True)
class Replication:
    seed: int
    family: str
    searcher: str
    s2_done: int
    s3_sr: float | None
    passed: bool
    reasons: tuple[str, ...]
    insufficient: bool = False  # the holdout run could not be judged (ADR-042): neither a pass nor a fail


def replicate(
    splits: Splits,
    catalog: Catalog,
    ledger: TrialLedger,
    *,
    family: str,
    factory: SearcherFactory,
    budget: SearchBudget,
    rule: DecisionRule,
    seed: int,
) -> Replication:
    """One replication: reduced search on selection/confirmation, verdict on the holdout."""
    searcher = factory(family, seed)
    res = run_family_search(
        ledger,
        family,
        searcher,
        selection=splits.selection,
        confirmation=splits.confirmation,
        catalog=catalog,
        config={"null_pipeline": True, "seed": seed, "family": family, "searcher": searcher.name},
        s1=S1Config(horizon_bars=4),
        budget=budget,
        seed=seed,
        fold=f"rep{seed}",
    )
    done3 = [o for o in res.s3 if o.status == "done"]
    if not done3:
        return Replication(seed, family, searcher.name, res.counts()["s2_done"], None, False, ("no S3 candidate",))
    best3 = max(done3, key=lambda o: float(o.metrics.get("sr_daily") or -math.inf))  # type: ignore[arg-type]
    sr3 = float(best3.metrics.get("sr_daily") or 0.0)  # type: ignore[arg-type]
    point_raw = best3.metrics.get("point")
    from quant_research.search.pipeline import point_from_json

    point = point_from_json(point_raw)  # type: ignore[arg-type]
    spec = build_point(space_of(family), point)
    verdict = holdout_evaluation(
        spec,
        splits.holdout,
        catalog,
        ledger,
        rule,
        in_sample_sr=sr3,
        seed=seed,
        panel_at_latency=splits.holdout_at_latency,
    )
    return Replication(
        seed,
        family,
        searcher.name,
        res.counts()["s2_done"],
        sr3,
        verdict.passed,
        verdict.reasons,
        insufficient=verdict.insufficient,
    )


@dataclass(frozen=True, slots=True)
class HarnessResult:
    label: str
    replications: tuple[Replication, ...]

    @property
    def judged(self) -> tuple[Replication, ...]:
        """Replications that produced a verdict (insufficient ones are neither passes nor fails)."""
        return tuple(r for r in self.replications if not r.insufficient)

    @property
    def n(self) -> int:
        return len(self.judged)

    @property
    def pass_rate(self) -> float:
        return sum(r.passed for r in self.judged) / self.n if self.n else math.nan

    def wilson_ci(self, z: float = 1.96) -> tuple[float, float]:
        n, p = self.n, self.pass_rate
        if n == 0:
            return math.nan, math.nan
        denom = 1 + z * z / n
        centre = (p + z * z / (2 * n)) / denom
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
        return max(0.0, centre - half), min(1.0, centre + half)

    def summary(self) -> dict[str, object]:
        lo, hi = self.wilson_ci()
        return {
            "label": self.label,
            "replications": len(self.replications),
            "judged": self.n,
            "insufficient": len(self.replications) - self.n,
            "measurable": self.n > 0,  # all insufficient: the harness measured NOTHING (not an FWER of 0)
            "pass_rate": self.pass_rate,
            "wilson_95": [lo, hi],
            "by_searcher": {
                s: sum(r.passed for r in self.judged if r.searcher == s)
                / max(1, sum(1 for r in self.judged if r.searcher == s))
                for s in sorted({r.searcher for r in self.judged})
            },
        }


def register_and_judge(
    store: ValidatorStore,
    request_id: int,
    spec_hash: str,
    rule: DecisionRule,
    verdict: Verdict,
    *,
    epoch: int,
    k: int,
    in_sample_sr: float,
) -> bool:
    """Book-keeping of one harness verdict in a (temporary) validator.db: budget, verdict, ack."""
    from quant_research.validator.store import Submission

    store.ensure_budget(epoch, k, rule_hash=rule.hash())
    sid = store.register(
        Submission(request_id, spec_hash, rule.hash(), f"null:{request_id}", in_sample_sr, ("synthetic",), epoch)
    )
    if verdict.insufficient:  # no verdict: the submission is refused and the query is not spent (ADR-042)
        store.refuse(sid, "; ".join(verdict.reasons))
        return False
    store.judge(sid, verdict.passed, verdict.detail)
    return verdict.passed


def families_round_robin(families: Sequence[str], reps: int) -> list[str]:
    return [families[i % len(families)] for i in range(reps)]


@dataclass(frozen=True, slots=True)
class EpochReplication:
    """One synthetic epoch: search over the families, then up to k holdout queries (ADR-043 end-to-end FWER)."""

    seed: int
    searcher: str
    candidates: int  # S3 survivors offered to the validator
    queries: int  # judged queries (insufficient ones are refused and spend nothing)
    insufficient: int
    passes: int
    records: tuple[dict[str, object], ...]  # per submitted candidate; kept so passes can be inspected

    @property
    def passed(self) -> bool:
        return self.passes > 0


def replicate_epoch(
    splits: Splits,
    catalog: Catalog,
    ledger: TrialLedger,
    vstore: ValidatorStore,
    *,
    families: Sequence[str],
    factory: SearcherFactory,
    budget: SearchBudget,
    rule: DecisionRule,
    seed: int,
    k: int,
    epoch: int = 1,
) -> EpochReplication:
    """Search every family on selection/confirmation, rank the S3 survivors with a positive confirmation SR, and submit
    them to the validator in that order until k queries are spent (review 1 finding 10: one query per replication
    measured a per-query rate, not the epoch's FWER)."""
    from quant_research.search.pipeline import point_from_json

    if k != rule.k:
        raise ValueError(f"the epoch budget k={k} must be the rule's k={rule.k} (alpha/k is the per-query level)")
    offered: list[tuple[float, str, RunOutcome]] = []
    name = ""
    for family in families:
        searcher = factory(family, seed)
        name = searcher.name
        res = run_family_search(
            ledger,
            family,
            searcher,
            selection=splits.selection,
            confirmation=splits.confirmation,
            catalog=catalog,
            config={"null_pipeline": "epoch", "seed": seed, "family": family, "searcher": searcher.name},
            s1=S1Config(horizon_bars=4),
            budget=budget,
            seed=seed,
            fold=f"epoch{seed}",
        )
        for o in res.s3:
            sr = o.metrics.get("sr_daily")
            # the submission policy research would follow: only survivors with a positive confirmation SR
            if o.status == "done" and isinstance(sr, int | float) and math.isfinite(float(sr)) and float(sr) > 0:
                offered.append((float(sr), family, o))
    offered.sort(key=lambda x: (-x[0], x[2].trial_id))
    vstore.ensure_budget(epoch, k, rule_hash=rule.hash())
    queries = insufficient = passes = 0
    records: list[dict[str, object]] = []
    for sr3, family, o in offered:
        if queries >= k:
            break
        spec = build_point(space_of(family), point_from_json(o.metrics.get("point")))  # type: ignore[arg-type]
        verdict = holdout_evaluation(
            spec,
            splits.holdout,
            catalog,
            ledger,
            rule,
            in_sample_sr=sr3,
            seed=seed,
            panel_at_latency=splits.holdout_at_latency,
        )
        request = seed * 1_000 + len(records) + 1
        ok = register_and_judge(
            vstore, request, f"{family}:{o.trial_id}", rule, verdict, epoch=epoch, k=k, in_sample_sr=sr3
        )
        if verdict.insufficient:
            insufficient += 1
        else:
            queries += 1
            passes += int(ok)
        records.append(
            {
                "family": family,
                "trial_id": o.trial_id,
                "sr3": sr3,
                "passed": ok,
                "insufficient": verdict.insufficient,
                "detail": {key: verdict.detail.get(key) for key in ("sr_holdout", "p_one_sided", "psr", "days")},
            }
        )
    return EpochReplication(seed, name, len(offered), queries, insufficient, passes, tuple(records))


@dataclass(frozen=True, slots=True)
class EpochResult:
    label: str
    replications: tuple[EpochReplication, ...]

    def summary(self) -> dict[str, object]:
        # an epoch with no positive survivor is a MEASURED non-pass; only an epoch whose every submission was
        # insufficient measured nothing (A3 review finding 6)
        judged = [r for r in self.replications if r.queries > 0 or r.candidates == 0]
        n = len(judged)
        rate = sum(r.passed for r in judged) / n if n else math.nan
        lo, hi = wilson(rate, n)
        return {
            "label": self.label,
            "replications": len(self.replications),
            "measurable": n > 0,  # no replication made a query: nothing was measured (not an FWER of 0)
            "judged_replications": n,
            "unmeasured": sum(1 for r in self.replications if r.candidates > 0 and r.queries == 0),
            "no_candidate": sum(1 for r in self.replications if r.candidates == 0),
            "fwer": rate,  # P(at least one of the epoch's queries passed)
            "wilson_95": [lo, hi],
            "mean_queries": sum(r.queries for r in self.replications) / max(1, len(self.replications)),
            "mean_candidates": sum(r.candidates for r in self.replications) / max(1, len(self.replications)),
            "insufficient_share": sum(r.insufficient for r in self.replications)
            / max(1, sum(r.insufficient + r.queries for r in self.replications)),
        }


def wilson(p: float, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0 or not math.isfinite(p):
        return math.nan, math.nan
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)
