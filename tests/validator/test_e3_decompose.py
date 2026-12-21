"""Powerplan P3c, ADR-083 decision 3 (addendum 1) and ADR-084 decision 2: the pure part of E3, the cost-prior pairs
with the keep-loss record (`validator/e3_decompose.py`). A decomposition, not an adoption verdict."""

from __future__ import annotations

import math
from collections.abc import Mapping
from fractions import Fraction
from typing import cast

import numpy as np
import pytest

from quant_research.validator import e3_decompose as e3
from quant_research.validator.e3_decompose import (
    ARMS,
    KEEP_FIELDS,
    SHARES,
    PointT,
    block_bootstrap,
    cost_share,
    decomposition,
    digest_e3,
    keep_decomposition,
    keep_record,
    null_increase,
    null_key,
    oracle_stage_table,
    pick,
    registered_keys,
    registration_problems,
    report_problems,
    settings_e3,
    signal_key,
    stage_survival,
    t_stat,
)
from quant_research.validator.funnel_power import E3_SEEDS, REGISTERED_SEEDS, STAGES

DIGEST = "11eb1d51d8b2d84ffd323d7295bc7d72b2e924e80f5ff71cb31330e0c1a5eec3"  # registered: 후보_v1 = 50
UNREGISTERED_DIGEST = "b0e891040e437e26afdf5f44e880c21d7e8efee4868a8f7c1e7f8cd1e2455af5"  # the frame of P3c


def test_e3_seeds_are_75_and_76() -> None:
    assert E3_SEEDS == {"signal": 75, "null_neutral": 76}
    assert (e3.SIGNAL_SEED, e3.NULL_SEED) == (75, 76)
    assert {75, 76} <= REGISTERED_SEEDS and e3.TRIAL_SEED == 9 and e3.TRIAL_SEED not in REGISTERED_SEEDS
    assert settings_e3()["seeds"] == {"signal": 75, "null_neutral": 76, "trial": 9}


def test_the_registered_keys_are_258_signal_pairs_and_888_neutral_null_batches() -> None:
    keys = registered_keys()
    signal = {k for k in keys if k.startswith("signal|")}
    null = {k for k in keys if k.startswith("null|")}
    assert (len(signal), len(null), len(keys)) == (258, 888, 1146)
    assert signal_key("cross", 128) in keys and signal_key("cross", 129) not in keys
    assert null_key("low_vol", 443) in keys and null_key("mean_reversion", 444) not in keys
    assert all(k.startswith("null|neutral|") for k in null)  # no bootstrap null in E3
    assert {k.split("|")[1] for k in signal} == {"slow_reversion", "cross"}


def test_the_arms_differ_in_the_cost_only() -> None:
    assert ARMS == {
        "c": {"selection_rule": "funnel", "selection_sr": "residual", "cost": "calibrated"},
        "p": {"selection_rule": "funnel", "selection_sr": "residual", "cost": "prior"},
    }


def test_the_e3_digest_is_pinned() -> None:
    """Changing an arm, a seed, the S rule, the keep fields, the oracle stages or the bootstrap moves the digest."""
    s = settings_e3()
    assert digest_e3() == DIGEST
    assert s["arms"] == ARMS and s["min_free_mb"] == 3_000
    cost = cast(Mapping[str, object], s["cost_share"])
    assert isinstance(cost, Mapping) and cost["reference_candidates"] == "50/1"  # 후보_v1 = 50
    assert cost["main"] == 0.5 and cost["minor"] == 0.2 and "denominator" in str(cost["undefined"])
    keep = cast(Mapping[str, object], s["keep"])
    assert isinstance(keep, Mapping) and keep["fields"] == list(KEEP_FIELDS) and keep["shares"] == list(SHARES)
    assert s["oracle_stage"] == {
        "stages": ["pass", "bar", "holdout_h0", "holdout_psr"],
        "bar": "expected_max_sr(pooled N, 1 / joined confirmation days)",
        "holdout": "sr_test rejects H0, then PSR > 1 - alpha / k (funnel_power.oracle_stage)",
    }
    assert s["bootstrap"] == {
        "unit": "batch",
        "replications": 10_000,
        "seed": 0,
        "level": 0.95,
        "interval": "percentile",
    }
    assert s["harness"] == {"version": "v2.1", "source": "neutral", "cost": "cost-cal-v1:ecb38effb8f1"}
    assert str(s["validator_rule"]).startswith("cd87ba40")
    assert digest_e3(candidates_v1=Fraction(50)) == DIGEST  # the reference count is part of the registration
    assert digest_e3(candidates_v1=None) == UNREGISTERED_DIGEST != DIGEST
    assert settings_e3(candidates_v1=Fraction(101, 2))["cost_share"] != cost


