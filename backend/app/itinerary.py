"""Day-by-day itinerary scheduler with budget and feasibility checks.

For each day:
  start location -> activity -> lunch -> activity -> cafe -> dinner -> evening -> home
Each stop must:
  - be open for the whole visit (Google opening hours),
  - be reachable within the group's max travel time (real subway/bus/walk legs),
  - not use out-of-scope transit (PATH, LIRR, Metro-North, NJ Transit, ...),
  - fit the remaining budget, keeping one fare in reserve for the trip home, and enough
    for today's remaining meals: a $44 observatory can't cost the group its dinner.
When a stop fails a check, the next-best candidate is tried and the adjustment
is recorded, so the UI can say what was changed and why.

`travel` is passed in (Google Routes in production, a fake in tests).
"""

from __future__ import annotations

import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .fairness import Lens
from .fares import reprice_trip
from .models import Candidate, CostBreakdown, DayPlan, DayRules, ItineraryStop, Leg, TripRequest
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
# From the organizer's notes: brunch replaces the morning stop and lunch, and the afternoon
# moves up so the gap after brunch isn't lost (a 2-hour museum still fits a day ending at 4pm).
BRUNCH_DAY: list[tuple[str, set[str], time]] = [
    ("brunch", {"food"}, time(11, 0)),
    ("afternoon", {"activity"}, time(12, 45)),
    ("break", {"cafe", "activity"}, time(15, 0)),
    ("dinner", {"food"}, time(18, 30)),
    ("evening", {"nightlife", "activity"}, time(20, 15)),
]
MAX_TRIES_PER_SLOT = 4
MAX_TRIES_PER_MEAL = 8  # a missing dinner is worse than a missing activity
EVENT_GRACE = timedelta(minutes=10)
KM_PENALTY = 0.4  # score points per km from the current stop: keeps the day from zig-zagging
CHOSEN_BONUS = 1.0  # bonus for stops the optimizer picked
FAIRNESS_BONUS = 2.0  # a stop for a member nothing in the plan covers yet (about as strong as two likes)
DAY_FLEX = 1.25  # a day may use up to 1.25x its even share of what is left (best day balance in evals)
MUST_DO_BONUS = 100.0  # places the group imported from social media: tried first, even if farther


def day_rules(req: TripRequest, d: int) -> DayRules | None:
    """Day d's changes from the organizer's notes, if any."""
    rules = req.note_rules
    return rules.days[d] if rules and d < len(rules.days) else None


def day_window(req: TripRequest, d: int = 0) -> tuple[time, time]:
    """When day d starts and ends: the trip's hours unless the notes changed that day."""
    dr = day_rules(req, d)
    return (dr and dr.day_start) or req.day_start, (dr and dr.day_end) or req.day_end


def day_slots(req: TripRequest, d: int = 0) -> list[tuple[str, set[str], time]]:
    """Day d's slots, after the organizer's notes (brunch, parts of the day to skip)."""
    dr = day_rules(req, d)
    if not dr:
        return SLOTS
    return [s for s in (BRUNCH_DAY if dr.brunch else SLOTS) if s[0] not in dr.skip]


def meals_per_day(req: TripRequest, d: int = 0) -> int:
    """Meal slots (lunch, dinner) that fall inside day d."""
    start, end = day_window(req, d)
    return sum(1 for _, kinds, t in day_slots(req, d) if "food" in kinds and start <= t < end)


def trip_meals(req: TripRequest) -> int:
    """Meal slots across the whole trip."""
    return sum(meals_per_day(req, d) for d in range(req.duration_days))


def cuisine_plan(req: TripRequest, n_hoods: int) -> list[list[str]]:
    """Which cuisines to search in each day's neighborhood: only as many as there are
    meals there, rotating through the group's picks so a longer trip covers them all.
    5 picks, 1 day -> [[pizza, chinese]]; 2 days -> [[pizza, chinese], [thai, mexican]]."""
    picks = req.cuisines
    out: list[list[str]] = []
    start = 0
    for h in range(n_hoods):
        meals_here = sum(meals_per_day(req, d) for d in range(req.duration_days) if d % n_hoods == h)
        n = min(meals_here, len(picks))
        out.append([picks[(start + k) % len(picks)] for k in range(n)] if picks else [])
        start += n
    return out


