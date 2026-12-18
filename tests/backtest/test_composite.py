"""ADR-073 (t5impl): a combination spec through `run_backtest`: one trial, the ingredients' returns under the rule."""

from __future__ import annotations

from typing import cast

import numpy as np
import pytest

from quant_research.backtest.composite import NOT_CHARGED, NOT_NETTED, Part, combine_parts
from quant_research.backtest.panel import Panel
from quant_research.backtest.run import RunConfig, RunOutcome, run_backtest, unblob
from quant_research.catalog.store import Catalog
from quant_research.research.ledger import TrialLedger
from quant_research.search.combine import causal_weights, combine_returns
from quant_research.search.pipeline import panel_datasets, spec_panel_datasets
from quant_research.strategy.ops import METRICS
from quant_research.strategy.spec import Combiner, StrategySpec, combination, parse_spec
from quant_research.strategy.templates import build

EVENT = RunConfig(engine="event")
EQUAL = Combiner(kind="equal")


def ingredient(lookback: int, **changes: object) -> StrategySpec:
    body = build("momentum", {"lookback": lookback, "quantile": 0.6}, n=2).model_dump(mode="json")
    body["sizing"] = {**body["sizing"], "method": "equal"}
    return StrategySpec.model_validate(body | changes)


def pnl(ledger: TrialLedger, out: RunOutcome) -> np.ndarray:
    row = ledger.store.conn.execute("select pnl_daily from backtest_run where trial_id = ?", (out.trial_id,)).fetchone()
    assert row is not None
    return unblob(bytes(row[0]))


def num(value: object) -> float:
    assert isinstance(value, int | float)
    return float(value)


def trials(ledger: TrialLedger) -> int:
    return int(ledger.store.conn.execute("select count(*) from trial").fetchone()[0])