def test_e3_is_registered_with_the_reference_count_50() -> None:
    """ADR-083 addendum 7: 후보_v1 = m1a's z 4 R0 candidates, 50 of 258 (22 slow_reversion + 28 cross)."""
    reference = e3.CANDIDATES_V1
    assert reference == Fraction(50)
    assert registration_problems() == []
    assert e3.REGISTRATION_DOC == "docs/measurements/2026-12-21-e3-registration.md"


def test_an_e3_without_a_reference_count_is_not_registered() -> None:
    assert any("후보_v1" in p for p in registration_problems(None))
    assert registration_problems(Fraction(50)) == []


# ---- the keep record


def _series(sr: float, days: int, seed: int) -> np.ndarray:
    x = np.random.default_rng(seed).standard_normal(days)
    x = (x - x.mean()) / x.std(ddof=1)
    return np.asarray(x + sr, dtype=np.float64)


def test_t_is_the_daily_sr_times_the_root_of_the_days() -> None:
    assert t_stat(_series(0.2, 400, 1)) == pytest.approx(0.2 * 20.0)
    assert t_stat(np.asarray([1.0, 3.0])) == pytest.approx(2.0 / math.sqrt(2.0) * math.sqrt(2.0))
    assert t_stat(np.zeros(120)) is None  # no variance: no SR
    assert t_stat(np.asarray([0.5])) is None and t_stat(np.zeros(0)) is None and t_stat(None) is None


def _points() -> list[PointT]:
    return [
        PointT(11, True, 0.30, 0.10, 3.0, 2.5),  # the raw SR's pick
        PointT(12, True, 0.20, 0.25, 2.0, 1.0),  # the residual SR's pick: what the rule really chose
        PointT(13, False, 0.90, 0.90, 5.0, 4.0),  # unexposed: an S2 point (p* may be it) that no rule may pick
        PointT(14, True, None, None, None, None),  # no pnl on the confirmation: neither p* nor a pick
    ]


def test_the_keep_record_names_the_five_t_values() -> None:
    """ADR-084 decision 2, read literally: p* = the S2 point with the largest GROSS confirmation t; t_N(p*) = that
    point's net t; t_S(raw) = the net t of the point the selection-split raw SR picks; t_S = the net t of the point
    the residual SR (the rule in force) picks."""
    oracle = _series(0.3, 100, 2)
    keep = keep_record(oracle, _points(), stage="bar")
    assert tuple(keep) == KEEP_FIELDS
    assert keep["t_o"] == pytest.approx(3.0) and keep["days"] == 100 and keep["oracle_stage"] == "bar"
    assert (keep["t_g_star"], keep["t_n_pstar"], keep["t_s_raw"], keep["t_s"]) == (5.0, 4.0, 2.5, 1.0)
    points = cast(list[dict[str, object]], keep["s2_points"])
    assert isinstance(points, list) and [p["trial_id"] for p in points] == [11, 12, 13, 14]
    assert [p["roles"] for p in points] == [["raw"], ["residual"], ["star"], []]
    assert points[2] == {
        "trial_id": 13,
        "exposed": False,
        "sr_raw": 0.9,
        "sr_residual": 0.9,
        "t_gross": 5.0,
        "t_net": 4.0,
        "roles": ["star"],
    }


def test_the_picks_follow_the_runner_s_rule() -> None:
    """Exposed points only, the largest SR, the EARLIER trial on a tie (campaign_runner.summarize)."""
    tie = [
        PointT(5, True, 0.2, 0.1, 1.0, 1.0),
        PointT(4, True, 0.2, 0.3, 1.0, 1.0),
        PointT(6, False, 0.9, 0.9, 1.0, 1.0),
    ]
    raw, resid = pick(tie, "raw"), pick(tie, "residual")
    assert raw is not None and resid is not None and (raw.trial_id, resid.trial_id) == (4, 4)
    assert pick([PointT(6, False, 0.9, 0.9, 1.0, 1.0)], "raw") is None  # nothing exposed: nothing picked
    only = pick([PointT(7, True, None, None, None, None)], "residual")  # the runner picks it (its SR reads -inf)
    assert only is not None and only.trial_id == 7


