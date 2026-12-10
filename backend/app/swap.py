"""Swap one stop: up to three replacements that really fit, everything else stays.

A replacement must be open, within the travel limit and the budget, and leave enough time
for the rest of the day. Later stops may move a little, but none is dropped and events
still start on time.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timedelta

from .discovery import discover_places
from .fairness import happiness
from .fares import reprice_trip
from .itinerary import EVENT_GRACE, KM_PENALTY, _km, _round_up, _where, cuisine_plan, day_window, is_open, same_place
from .models import Candidate, CostBreakdown, Itinerary, Neighborhood, TripRequest
from .scoring import score_candidate
from .taste import Taste
from .tools import prices, routes

OPTIONS = 3
MAX_CHECKED = 9  # three at a time, stopping once we have enough: each one costs Google route requests
COVERAGE_BONUS = 2.0  # prefer replacements that don't take away someone's only museum
SAME_KIND_BONUS = 0.5
REPLACES = {
    "food": {"food"},  # a meal is only swapped for a meal
    "cafe": {"cafe", "activity"},
    "activity": {"activity", "cafe"},
    "nightlife": {"nightlife", "activity"},
    "event": {"activity", "nightlife", "cafe"},
}


def find_stop(itin: Itinerary, stop_id: str) -> tuple[int, int] | None:
    return next(
        ((d, i) for d, day in enumerate(itin.days) for i, s in enumerate(day.stops) if s.candidate.id == stop_id), None
    )


def add_up(itin: Itinerary, fare_rules: dict | None) -> None:
    """Recalculate costs from the stops and rides now in the plan."""
    costs = CostBreakdown()
    for c in (s.candidate for d in itin.days for s in d.stops):
        if c.price_known:
            bucket = "food" if c.kind in ("food", "cafe") else "events" if c.kind == "event" else "activities"
            setattr(costs, bucket, round(getattr(costs, bucket) + c.cost_per_person_usd, 2))
    if fare_rules:
        costs.transit = reprice_trip(itin.days, fare_rules)
    else:
        legs = [leg for d in itin.days for leg in (*(s.leg_in for s in d.stops), d.leg_home) if leg]
        costs.transit = round(sum(leg.fare_usd or 0 for leg in legs), 2)
    itin.costs, itin.total_cost_per_person_usd = costs, costs.total


async def try_swap(itin: Itinerary, d: int, i: int, new: Candidate, req: TripRequest) -> Itinerary | None:
    """The plan with stop i of day d replaced by `new`, or None if it doesn't fit."""
    itin = itin.model_copy(deep=True)
    day = itin.days[d]
    stop, after = day.stops[i], day.stops[i + 1] if i + 1 < len(day.stops) else None
    here, here_name, clock = req.start_location, "Start", datetime.combine(day.date, day_window(req, d)[0])
    if i:
        before = day.stops[i - 1]
        here, here_name, clock = _where(before.candidate), before.candidate.name, before.end

    def ok(leg) -> bool:
        return bool(leg) and not leg.out_of_scope and leg.duration_min <= req.max_travel_min

    leg_in = await routes.directions(here, _where(new), clock, here_name, new.name, f"d{d}.{i}")
    if not ok(leg_in):
        return None
    start = _round_up(max(clock + timedelta(minutes=leg_in.duration_min), stop.start))
    end = start + timedelta(hours=new.duration_hours)
    if after:
        leg = await routes.directions(
            _where(new), _where(after.candidate), end, new.name, after.candidate.name, f"d{d}.{i + 1}"
        )
        if not ok(leg):
            return None
        after.leg_in = leg
    else:
        leg = await routes.directions(_where(new), req.start_location, end, new.name, "Start", f"d{d}.home")
        if not ok(leg):
            return None
        day.leg_home = leg
    stop.candidate, stop.leg_in, stop.start, stop.end = new, leg_in, start, end

    day_end = datetime.combine(day.date, day_window(req, d)[1])
    for k, s in enumerate(day.stops[i:]):
        c = s.candidate
        if k:  # later stops move only if we'd arrive late
            arrive = clock + timedelta(minutes=s.leg_in.duration_min if s.leg_in else 0)
            if c.kind == "event":
                if arrive > s.start + EVENT_GRACE:
                    return None
            elif arrive > s.start:
                length = s.end - s.start
                s.start = _round_up(arrive)
                s.end = s.start + length
        if c.kind != "event" and (s.end > day_end or not is_open(c.open_periods, s.start, s.end)):
            return None
        clock = s.end

    add_up(itin, routes.subway_fare())
    return itin if itin.total_cost_per_person_usd <= itin.budget_per_person_usd + 1e-9 else None


async def swap_options(
    itin: Itinerary,
    d: int,
    i: int,
    req: TripRequest,
    hoods: list[Neighborhood],
    tally: dict[str, Counter],
    saved: list[Candidate],
    taste: Taste | None,
    only: str | None = None,
) -> list[tuple[Candidate, Itinerary]]:
    """Best replacements for one stop, each with the plan it would give. `only`: just this place."""
    day, old = itin.days[d], itin.days[d].stops[i].candidate
    others = [s.candidate for x in itin.days for s in x.stops if s.candidate.id != old.id]
    saved_ids = {c.id for c in saved}
    # The same searches the plan was built from, so they normally come from the cache
    names = list(dict.fromkeys(x.neighborhood for x in itin.days))
    where = names.index(day.neighborhood)
    hood = next((h for h in hoods if h.name == day.neighborhood), None)
    found = (
        await discover_places(req, hood, tally, saved_ids, cuisine_plan(req, len(names))[where], taste) if hood else []
    )
    for c in saved:
        c.score, c.required = score_candidate(c, req, tally, saved_ids, taste), True
    eaten = {s.candidate.cuisine for s in day.stops if s.candidate.kind == "food" and s.candidate.id != old.id} - {None}
    if len(req.cuisines) == 1:
        eaten = set()
    prev = _where(day.stops[i - 1].candidate if i else old)

    def rank(c: Candidate) -> float:
        return (
            c.score
            + COVERAGE_BONUS * sum(happiness([*others, c], req))
            + SAME_KIND_BONUS * (c.kind == old.kind)
            - KM_PENALTY * _km(prev, _where(c))
        )

    pool = [
        c
        for c in {c.id: c for c in (*found, *saved)}.values()
        if c.kind in REPLACES[old.kind]
        and c.score > -50
        and c.id != old.id
        and only in (None, c.id)
        and not any(c.id == o.id or same_place(c.name, o.name) for o in others)
        and c.cuisine not in eaten
    ]
    spare = (
        itin.budget_per_person_usd
        - itin.total_cost_per_person_usd
        + (old.cost_per_person_usd if old.price_known else 0)
    )
    start = day.stops[i].start
    pool = [
        c
        for c in pool
        if (not c.price_known or c.cost_per_person_usd <= spare + 1e-9)
        and is_open(c.open_periods, start, start + timedelta(minutes=30))
    ]
    pool = sorted(pool, key=rank, reverse=True)[:MAX_CHECKED]
    fits: list[tuple[Candidate, Itinerary]] = []
    for k in range(0, len(pool), OPTIONS):
        batch = pool[k : k + OPTIONS]
        await prices.check_planned(batch, set())  # real prices before anyone taps
        plans = await asyncio.gather(*(try_swap(itin, d, i, c, req) for c in batch))
        fits += [(c, p) for c, p in zip(batch, plans, strict=True) if p]
        if len(fits) >= OPTIONS:
            break
    return fits[:OPTIONS]