def test_an_equal_weight_combination_earns_the_mean_of_its_ingredients(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    sel, _ = panels
    a, b = ingredient(24), ingredient(48)
    ra = pnl(ledger, run_backtest(a, sel, catalog, ledger, EVENT))
    rb = pnl(ledger, run_backtest(b, sel, catalog, ledger, EVENT))
    assert not np.allclose(ra, rb)  # two different ingredients, or the test proves nothing
    out = run_backtest(combination((a, b), EQUAL), sel, catalog, ledger, EVENT)
    assert out.status == "done"
    assert np.allclose(pnl(ledger, out), 0.5 * (ra + rb), rtol=0, atol=1e-15)
    assert out.metrics["days"] == len(ra)


def test_a_rule_combination_weighs_each_day_by_the_days_before_it(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    sel, _ = panels
    a, b = ingredient(24), ingredient(48)
    returns = np.column_stack(
        [pnl(ledger, run_backtest(s, sel, catalog, ledger, EVENT)) for s in (a, b)],
    )
    for combiner in (Combiner(kind="inv_vol", lookback_days=4), Combiner(kind="ridge", lookback_days=4, alpha=0.5)):
        out = run_backtest(combination((a, b), combiner), sel, catalog, ledger, EVENT)
        weights = causal_weights(returns, combiner.kind, lookback_days=combiner.lookback_days, alpha=combiner.alpha)
        assert not np.allclose(weights, 0.5)  # the rule moved away from equal weights on this panel
        assert np.allclose(pnl(ledger, out), combine_returns(returns, weights), rtol=0, atol=1e-15)
        mean_weight = out.metrics["component_mean_weight"]
        assert isinstance(mean_weight, list)
        assert np.isclose(sum(num(w) for w in cast(list[object], mean_weight)), 1.0)


def test_a_combination_is_one_trial_whose_stored_spec_reproduces_it(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    sel, _ = panels
    combo = combination((ingredient(24), ingredient(48)), EQUAL)
    before = trials(ledger)
    out = run_backtest(combo, sel, catalog, ledger, EVENT, stage="S3", fold="c")
    assert trials(ledger) == before + 1  # the ingredients inside it are not trials
    row = ledger.store.conn.execute(
        "select e.spec_json from experiment e join trial t on t.experiment_key = e.experiment_key where t.trial_id = ?",
        (out.trial_id,),
    ).fetchone()
    stored = parse_spec(str(row[0]))
    assert stored == combo
    again = run_backtest(stored, sel, catalog, ledger, EVENT, stage="S3", fold="c2")
    assert np.array_equal(pnl(ledger, again), pnl(ledger, out))  # same input, same result


def test_the_metrics_the_validator_reads_are_there_and_the_cost_caveat_is_flagged(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    sel, _ = panels
    a, b = ingredient(24), ingredient(48)
    oa = run_backtest(a, sel, catalog, ledger, EVENT)
    ob = run_backtest(b, sel, catalog, ledger, EVENT)
    out = run_backtest(combination((a, b), EQUAL), sel, catalog, ledger, EVENT)
    m = out.metrics
    assert m["entries"] == min(num(oa.metrics["entries"]), num(ob.metrics["entries"]))  # every ingredient must trade
    assert num(oa.metrics["entries"]) != num(ob.metrics["entries"])
    assert "component_sr_daily" not in m  # no per-ingredient performance in what the validator stores
    assert num(oa.metrics["entries"]) > 0 and num(ob.metrics["entries"]) > 0
    gross = 0.5 * (num(oa.metrics["gross_exposure"]) + num(ob.metrics["gross_exposure"]))
    assert m["gross_exposure"] == pytest.approx(gross)
    assert isinstance(m["sr_daily"], float) and isinstance(m["sr_residual_daily"], float)
    flags = m["flags"]
    assert isinstance(flags, list) and NOT_NETTED in flags
    assert out.result is not None and len(out.result.equity) == m["days"]


def test_a_combination_records_the_settlements_of_all_its_ingredients(
    env: tuple[Catalog, TrialLedger], funded_panels: tuple[Panel, Panel]
) -> None:
    """ADR-080 recurrence check (review finding): the combination trial carries the summed settlement counts."""
    catalog, ledger = env
    sel, _ = funded_panels
    a, b = ingredient(24), ingredient(48)
    oa = run_backtest(a, sel, catalog, ledger, EVENT)
    ob = run_backtest(b, sel, catalog, ledger, EVENT)
    out = run_backtest(combination((a, b), EQUAL), sel, catalog, ledger, EVENT)
    for key in ("funding_settlements_in", "funding_settlements_applied"):
        assert out.metrics[key] == num(oa.metrics[key]) + num(ob.metrics[key])
    # settlements on the panel (its marks are absent, so none is applied): a first-ingredient-only or max "sum"
    # would fail here
    assert num(oa.metrics["funding_settlements_in"]) > 0 and num(ob.metrics["funding_settlements_in"]) > 0
    assert num(out.metrics["funding_settlements_in"]) > max(
        num(oa.metrics["funding_settlements_in"]), num(ob.metrics["funding_settlements_in"])
    )


def test_an_ingredient_the_engine_refuses_refuses_the_combination(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    sel, _ = panels
    stateful = ingredient(48, exit={"time_stop_bars": 24})  # path-dependent: not for the vector engine
    out = run_backtest(combination((ingredient(24), stateful), EQUAL), sel, catalog, ledger, RunConfig(engine="vector"))
    assert out.status == "rejected"
    assert out.reason is not None and out.reason.startswith("component 1:")
    row = ledger.store.conn.execute("select count(*) from backtest_run where trial_id = ?", (out.trial_id,)).fetchone()
    assert int(row[0]) == 0  # nothing recorded for a refused combination


def test_a_combination_that_fails_s0_is_a_rejected_trial(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    catalog, ledger = env
    sel, _ = panels
    out = run_backtest(combination((ingredient(24), ingredient(24)), EQUAL), sel, catalog, ledger, EVENT)
    assert out.status == "rejected" and out.reason is not None
    assert out.reason.startswith("S0:") and "twice" in out.reason


def test_the_panel_of_a_combination_reads_the_datasets_of_every_ingredient() -> None:
    plain = ingredient(24)
    assert spec_panel_datasets(plain) == panel_datasets("momentum")
    positioning = ingredient(48, family="oi_positioning")  # the family decides the panel's datasets
    combo = combination((plain, positioning), EQUAL)
    datasets = spec_panel_datasets(combo)
    assert set(datasets) == set(panel_datasets("momentum")) | set(panel_datasets("oi_positioning"))
    assert METRICS in datasets and METRICS not in panel_datasets("momentum")


def test_a_fixed_weight_combination_earns_its_weights_of_the_ingredients_on_every_day(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    """Powerplan P4a (ADR-085 A2): `Combiner(kind="fixed")` through `run_backtest`: one trial, the registered
    weights on every evaluated day (the first included), no uncharged-move flag (the weights never change)."""
    catalog, ledger = env
    sel, _ = panels
    a, b = ingredient(24), ingredient(48)
    ra, rb = (pnl(ledger, run_backtest(s, sel, catalog, ledger, EVENT, stage="reference")) for s in (a, b))
    before = trials(ledger)
    spec = combination((a, b), Combiner(kind="fixed", weights=(0.7, 0.3)))
    out = run_backtest(spec, sel, catalog, ledger, EVENT)
    assert out.status == "done" and trials(ledger) == before + 1
    got = pnl(ledger, out)
    assert np.allclose(got, 0.7 * ra + 0.3 * rb) and not np.allclose(got, 0.5 * (ra + rb))  # precondition: they differ
    assert out.metrics["component_mean_weight"] == pytest.approx([0.7, 0.3])  # a mean over the days: rounding
    flags = out.metrics["flags"]
    assert isinstance(flags, list) and NOT_NETTED in flags and NOT_CHARGED not in flags
    swapped = run_backtest(combination((b, a), Combiner(kind="fixed", weights=(0.3, 0.7))), sel, catalog, ledger, EVENT)
    assert np.array_equal(pnl(ledger, swapped), got)  # the same pairs listed the other way round
    wrong = run_backtest(combination((a, b), Combiner(kind="fixed", weights=(0.7, 0.2))), sel, catalog, ledger, EVENT)
    assert wrong.status == "rejected" and wrong.reason is not None and "sum to 1" in wrong.reason


def test_combine_parts_refuses_ingredients_on_different_days() -> None:
    days = np.arange(5)
    a = Part(np.zeros(5), np.zeros(5), days, {})
    b = Part(np.zeros(5), np.zeros(5), days + 1, {})
    with pytest.raises(ValueError, match="different days"):
        combine_parts([a, b], EQUAL, 10_000.0)
    with pytest.raises(ValueError, match="two or more"):
        combine_parts([a], EQUAL, 10_000.0)


def test_a_rule_that_could_never_apply_on_the_panel_is_refused_and_a_rule_run_flags_the_uncharged_moves(
    env: tuple[Catalog, TrialLedger], panels: tuple[Panel, Panel]
) -> None:
    """Review (t5impl): a lookback as long as the run gives equal weights on every day, i.e. the equal-weight
    spec's run under another hash (a second validator query for the same returns)."""
    catalog, ledger = env
    sel, _ = panels
    a, b = ingredient(24), ingredient(48)
    days = len(pnl(ledger, run_backtest(a, sel, catalog, ledger, EVENT)))
    never = run_backtest(combination((a, b), Combiner(kind="inv_vol", lookback_days=days)), sel, catalog, ledger, EVENT)
    assert never.status == "rejected" and never.reason is not None and "never applies" in never.reason
    last = run_backtest(
        combination((a, b), Combiner(kind="inv_vol", lookback_days=days - 1)), sel, catalog, ledger, EVENT
    )
    assert last.status == "done"  # one day of the run is weighed by the rule
    flags = last.metrics["flags"]
    assert isinstance(flags, list) and NOT_CHARGED in flags and NOT_NETTED in flags
    equal = run_backtest(combination((a, b), EQUAL), sel, catalog, ledger, EVENT)
    equal_flags = equal.metrics["flags"]
    assert isinstance(equal_flags, list) and NOT_CHARGED not in equal_flags  # equal weights never move
