"""Day-by-day itinerary scheduler with budget and feasibility checks.

For each day:
  start location -> activity -> lunch -> activity -> cafe -> dinner -> evening -> home
Each stop must:
  - be open for the whole visit (Google opening hours),
  - be reachable within the group's max travel time (real subway/bus/walk legs),
  - not use out-of-scope transit (PATH, LIRR, Metro-North, NJ Transit, ...),
  - fit the remaining budget, keeping one fare in reserve for the trip home.
When a stop fails a check, the next-best candidate is tried and the adjustment
is recorded, so the UI can say what was changed and why.

`travel` is passed in (Google Routes in production, a fake in tests).
"""
from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .models import Candidate, CostBreakdown, DayPlan, ItineraryStop, Leg, TripRequest
from .optimizer import optimize

Place = str | tuple[float, float]
TravelFn = Callable[[Place, Place, datetime, str, str, str], Awaitable[Leg | None]]

# (slot name, accepted kinds, preferred start)
SLOTS: list[tuple[str, set[str], time]] = [
    ("morning", {"activity", "cafe"}, time(10, 30)),
    ("lunch", {"food"}, time(12, 30)),
    ("afternoon", {"activity"}, time(14, 15)),
    ("break", {"cafe", "activity"}, time(16, 15)),
    ("dinner", {"food"}, time(18, 30)),
    ("evening", {"nightlife", "activity"}, time(20, 15)),
]
MAX_TRIES_PER_SLOT = 4
EVENT_GRACE = timedelta(minutes=10)
KM_PENALTY = 0.4  # score points per km from the current stop: keeps the day from zig-zagging
CHOSEN_BONUS = 1.0  # bonus for stops the optimizer picked


# --------------------------------------------------------------------------- #
# Opening hours
# --------------------------------------------------------------------------- #
def _week_min(day: int, hour: int, minute: int) -> int:
    return day * 1440 + hour * 60 + minute


def is_open(periods: list[dict], start: datetime, end: datetime) -> bool:
    """True if a Google `regularOpeningHours.periods` schedule covers [start, end].
    No periods = unknown hours (parks, plazas): treated as open."""
    if not periods:
        return True
    gday = (start.weekday() + 1) % 7  # Google: 0 = Sunday; Python: 0 = Monday
    s = _week_min(gday, start.hour, start.minute)
    e = s + int((end - start).total_seconds() // 60)
    week = 7 * 1440
    for p in periods:
        o = p.get("open") or {}
        c = p.get("close")
        if c is None:  # open 24 hours
            return True
        om = _week_min(o.get("day", 0), o.get("hour", 0), o.get("minute", 0))
        cm = _week_min(c.get("day", 0), c.get("hour", 0), c.get("minute", 0))
        if cm <= om:
            cm += week
        for shift in (0, week):
            if om <= s + shift and e + shift <= cm:
                return True
    return False


# --------------------------------------------------------------------------- #
# Scheduler
# --------------------------------------------------------------------------- #
@dataclass
class Budget:
    left: float
    fare_reserve: float  # one ride home
    costs: CostBreakdown = field(default_factory=CostBreakdown)

    def can_afford(self, item_cost: float, leg_fare: float | None) -> bool:
        return item_cost + (leg_fare or 0) + self.fare_reserve <= self.left + 1e-9

    def spend(self, c: Candidate | None, leg: Leg | None) -> None:
        if leg and leg.fare_usd:
            self.left -= leg.fare_usd
            self.costs.transit = round(self.costs.transit + leg.fare_usd, 2)
        if c and c.price_known:
            self.left -= c.cost_per_person_usd
            bucket = "food" if c.kind in ("food", "cafe") else "events" if c.kind == "event" else "activities"
            setattr(self.costs, bucket, round(getattr(self.costs, bucket) + c.cost_per_person_usd, 2))


def _where(c: Candidate) -> Place:
    return (c.lat, c.lng) if c.lat is not None and c.lng is not None else (c.address or c.name)

def _km(a: Place, b: Place) -> float:
    if not (isinstance(a, tuple) and isinstance(b, tuple)):
        return 0.0
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))

def _round_up(dt: datetime, minutes: int = 5) -> datetime:
    extra = (-dt.minute) % minutes
    return (dt + timedelta(minutes=extra)).replace(second=0, microsecond=0)


def preselect(pool: list[Candidate], req: TripRequest, fare: float) -> tuple[list[Candidate], set[str]]:
    """Use the knapsack optimizer to pick the best-scoring set that fits the money
    and time available. Returns the pool (chosen first) and the chosen ids."""
    days = req.duration_days
    window_h = (datetime.combine(date.min, req.day_end) - datetime.combine(date.min, req.day_start)).seconds / 3600
    est_legs = days * (len(SLOTS) + 1)
    money = max(req.budget_per_person_usd - est_legs * fare, 0)
    hours = max(days * window_h - est_legs * 0.4, 1)
    priced = [c for c in pool if c.kind != "event"][:40]
    try:
        chosen = optimize(priced, budget_usd=money, hours_available=hours)
    except ValueError:
        chosen = []
    chosen_ids = {c.id for c in chosen}
    return sorted(pool, key=lambda c: (c.id not in chosen_ids, -c.score)), chosen_ids