def test_a_keep_record_without_a_pick_has_no_t_s() -> None:
    keep = keep_record(_series(0.3, 100, 2), [PointT(13, False, 0.9, 0.9, 5.0, 4.0)], stage="pass")
    assert (keep["t_g_star"], keep["t_n_pstar"], keep["t_s_raw"], keep["t_s"]) == (5.0, 4.0, None, None)
    empty = keep_record(np.zeros(0), [], stage="bar")
    assert [empty[f] for f in ("t_o", "t_g_star", "t_n_pstar", "t_s_raw", "t_s")] == [None] * 5 and empty["days"] == 0
    star_tie = keep_record(  # two points with the same gross t: the earlier trial is p*
        _series(0.3, 100, 2), [PointT(9, True, 0.1, 0.1, 2.0, 0.5), PointT(8, True, 0.2, 0.2, 2.0, 1.5)], stage="pass"
    )
    assert star_tie["t_n_pstar"] == 1.5


# ---- the decomposition


def _keep(
    t_o: float | None, t_g: float | None, t_n: float | None, t_raw: float | None, t_s: float | None
) -> dict[str, object]:
    return {
        "t_o": t_o,
        "t_g_star": t_g,
        "t_n_pstar": t_n,
        "t_s_raw": t_raw,
        "t_s": t_s,
        "days": 454,
        "s2_points": [],
        "oracle_stage": "pass",
    }


def _signal(k: int, keep: Mapping[str, object] | None, *, alpha: str = "cross") -> dict[str, object]:
    c: dict[str, object] = {"cause": "below_bar", "r0": False, "r1": False, "r2": False}
    if keep is not None:
        c["keep"] = dict(keep)
    return {"key": signal_key(alpha, k), "c": c, "p": {"cause": "below_bar", "r0": False, "r1": False, "r2": False}}


def test_keep_shares_telescope_to_the_total_loss() -> None:
    """Two batches by hand. t_O 4 and 6, t_S 1 and 4: L = 5 of 10. The four shares (of the oracle's t) sum to
    1 - t_S / t_O = 0.5; a negative share is reported as it is."""
    rows = [_signal(0, _keep(4.0, 3.0, 2.5, 2.0, 1.0)), _signal(1, _keep(6.0, 5.0, 3.0, 3.5, 4.0))]
    d = keep_decomposition(rows, reps=200, seed=0)
    assert (d.batches, d.excluded, d.t_o, d.t_s, d.loss) == (2, 0, 10.0, 5.0, 5.0)
    assert tuple(d.shares) == SHARES == ("expression", "cost", "s3_noise", "residual_selection")
    assert [d.shares[s].total for s in SHARES] == [2.0, 2.5, 0.0, 0.5]  # (1 + 1), (0.5 + 2), (0.5 - 0.5), (1 - 0.5)
    assert [d.shares[s].of_oracle for s in SHARES] == pytest.approx([0.2, 0.25, 0.0, 0.05])
    assert math.fsum(d.shares[s].of_oracle or 0.0 for s in SHARES) == pytest.approx(1.0 - d.t_s / d.t_o)
    assert [d.shares[s].of_loss for s in SHARES] == pytest.approx([0.4, 0.5, 0.0, 0.1])  # ADR-084 decision 4 reads L
    assert math.fsum(d.shares[s].total for s in SHARES) == pytest.approx(d.loss)
    one = keep_decomposition([_signal(1, _keep(6.0, 5.0, 3.0, 3.5, 4.0))], reps=50, seed=0)
    assert [one.shares[s].total for s in SHARES] == [1.0, 2.0, -0.5, -0.5]  # negative shares stay


