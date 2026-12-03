"""Explicit utility of a research action (decision, design v3.1 section 10). Pure.

All quantities are in one unit, "expected value per unit of capital over the evaluation horizon", so different
actions (run more batches, submit to the validator, collect a dataset) can be compared. Every price (cost of a
trial, of a validator query, of compute) is an argument to be pre-registered; nothing has a default.

    U(action) = P(true) * V_true - (1 - P(true)) * L_false - c_trial * trials - c_query * queries - c_compute * hours
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Prices:
    trial: float  # value lost per extra trial (its effect on the multiple-testing bar, in value units)
    query: float  # value of one of the k = 20 validator queries (ADR-042 budget)
    compute_hour: float  # value of one hour of the laptop's heavy-work slot


@dataclass(frozen=True, slots=True)
class Action:
    p_true: float  # posterior that the candidate / hypothesis is real (from calibration, not a guess)
    value_if_true: float  # e.g. net SR x capital share x horizon, in value units
    loss_if_false: float  # e.g. expected paper / live loss and wasted follow-up if it is false
    trials: int
    queries: int
    compute_hours: float


def utility(a: Action, prices: Prices) -> float:
    if not 0.0 <= a.p_true <= 1.0:
        raise ValueError("p_true must be in [0, 1]")
    for name, v in (("value_if_true", a.value_if_true), ("loss_if_false", a.loss_if_false)):
        if not math.isfinite(v) or v < 0:
            raise ValueError(f"{name} must be finite and >= 0")
    if a.trials < 0 or a.queries < 0 or a.compute_hours < 0:
        raise ValueError("costs must be >= 0")
    return (
        a.p_true * a.value_if_true
        - (1.0 - a.p_true) * a.loss_if_false
        - prices.trial * a.trials
        - prices.query * a.queries
        - prices.compute_hour * a.compute_hours
    )


def break_even_p(a: Action, prices: Prices) -> float | None:
    """Smallest P(true) at which the action has non-negative utility; None if no P in [0, 1] does."""
    costs = prices.trial * a.trials + prices.query * a.queries + prices.compute_hour * a.compute_hours
    denom = a.value_if_true + a.loss_if_false
    if denom <= 0:
        return None
    p = (costs + a.loss_if_false) / denom
    return p if 0.0 <= p <= 1.0 else None
