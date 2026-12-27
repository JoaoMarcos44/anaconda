"""Estimate how many reserved RSI cycles fit within a budget."""
from decimal import localcontext

import pytest

from anaconda_harness.rsi_budget import Budget


@pytest.mark.parametrize("budget,reserve_tokens,reserve_cost,expected", [
    (Budget(1, 100, 0.3, 60), 100, 0.3,
     {"cycles": 1, "tokens": 100, "cost_usd": 0.3, "limits": []}),
    (Budget(1, 100, 0.3, 60), 101, 0.31,
     {"cycles": 0, "tokens": 0, "cost_usd": 0.0,
      "limits": ["max_tokens_previsto", "max_custo_previsto"]}),
    (Budget(5, 9, 10, 60), 4, 0.5,
     {"cycles": 2, "tokens": 8, "cost_usd": 1.0, "limits": ["max_tokens_previsto"]}),
    (Budget(5, 100, 0.3, 60), 1, 0.1,
     {"cycles": 3, "tokens": 3, "cost_usd": 0.3, "limits": ["max_custo_previsto"]}),
    (Budget(5, 100, 0.29999999999999993, 60), 1, 0.1,
     {"cycles": 2, "tokens": 2, "cost_usd": 0.2, "limits": ["max_custo_previsto"]}),
    (Budget(4, 90, 0.4, 60), 30, 0.1,
     {"cycles": 3, "tokens": 90, "cost_usd": 0.3, "limits": ["max_tokens_previsto"]}),
    (Budget(5, 90, 0.3, 60), 30, 0.1,
     {"cycles": 3, "tokens": 90, "cost_usd": 0.3,
      "limits": ["max_tokens_previsto", "max_custo_previsto"]}),
    (Budget(3, 90, 0.3, 60), 30, 0.1,
     {"cycles": 3, "tokens": 90, "cost_usd": 0.3, "limits": []}),
    (Budget(5, 5, 1, 60), 6, 0,
     {"cycles": 0, "tokens": 0, "cost_usd": 0.0, "limits": ["max_tokens_previsto"]}),
    (Budget(5, 5, 1, 60), 0, 1.1,
     {"cycles": 0, "tokens": 0, "cost_usd": 0.0, "limits": ["max_custo_previsto"]}),
    (Budget(5, 100, 0.3, 60), 0, 0.30000000000000004,
     {"cycles": 0, "tokens": 0, "cost_usd": 0.0, "limits": ["max_custo_previsto"]}),
    (Budget(4, 100, 0.3, 60), 0, 0.1,
     {"cycles": 3, "tokens": 0, "cost_usd": 0.3, "limits": ["max_custo_previsto"]}),
    (Budget(10, 5, 1, 60), 2, 0,
     {"cycles": 2, "tokens": 4, "cost_usd": 0.0, "limits": ["max_tokens_previsto"]}),
    (Budget(10, 5, 1, 60), 0, 0,
     {"cycles": 10, "tokens": 0, "cost_usd": 0.0, "limits": []}),
])
def test_projection_fits_cycles_and_reports_next_reservation_limits(budget, reserve_tokens, reserve_cost, expected):
    assert budget.projection(reserve_tokens, reserve_cost) == expected


def test_projection_uses_exact_decimal_arithmetic_independent_of_context():
    budget = Budget(4, 100, 0.1242, 60)
    with localcontext() as context:
        context.prec = 2
        assert budget.projection(1, 0.0414) == {
            "cycles": 3, "tokens": 3, "cost_usd": 0.1242, "limits": ["max_custo_previsto"]}
        assert context.prec == 2


def test_projection_handles_enormous_cycle_counts_without_iterating():
    count = 10**250
    budget = Budget(count + 1, count + 1, 1e150, 60)
    assert budget.projection(1, 1e-100) == {
        "cycles": count, "tokens": count, "cost_usd": 1e150, "limits": ["max_custo_previsto"]}


def test_projection_handles_subnormal_cost_and_both_zero_reservations():
    count = 10**300
    budget = Budget(count, count, 1, 60)
    assert budget.projection(0, 5e-324) == {
        "cycles": count, "tokens": 0, "cost_usd": 5e-24, "limits": []}
    assert budget.projection(0, 0) == {"cycles": count, "tokens": 0, "cost_usd": 0.0, "limits": []}


@pytest.mark.parametrize("tokens,cost", [
    (-1, 0), (True, 0), (0.1, 1), (10**400, 0), (None, 1),
    (1, -1), (0, float("nan")), (0, float("inf")), (1, True), (1, "1"),
])
def test_projection_rejects_invalid_reservations_using_existing_spending_rules(tokens, cost):
    with pytest.raises(ValueError, match="consumo exige tokens inteiros"):
        Budget(2, 10, 1, 60).projection(tokens, cost)


def test_projection_does_not_change_the_budget_or_journal_record():
    budget = Budget(3, 90, 0.3, 60)
    record = {"max_ciclos": 3, "max_tokens": 90, "max_custo_usd": 0.3, "prazo_s": 60}
    assert budget.to_record() == record
    budget.projection(30, 0.1)
    assert budget.to_record() == record
    assert (budget.max_cycles, budget.max_tokens, budget.max_cost_usd, budget.timeout_s) == (3, 90, 0.3, 60)
