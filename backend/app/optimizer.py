"""Budget optimizer: the LLM proposes candidates, this picks the combination.

This is a deterministic 2-constraint knapsack (money + time). LLMs are bad at
arithmetic; this guarantees the plan never exceeds the budget.

Pure Python so it runs anywhere. If the candidate pool grows large or you add
constraints (opening hours, ordering), swap in OR-Tools CP-SAT behind the same
`optimize()` signature.
"""

from __future__ import annotations

import math

from .models import Candidate


class InfeasibleError(ValueError):
    """Required items alone already exceed the budget or time available."""


def optimize(
    candidates: list[Candidate],
    budget_usd: float,
    hours_available: float,
    time_step_hours: float = 0.5,
) -> list[Candidate]:
    """Return the max-score subset with cost <= budget and duration <= hours.

    Required candidates (e.g. the outbound/return train) are always included.
    Costs are rounded UP to whole dollars and durations UP to time steps, so
    the real totals can only be under the limits, never over.
    """
    required = [c for c in candidates if c.required]
    optional = [c for c in candidates if not c.required]

    def cost_units(c: Candidate) -> int:
        return math.ceil(c.cost_per_person_usd)

    def time_units(c: Candidate) -> int:
        return math.ceil(c.duration_hours / time_step_hours)

    budget = math.floor(budget_usd) - sum(cost_units(c) for c in required)
    time_cap = math.floor(hours_available / time_step_hours) - sum(time_units(c) for c in required)
    if budget < 0 or time_cap < 0:
        raise InfeasibleError(
            "Required items exceed the budget or time window "
            f"(remaining budget={budget}, remaining time units={time_cap})."
        )

    # state: (cost, time) -> (score, chosen indices)
    states: dict[tuple[int, int], tuple[float, tuple[int, ...]]] = {(0, 0): (0.0, ())}
    for i, c in enumerate(optional):
        cu, tu = cost_units(c), time_units(c)
        new_states = dict(states)
        for (cost, t), (score, chosen) in states.items():
            nc, nt = cost + cu, t + tu
            if nc > budget or nt > time_cap:
                continue
            ns = score + c.score
            prev = new_states.get((nc, nt))
            if prev is None or ns > prev[0]:
                new_states[(nc, nt)] = (ns, chosen + (i,))
        states = _prune_dominated(new_states)

    best_score, best_chosen = max(states.values(), key=lambda s: (s[0], -len(s[1])))
    return required + [optional[i] for i in best_chosen]


def _prune_dominated(
    states: dict[tuple[int, int], tuple[float, tuple[int, ...]]],
) -> dict[tuple[int, int], tuple[float, tuple[int, ...]]]:
    """Drop states that cost more AND take longer AND score no better than another."""
    items = sorted(states.items(), key=lambda kv: (kv[0][0], kv[0][1], -kv[1][0]))
    kept: dict[tuple[int, int], tuple[float, tuple[int, ...]]] = {}
    frontier: list[tuple[int, float]] = []  # (time, score) of kept states so far
    for (cost, t), val in items:
        if any(ft <= t and fs >= val[0] for ft, fs in frontier):
            continue
        kept[(cost, t)] = val
        frontier.append((t, val[0]))
    return kept


def total_cost(selected: list[Candidate]) -> float:
    return round(sum(c.cost_per_person_usd for c in selected), 2)