def test_a_batch_without_all_five_t_values_is_left_out_and_counted() -> None:
    rows = [
        _signal(0, _keep(4.0, 3.0, 2.5, 2.0, 1.0)),
        _signal(1, _keep(6.0, 5.0, 3.0, None, None)),  # nothing was picked
        _signal(2, _keep(None, 5.0, 3.0, 3.5, 4.0)),  # the oracle had no variance
        _signal(3, _keep(5.0, 4.0, math.nan, 3.0, 2.0)),
    ]
    d = keep_decomposition(rows, reps=50, seed=0)
    assert (d.batches, d.excluded, d.t_o, d.loss) == (1, 3, 4.0, 3.0)
    none = keep_decomposition(rows[1:], reps=50, seed=0)
    assert (none.batches, none.excluded, none.loss) == (0, 3, 0.0)
    assert all(none.shares[s].of_oracle is None and none.shares[s].interval is None for s in SHARES)
    zero_loss = keep_decomposition([_signal(0, _keep(4.0, 4.0, 4.0, 4.0, 4.0))], reps=50, seed=0)
    assert all(zero_loss.shares[s].of_loss is None for s in SHARES)  # L = 0: no share of the loss
    assert [zero_loss.shares[s].of_oracle for s in SHARES] == [0.0] * 4
    with pytest.raises(ValueError, match="keep"):
        keep_decomposition([_signal(0, None)], reps=50, seed=0)


def test_block_bootstrap_interval_is_deterministic_for_a_seed() -> None:
    rng = np.random.default_rng(5)
    t_o = 4.0 + rng.random(40)
    parts = rng.normal(0.5, 0.4, size=(40, 4))
    a = block_bootstrap(parts, t_o, reps=500, seed=3)
    b = block_bootstrap(parts, t_o, reps=500, seed=3)
    c = block_bootstrap(parts, t_o, reps=500, seed=4)
    assert a is not None and b is not None and c is not None
    assert a == b and a != c
    assert len(a.of_oracle) == 4 and len(a.of_loss) == 4
    point = parts.sum(axis=0) / t_o.sum()
    for interval, p in zip(a.of_oracle, point, strict=True):
        assert interval is not None
        assert interval[0] < float(p) < interval[1]  # the batch-resampled 95 % interval holds the point estimate here
    same = block_bootstrap(np.tile(parts[:1], (9, 1)), np.tile(t_o[:1], 9), reps=100, seed=1)
    assert same is not None
    for interval, p in zip(same.of_oracle, parts[0] / t_o[0], strict=True):
        assert interval == (
            pytest.approx(float(p)),
            pytest.approx(float(p)),
        )  # identical batches: every resample is the same
    assert block_bootstrap(np.zeros((0, 4)), np.zeros(0), reps=100, seed=1) is None
    with pytest.raises(ValueError):
        block_bootstrap(parts, t_o[:-1], reps=100, seed=1)
    rows = [
        _signal(k, _keep(float(t_o[k]), *(float(t_o[k] - parts[k, : j + 1].sum()) for j in range(4))))
        for k in range(40)
    ]
    d1, d2 = keep_decomposition(rows, reps=300, seed=7), keep_decomposition(rows, reps=300, seed=7)
    assert d1 == d2 and d1.shares["cost"].interval is not None and d1.shares["cost"].loss_interval is not None


def test_cost_share_is_undefined_when_the_denominator_is_not_positive() -> None:
    """ADR-083 addendum 1: S is not computed; the reading is "판정 불가", recorded as mixed."""
    for cand_c, v1 in ((10, Fraction(10)), (12, Fraction(10)), (0, Fraction(0))):
        s = cost_share(cand_p=15, cand_c=cand_c, cand_v1=v1)
        assert (s.value, s.band, s.recorded_as) == (None, "undefined", "mixed")
    no_reference = cost_share(cand_p=15, cand_c=10, cand_v1=None)
    assert (no_reference.value, no_reference.band, no_reference.recorded_as) == (None, "undefined", "mixed")
    assert "판정 불가" in e3.BAND_TEXT["undefined"]


