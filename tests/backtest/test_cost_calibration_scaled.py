"""powerplan P4b-3: `cost_calibration.scaled`, the table of the cost-underestimate defect arm (every half spread and
impact k times a factor; the bucket edges stay; a new content and so a new id)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_research.backtest import cost_calibration as cc

HOUR = 3_600 * 10**9
T0 = 1_794_009_600 * 10**9  # 2026-11-07 00:00:00Z, an hour boundary


def _table() -> cc.CostCalibration:
    return cc.CostCalibration(
        symbol_level={"AAAUSDT": 0.0004, "BBBUSDT": 0.0008},
        cells={"AAAUSDT|3": 0.0006, "AAAUSDT|3|2": 0.001},
        vol_edges={"AAAUSDT": (0.02, 0.05)},
        adv_edges=(1e6, 1e7),
        adv_levels=(0.002, 0.001, 0.0005),
        month_level={"CCCUSDT": {"2025-01": 0.0012}},
        impact_k={"AAAUSDT": 1.5, "BBBUSDT": 0.8},
    )


def test_scaled_multiplies_every_half_spread_and_impact_k_and_keeps_the_edges() -> None:
    t = _table()
    s = cc.scaled(t, 0.25)
    assert dict(s.symbol_level) == {k: 0.25 * v for k, v in t.symbol_level.items()}
    assert dict(s.cells) == {k: 0.25 * v for k, v in t.cells.items()}
    assert s.adv_levels == tuple(0.25 * v for v in t.adv_levels)
    assert {k: dict(v) for k, v in s.month_level.items()} == {"CCCUSDT": {"2025-01": 0.25 * 0.0012}}
    assert dict(s.impact_k) == {k: 0.25 * v for k, v in t.impact_k.items()}
    assert dict(s.vol_edges) == dict(t.vol_edges) and s.adv_edges == t.adv_edges  # bucket edges are not costs


def test_a_scaled_table_has_a_new_id_and_the_original_is_unchanged() -> None:
    t = _table()
    before = t.version_id
    s = cc.scaled(t, 0.25)
    assert s.version_id != t.version_id and s.sha256 != t.sha256
    assert t.version_id == before and t.symbol_level["AAAUSDT"] == 0.0004
    assert cc.from_json(cc.to_json(s)) == s  # an ordinary table: it round-trips with its own id


def test_every_lookup_and_the_arrays_of_a_scaled_table_are_the_factor_times_the_original() -> None:
    t, s = _table(), cc.scaled(_table(), 0.25)
    ts = T0 + 3 * HOUR
    for symbol, sigma, adv in (("AAAUSDT", 0.06, 1e8), ("AAAUSDT", None, 1e8), ("BBBUSDT", 0.01, 1e8)):
        assert s.lookup(symbol, ts, sigma_daily=sigma, adv=adv) == pytest.approx(
            0.25 * t.lookup(symbol, ts, sigma_daily=sigma, adv=adv)
        )
    assert s.lookup("DDDUSDT", ts, sigma_daily=None, adv=5e6) == pytest.approx(0.25 * 0.001)  # ADV decile
    assert math.isnan(s.lookup("DDDUSDT", ts, sigma_daily=None, adv=None))  # no estimate stays the prior
    symbols = ["AAAUSDT", "BBBUSDT", "DDDUSDT"]
    dec = np.asarray([ts, ts + HOUR], dtype=np.int64)
    sig = np.full((2, 3), 0.06)
    adv = np.full((2, 3), 5e6)
    half_t, k_t = cc.calibration_arrays(t, symbols, dec, sig, adv)
    half_s, k_s = cc.calibration_arrays(s, symbols, dec, sig, adv)
    np.testing.assert_allclose(half_s, 0.25 * half_t, rtol=1e-12)
    np.testing.assert_allclose(k_s[:2], 0.25 * k_t[:2], rtol=1e-12)
    assert math.isnan(k_s[2]) and math.isnan(k_t[2])


@pytest.mark.parametrize("factor", [0.0, -0.5, math.nan, math.inf])
def test_scaled_refuses_a_factor_that_is_not_finite_and_positive(factor: float) -> None:
    with pytest.raises(ValueError, match="factor"):
        cc.scaled(_table(), factor)
