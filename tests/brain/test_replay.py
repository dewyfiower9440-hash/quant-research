import math

import pytest

from quant_research.brain.replay import PoolCandidate, PoolPoint, replay, spearman, summarize_pool


def pt(key: str, pooled: float, sel: float, *, s1: float = 1.0, exp: float = 0.1, chosen: bool = False) -> PoolPoint:
    return PoolPoint(key, s1, sel, exp, pooled, pooled, pooled, chosen, chosen)


def test_spearman_basic_and_ties() -> None:
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert spearman([1, 1, 1, 1], [1, 2, 3, 4]) is None
    assert spearman([1, 2, 3], [1, 2, 3]) is None
    r = spearman([1, 2, 2, 3], [1, 2, 3, 4])
    assert r is not None
    assert 0.9 < r < 1.0


def test_summarize_pool_selection_efficiency_and_rank() -> None:
    pts = [
        pt("a", 0.16, 0.10),
        pt("b", 0.12, 0.14),
        pt("c", 0.10, 0.09, chosen=True),
        pt("d", 0.20, 0.05, exp=0.01),  # not eligible: exposure below the floor
        pt("e", 0.05, 0.02),
    ]
    r = summarize_pool(pts, bar=0.118, min_exposure=0.05)
    assert r.points == 5
    assert r.eligible == 4
    assert r.above_bar == 2
    assert r.pool_best == pytest.approx(0.16)
    assert r.chosen == pytest.approx(0.10)
    assert r.chosen_rank == 3
    assert r.by_selection == pytest.approx(0.12)
    assert r.selection_efficiency == pytest.approx(0.10 / 0.16)


def test_summarize_pool_empty_and_negative_best() -> None:
    r = summarize_pool([], bar=0.1, min_exposure=0.05)
    assert r.eligible == 0
    assert r.pool_best is None
    neg = summarize_pool([pt("a", -0.1, 0.1, chosen=True)], bar=0.1, min_exposure=0.05)
    assert neg.selection_efficiency is None


def test_replay_keeps_chosen_and_s2_points_when_sampling() -> None:
    pool = [PoolCandidate(f"p{i}", float(i), chosen=(i == 7), in_s2=(i in (3, 7, 9))) for i in range(30)]
    seen: list[str] = []

    def evaluate(key: str) -> dict[str, float | None]:
        seen.append(key)
        v = float(key[1:]) / 100
        return {"selection_sr": v, "selection_exposure": 0.1, "own_sr": v, "cross_sr": v, "pooled_sr": v}

    r = replay(pool, evaluate, sample=8, seed=1, bar=0.2, min_exposure=0.05)
    assert len(seen) == 8
    assert {"p3", "p7", "p9"} <= set(seen)
    assert r.chosen == pytest.approx(0.07)
    again: list[str] = []

    def evaluate2(key: str) -> dict[str, float | None]:
        again.append(key)
        return evaluate(key)

    replay(pool, evaluate2, sample=8, seed=1, bar=0.2, min_exposure=0.05)
    assert again == seen[:8]  # same seed, same sample and order


def test_replay_full_pool_when_no_sample() -> None:
    pool = [PoolCandidate(f"p{i}", None, False, False) for i in range(5)]
    r = replay(
        pool,
        lambda k: {
            "selection_sr": 0.1,
            "selection_exposure": 0.1,
            "own_sr": 0.1,
            "cross_sr": 0.1,
            "pooled_sr": math.nan,
        },
        sample=None,
        seed=0,
        bar=0.1,
        min_exposure=0.05,
    )
    assert r.points == 5
    assert r.eligible == 0
