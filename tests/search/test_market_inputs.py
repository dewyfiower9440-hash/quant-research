"""powerplan P4b-2: the market-level stablecoin column as a data need (ADR-084 decision 3). Its coverage is the
ordinary input rule: the share of member rows with a value (a market column has one value per decision)."""

from __future__ import annotations

import polars as pl

from quant_research.backtest.panel import Panel, PanelConfig
from quant_research.search.pipeline import DATA_COLUMNS, MIN_INPUT_COVERAGE, missing_inputs
from quant_research.strategy.ops import STABLECOINS

D = 86_400 * 10**9


def _panel(valued_decisions: int, *, decisions: int = 10, column: bool = True) -> Panel:
    rows = [(d, s) for d in range(decisions) for s in ("AUSDT", "BUSDT", "CUSDT")]
    frame = pl.DataFrame(
        {
            "decision_ns": [d * D for d, _s in rows],
            "symbol": [s for _d, s in rows],
            "member": [s != "CUSDT" or d < 5 for d, s in rows],  # C leaves the universe halfway
        }
    )
    if column:
        value = pl.when(pl.col("decision_ns") < valued_decisions * D).then(1.0e11).otherwise(None)
        frame = frame.with_columns(value.alias("stable_usd"))
    return Panel(frame, pl.DataFrame(), [], PanelConfig(D))


def test_the_stablecoin_need_names_its_column_and_dataset() -> None:
    assert DATA_COLUMNS["stablecoin_supply"] == ("stable_usd", STABLECOINS)


def test_the_stablecoin_column_counts_member_rows_like_any_input() -> None:
    assert MIN_INPUT_COVERAGE == 0.8
    # member rows: 2 x 10 + 5 = 25; values on the first k decisions
    assert missing_inputs("momentum", _panel(10), also=("stablecoin_supply",)) == ()
    assert missing_inputs("momentum", _panel(8), also=("stablecoin_supply",)) == ()  # 16 + 5 = 21 of 25 = 0.84
    assert missing_inputs("momentum", _panel(7), also=("stablecoin_supply",)) == (STABLECOINS,)  # 14 + 5 = 0.76
    assert missing_inputs("momentum", _panel(10, column=False), also=("stablecoin_supply",)) == (STABLECOINS,)
