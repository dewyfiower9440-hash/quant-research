"""Powerplan P3c: E2 (ADR-083 decision 4 with addendum 1), the effective-N bar M-rho. The registered design, the
bar, the candidate and verdict-coverage rules and the judgment (pure; the tool is tested in test_e2_tool.py)."""

from __future__ import annotations

import math
from collections.abc import Callable

import pytest

from quant_research.search.multiplicity import expected_max_sr
from quant_research.validator import e2_effective_n as e2
from quant_research.validator.e2_effective_n import (
    ALPHAS,
    ARM_KEY,
    CELL_FAMILY,
    NULL_MARKETS,
    NULL_SEED,
    NULLS,
    PAIRS_PER_ALPHA,
    SIGNAL_SEED,
    arm_flags,
    cover_rho,
    covered,
    digest_e2,
    judgment,
    m_rho_bar,
    m_rho_candidate,
    null_key,
    reached,
    registered_keys,
    registration_problems,
    report_problems,
    sensitivity_rhos,
    settings_e2,
    signal_key,
)
from quant_research.validator.funnel_power import E2_SEEDS, REGISTERED_SEEDS, mcnemar_p

N, DAYS = 481, 454  # the pooled N of a pair's one batch and the joined confirmation days of the registered shapes
RHO = 0.5
REGISTERED_DIGEST = "a1cd6d64ed9f8c5cd14069b25a0b9d757cce4cf78f5bb1f4aaac7f2f137457b4"  # rho-bar 0.0919... in it
Arm = dict[str, object]


def _bar(rho: float) -> float:
    return expected_max_sr(N, 1.0 / DAYS, rho=rho)


def _arm(kind: str, passed: bool | None = None, *, rho: float = RHO) -> Arm:
    """One arm record by where its pooled SR lies: "out" (the batch never reached the pooled comparison), "under"
    (reached, under every bar), "cover" (over the bar of rho + 0.1 only), "m" (over the bar of rho), "wide" (over
    the bar of rho - 0.1, under R0's), "r0" (an R0 candidate)."""
    lo, hi = sensitivity_rhos(rho)
    levels = {
        "under": 0.5 * _bar(0.95),
        "cover": (_bar(hi) + _bar(rho)) / 2,
        "m": (_bar(rho) + _bar(lo)) / 2,
        "wide": (_bar(lo) + _bar(0.0)) / 2,
        "r0": 1.5 * _bar(0.0),
    }
    if kind == "out":
        arm: Arm = {"cause": "sparse", "r0": False, "r1": False, "r2": False, "pooled_sr": None, "pooled_days": None}
        arm |= {"cross_sr": None, "not_cell_best": False, "pooled_n": N}
    else:
        arm = {
            "cause": "candidate" if kind == "r0" else "below_bar",
            "r0": kind == "r0",
            "r1": kind == "r0",
            "r2": kind == "r0",
            "pooled_sr": levels[kind],
            "pooled_threshold": _bar(0.0),
            "pooled_days": DAYS,
            "cross_sr": 0.01,
            "not_cell_best": False,
            "pooled_n": N,
        }
    arm |= arm_flags(arm, rho)
    if passed is not None:
        arm["verdict"] = {"passed": passed, "reasons": [], "insufficient": False}
    return arm


SignalArm = Callable[[str, int], Arm]
NullArm = Callable[[str, str, int], Arm]


def _signal_yes(alpha: str, k: int) -> Arm:
    """8 pairs pass at M-rho only, 2 pass at both bars: gain 8 / 258 = 0.031."""
    if alpha == "slow_reversion" and k < 8:
        return _arm("m", True)
    if alpha == "cross" and k < 2:
        return _arm("r0", True)
    return _arm("out")


def _null_quiet(_kind: str, _family: str, _k: int) -> Arm:
    return _arm("out")


def _whole(
    signal: SignalArm = _signal_yes, null: NullArm = _null_quiet, *, rho: float = RHO
) -> list[dict[str, object]]:
    prov: dict[str, object] = {
        "code_sha": "c" * 40,
        "settings_digest": digest_e2(rho),
        "registration_sha256": "r" * 64,
        "trial": False,
    }
    rows: list[dict[str, object]] = [
        {"key": signal_key(a, k), ARM_KEY: signal(a, k)} | prov for a in ALPHAS for k in range(PAIRS_PER_ALPHA)
    ]
    rows += [
        {"key": null_key(n, f, k), ARM_KEY: null(n, f, k)} | prov
        for n in NULLS
        for f in CELL_FAMILY.values()
        for k in range(NULL_MARKETS)
    ]
    return rows


