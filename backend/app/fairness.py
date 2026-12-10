"""Fair group planning: draft several plans, keep the one that is best for the least happy person.

The scheduler is greedy (best stop now), so one draft can give Ana three museums and Ben
nothing he asked for. Here each `Lens` makes the scheduler favor different people, or save
money for more stops. Every draft is scored for every member, and drafts are compared
"leximin": raise the least happy person first, then the next one, and so on.

Drafts use estimated travel times (arithmetic, no API calls). Only the best ones are then
planned with real subway routes, and one replaces the normal plan only if it's still better.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from .models import Candidate, DayPlan, Leg, MemberMatch, Neighborhood, TripRequest
from .tools.routes import km_between

MAX_MEMBER_LENSES = 6  # bigger groups: drafts for the first few people are enough variety
LENS_WEIGHT = 3.0  # covering all of someone's interests is worth about three likes
THRIFT = 0.05  # score points lost per dollar: a $20 lunch beats a $50 one, leaving $30 for a museum
WALK_MIN_PER_KM = 16
UNKNOWN_TRAVEL_MIN = 30


@dataclass(frozen=True)
class Lens:
    """Whose missing interests a draft favors. No members = whoever is least happy so far."""

    members: frozenset[str] = frozenset()
    thrifty: bool = False

    def bonus(self, c: Candidate, req: TripRequest, seen: set[str]) -> float:
        cost = THRIFT * c.cost_per_person_usd if self.thrifty and c.price_known else 0.0
        if c.score <= 0:  # the group dislikes it: being someone's interest doesn't rescue it
            return -cost
        wants = {m.name: {i.value for i in m.interests} for m in req.members if m.interests}
        have = {name: len(w & seen) / len(w) for name, w in wants.items()}
        who = self.members or {name for name, v in have.items() if v == min(have.values())}
        gain = sum(len(c.tags & wants[n] - seen) / len(wants[n]) for n in who if n in wants)
        return LENS_WEIGHT * gain - cost


def lenses(req: TripRequest) -> list[Lens]:
    who = [frozenset(), frozenset(m.name for m in req.members if m.interests)]
    if len(req.members) > 1:
        who += [frozenset({m.name}) for m in req.members[:MAX_MEMBER_LENSES] if m.interests]
    return [Lens(w, thrifty) for w in dict.fromkeys(who) for thrifty in (False, True)]


def member_matches(stops: Iterable[Candidate], req: TripRequest) -> dict[str, MemberMatch]:
    """Which of each person's interests the plan has. Nothing picked = happy with anything."""
    tags = {t for c in stops for t in c.tags}
    return {
        m.name: MemberMatch(
            got=[i.value for i in m.interests if i.value in tags],
            missed=[i.value for i in m.interests if i.value not in tags],
        )
        for m in req.members
    }


def happiness(stops: Iterable[Candidate], req: TripRequest) -> list[float]:
    """Share of each member's interests in the plan, least happy person first."""
    return sorted(m.share for m in member_matches(stops, req).values())


def plan_rank(days: list[DayPlan], req: TripRequest, favorites: set[str]) -> tuple:
    """Higher is better. Places the group saved, meals, and places most of the group liked
    are never traded away for fairness. Then fairness, then a fuller plan."""
    stops = [s.candidate for d in days for s in d.stops]
    return (
        sum(c.required for c in stops),
        sum(c.kind == "food" for c in stops),
        sum(c.id in favorites for c in stops),
        tuple(round(h, 3) for h in happiness(stops, req)),
        len(stops),
        round(sum(c.score for c in stops), 3),
    )


def estimated_travel(hoods: list[Neighborhood], start: str, fare: float | None):
    """Same shape as routes.directions, from distances alone. Rides from the start use the
    real time to that neighborhood, which we already know."""
    located = [h for h in hoods if h.lat is not None and h.lng is not None and h.travel_min is not None]

    async def travel(a, b, _depart: datetime, from_name: str, to_name: str, _key: str) -> Leg:
        place = b if a == start else a
        walk = False
        if start in (a, b) and isinstance(place, tuple) and located:
            minutes = min(located, key=lambda h: km_between((h.lat, h.lng), place)).travel_min
        elif (km := km_between(a, b)) is None:
            minutes = UNKNOWN_TRAVEL_MIN
        else:
            minutes = round(km * WALK_MIN_PER_KM)
            walk = minutes <= 20
            if not walk:
                minutes = round(12 + 3.5 * km)
        return Leg(from_name=from_name, to_name=to_name, duration_min=minutes, fare_usd=0 if walk else fare)

    return travel
