"""v2.5 step 8a (ADR-062): the measurements V0' and V1. Which runs are registered, the null precondition, the paired
reading (exact McNemar), the adoption rule, and the synthetic quote volume of ADR-061's addendum."""

from __future__ import annotations

import json
import math

import polars as pl
import pytest
from search_fixtures import DAYS, NAMES, T0, H, walk_klines

from quant_research.backtest.panel import Panel, PanelConfig, assemble, decision_grid, settlements
from quant_research.validator.funnel_power import (
    PAIRED_NULL_REPS,
    PAIRED_SEED,
    REPS,
    Condition,
    RunKind,
    adoption,
    closing_line,
    criterion_conditions,
    mcnemar_p,
    null_hits,
    oracle_relative,
    paired_conditions,
    paired_counts,
    paired_design_keys,
    paired_null_conditions,
    paired_report_problems,
    paired_run_kind,
    paired_variant,
    render_paired,
    row_of,
    v1_setup_problem,
    variant_problem,
)
from quant_research.validator.null_pipeline import SyntheticSpec, median_quote_volume, parse_alpha, synthetic_panel

SUMMARY: dict[str, object] = {
    "s1_finite": 60,
    "s2_done": 5,
    "s2_exposed": 2,
    "best_sr_net": 0.05,
    "s3_sr": 0.1,
    "cross_sr": 0.08,
    "pooled_sr": 0.2,
    "pooled_threshold": 0.13,
}


def _kind(funnel: str = "v0p", **changes: object) -> RunKind:
    args: dict[str, object] = {
        "funnel": funnel,
        "space_version": 5,
        "n_rule": "raw",
        "only_criterion": False,
        "seed": PAIRED_SEED,
        "reps": None,
        "null_reps": None,
        "zs": [6.0, 4.0],
        "setup_given": funnel == "v1",
        "trial": False,
    } | changes
    return paired_run_kind(**json.loads(json.dumps(args)))  # as argparse hands them over: plain values


def _row(
    kind: RunKind, cond: Condition, rep: int, *, recovered: bool = False, candidate: bool = False, oracle: bool = True
) -> dict[str, object]:
    """One batch: `recovered` passed the validator rule, `candidate` only cleared the bar."""
    cause = "candidate" if recovered or candidate else "unstable"
    validated = recovered if cause == "candidate" else None
    is_null = cond.alpha == "none"
    return row_of(
        cond, rep, cause, SUMMARY, validated=validated, variant=paired_variant(kind), oracle=None if is_null else oracle
    )


def _run(
    kind: RunKind,
    *,
    recovered: dict[tuple[str, float], set[int]] | None = None,
    oracle_fail: set[int] | None = None,
    null_validated: set[int] | None = None,
    null_candidate: set[int] | None = None,
) -> list[dict[str, object]]:
    """A whole registered run. `recovered`: (alpha, z) -> the replications the criterion cell recovered."""
    rows: list[dict[str, object]] = []
    for cond in paired_null_conditions(kind):
        first = cond.family == paired_null_conditions(kind)[0].family
        for rep in range(PAIRED_NULL_REPS):
            hit = first and rep in (null_validated or set())
            cand = first and rep in (null_candidate or set())
            rows.append(_row(kind, cond, rep, recovered=hit, candidate=cand))
    for cond in paired_conditions(kind):
        won: set[int] = set()
        if cond.role == "expressible" and recovered is not None:
            won = recovered.get((cond.alpha, cond.z), set())
        for rep in range(REPS):
            rows.append(_row(kind, cond, rep, recovered=rep in won, oracle=rep not in (oracle_fail or set())))
    return rows


