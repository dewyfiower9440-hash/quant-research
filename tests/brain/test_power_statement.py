"""ADR-072 decisions 3 and 5 (power of K batches) and ADR-075 decisions 1 and 2 (the switch registration table)."""

from __future__ import annotations

import math

import pytest

from quant_research.brain.power_statement import (
    SwitchPowerTable,
    aggregate_power,
    f_cdf,
    f_quantile,
    icc_upper_exact,
    mcnemar_one_sided,
    noninferiority_power,
    null_gate_pass,
    superiority_power,
    switch_power,
)


def test_k_batches_give_the_per_batch_lower_bound_and_the_independent_upper_bound() -> None:
    a = aggregate_power(0.083, 14, None)
    assert a.lower == 0.083
    assert a.independent_upper == pytest.approx(1 - (1 - 0.083) ** 14)
    assert (a.k_eff, a.with_rho) == (None, None)  # rho not measured: no absence with power


def test_the_within_market_correlation_shrinks_the_effective_batch_count() -> None:
    """ADR-072 numbers: at p 0.083 (N 1000) power 0.8 needs 18.6 effective batches; with rho 0.054 that takes many
    batches, with rho 0.15 it is out of reach (K_eff tends to 1 / rho = 6.7)."""
    needed = math.log(0.2) / math.log(1 - 0.083)
    assert needed == pytest.approx(18.6, abs=0.05)
    a = aggregate_power(0.083, 40, 0.15)
    assert a.k_eff == pytest.approx(40 / (1 + 39 * 0.15))
    assert a.with_rho is not None and a.with_rho < 0.8 <= a.independent_upper
    assert aggregate_power(0.083, 40, 0.0).with_rho == pytest.approx(a.independent_upper)  # rho 0: independent
    one = aggregate_power(0.083, 1, 0.5)
    assert one.k_eff == 1.0 and one.with_rho == pytest.approx(0.083)  # one batch: rho plays no part
    zero = aggregate_power(0.083, 0, 0.1)
    assert (zero.independent_upper, zero.with_rho) == (0.0, 0.0)


@pytest.mark.parametrize(("p", "k", "rho"), [(-0.1, 3, None), (1.1, 3, None), (0.1, -1, None), (0.1, 3, 1.5)])
def test_malformed_aggregate_inputs_are_refused(p: float, k: int, rho: float | None) -> None:
    with pytest.raises(ValueError):
        aggregate_power(p, k, rho)


def test_the_exact_one_sided_mcnemar_p() -> None:
    assert mcnemar_one_sided(0, 0) == 1.0
    assert mcnemar_one_sided(5, 0) == pytest.approx(1 / 32)
    assert mcnemar_one_sided(3, 2) == pytest.approx((10 + 5 + 1) / 32)
    with pytest.raises(ValueError):
        mcnemar_one_sided(-1, 2)


def test_the_null_gate_probabilities_are_the_registered_table() -> None:
    """ADR-075's table: <= 3 of 888 at rates 0.002 / 0.0045 / 0.0099."""
    assert null_gate_pass(0.002, allowed=3, batches=888) == pytest.approx(0.895, abs=0.0005)
    assert null_gate_pass(0.0045, allowed=3, batches=888) == pytest.approx(0.434, abs=0.0005)
    assert null_gate_pass(0.0099, allowed=8, batches=888) == pytest.approx(0.483, abs=0.0005)
    assert null_gate_pass(0.0, allowed=0, batches=888) == 1.0
    assert null_gate_pass(0.5, allowed=10, batches=3) == pytest.approx(1.0)
    with pytest.raises(ValueError):
        null_gate_pass(1.5, allowed=3, batches=888)


def test_the_superiority_power_reproduces_adr_075_within_simulation_error() -> None:
    """ADR-075's table (z 4 base 0.136, 258 pairs, KEEP 0.8, 4000 simulations): >= 0.05 and p <= 0.05 adopts with
    0.534 at a true gain of 0.05 and 0.989 at 0.10; the M1b rule (>= 0.10) 0.522 at 0.10. 2000 simulations here:
    se about 0.011 at 0.5."""

    def adopt(gain: float, min_gain: float) -> float:
        return superiority_power(
            n=258, base=35 / 258, gain=gain, keep=0.8, min_gain=min_gain, alpha=0.05, sims=2000, seed=7
        )

    assert adopt(0.05, 0.05) == pytest.approx(0.534, abs=0.04)
    assert adopt(0.10, 0.05) == pytest.approx(0.989, abs=0.02)
    assert adopt(0.10, 0.10) == pytest.approx(0.522, abs=0.04)


def test_the_non_inferiority_power_reproduces_adr_070_within_simulation_error() -> None:
    """ADR-070's table (z 4, KEEP 0.8): pass probability 0.11 at a true difference of -0.05 and 0.95 at 0."""

    def passes(diff: float) -> float:
        return noninferiority_power(n=258, base=35 / 258, diff=diff, keep=0.8, margin=0.05, sims=2000, seed=3)

    assert passes(-0.05) == pytest.approx(0.11, abs=0.03)
    assert passes(0.0) == pytest.approx(0.95, abs=0.02)


def test_a_switch_table_states_whether_it_meets_the_registration_minimum() -> None:
    """ADR-075 decision 2: P(adopt | 0.10) >= 0.8, else the table says "screening only"."""

    def table(min_gain: float) -> SwitchPowerTable:
        return switch_power(
            n=258, base=35 / 258, keep=0.8, min_gain=min_gain, alpha=0.05, null_allowed=3, null_batches=888,
            sims=500, seed=1,
        )  # fmt: skip

    good, weak = table(0.05), table(0.10)
    assert good.meets_minimum and not weak.meets_minimum
    assert set(good.adopt) == {0.0, 0.05, 0.10} and set(good.null_gate) == {0.002, 0.0045, 0.0099}
    assert good.adopt[0.0] < 0.05  # no gain: adopted rarely
    assert "선별용" in "\n".join(weak.lines()) and "선별용" not in "\n".join(good.lines())


