"""ADR-073 (t5impl): the three pre-registered combiners, the correlation gate and the composition rule."""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_research.search.combine import (
    FIXED_WEIGHT_TOLERANCE,
    Candidate,
    CombinerKind,
    causal_weights,
    check_combiner,
    choose_combiner,
    combine_returns,
    pairwise_correlation,
    select_ingredients,
)


def _returns(days: int = 120, k: int = 3, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    scale = np.array([0.01, 0.02, 0.04])[:k]
    return rng.normal(0.0005, 1.0, size=(days, k)) * scale


def test_equal_weights_are_one_over_k_on_every_day() -> None:
    w = causal_weights(_returns(), "equal")
    assert w.shape == (120, 3)
    assert np.allclose(w, 1.0 / 3.0)


def test_inv_vol_is_equal_before_the_lookback_and_inverse_volatility_after() -> None:
    r = _returns()
    w = causal_weights(r, "inv_vol", lookback_days=30)
    assert np.allclose(w[:30], 1.0 / 3.0)  # day 30 is the first with 30 earlier days
    sd = np.std(r[10:40], axis=0, ddof=1)  # day 40 reads days 10..39
    assert np.allclose(w[40], (1.0 / sd) / np.sum(1.0 / sd))
    assert np.allclose(np.sum(w, axis=1), 1.0)
    assert w[100, 0] > w[100, 1] > w[100, 2]  # the calmest ingredient weighs most


@pytest.mark.parametrize(("kind", "alpha"), [("inv_vol", None), ("ridge", 0.5)])
def test_weights_do_not_read_the_day_they_apply_to_or_later(kind: CombinerKind, alpha: float | None) -> None:
    r = _returns()
    changed = r.copy()
    changed[60:] = changed[60:] * -3.0 + 0.01
    a = causal_weights(r, kind, lookback_days=30, alpha=alpha)
    b = causal_weights(changed, kind, lookback_days=30, alpha=alpha)
    assert np.array_equal(a[:61], b[:61])  # day 60 reads days 30..59 only
    assert not np.allclose(a[61:], b[61:])


def test_ridge_converges_to_equal_weights_under_a_strong_penalty() -> None:
    r = _returns()
    loose = causal_weights(r, "ridge", lookback_days=30, alpha=0.01)
    strong = causal_weights(r, "ridge", lookback_days=30, alpha=1e6)
    assert np.allclose(strong, 1.0 / 3.0, atol=1e-4)
    assert np.max(np.abs(loose[30:] - 1.0 / 3.0)) > 0.05
    assert np.allclose(np.sum(loose, axis=1), 1.0)
    assert np.all(loose >= 0.0)  # an ingredient is never shorted


def test_ridge_prefers_the_ingredient_that_earned_in_the_lookback() -> None:
    rng = np.random.default_rng(3)
    r = rng.normal(0.0, 0.01, size=(90, 2))
    r[:, 0] += 0.01  # ingredient 0 earns one sd a day
    w = causal_weights(r, "ridge", lookback_days=60, alpha=0.1)
    assert w[80, 0] > w[80, 1]


def test_a_flat_ingredient_in_the_lookback_keeps_equal_weights() -> None:
    r = _returns()
    r[:, 1] = 0.0
    assert np.allclose(causal_weights(r, "inv_vol", lookback_days=30), 1.0 / 3.0)
    assert np.allclose(causal_weights(r, "ridge", lookback_days=30, alpha=1.0)[30:].sum(axis=1), 1.0)


@pytest.mark.parametrize(
    ("kind", "lookback", "alpha"),
    [("inv_vol", None, None), ("ridge", 30, None), ("ridge", None, 1.0), ("ridge", 30, 0.0), ("inv_vol", 1, None)],
)
def test_a_combiner_without_its_registered_numbers_is_refused(
    kind: CombinerKind, lookback: int | None, alpha: float | None
) -> None:
    with pytest.raises(ValueError, match="combiner"):
        causal_weights(_returns(), kind, lookback_days=lookback, alpha=alpha)


def test_equal_takes_no_numbers_and_one_column_is_refused() -> None:
    with pytest.raises(ValueError, match="combiner"):
        causal_weights(_returns(), "equal", lookback_days=30)
    with pytest.raises(ValueError, match="two"):
        causal_weights(_returns(k=1), "equal")


def test_combined_return_is_the_weighted_sum_of_the_day() -> None:
    r = _returns()
    w = causal_weights(r, "inv_vol", lookback_days=30)
    c = combine_returns(r, w)
    assert c.shape == (120,)
    assert math.isclose(c[50], float(np.dot(r[50], w[50])))


def test_pairwise_correlation_matches_numpy_and_marks_a_flat_series_undefined() -> None:
    r = _returns()
    corr = pairwise_correlation([r[:, 0], r[:, 1], np.zeros(120)])
    assert math.isclose(corr[0, 1], float(np.corrcoef(r[:, 0], r[:, 1])[0, 1]))
    assert corr[0, 0] == 1.0
    assert math.isnan(corr[0, 2])
    with pytest.raises(ValueError, match="days"):
        pairwise_correlation([r[:, 0], r[:50, 1]])


def _corr(pairs: dict[tuple[int, int], float], k: int) -> np.ndarray:
    m = np.eye(k)
    for (i, j), v in pairs.items():
        m[i, j] = m[j, i] = v
    return m


def test_selection_keeps_one_ingredient_per_source_in_registered_order() -> None:
    cands = [
        Candidate("px-a", "price", True),
        Candidate("px-b", "price", True),
        Candidate("dv-a", "derivatives", True),
    ]
    sel = select_ingredients(cands, _corr({}, 3), limit=0.2)
    assert sel.chosen == ("px-a", "dv-a")
    assert sel.same_source == ("px-b",)
    assert sel.correlated == ()


def test_selection_skips_ineligible_ingredients_and_lets_the_next_of_the_source_in() -> None:
    cands = [
        Candidate("px-a", "price", False),
        Candidate("px-b", "price", True),
        Candidate("dv-a", "derivatives", True),
    ]
    sel = select_ingredients(cands, _corr({}, 3), limit=0.2)
    assert sel.chosen == ("px-b", "dv-a")
    assert sel.ineligible == ("px-a",)


def test_correlation_at_the_limit_passes_and_above_it_drops_the_later_ingredient() -> None:
    cands = [Candidate("a", "price", True), Candidate("b", "derivatives", True), Candidate("c", "flow", True)]
    at = select_ingredients(cands, _corr({(0, 1): 0.2}, 3), limit=0.2)
    assert at.chosen == ("a", "b", "c")
    above = select_ingredients(cands, _corr({(0, 1): 0.2001}, 3), limit=0.2)
    assert above.chosen == ("a", "c")
    assert above.correlated == ("b",)
    negative = select_ingredients(cands, _corr({(0, 1): -0.9}, 3), limit=0.2)
    assert negative.chosen == ("a", "b", "c")  # the gate is on the correlation, not its size


def test_an_undefined_correlation_drops_the_later_ingredient() -> None:
    cands = [Candidate("a", "price", True), Candidate("b", "derivatives", True)]
    sel = select_ingredients(cands, _corr({(0, 1): math.nan}, 2), limit=0.2)
    assert sel.chosen == ("a",)
    assert sel.correlated == ("b",)


def test_a_dropped_ingredient_does_not_block_a_later_one_it_correlates_with() -> None:
    cands = [Candidate("a", "price", True), Candidate("b", "derivatives", True), Candidate("c", "flow", True)]
    sel = select_ingredients(cands, _corr({(0, 1): 0.5, (1, 2): 0.9}, 3), limit=0.2)
    assert sel.chosen == ("a", "c")


def test_selection_refuses_a_matrix_of_the_wrong_shape_and_duplicate_ids() -> None:
    cands = [Candidate("a", "price", True), Candidate("b", "derivatives", True)]
    with pytest.raises(ValueError, match="correlation"):
        select_ingredients(cands, np.eye(3), limit=0.2)
    with pytest.raises(ValueError, match="duplicate"):
        select_ingredients([cands[0], cands[0]], np.eye(2), limit=0.2)


def test_another_combiner_is_used_only_when_it_beats_equal_weights() -> None:
    assert choose_combiner({"equal": 0.10, "inv_vol": 0.10, "ridge": 0.09}) == "equal"
    assert choose_combiner({"equal": 0.10, "inv_vol": 0.11, "ridge": 0.12}) == "ridge"
    assert choose_combiner({"equal": 0.10, "inv_vol": None}) == "equal"
    assert choose_combiner({"equal": None, "inv_vol": 0.3}) == "equal"  # nothing to beat: the default stays
    with pytest.raises(ValueError, match="equal"):
        choose_combiner({"inv_vol": 0.2})


# powerplan P4a (2026-12-18), ADR-085 A2: the combiner kind "fixed" (weights fixed before any result)


def test_a_fixed_combiner_needs_one_positive_weight_per_component_summing_to_one() -> None:
    ok = check_combiner("fixed", None, None, weights=(0.7, 0.3), components=2)
    assert ok == []
    assert check_combiner("fixed", None, None, weights=(0.5, 0.25, 0.25), components=3) == []
    assert check_combiner("fixed", None, None, weights=(0.7, 0.3)) == []  # the count is checked where it is known
    assert any("weights" in p for p in check_combiner("fixed", None, None))  # no weights at all
    assert any("one weight per" in p for p in check_combiner("fixed", None, None, weights=(0.7, 0.3), components=3))
    assert any("one weight per" in p for p in check_combiner("fixed", None, None, weights=(1.0,), components=2))
    for bad in ((1.0, 0.0), (1.2, -0.2), (math.nan, 0.5), (math.inf, 0.5)):
        assert any("> 0" in p for p in check_combiner("fixed", None, None, weights=bad, components=2)), bad
    for off in ((0.7, 0.2), (0.7, 0.31), (0.5, 0.5 + 1e-6)):
        assert any("sum to 1" in p for p in check_combiner("fixed", None, None, weights=off, components=2)), off
    assert check_combiner("fixed", None, None, weights=(0.1, 0.2, 0.7), components=3) == []  # float sum 0.999..9
    assert check_combiner("fixed", None, None, weights=(0.5, 0.5 + FIXED_WEIGHT_TOLERANCE / 2), components=2) == []
    # fixed takes nothing but its weights, and no other kind takes weights
    assert any("lookback_days" in p for p in check_combiner("fixed", 30, None, weights=(0.7, 0.3)))
    assert any("alpha" in p for p in check_combiner("fixed", None, 1.0, weights=(0.7, 0.3)))
    assert any("weights" in p for p in check_combiner("equal", None, None, weights=(0.5, 0.5)))
    assert any("weights" in p for p in check_combiner("inv_vol", 30, None, weights=(0.5, 0.5)))
    assert any("weights" in p for p in check_combiner("ridge", 30, 1.0, weights=(0.5, 0.5)))
    # the three earlier kinds are judged as before when no weights are given
    assert check_combiner("equal", None, None) == [] and check_combiner("inv_vol", 30, None) == []
    assert check_combiner("ridge", 30, 1.0) == []


def test_fixed_weights_are_applied_every_day() -> None:
    r = _returns()
    w = causal_weights(r, "fixed", weights=(0.5, 0.3, 0.2))
    assert w.shape == r.shape
    assert np.array_equal(w, np.tile(np.array([0.5, 0.3, 0.2]), (len(r), 1)))  # day 0 too: no equal-weight start
    assert np.allclose(combine_returns(r, w), 0.5 * r[:, 0] + 0.3 * r[:, 1] + 0.2 * r[:, 2])
    changed = r.copy()
    changed[60:] *= -3.0
    assert np.array_equal(causal_weights(changed, "fixed", weights=(0.5, 0.3, 0.2)), w)  # nothing is read
    with pytest.raises(ValueError, match="one weight per"):
        causal_weights(r, "fixed", weights=(0.5, 0.5))
    with pytest.raises(ValueError, match="weights"):
        causal_weights(r, "fixed")
    with pytest.raises(ValueError, match="weights"):
        causal_weights(r, "equal", weights=(0.5, 0.3, 0.2))