def _judge(rows: list[dict[str, object]], rho: float = RHO) -> e2.Judgment:
    return judgment(rows, rho_bar=rho, settings_digest=digest_e2(rho))


# ---- the design


def test_e2_seeds_are_73_73_74() -> None:
    assert E2_SEEDS == {"signal_neutral": 73, "bootstrap": 74}
    assert (SIGNAL_SEED, NULL_SEED["neutral"], NULL_SEED["bootstrap"]) == (73, 73, 74)
    assert {73, 74} <= REGISTERED_SEEDS and e2.TRIAL_SEED == 9 and e2.TRIAL_SEED not in REGISTERED_SEEDS
    assert settings_e2(0.5)["seeds"] == {"signal": 73, "null_neutral": 73, "null_bootstrap": 74, "trial": 9}


def test_the_registered_keys_are_258_pairs_and_two_nulls_of_888() -> None:
    keys = registered_keys()
    assert len(keys) == 258 + 2 * 888
    assert sum(k.startswith("signal|") for k in keys) == 258
    for kind in ("neutral", "bootstrap"):
        assert sum(k.startswith(f"null|{kind}|") for k in keys) == 888
    assert {"signal|cross|128", "null|bootstrap|low_vol|443", "null|neutral|mean_reversion|0"} <= keys
    assert "signal|cross|129" not in keys and "null|neutral|low_vol|444" not in keys


def test_the_digest_is_pinned_and_rho_bar_is_in_it() -> None:
    """The registered digest (ADR-083 addendum 9: rho-bar from c1 / c2) and the frame's (no rho-bar) are both
    pinned; any rho-bar gives another digest, so rows written under one value are not read under another."""
    assert e2.RHO_BAR == 0.09191609165990049
    assert e2.REGISTRATION_DOC == "docs/measurements/2026-12-22-e2-registration.md"
    assert digest_e2() == digest_e2(e2.RHO_BAR) == REGISTERED_DIGEST
    assert digest_e2(None) == "8034d5089c63ed30c2ee1ec00a726cb5a83814050c78d5fce59e15594cee92a4"
    assert len({digest_e2(None), digest_e2(0.4), digest_e2(0.5), digest_e2(0.5000001), digest_e2()}) == 5
    assert settings_e2(0.5)["rho_bar"] == 0.5 and settings_e2()["rho_bar"] == e2.RHO_BAR
    assert settings_e2(None)["rho_bar"] is None
    assert settings_e2(0.5)["arm"] == {"selection_rule": "funnel", "selection_sr": "residual", "cost": "calibrated"}


def test_without_a_rho_bar_nothing_is_registered() -> None:
    assert registration_problems() == []  # registered
    assert any("RHO_BAR" in p for p in registration_problems(None))
    assert registration_problems(0.5) == [] and registration_problems(0.0) == [] and registration_problems(0.95) == []
    for bad in (-0.01, 0.951, 1.0, math.nan):
        assert any("[0, 0.95]" in p for p in registration_problems(bad))


# ---- the bar


def test_the_m_rho_bar_is_expected_max_sr_with_rho() -> None:
    r0 = expected_max_sr(N, 1.0 / DAYS)
    assert m_rho_bar(N, DAYS, 0.0) == r0  # rho-bar 0: the R0 bar itself
    for rho in (0.3, 0.5, 0.7, 0.95):
        assert m_rho_bar(N, DAYS, rho) == expected_max_sr(N, 1.0 / DAYS, rho=rho)
        assert m_rho_bar(N, DAYS, rho) == pytest.approx(math.sqrt(1.0 - rho) * r0, rel=1e-12)
    assert m_rho_bar(N, DAYS, 0.7) < m_rho_bar(N, DAYS, 0.3) < r0
    with pytest.raises(ValueError, match="rho"):
        m_rho_bar(N, DAYS, 1.0)


def test_the_sensitivity_values_are_clipped_to_0_and_0_95() -> None:
    assert sensitivity_rhos(0.5) == (0.4, 0.6)
    assert sensitivity_rhos(0.7) == (0.6, 0.8)  # no float residue (0.7 + 0.1 is not 0.8 in binary)
    assert sensitivity_rhos(0.05) == (0.0, 0.15)
    assert sensitivity_rhos(0.9) == (0.8, 0.95)
    assert sensitivity_rhos(0.95) == (0.85, 0.95)
    assert cover_rho(0.5) == 0.6 and cover_rho(0.9) == 0.95 and cover_rho(0.95) == 0.95