def test_the_f_distribution_matches_table_values() -> None:
    """F quantiles from the regularized incomplete beta function (no scipy in the project): textbook table values,
    the reciprocal identity F_p(d1, d2) = 1 / F_{1-p}(d2, d1), and the median of F(d, d) = 1."""
    assert f_quantile(0.95, 1, 10) == pytest.approx(4.9646, abs=1e-4)
    assert f_quantile(0.95, 5, 10) == pytest.approx(3.3258, abs=1e-4)
    assert f_quantile(0.99, 4, 20) == pytest.approx(4.4307, abs=1e-4)
    assert f_quantile(0.05, 42, 172) == pytest.approx(1 / f_quantile(0.95, 172, 42), rel=1e-9)
    assert f_cdf(1.0, 10, 10) == pytest.approx(0.5) and f_cdf(0.0, 3, 7) == 0.0
    assert f_cdf(f_quantile(0.3, 7, 13), 7, 13) == pytest.approx(0.3, abs=1e-10)
    for bad in (0.0, 1.0):
        with pytest.raises(ValueError):
            f_quantile(bad, 3, 7)
    with pytest.raises(ValueError):
        f_cdf(1.0, 0, 7)


def test_the_exact_icc_upper_bound_follows_searles_interval() -> None:
    """F0 = MSB / MSW; the bound is (F - 1) / (F + k - 1) at F = F0 / F_0.05(m - 1, m (k - 1)); it grows with F0, is
    capped at 1, and is undefined without within-group variation."""
    q = f_quantile(0.05, 42, 172)
    f_up = 2.0 / q
    assert icc_upper_exact(0.2, 0.1, groups=43, per_group=5) == pytest.approx((f_up - 1) / (f_up + 4))
    low = icc_upper_exact(0.1, 0.1, groups=43, per_group=5)
    high = icc_upper_exact(0.4, 0.1, groups=43, per_group=5)
    assert low is not None and high is not None and 0 < low < high < 1
    # review: the bound is cut to [0, 1] (K_eff takes rho >= 0); MSW = 0 with MSB > 0 is the limit 1.0, not "none"
    assert icc_upper_exact(0.0, 0.1, groups=43, per_group=5) == 0.0
    assert icc_upper_exact(0.06, 0.1, groups=43, per_group=5) == 0.0  # raw bound about -0.02
    assert icc_upper_exact(0.2, 0.0, groups=43, per_group=5) == 1.0
    assert icc_upper_exact(0.0, 0.0, groups=43, per_group=5) is None
    with pytest.raises(ValueError):
        icc_upper_exact(0.2, 0.1, groups=1, per_group=5)


def test_the_regression_power_of_a_calibration_case_is_the_exact_binomial_of_its_rule() -> None:
    """ADR-076 addendum 2 (the ADR-075 table of the M2 tolerance): `detect_regression` flags a planted case when
    its rate fell by more than the tolerance AND the current Wilson upper bound is below the baseline rate."""
    from quant_research.brain.power_statement import false_rise_power, regression_power, wilson_interval

    def brute(base: float, true: float, n: int, drop: float) -> float:
        total = 0.0
        for k in range(n + 1):
            iv = wilson_interval(k, n)
            assert iv is not None
            if base - k / n > drop and iv[1] < base:
                total += math.comb(n, k) * true**k * (1 - true) ** (n - k)
        return total

    for base, true in ((0.5, 0.5), (0.5, 0.3), (0.3, 0.1), (0.1, 0.0)):
        assert regression_power(base=base, true=true, n=30, drop=0.10) == pytest.approx(brute(base, true, 30, 0.10))
    # at a baseline of 0.5 the Wilson condition binds: 9 / 30 or fewer, not 11 / 30
    at_most_9 = sum(math.comb(30, k) * 0.3**k * 0.7 ** (30 - k) for k in range(10))
    assert regression_power(base=0.5, true=0.3, n=30, drop=0.10) == pytest.approx(at_most_9)
    assert regression_power(base=0.5, true=0.5, n=30, drop=0.10) < 0.03  # a false alarm is rare
    assert regression_power(base=0.5, true=0.0, n=30, drop=0.10) == pytest.approx(1.0)
    # a baseline at or below the tolerance cannot regress: nothing can fall by more than 0.10 from 0.10
    assert regression_power(base=0.10, true=0.0, n=30, drop=0.10) == 0.0
    assert regression_power(base=0.5, true=0.2, n=30, drop=0.10) > regression_power(base=0.5, true=0.3, n=30, drop=0.10)
    # the null side: more than `rise` above the baseline AND the Wilson lower bound above it; 3 of 40 at a baseline 0
    three_or_more = 1 - sum(math.comb(40, k) * 0.1**k * 0.9 ** (40 - k) for k in range(3))
    assert false_rise_power(base=0.0, true=0.1, n=40, rise=0.05) == pytest.approx(three_or_more)
    assert false_rise_power(base=0.0, true=0.0, n=40, rise=0.05) == 0.0
    for bad in ({"base": 1.2}, {"true": -0.1}, {"n": 0}, {"drop": 1.5}):
        with pytest.raises(ValueError):
            regression_power(**({"base": 0.5, "true": 0.3, "n": 30, "drop": 0.1} | bad))  # type: ignore[arg-type]
