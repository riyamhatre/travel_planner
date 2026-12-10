import itertools

import pytest

from app.models import Candidate
from app.optimizer import InfeasibleError, optimize, total_cost


def c(id, cost, hours, score=1.0, required=False):
    return Candidate(
        id=id, name=id, kind="activity", cost_per_person_usd=cost, duration_hours=hours, score=score, required=required
    )


def test_never_exceeds_budget_or_time():
    pool = [c("a", 40, 2, 3), c("b", 60, 3, 4), c("c", 25, 1, 2), c("d", 90, 2, 6)]
    picked = optimize(pool, budget_usd=100, hours_available=5)
    assert total_cost(picked) <= 100
    assert sum(x.duration_hours for x in picked) <= 5


def test_matches_brute_force():
    pool = [
        c(str(i), cost, hrs, s)
        for i, (cost, hrs, s) in enumerate([(30, 2, 3), (45, 1, 4), (20, 3, 2), (60, 2, 7), (15, 1, 1), (35, 2, 3.5)])
    ]
    budget, hours = 110, 6
    best = 0.0
    for r in range(len(pool) + 1):
        for combo in itertools.combinations(pool, r):
            if sum(x.cost_per_person_usd for x in combo) <= budget and sum(x.duration_hours for x in combo) <= hours:
                best = max(best, sum(x.score for x in combo))
    picked = optimize(pool, budget_usd=budget, hours_available=hours)
    assert sum(x.score for x in picked) == pytest.approx(best)


def test_required_items_always_included():
    train = c("train", 35, 2, score=0, required=True)
    picked = optimize([train, c("museum", 30, 2, 5)], budget_usd=70, hours_available=10)
    assert train in picked


def test_infeasible_when_required_over_budget():
    with pytest.raises(InfeasibleError):
        optimize([c("train", 120, 2, required=True)], budget_usd=100, hours_available=10)


def test_fractional_costs_round_safely():
    picked = optimize([c("a", 49.99, 1), c("b", 50.01, 1)], budget_usd=100, hours_available=10)
    assert total_cost(picked) <= 100