# ---- the candidate and the verdict coverage


def test_the_m_rho_candidate_has_the_reach_conditions_of_r0_and_r1() -> None:
    arm = _arm("m")
    assert reached(arm) and m_rho_candidate(arm, RHO) and not arm["r0"]
    assert not m_rho_candidate(arm, 0.4)  # under the bar of a smaller rho
    assert m_rho_candidate(_arm("r0"), RHO) and m_rho_candidate(_arm("wide"), 0.4)
    assert not m_rho_candidate(_arm("cover"), RHO) and not m_rho_candidate(_arm("out"), RHO)
    for change in (
        {"cause": "sparse"},  # the batch never reached the pooled comparison
        {"cross_sr": 0.0},
        {"cross_sr": -0.01},
        {"cross_sr": None},
        {"not_cell_best": True},
        {"pooled_sr": None},
        {"pooled_days": None},
        {"pooled_sr": m_rho_bar(N, DAYS, RHO)},  # on the bar is not over it
    ):
        assert not m_rho_candidate(arm | change, RHO), change
    assert m_rho_candidate(arm | {"pooled_sr": math.nextafter(m_rho_bar(N, DAYS, RHO), 1.0)}, RHO)
    assert m_rho_candidate(arm | {"cause": "candidate"}, RHO)


def test_every_batch_over_the_lower_bar_has_a_verdict() -> None:
    """Rho-bar 0.5: a batch under R1's bar and over the M-rho bar is judged, and so is one over the bar of rho-bar +
    0.1 (what the sensitivity report needs); a batch under that is not. An M-rho candidate without a verdict makes
    the rows unreadable."""
    between = _arm("m")
    assert between["r1"] is False and covered(between, RHO) and between["m_cover"] is True
    assert covered(_arm("cover"), RHO) and not m_rho_candidate(_arm("cover"), RHO)
    assert not covered(_arm("under"), RHO) and not covered(_arm("out"), RHO)
    assert covered(_arm("out") | {"r1": True}, RHO)  # the R1 flag alone is enough
    rows = _whole()
    assert report_problems(rows, digest_e2(RHO), RHO) == []
    rows[0] = rows[0] | {ARM_KEY: _arm("m")}  # an M-rho candidate that was never judged
    problems = report_problems(rows, digest_e2(RHO), RHO)
    assert len(problems) == 1 and "1 candidates have no verdict" in problems[0]
    assert "signal|slow_reversion|0" in problems[0]
    with pytest.raises(ValueError, match="no verdict"):
        _judge(rows)
    rows[0] = rows[0] | {ARM_KEY: _arm("cover")}  # a candidate at rho-bar + 0.1 only: the sensitivity needs it
    assert any("no verdict" in p for p in report_problems(rows, digest_e2(RHO), RHO))
    rows[0] = rows[0] | {ARM_KEY: _arm("under")}
    assert report_problems(rows, digest_e2(RHO), RHO) == []


def test_a_stored_flag_that_is_not_the_rule_s_is_refused() -> None:
    rows = _whole()
    rows[5] = rows[5] | {ARM_KEY: _arm("m", True) | {"m_rho": False}}
    assert any("stored M-rho flag" in p for p in report_problems(rows, digest_e2(RHO), RHO))


# ---- report problems


def test_a_partial_design_is_refused() -> None:
    rows = _whole()
    digest = digest_e2(RHO)
    assert any("1 registered keys have no row yet" in p for p in report_problems(rows[:-1], digest, RHO))
    assert any("more than once" in p for p in report_problems([*rows, rows[0]], digest, RHO))
    extra = {**rows[0], "key": "signal|cross|999"}
    assert any("outside the registered design" in p for p in report_problems([*rows, extra], digest, RHO))
    assert any("trial rows" in p for p in report_problems([{**rows[0], "trial": True}, *rows[1:]], digest, RHO))
    assert any("settings digest" in p for p in report_problems(rows, digest_e2(0.4), 0.4))  # another rho-bar's rows
    other_code = [{**rows[0], "code_sha": "d" * 40}, *rows[1:]]
    assert any("different code_sha" in p for p in report_problems(other_code, digest, RHO))
    assert any("arm is missing" in p for p in report_problems([{"key": rows[0]["key"]}, *rows[1:]], digest, RHO))
    assert any("RHO_BAR" in p for p in report_problems(rows, digest_e2(None), None))
    with pytest.raises(ValueError, match="cannot be judged"):
        judgment(rows[:-1], rho_bar=RHO, settings_digest=digest)
    with pytest.raises(ValueError, match="RHO_BAR"):
        judgment(rows, rho_bar=None, settings_digest=digest_e2(None))