def test_cost_share_bands_at_their_boundaries() -> None:
    """S >= 0.5: cost is the main cause; S <= 0.2: it is not; between: mixed. The boundaries belong to the outer
    bands and are compared in whole counts (10 / 50 is 0.2 exactly)."""

    def band(p: int, c: int, v1: Fraction) -> tuple[float | None, str]:
        s = cost_share(cand_p=p, cand_c=c, cand_v1=v1)
        return s.value, s.band

    assert band(30, 10, Fraction(50)) == (0.5, "main")  # 20 / 40
    assert band(29, 10, Fraction(50)) == (pytest.approx(19 / 40), "mixed")
    assert band(18, 10, Fraction(50)) == (0.2, "minor")  # 8 / 40
    assert band(19, 10, Fraction(50)) == (pytest.approx(9 / 40), "mixed")
    assert band(10, 10, Fraction(50)) == (0.0, "minor")
    assert band(8, 10, Fraction(50)) == (pytest.approx(-0.05), "minor")  # arm P found fewer: reported as it is
    assert band(60, 10, Fraction(50)) == (1.25, "main")
    assert band(13, 10, Fraction(25)) == (0.2, "minor")  # 3 / 15: 0.2 in whole counts, not 0.19999999999999998
    assert band(11, 4, Fraction(35, 2)) == (pytest.approx(7 / 13.5), "main")  # a converted reference need not be whole
    s = cost_share(cand_p=30, cand_c=10, cand_v1=Fraction(50))
    assert (s.cand_p, s.cand_c, s.cand_v1, s.recorded_as) == (30, 10, Fraction(50), "main")


# ---- rows


PROV: dict[str, object] = {
    "code_sha": "c" * 40,
    "settings_digest": DIGEST,
    "registration_sha256": "r" * 64,
    "trial": False,
}