async def schedule(
    req: TripRequest,
    day_hoods: list[tuple[str, str]],  # [(neighborhood_id, display name)] one per day
    pool: list[Candidate],
    travel: TravelFn,
    fare: float | None,
) -> tuple[list[DayPlan], CostBreakdown, list[str]]:
    notes: list[str] = []
    budget = Budget(left=req.budget_per_person_usd, fare_reserve=fare or 0)
    ordered, chosen_ids = preselect(pool, req, fare or 0)
    used: set[str] = set()
    plans: list[DayPlan] = []

    for d in range(req.duration_days):
        day = req.start_date + timedelta(days=d)
        hood_id, hood_name = day_hoods[d % len(day_hoods)]
        day_start = datetime.combine(day, req.day_start)
        day_end = datetime.combine(day, req.day_end)
        plan = DayPlan(date=day, neighborhood=hood_name)

        here: Place = req.start_location
        here_name = "Start"
        clock = day_start

        events_today = sorted(
            (c for c in ordered if c.kind == "event" and c.fixed_start and c.fixed_start.date() == day and c.score > 0),
            key=lambda c: c.fixed_start,
        )
        timeline: list[tuple[datetime, str, set[str] | Candidate]] = []
        for name, kinds, t in SLOTS:
            at = datetime.combine(day, t)
            if day_start <= at < day_end:
                timeline.append((at, name, kinds))
        for ev in events_today:
            if day_start <= ev.fixed_start < day_end:
                timeline.append((ev.fixed_start, "event", ev))
        timeline.sort(key=lambda x: x[0])

        for i, (at, slot, what) in enumerate(timeline):
            next_fixed = next((x[0] for x in timeline[i + 1 :] if x[1] == "event"), None)

            # Fixed-time events: go if we can arrive on time
            if isinstance(what, Candidate):
                ev = what
                if ev.id in used:
                    continue
                leg = await travel(here, _where(ev), clock, here_name, ev.name, f"d{d}.{len(plan.stops)}")
                if not leg or leg.out_of_scope or leg.duration_min > req.max_travel_min:
                    notes.append(f"Skipped {ev.name}: can't get there within {req.max_travel_min} min by subway or bus.")
                    continue
                if clock + timedelta(minutes=leg.duration_min) > ev.fixed_start + EVENT_GRACE:
                    continue
                if not budget.can_afford(0, leg.fare_usd):
                    notes.append(f"Skipped {ev.name}: no budget left for the ride.")
                    continue
                end = ev.fixed_start + timedelta(hours=ev.duration_hours)
                plan.stops.append(ItineraryStop(candidate=ev, start=ev.fixed_start, end=end, leg_in=leg))
                budget.spend(ev, leg)
                used.add(ev.id)
                here, here_name, clock = _where(ev), ev.name, end
                continue

            # Regular slots: try candidates in order until one fits every check
            kinds = what
            tries = 0

            def rank(c: Candidate, here: Place = here) -> float:
                bonus = CHOSEN_BONUS if c.id in chosen_ids else 0
                return -(c.score + bonus - KM_PENALTY * _km(here, _where(c)))

            nearby_first = sorted(ordered, key=rank)
            for c in nearby_first:
                if tries >= MAX_TRIES_PER_SLOT:
                    break
                if c.id in used or c.kind not in kinds or c.kind == "event" or c.score <= -50:
                    continue
                if c.neighborhood_id not in (hood_id, None):
                    continue
                if not budget.can_afford(c.cost_per_person_usd if c.price_known else 0, fare):
                    continue
                tries += 1
                leg = await travel(here, _where(c), clock, here_name, c.name, f"d{d}.{len(plan.stops)}")
                if not leg or leg.out_of_scope:
                    notes.append(f"Skipped {c.name}: no subway/bus route within NYC.")
                    used.add(c.id)
                    continue
                if leg.duration_min > req.max_travel_min:
                    notes.append(f"Skipped {c.name}: {leg.duration_min} min away, over your {req.max_travel_min}-min limit.")
                    continue
                start = _round_up(max(clock + timedelta(minutes=leg.duration_min), at))
                end = start + timedelta(hours=c.duration_hours)
                if end > day_end or (next_fixed and end > next_fixed - timedelta(minutes=20)):
                    continue
                if not is_open(c.open_periods, start, end):
                    continue
                if not budget.can_afford(c.cost_per_person_usd if c.price_known else 0, leg.fare_usd):
                    continue
                plan.stops.append(ItineraryStop(candidate=c, start=start, end=end, leg_in=leg))
                budget.spend(c, leg)
                used.add(c.id)
                here, here_name, clock = _where(c), c.name, end
                break

        # Home
        if plan.stops:
            leg = await travel(here, req.start_location, clock, here_name, "Start", f"d{d}.home")
            if leg:
                plan.leg_home = leg
                budget.spend(None, leg)
                if leg.duration_min > req.max_travel_min:
                    notes.append(f"Day {d + 1}: the ride home takes {leg.duration_min} min, over your limit.")
        else:
            notes.append(f"Day {d + 1}: nothing in {hood_name} fit your time, travel and budget limits.")
        plans.append(plan)

    return plans, budget.costs, notes[:8]