def _name_tokens(name: str) -> list[str]:
    """'The Champion Pizza - Ditmars' -> ['champion', 'pizza']"""
    base = re.split(r"\s+[-–|]\s+", name.lower())[0]
    words = re.sub(r"[^a-z0-9 ]+", "", base.replace("'", "")).split()
    return words[1:] if words[:1] == ["the"] else words


def same_place(a: str, b: str) -> bool:
    """Same venue or same chain: one name is the other plus a branch suffix
    ('Champion Pizza' / 'Champion Pizza Ditmars'), or an event repeating on another day."""
    x, y = sorted((_name_tokens(a), _name_tokens(b)), key=len)
    if not x:
        return False
    distinctive = len(x) >= 2 or len("".join(x)) >= 6  # never match on a bare word like 'pizza'
    return distinctive and y[: len(x)] == x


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
    day_left: float = math.inf  # today's share, so day 1 can't spend what day 2 needs

    def start_day(self, days_remaining: int) -> None:
        """Today gets an even share of what is left, plus a little slack (DAY_FLEX) so one
        pricier stop still fits; anything unspent rolls over to later days."""
        share = self.left / max(days_remaining, 1)
        self.day_left = self.left if days_remaining <= 1 else share * DAY_FLEX

    def meal_money(self, prices: list[float]) -> float:
        """What to keep for today's remaining meals, each with a ride there. If today's money
        can't cover them all, keep enough for as many as it can."""
        meals = [p + self.fare_reserve for p in prices]
        while meals and sum(meals) + self.fare_reserve > self.day_left:
            meals.pop()
        return sum(meals)

    def can_afford(self, item_cost: float, leg_fare: float | None, any_day: bool = False, keep: float = 0.0) -> bool:
        """`any_day`: must-do places (social saves) may dip into later days' share.
        `keep`: meal money that paid stops can't touch. Free stops are always fine."""
        need = item_cost + (leg_fare or 0) + self.fare_reserve + (keep if item_cost > 0 else 0)
        return need <= self.left + 1e-9 and (any_day or need <= self.day_left + 1e-9)

    def spend(self, c: Candidate | None, leg: Leg | None) -> None:
        before = self.left
        self._spend(c, leg)
        self.day_left -= before - self.left

    def _spend(self, c: Candidate | None, leg: Leg | None) -> None:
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
    window_h = sum(
        (datetime.combine(date.min, end) - datetime.combine(date.min, start)).seconds / 3600
        for start, end in (day_window(req, d) for d in range(days))
    )
    est_legs = sum(len(day_slots(req, d)) + 1 for d in range(days))
    money = max(req.budget_per_person_usd - est_legs * fare, 0)
    hours = max(window_h - est_legs * 0.4, 1)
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
    fare_rules: dict | None = None,  # MTA rules (fares.json): re-price rides once the plan is fixed
    lens: Lens | None = None,  # fair planner: whose missing interests to favor in this draft
    preselected: tuple[list[Candidate], set[str]] | None = None,  # reuse preselect() across drafts
) -> tuple[list[DayPlan], CostBreakdown, list[str]]:
    notes: list[str] = []
    budget = Budget(left=req.budget_per_person_usd, fare_reserve=fare or 0)
    ordered, chosen_ids = preselected or preselect(pool, req, fare or 0)
    used: set[str] = set()
    used_names: list[str] = []  # scheduled names: no chain branch or repeat event twice
    plans: list[DayPlan] = []
    hungry: list[str] = []  # days missing a meal: shown before the other notes

    def repeat(c: Candidate) -> bool:
        return c.id in used or any(same_place(c.name, n) for n in used_names)

    # Fairness: until each member has at least one stop matching their interests, stops for
    # the members still left out are preferred (within budget, hours and travel limits).
    # Lunch doesn't count for someone who also wants museums: everybody gets lunch anyway.
    wants = {m.name: {i.value for i in m.interests} - {"food"} or {"food"} for m in req.members if m.interests}
    served: set[str] = set()
    tags_seen: set[str] = set()

    def serve(c: Candidate) -> None:
        tags_seen.update(c.tags)
        served.update(name for name, w in wants.items() if c.tags & w)

    def left_out_interests() -> set[str]:
        return {i for name, w in wants.items() if name not in served for i in w}

    # Variety: no two meals of the same cuisine in one day (pizza Monday and Tuesday is
    # fine, pizza for lunch and dinner isn't), unless the group picked just one cuisine.
    vary_cuisine = len(req.cuisines) != 1

    for d in range(req.duration_days):
        day = req.start_date + timedelta(days=d)
        hood_id, hood_name = day_hoods[d % len(day_hoods)]
        budget.start_day(req.duration_days - d)
        day_start, day_end = (datetime.combine(day, t) for t in day_window(req, d))
        plan = DayPlan(date=day, neighborhood=hood_name)
        cuisines_today: set[str] = set()

        here: Place = req.start_location
        here_name = "Start"
        clock = day_start

        events_today = sorted(
            (c for c in ordered if c.kind == "event" and c.fixed_start and c.fixed_start.date() == day and c.score > 0),
            key=lambda c: c.fixed_start,
        )
        timeline: list[tuple[datetime, str, set[str] | Candidate]] = []
        for name, kinds, t in day_slots(req, d):
            at = datetime.combine(day, t)
            if day_start <= at < day_end:
                timeline.append((at, name, kinds))
        for ev in events_today:
            if day_start <= ev.fixed_start < day_end:
                timeline.append((ev.fixed_start, "event", ev))
        timeline.sort(key=lambda x: x[0])

        def meal_prices(slots: list[datetime], hood_id: str = hood_id, eaten: set[str] = cuisines_today) -> list[float]:
            """Cost of an inexpensive restaurant that could really fill each meal: unused, open
            then, and a cuisine not eaten today. With plenty of options, not the very cheapest
            one, so there's still a choice, unless only the cheapest fits an even share of today's
            money. Meals with no option are left out: nothing to save for."""
            taken, cuisines, out = set(), set(eaten), []
            share = (budget.day_left - budget.fare_reserve) / max(len(slots), 1) - budget.fare_reserve
            for t in slots:
                options = sorted(
                    (
                        c
                        for c in ordered
                        if c.kind == "food"
                        and c.price_known
                        and c.score > -50
                        and c.neighborhood_id in (hood_id, None)
                        and c.id not in taken
                        and not repeat(c)
                        and not (vary_cuisine and c.cuisine in cuisines)
                        and is_open(c.open_periods, t, t + timedelta(hours=c.duration_hours))
                    ),
                    key=lambda c: c.cost_per_person_usd,
                )
                if options:
                    cheap = options[: 1 if lens and lens.thrifty else len(options) // 4 + 1]
                    pick = next((c for c in reversed(cheap) if c.cost_per_person_usd <= share), cheap[0])
                    taken.add(pick.id)
                    cuisines |= {pick.cuisine} - {None}
                    out.append(pick.cost_per_person_usd)
            return out

        for i, (at, _slot, what) in enumerate(timeline):
            next_fixed = next((x[0] for x in timeline[i + 1 :] if x[1] == "event"), None)
            keep = budget.meal_money(meal_prices([x[0] for x in timeline[i + 1 :] if x[2] == {"food"}]))

            # Fixed-time events: go if we can arrive on time
            if isinstance(what, Candidate):
                ev = what
                if repeat(ev):
                    continue
                leg = await travel(here, _where(ev), clock, here_name, ev.name, f"d{d}.{len(plan.stops)}")
                if not leg or leg.out_of_scope or leg.duration_min > req.max_travel_min:
                    notes.append(
                        f"Skipped {ev.name}: can't get there within {req.max_travel_min} min by subway or bus."
                    )
                    continue
                if clock + timedelta(minutes=leg.duration_min) > ev.fixed_start + EVENT_GRACE:
                    continue
                if not budget.can_afford(ev.cost_per_person_usd if ev.price_known else 0, leg.fare_usd, keep=keep):
                    notes.append(f"Skipped {ev.name}: not enough budget left for it and the day's meals.")
                    continue
                end = ev.fixed_start + timedelta(hours=ev.duration_hours)
                plan.stops.append(ItineraryStop(candidate=ev, start=ev.fixed_start, end=end, leg_in=leg))
                budget.spend(ev, leg)
                used.add(ev.id)
                used_names.append(ev.name)
                serve(ev)
                here, here_name, clock = _where(ev), ev.name, end
                continue

            # Regular slots: try candidates in order until one fits every check
            kinds = what
            tries = 0

            left_out = left_out_interests()

            def rank(c: Candidate, here: Place = here, left_out: set[str] = left_out) -> float:
                bonus = (CHOSEN_BONUS if c.id in chosen_ids else 0) + (MUST_DO_BONUS if c.required else 0)
                bonus += FAIRNESS_BONUS if c.tags & left_out else 0
                bonus += lens.bonus(c, req, tags_seen) if lens else 0
                return -(c.score + bonus - KM_PENALTY * _km(here, _where(c)))

            nearby_first = sorted(ordered, key=rank)
            # Meals get a second pass that saves nothing: a lunch now beats saving for a dinner
            is_meal = kinds == {"food"}
            passes = [keep, 0.0] if is_meal and keep else [keep]
            for c, keep_now in ((c, k) for k in passes for c in nearby_first):
                if tries >= (MAX_TRIES_PER_MEAL if is_meal else MAX_TRIES_PER_SLOT):
                    break
                set_aside = 0.0 if c.required else keep_now  # places the group saved come first
                if vary_cuisine and c.kind == "food" and c.cuisine in cuisines_today:
                    continue
                if repeat(c) or c.kind not in kinds or c.kind == "event" or c.score <= -50:
                    continue
                if c.neighborhood_id not in (hood_id, None):
                    continue
                if not budget.can_afford(
                    c.cost_per_person_usd if c.price_known else 0, fare, any_day=c.required, keep=set_aside
                ):
                    continue
                tries += 1
                leg = await travel(here, _where(c), clock, here_name, c.name, f"d{d}.{len(plan.stops)}")
                if not leg or leg.out_of_scope:
                    notes.append(f"Skipped {c.name}: no subway/bus route within NYC.")
                    used.add(c.id)
                    continue
                if leg.duration_min > req.max_travel_min:
                    notes.append(
                        f"Skipped {c.name}: {leg.duration_min} min away, over your {req.max_travel_min}-min limit."
                    )
                    continue
                start = _round_up(max(clock + timedelta(minutes=leg.duration_min), at))
                end = start + timedelta(hours=c.duration_hours)
                if end > day_end or (next_fixed and end > next_fixed - timedelta(minutes=20)):
                    continue
                if not is_open(c.open_periods, start, end):
                    continue
                if not budget.can_afford(
                    c.cost_per_person_usd if c.price_known else 0, leg.fare_usd, any_day=c.required, keep=set_aside
                ):
                    continue
                plan.stops.append(ItineraryStop(candidate=c, start=start, end=end, leg_in=leg))
                budget.spend(c, leg)
                used.add(c.id)
                used_names.append(c.name)
                serve(c)
                if c.kind == "food" and c.cuisine:
                    cuisines_today.add(c.cuisine)
                here, here_name, clock = _where(c), c.name, end
                break

        meals, wanted = sum(s.candidate.kind == "food" for s in plan.stops), meals_per_day(req, d)
        if plan.stops and meals < wanted:
            what = "lunch or dinner" if meals == 0 and wanted > 1 else "one meal"
            hungry.append(f"Day {d + 1}: couldn't fit {what} into your budget and schedule. Plan for food separately.")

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

    # Planning charged a full fare per leg (never too low). Now apply MTA's free
    # transfers and weekly cap to the final rides, which can only lower the total.
    if fare_rules:
        budget.costs.transit = reprice_trip(plans, fare_rules)
    return plans, budget.costs, (hungry + notes)[:8]