def test_v0p_measures_the_criterion_and_model_cells_and_v1_the_criterion_cells_only() -> None:
    v0p, v1 = paired_conditions("v0p"), paired_conditions("v1")
    assert [(c.alpha, c.z, c.family) for c in v1] == [(c.alpha, c.z, c.family) for c in criterion_conditions()]
    assert [(c.alpha, c.family) for c in v0p if c.z == 6.0] == [
        ("slow_reversion", "mean_reversion"),
        ("slow_reversion", "combo"),
        ("slow_reversion", "ridge"),
        ("cross", "low_vol"),
        ("cross", "combo"),
        ("cross", "ridge"),
    ]
    assert [c.family for c in paired_null_conditions("v0p")] == ["mean_reversion", "low_vol", "combo", "ridge"]
    assert [c.family for c in paired_null_conditions("v1")] == ["mean_reversion", "low_vol"]
    # ADR-062 decision 2: 516 + 444 and 172 + 222 batches
    assert len(paired_design_keys("v0p")) == 960 and len(set(paired_design_keys("v0p"))) == 960
    assert len(paired_design_keys("v1")) == 394
    assert len(paired_design_keys("v0p", null=False)) == 516 and len(paired_design_keys("v1", zs=[6.0])) == 86 + 222
    with pytest.raises(ValueError, match="not a run of ADR-062"):
        paired_design_keys("after")


def test_only_the_registered_command_lines_are_runs_of_adr_062() -> None:
    assert _kind("v0p") == "v0p" and _kind("v1") == "v1"
    assert _kind("v0p", zs=[6.0]) == "v0p"  # one z per call is the registered design in parts
    assert _kind("v0p", seed=9058, space_version=4, trial=True) == "trial"  # anything goes as an explicit trial