# ---- the judgment


def test_the_three_criteria_met_is_yes() -> None:
    j = _judge(_whole())
    m = j.main
    assert j.verdict == "예" and j.rho_bar == RHO and m.rho == RHO
    assert (m.pairs, m.pass_current, m.pass_m_rho, m.gained, m.lost) == (258, 2, 10, 8, 0)
    assert (m.candidates_current, m.candidates_m_rho) == (2, 10)
    assert m.gain == pytest.approx(8 / 258) and m.p_gain == mcnemar_p(8, 0) == 1 / 256
    assert m.gate_a and m.gate_b and m.gate_c
    assert m.bar == m_rho_bar(N, DAYS, RHO) and m.factor == pytest.approx(math.sqrt(0.5))
    for kind in NULLS:
        n = m.nulls[kind]
        assert (n.batches, n.current, n.m_rho, n.passes_m_rho, n.limit_c) == (888, 0, 0, 0, 2)
        assert n.gate_a and n.gate_c


def test_the_gain_boundary_is_8_of_258() -> None:
    def seven(alpha: str, k: int) -> Arm:
        return _arm("out") if (alpha, k) == ("slow_reversion", 7) else _signal_yes(alpha, k)

    j = _judge(_whole(signal=seven))
    assert j.main.gained == 7 and j.main.gain == pytest.approx(7 / 258) and j.main.p_gain <= 0.05
    assert not j.main.gate_b and j.main.gate_a and j.main.gate_c and j.verdict == "구분 불가"


def _pairs(n: int, gained: int) -> list[dict[str, object]]:
    return [{"key": f"signal|cross|{k}", ARM_KEY: _arm("m", True) if k < gained else _arm("out")} for k in range(n)]


def test_the_gain_is_compared_exactly_at_0_03() -> None:
    at = judgment(_pairs(200, 6), rho_bar=RHO, settings_digest="", check=False).main
    assert at.gain == 0.03 and at.p_gain == 1 / 64 and at.gate_b  # exactly 0.03 meets ">= 0.03"
    under = judgment(_pairs(200, 5), rho_bar=RHO, settings_digest="", check=False).main
    assert under.gain == 0.025 and under.p_gain == 1 / 32 and not under.gate_b
    third = judgment(_pairs(300, 9), rho_bar=RHO, settings_digest="", check=False).main
    assert third.gate_b  # 9 / 300 is 0.03 as a fraction, whatever its float is


def test_mcnemar_decides_at_0_05() -> None:
    four = judgment(_pairs(20, 4), rho_bar=RHO, settings_digest="", check=False)
    assert four.main.gain == 0.2 and four.main.p_gain == 1 / 16 and not four.main.gate_b
    assert four.verdict == "구분 불가"
    five = judgment(_pairs(20, 5), rho_bar=RHO, settings_digest="", check=False)
    assert five.main.p_gain == 1 / 32 and five.main.gate_b and five.verdict == "예"
    with pytest.raises(ValueError, match="signal pairs"):
        judgment(_pairs(1, 1), rho_bar=RHO, settings_digest="", check=False)


def test_a_loss_against_the_current_bar_is_no() -> None:
    """Rows where the current bar passes more (a passing R0 candidate the M-rho rule does not reach cannot come
    from the runner; the branch is the F1b convention's)."""
    odd = _arm("r0", True) | {"cross_sr": None}
    rows = [{"key": f"signal|cross|{k}", ARM_KEY: odd if k < 5 else _arm("out")} for k in range(20)]
    j = judgment(rows, rho_bar=RHO, settings_digest="", check=False)
    assert (j.main.pass_current, j.main.pass_m_rho, j.main.lost) == (5, 0, 5)
    assert j.main.p_loss == 1 / 32 and j.verdict == "아니오"


def _null_with(kind_hit: str, arms: list[Arm]) -> NullArm:
    def null(kind: str, family: str, k: int) -> Arm:
        if kind == kind_hit and family == "low_vol" and k < len(arms):
            return arms[k]
        return _arm("out")

    return null