def _arm(r0: bool, r1: bool, passed: bool | None = None, *, reach: int = 3) -> dict[str, object]:
    arm: dict[str, object] = {
        "cause": "candidate" if r0 else "below_bar",
        "r0": r0,
        "r1": r1,
        "r2": r1,
        "stages": {name: i < reach for i, name in enumerate(STAGES)},
    }
    if passed is not None:
        arm["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return arm


def _whole() -> list[dict[str, object]]:
    """The whole registered key set: arm C has 6 R0 candidates (4 pass), arm P 16 (12 pass) among the 258 signal
    pairs; the null has 1 false candidate in arm C and 3 in arm P."""
    rows: list[dict[str, object]] = []
    for alpha in e3.ALPHAS:
        for k in range(e3.PAIRS_PER_ALPHA):
            c = (
                _arm(True, True, k < 2, reach=8 if k < 2 else 7)
                if k < 3
                else _arm(False, k < 5, False if k < 5 else None)
            )
            p = _arm(True, True, k < 5 or k == 7, reach=7) if k < 8 else _arm(False, False)
            stage = "pass" if k < 60 else "bar" if k < 100 else "holdout_h0" if k < 120 else "holdout_psr"
            c["keep"] = _keep(4.0, 3.0, 2.5, 2.0, 1.0) | {"oracle_stage": stage}
            p["t_s"] = 1.5
            rows.append({"key": signal_key(alpha, k), "kind": "signal", "alpha": alpha, "k": k, "c": c, "p": p} | PROV)
    for family in e3.CELL_FAMILY.values():
        for k in range(e3.NULL_MARKETS):
            c = _arm(True, True, False) if (family, k) == ("low_vol", 0) else _arm(False, False)
            p = (
                _arm(True, True, k == 1)
                if family == "low_vol" and k < 3
                else _arm(False, k == 5, False if k == 5 else None)
            )
            rows.append(
                {"key": null_key(family, k), "kind": "null_neutral", "family": family, "k": k, "c": c, "p": p} | PROV
            )
    return rows


def test_the_whole_design_has_no_report_problem() -> None:
    assert report_problems(_whole(), DIGEST) == []


def test_report_problems_name_what_keeps_the_rows_from_being_read() -> None:
    rows = _whole()
    assert any("trial rows" in p for p in report_problems([rows[0] | {"trial": True}, *rows[1:]], DIGEST))
    assert any("1 registered keys have no row" in p for p in report_problems(rows[:-1], DIGEST))
    assert any("more than once" in p for p in report_problems([*rows, rows[0]], DIGEST))
    extra = rows[0] | {"key": "null|bootstrap|low_vol|0"}  # E3 has no bootstrap null
    assert any("outside the registered design" in p for p in report_problems([*rows, extra], DIGEST))
    mixed = [rows[0] | {"code_sha": "d" * 40}, *rows[1:]]
    assert any("2 different code_sha" in p for p in report_problems(mixed, DIGEST))
    assert any("settings digest" in p for p in report_problems(rows, "0" * 64))
    other = [r | {"settings_digest": "0" * 64} for r in rows]
    assert any("settings digest" in p for p in report_problems(other, DIGEST))
    for arm in ("c", "p"):
        unjudged = dict(rows[0])
        unjudged[arm] = {k: v for k, v in _arm(True, True, True).items() if k != "verdict"} | {
            "keep": _keep(4, 3, 2, 2, 1)
        }
        problems = report_problems([unjudged, *rows[1:]], DIGEST)
        assert any(f"1 R0 candidates have no verdict, e.g. signal|slow_reversion|0 arm {arm}" in p for p in problems)
    no_keep = dict(rows[0])
    no_keep["c"] = {k: v for k, v in _arm(False, False).items()}
    assert any("1 signal rows have no whole keep record" in p for p in report_problems([no_keep, *rows[1:]], DIGEST))
    half = dict(rows[0])
    half["c"] = _arm(False, False) | {"keep": {"t_o": 1.0}}
    assert any("keep record" in p for p in report_problems([half, *rows[1:]], DIGEST))
    assert any("arm p is missing" in p for p in report_problems([{**rows[0], "p": None}, *rows[1:]], DIGEST))
    assert report_problems([], DIGEST)  # nothing at all is not the design


def test_the_decomposition_reads_the_whole_design_only() -> None:
    rows = _whole()
    with pytest.raises(ValueError, match="cannot be read"):
        decomposition(rows[:-1], settings_digest=DIGEST, candidates_v1=Fraction(50), reps=50)
    d = decomposition(rows, settings_digest=DIGEST, candidates_v1=Fraction(50), reps=50)
    assert (d.pairs, d.candidates["c"], d.candidates["p"]) == (258, 6, 16)
    assert (d.passes["c"], d.passes["p"]) == (4, 12)
    assert d.cost.value == pytest.approx(10 / 44) and d.cost.band == "mixed"
    assert d.keep.batches == 258 and d.keep.excluded == 0
    assert [d.keep.shares[s].of_oracle for s in SHARES] == pytest.approx([0.25, 0.125, 0.125, 0.25])
    assert d.t_s_p == (258, pytest.approx(1.5 * 258))
    undefined = decomposition(rows, settings_digest=DIGEST, candidates_v1=None, reps=50)
    assert undefined.cost.band == "undefined" and undefined.keep == d.keep  # the keep reading does not need 후보_v1


def test_the_oracle_stage_table_counts_where_the_oracle_fell() -> None:
    table = oracle_stage_table(_whole())
    assert list(table) == ["pass", "bar", "holdout_h0", "holdout_psr"]
    assert {s: row.batches for s, row in table.items()} == {"pass": 120, "bar": 80, "holdout_h0": 40, "holdout_psr": 18}
    assert (table["pass"].candidates_c, table["pass"].passes_c, table["pass"].candidates_p) == (6, 4, 16)
    assert table["bar"].candidates_c == 0
    odd = _signal(0, _keep(4.0, 3.0, 2.5, 2.0, 1.0) | {"oracle_stage": "lost"})
    with pytest.raises(ValueError, match="oracle stage"):
        oracle_stage_table([odd])


def test_the_null_increase_is_arm_p_minus_arm_c() -> None:
    n = null_increase(_whole())
    assert (n.batches, n.candidates_c, n.candidates_p, n.increase) == (888, 1, 3, 2)
    assert (n.r1_c, n.r1_p, n.passes_c, n.passes_p) == (1, 5, 0, 1)
    assert null_increase([]).batches == 0


def test_stage_survival_counts_each_arm_s_batches_per_stage() -> None:
    rows = _whole()
    c, p = stage_survival(rows, "c"), stage_survival(rows, "p")
    assert tuple(c) == STAGES
    assert c["s1"] == p["s1"] == 258 and c["candidate"] == 6 and c["validated"] == 4
    assert p["candidate"] == 16 and p["validated"] == 0 and p["exposed"] == 258
    assert c["cross_positive"] == 6 and p["s2_positive"] == 16
    with pytest.raises(ValueError, match="stages"):
        stage_survival([{"key": signal_key("cross", 0), "c": {"cause": "x"}, "p": {}}], "c")