@pytest.mark.parametrize(
    ("funnel", "changes", "message"),
    [
        ("v0p", {"seed": 57}, "seed 57"),
        ("v0p", {"space_version": 4}, "space version 4"),
        ("v0p", {"n_rule": "cell"}, "N rule cell"),
        ("v0p", {"reps": 5}, "--reps 5"),
        ("v0p", {"null_reps": 43}, "--null-reps 43"),
        ("v0p", {"zs": [6.0, 2.0]}, "--z"),
        ("v0p", {"only_criterion": True}, "--only-criterion"),
        ("v1", {"setup_given": False}, "give --setup"),
        ("v2", {}, "--funnel v2"),
    ],
)
def test_a_command_line_that_is_not_registered_is_refused(
    funnel: str, changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _kind(funnel, **changes)


def test_a_row_records_its_funnel_and_the_cell_group_fields() -> None:
    """ADR-061 decision 5: the rows of the re-measurement lacked `cell_judged` and `not_cell_best`."""
    cond = criterion_conditions()[0]
    raw = row_of(cond, 0, "candidate", SUMMARY, validated=True, variant=paired_variant("v1"), oracle=True)
    assert (raw["space_version"], raw["n_rule"], raw["funnel"]) == (5, "raw", "v1")
    assert raw["cell_judged"] is None and raw["not_cell_best"] is False  # the raw rule judges no cell group
    judged = SUMMARY | {"cell_judged": 3, "not_cell_best": True, "pooled_threshold_raw": 0.14}
    cell = row_of(cond, 0, "below_bar", judged, validated=None, variant={"space_version": 4, "n_rule": "cell"})
    assert (cell["cell_judged"], cell["not_cell_best"], cell["pooled_threshold_raw"]) == (3, True, 0.14)
    plain = row_of(cond, 0, "candidate", SUMMARY, validated=True)  # the first measurement's rows keep their shape
    assert not {"cell_judged", "not_cell_best", "funnel"} & set(plain)
    json.dumps(raw)


def test_a_state_file_never_mixes_the_two_variants_or_a_trial() -> None:
    v0p = _run("v0p")[:8]
    assert variant_problem(v0p, "v0p", paired_variant("v0p")) is None
    assert variant_problem(v0p, "v1", paired_variant("v1")) is not None
    assert variant_problem([], "v1", paired_variant("v1")) is None
    trial: dict[str, object] = {"space_version": 5, "n_rule": "raw", "funnel": "v0p", "trial": True}
    assert variant_problem(v0p, "trial", trial) is not None
    assert variant_problem([dict(r) | {"trial": True} for r in v0p], "v0p", paired_variant("v0p")) is not None


def test_the_exact_one_sided_mcnemar_test() -> None:
    assert mcnemar_p(0, 0) == 1.0 and mcnemar_p(0, 4) == 1.0
    assert mcnemar_p(5, 0) == pytest.approx(1 / 32)  # the smallest all-one-way count under 0.05
    assert mcnemar_p(4, 0) == pytest.approx(1 / 16)
    assert mcnemar_p(9, 2) == pytest.approx(67 / 2048)
    assert mcnemar_p(3, 3) == pytest.approx(42 / 64)
    assert mcnemar_p(8, 2) > 0.05 > mcnemar_p(9, 2)
    with pytest.raises(ValueError, match="negative"):
        mcnemar_p(-1, 2)


def test_the_null_is_read_per_replication_at_the_candidate_and_the_final_stage() -> None:
    rows = _run("v0p", null_validated={3}, null_candidate={3, 7, 9})
    hits = null_hits(rows)
    assert (hits.reps, hits.candidate_reps, hits.validated_reps) == (111, 3, 1)
    assert (hits.batches, hits.candidate_batches, hits.validated_batches) == (444, 3, 1)
    assert hits.trusted  # one of 111: Wilson upper 0.049
    assert not null_hits(_run("v0p", null_validated={3, 8})).trusted  # two of 111: 0.063
    assert null_hits(_run("v1")).reps == 111 and null_hits(_run("v1")).batches == 222
    assert null_hits(rows, ["low_vol"]).validated_reps == 0  # the hit was in the first family (mean_reversion)
    assert not null_hits([]).trusted  # nothing measured is not a pass
    # the unit is the replication over ALL its null cells: two validated cells of one replication are one hit
    cells = {c.family: c for c in paired_null_conditions("v0p")}
    spread = [
        _row("v0p", cells["mean_reversion"], 5, recovered=True),
        _row("v0p", cells["low_vol"], 5, recovered=True),
        _row("v0p", cells["combo"], 5),
        _row("v0p", cells["combo"], 6, candidate=True),
        _row("v0p", cells["ridge"], 7),
    ]
    across = null_hits(spread)
    assert (across.reps, across.validated_reps, across.validated_batches) == (3, 1, 2)
    assert (across.candidate_reps, across.candidate_batches) == (2, 3)  # a validated batch was a candidate first
    assert null_hits(spread, ["combo", "ridge"]).validated_reps == 0


def test_the_pairs_and_the_oracle_relative_recovery_are_read_over_the_criterion_cells() -> None:
    v0p = _run("v0p", recovered={("slow_reversion", 6.0): {0, 1, 2}, ("cross", 4.0): {5}}, oracle_fail={40, 41, 42})
    v1 = _run("v1", recovered={("slow_reversion", 6.0): {1, 2, 3, 4}, ("cross", 4.0): set()}, oracle_fail={40, 41, 42})
    counts = paired_counts(v0p, v1)
    assert counts[("slow_reversion", 6.0, "mean_reversion")] == (2, 1, 2, 38)  # both, V0' only, V1 only, neither
    assert counts[("cross", 4.0, "low_vol")] == (0, 1, 0, 42)
    assert sum(sum(c) for c in counts.values()) == 172
    assert oracle_relative(v0p) == (4, 160) and oracle_relative(v1) == (4, 160)  # 4 cells x (43 - 3) oracle passes


def test_v1_is_adopted_only_with_a_trusted_null_a_significant_pairing_and_the_oracle_gain() -> None:
    base = {("slow_reversion", 6.0): set(range(5)), ("cross", 6.0): set(range(3))}  # 8 of 172, oracle 172
    more = {k: v | set(range(10, 24)) for k, v in base.items()}  # +28: gain 28 / 172 = 0.163
    won = adoption(_run("v0p", recovered=base), _run("v1", recovered=more))
    assert (won.verdict, won.gained, won.lost) == ("adopt", 28, 0) and won.p_value < 1e-6
    assert won.relative_v0p == pytest.approx(8 / 172) and won.relative_v1 == pytest.approx(36 / 172)
    # significant but small: 6 more of 172 is a gain of 0.035 < 0.10
    small = adoption(_run("v0p", recovered=base), _run("v1", recovered={k: v | {30, 31, 32} for k, v in base.items()}))
    assert small.verdict == "keep" and small.p_value == pytest.approx(1 / 64) and "gain 0.035 < 0.1" in small.detail
    # a large gain that could be chance: 12 against 8 discordant pairs with only 20 oracle passes (gain 0.20)
    few = set(range(5, REPS))
    chance = adoption(
        _run("v0p", recovered={("slow_reversion", 6.0): set(range(8))}, oracle_fail=few),
        _run("v1", recovered={("slow_reversion", 6.0): set(range(8, 20))}, oracle_fail=few),
    )
    assert (chance.verdict, chance.gained, chance.lost) == ("keep", 12, 8)
    assert chance.relative_v1 == pytest.approx(0.6) and chance.relative_v0p == pytest.approx(0.4)
    assert chance.detail == "McNemar p 0.2517 > 0.05 (V1 only 12, V0' only 8)"
    # the boundary of decision 8.3: a gain of exactly 0.10 is met (30/100 - 20/100 is below 0.1 in floating point)
    hundred = set(range(25, REPS))  # 4 cells x 25 replications with a passing oracle
    twenty = {("slow_reversion", 6.0): set(range(20))}
    exact = adoption(
        _run("v0p", recovered=twenty, oracle_fail=hundred),
        _run("v1", recovered={("slow_reversion", 6.0): set(range(30))}, oracle_fail=hundred),
    )
    assert exact.verdict == "adopt" and (exact.relative_v0p, exact.relative_v1) == (0.2, 0.3)
    short = adoption(
        _run("v0p", recovered=twenty, oracle_fail=hundred),
        _run("v1", recovered={("slow_reversion", 6.0): set(range(29))}, oracle_fail=hundred),
    )
    assert short.verdict == "keep" and short.detail == "oracle-relative recovery 0.200 -> 0.290: gain 0.090 < 0.1"
    none = adoption(_run("v0p", recovered=base), _run("v1", recovered=base))
    assert none.verdict == "keep" and "McNemar p 1.0000 > 0.05" in none.detail and "gain 0.000" in none.detail
    # the precondition: two null replications with a validated batch
    untrusted = adoption(_run("v0p", recovered=base, null_validated={1, 2}), _run("v1", recovered=more))
    assert untrusted.verdict == "no_trust" and "V0'" in untrusted.detail
    v1_null = adoption(_run("v0p", recovered=base), _run("v1", recovered=more, null_validated={1, 2}))
    assert v1_null.verdict == "keep" and "V1: null replications with a validated batch 2 of 111" in v1_null.detail
    # candidates in the null that the validator stops do not break the precondition (decision 7: reported only)
    assert (
        adoption(_run("v0p", recovered=base, null_candidate={1, 2, 3}), _run("v1", recovered=more)).verdict == "adopt"
    )
    # no oracle passed anywhere: the ratio is undefined and nothing is adopted
    blind = adoption(
        _run("v0p", recovered=base, oracle_fail=set(range(REPS))),
        _run("v1", recovered=more, oracle_fail=set(range(REPS))),
    )
    assert blind.verdict == "keep" and blind.relative_v1 is None and "undefined" in blind.detail


def test_the_report_waits_for_both_whole_runs_and_names_batch_counts_only() -> None:
    v0p, v1 = _run("v0p"), _run("v1")
    assert paired_report_problems(v0p, v1, seed=PAIRED_SEED) == []
    assert paired_report_problems(v0p, [], seed=PAIRED_SEED) == ["v1: 394 of 394 batches are missing"]
    assert paired_report_problems(v0p[:-1], v1 + v1[:2], seed=PAIRED_SEED) == [
        "v0p: 1 of 960 batches are missing",
        "v1: 2 batches are there more than once",
    ]
    assert paired_report_problems(v0p, v1, seed=57) == ["the setup was fixed with seed 57, not the registered 58"]
    swapped = paired_report_problems(v1, v0p, seed=PAIRED_SEED)
    assert any("394 rows are not" in line for line in swapped) and any(
        "outside the registered design" in s for s in swapped
    )
    marked = [dict(r) | {"trial": True} for r in v1]
    assert "v1: 394 rows are of a trial run" in paired_report_problems(v0p, marked, seed=PAIRED_SEED)
    line = closing_line("v1", v1[:10], ran=10, wanted=paired_design_keys("v1"), seconds_per_batch=61.23, report=None)
    assert line == {
        "kind": "v1",
        "ran": 10,
        "batches": 10,
        "this_call_missing": 384,
        "seconds_per_batch": 61.2,
        "failed": 0,
        "report": None,
        "report_waits_for": [],
    }
    assert not any("candidate" in k or "validated" in k for k in line)


def test_the_report_states_the_verdict_the_null_in_both_stages_and_the_pairs() -> None:
    base = {("slow_reversion", 6.0): set(range(5))}
    more = {("slow_reversion", 6.0): set(range(25))}
    text = render_paired(
        _run("v0p", recovered=base, null_candidate={4}),
        _run("v1", recovered=more),
        start_n={"w2": 130, "w1": 125},
        strengths={"cross:6": 0.0065},
        seconds_per_batch={"V0'": 11.0, "V1": None},
    )
    assert "ADR-062" in text and "시작 N(고정, 원시 판정 수): 255" in text
    assert "V1 채택 판정(결정 8): 채택" in text and "V1만 회수 20, V0'만 회수 0" in text
    assert "| V0' | 4 | 111 | 1 | 0.049 | 0 | 0.033 | 충족 | 444 | 1 | 0 |" in text
    assert (
        "| V0' (규칙 계열만) | 2 | 111 | 1 |" in text
        and "| V1 | 2 | 111 | 0 | 0.033 | 0 | 0.033 | 충족 | 222 | 0 | 0 |" in text
    )
    assert "| slow_reversion | 6 | mean_reversion | 5 | 0 | 20 | 18 |" in text
    assert "| slow_reversion | 6 | 43 | 43 | 1.000 | mean_reversion | 5 | 25 |" in text
    assert "V0' 11.0초, V1 -" in text and "비교용" in text
    stopped = render_paired(
        _run("v0p", null_validated={1, 2}), _run("v1"), start_n={"w2": 1}, strengths={}, seconds_per_batch={}
    )
    assert "판단하지 않음" in stopped and "불충족" in stopped


def _base() -> Panel:
    cfg = PanelConfig(H)
    frame = assemble(decision_grid(T0, T0 + (DAYS * 24 - 2) * H, cfg), NAMES, walk_klines(NAMES, DAYS, drift=0.0), cfg)
    return Panel(frame, settlements(None, None), [("lake/rw.parquet", 1)], cfg)


def test_the_synthetic_quote_volume_is_the_old_constant_unless_one_is_given() -> None:
    """ADR-061 addendum: 1,000 x (position + 1) per bar made every trade a large share of the market."""
    base = _base()
    spec = SyntheticSpec(alpha=parse_alpha("slow_reversion"), strength=0.3, block_len=5, hours=120)
    old = synthetic_panel(base, spec, seed=3)
    order = sorted(NAMES)
    seen = {
        str(s): float(v) for s, v in old.frame.group_by("symbol").max().select("symbol", "quote_volume").iter_rows()
    }
    assert seen == {s: 1_000.0 * (j + 1) for j, s in enumerate(order)}  # what it always was
    real = {s: 2.5e7 * (j + 1) for j, s in enumerate(order)}
    new = synthetic_panel(base, spec, seed=3, quote_volume=real)
    got = {str(s): float(v) for s, v in new.frame.group_by("symbol").max().select("symbol", "quote_volume").iter_rows()}
    assert got == real
    same = [c for c in old.frame.columns if c != "quote_volume"]
    assert new.frame.select(same).equals(old.frame.select(same))  # the market itself is the same
    assert new.files != old.files  # but never the cached result of the other one
    assert synthetic_panel(base, spec, seed=3, quote_volume=dict(real)).files == new.files
    assert synthetic_panel(base, spec, seed=3).frame.equals(old.frame)
    with pytest.raises(ValueError, match="positive value for every symbol"):
        synthetic_panel(base, spec, seed=3, quote_volume={s: 1.0 for s in order[:-1]})
    with pytest.raises(ValueError, match="positive value for every symbol"):
        synthetic_panel(base, spec, seed=3, quote_volume=real | {order[0]: math.nan})


def test_v1_starts_only_on_the_setup_v0p_fixed() -> None:
    """ADR-062 decision 3: a mistyped --setup must not let V1 fix an N and volumes of its own."""
    whole: dict[str, object] = {
        "start_n": {"w2": 130, "w1": 125},
        "symbols": ["A", "B"],
        "strengths": {"cross:6": 0.0065},
        "quote_volume": {"A": 2.0e7, "B": 3.0e7},
    }
    assert v1_setup_problem(whole) is None
    assert v1_setup_problem({}) == (
        "the setup of V0' is missing or has no start_n, symbols, strengths, quote_volume: run --funnel v0p first"
    )
    for key in whole:
        assert key in (v1_setup_problem({k: v for k, v in whole.items() if k != key}) or "")
    empty: dict[str, object] = whole | {"quote_volume": dict[str, float]()}
    assert "quote_volume" in (v1_setup_problem(empty) or "")


def test_a_symbol_without_a_positive_median_volume_stops_before_a_setup_is_fixed() -> None:
    base = _base()
    dead = base.frame.with_columns(
        pl.when(pl.col("symbol") == NAMES[0]).then(0.0).otherwise(pl.col("quote_volume")).alias("quote_volume")
    )
    with pytest.raises(ValueError, match=f"no positive median quote volume for 1 symbols, e.g. .*{NAMES[0]}"):
        median_quote_volume(Panel(dead, base.funding, base.files, base.config))


def test_the_median_quote_volume_of_a_panel_is_what_the_synthetic_market_takes() -> None:
    base = _base()
    volumes = median_quote_volume(base)
    assert sorted(volumes) == sorted(NAMES) and all(v > 0 and math.isfinite(v) for v in volumes.values())
    frame = base.frame.filter(base.frame["symbol"] == NAMES[0])
    values = sorted(float(v) for v in frame["quote_volume"].to_list())
    middle = len(values) // 2
    median = values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2
    assert volumes[NAMES[0]] == pytest.approx(median)
    spec = SyntheticSpec(alpha=parse_alpha("random"), strength=0.0, block_len=5, hours=60)
    assert synthetic_panel(base, spec, seed=1, quote_volume=volumes).frame["quote_volume"].min() == min(
        volumes.values()
    )


def test_the_null_report_states_the_expected_false_candidates_beside_k() -> None:
    """v2.5 P11: a per-batch upper bound alone hides the count a run can produce; the report also gives the
    expected false candidates (batches x the batch upper bound) and the validator's k to read it against."""
    from quant_research.validator.funnel_power import expected_false
    from quant_research.validator.null_pipeline import wilson

    assert expected_false(444, 0) == pytest.approx(444 * wilson(0.0, 444)[1])
    assert expected_false(888, 3) == pytest.approx(888 * wilson(3 / 888, 888)[1])
    assert expected_false(0, 0) == 0.0
    text = render_paired(
        _run("v0p", null_candidate={4}), _run("v1"), start_n={"w2": 1}, strengths={}, seconds_per_batch={}
    )
    assert f"기대 거짓 후보 수(배치 x 배치 상한) V0' {expected_false(444, 1):.1f}" in text
    assert "k = 20" in text