@pytest.mark.parametrize("kind", ["neutral", "bootstrap"])
def test_criterion_a_allows_3_false_candidates_of_888_and_1_pass(kind: str) -> None:
    """One false R0 candidate keeps (c) out of the way (limit 3 x 1 + 2 = 5): 3 M-rho candidates hold, 4 do not;
    1 pass holds, 2 do not. Each null is judged by itself."""
    three = _judge(_whole(null=_null_with(kind, [_arm("r0", False), _arm("m", False), _arm("m", True)])))
    n = three.main.nulls[kind]
    assert (n.current, n.m_rho, n.passes_m_rho, n.passes_current, n.limit_c) == (1, 3, 1, 0, 5)
    assert n.gate_a and n.gate_c and three.verdict == "예"
    four = _judge(_whole(null=_null_with(kind, [_arm("r0", False), *[_arm("m", False)] * 3])))
    n = four.main.nulls[kind]
    assert n.m_rho == 4 and not n.gate_a and n.gate_c
    assert not four.main.gate_a and four.main.gate_b and four.verdict == "아니오"
    other = next(k for k in NULLS if k != kind)
    assert four.main.nulls[other].gate_a  # the other null holds: the worse decides
    two = _judge(_whole(null=_null_with(kind, [_arm("r0", True), _arm("m", True)])))
    n = two.main.nulls[kind]
    assert (n.m_rho, n.passes_m_rho, n.passes_current) == (2, 2, 1) and not n.gate_a and two.verdict == "아니오"


@pytest.mark.parametrize("kind", ["neutral", "bootstrap"])
def test_criterion_c_is_three_times_the_current_count_plus_two(kind: str) -> None:
    """No false R0 candidate: 2 M-rho candidates hold, 3 are refused although (a) allows 3."""
    two = _judge(_whole(null=_null_with(kind, [_arm("m", False)] * 2)))
    n = two.main.nulls[kind]
    assert (n.current, n.m_rho, n.limit_c) == (0, 2, 2) and n.gate_a and n.gate_c and two.verdict == "예"
    three = _judge(_whole(null=_null_with(kind, [_arm("m", False)] * 3)))
    n = three.main.nulls[kind]
    assert (n.current, n.m_rho, n.limit_c) == (0, 3, 2) and n.gate_a and not n.gate_c
    assert three.main.gate_a and not three.main.gate_c and three.verdict == "아니오"


def test_sensitivity_is_reported_not_judged() -> None:
    """At rho-bar 0.5 seven pairs gain (not enough); at 0.6 three more clear the lower bar (the criteria would be
    met), at 0.4 four fewer. The verdict is rho-bar's alone; the two other readings are beside it."""

    def signal(alpha: str, k: int) -> Arm:
        if alpha == "slow_reversion" and k < 3:
            return _arm("wide", True)
        if alpha == "slow_reversion" and k < 7:
            return _arm("m", True)
        if alpha == "slow_reversion" and k < 10:
            return _arm("cover", True)
        return _arm("out")

    def null(kind: str, family: str, k: int) -> Arm:
        return _arm("cover", False) if (kind, family, k) == ("neutral", "low_vol", 0) else _arm("out")

    j = _judge(_whole(signal=signal, null=null))
    assert j.verdict == "구분 불가" and j.main.gained == 7 and not j.main.gate_b
    lower, upper = j.sensitivity
    assert (lower.rho, upper.rho) == (0.4, 0.6)
    assert (lower.pass_m_rho, lower.verdict) == (3, "구분 불가")
    assert (upper.pass_m_rho, upper.gained, upper.gate_b, upper.verdict) == (10, 10, True, "예")
    assert upper.nulls["neutral"].m_rho == 1 and j.main.nulls["neutral"].m_rho == 0
    bars = (lower.bar, j.main.bar, upper.bar)
    assert bars == (m_rho_bar(N, DAYS, 0.4), m_rho_bar(N, DAYS, 0.5), m_rho_bar(N, DAYS, 0.6))
    assert m_rho_bar(N, DAYS, 0.4) > m_rho_bar(N, DAYS, 0.5) > m_rho_bar(N, DAYS, 0.6)
    assert j.verdict == j.main.verdict


def test_the_bar_is_not_named_when_the_rows_disagree_on_n_or_days() -> None:
    rows = _pairs(20, 5)
    rows[0] = {"key": rows[0]["key"], ARM_KEY: _arm("m", True) | {"pooled_days": DAYS - 1}}
    j = judgment(rows, rho_bar=RHO, settings_digest="", check=False)
    assert j.main.bar is None and j.main.factor == pytest.approx(math.sqrt(0.5))
