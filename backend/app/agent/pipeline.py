"""Itinerary pipeline:

pick days' neighborhoods (votes, then ranking)
-> gather places + events in them (+ the group's social saves)
-> score with interests, cuisines, vetoes and votes
-> schedule day by day with real subway/bus legs, hours, budget, travel limit
-> draft alternatives and keep the one that is fairest to the whole group (fairness.py)
-> LLM writes a short summary using ONLY numbers from the receipts
-> verifier rejects any ungrounded number (one retry, then a plain summary)
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import UTC, datetime, timedelta

from .. import llm, prompts
from ..discovery import discover_places
from ..fairness import estimated_travel, happiness, lenses, member_matches, plan_rank
from ..itinerary import cuisine_plan, preselect, schedule, trip_meals
from ..models import Candidate, DayPlan, Fact, Itinerary, Leg, Neighborhood, TripRequest
from ..notes import plan_notes
from ..scoring import member_fit, score_candidate, vote_score
from ..taste import Taste
from ..tools import prices, routes, weather
from ..verifier import verify

log = logging.getLogger(__name__)
FAIR_FINALISTS = 1  # best drafts re-planned with real subway routes. More cost more and scored the same in evals
SUMMARY_NOTE = "Summary simplified"
STOP_NOTES = ("Couldn't fit these saved places", "Ticket price not found for", "Price not available", SUMMARY_NOTE)
PRICE_CHECK_ROUNDS = 3  # a new price can swap in a new stop, which then needs checking too


def pick_day_neighborhoods(ranked: list[Neighborhood], tally: dict[str, Counter], days: int) -> list[Neighborhood]:
    """Liked neighborhoods first (by votes), then the best-ranked ones. 'Liked' means the
    group leans yes: more likes + saves than dislikes, so one fan can't outvote three."""

    def votes(n: Neighborhood) -> tuple[int, int]:
        t = tally.get(n.id) or Counter()
        return t["like"] + t["save"], t["dislike"]

    liked = sorted(
        (n for n in ranked if votes(n)[0] > votes(n)[1]),
        key=lambda n: (vote_score(tally.get(n.id)), n.score),
        reverse=True,
    )
    picked = liked[:days]
    for n in ranked:
        if len(picked) >= days:
            break
        yes, no = votes(n)
        if n not in picked and no <= yes:
            picked.append(n)
    return picked or ranked[:1]


async def narrate(itin: Itinerary, facts: list[Fact]) -> tuple[str, str, list[str]]:
    stops = [
        {"day": i + 1, "area": d.neighborhood, "stops": [s.candidate.name for s in d.stops]}
        for i, d in enumerate(itin.days)
    ]
    fact_lines = [{"key": f.key, "value": f.value} for f in facts]
    total = itin.total_cost_per_person_usd
    if any(
        not s.candidate.price_known for d in itin.days for s in d.stops
    ):  # not the real total: don't let the AI quote it
        total, fact_lines = None, [f for f in fact_lines if f["key"] != "trip.total_usd"]
    payload = json.dumps({"days": stops, "total_usd": total, "FACTS": fact_lines}, default=str)
    warnings: list[str] = []
    for attempt in range(2):
        out = await llm.json_chat(prompts.NARRATE_SYSTEM, payload)
        result = verify(out.get("narrative", ""), facts)
        if result.ok:
            return out.get("title", "Your NYC plan"), out["narrative"], warnings
        log.warning("verifier rejected narrative (attempt %d): %s", attempt, result.ungrounded_numbers)
        payload += f"\nYour last draft used ungrounded numbers {result.ungrounded_numbers}. Remove them."
    warnings.append(f"{SUMMARY_NOTE}: the AI draft contained numbers we couldn't verify.")
    areas = ", ".join(dict.fromkeys(d.neighborhood for d in itin.days))
    return "Your NYC plan", f"A plan around {areas}, built from live maps, transit and event data.", warnings


def plan_facts(days: list[DayPlan], total: float) -> list[Fact]:
    facts: list[Fact] = []
    for d in days:
        for s in d.stops:
            facts += s.candidate.facts + (s.leg_in.facts if s.leg_in else [])
        if d.leg_home:
            facts += d.leg_home.facts
    return [*facts, Fact(key="trip.total_usd", value=total, source="TravelTogether budget calculation")]


def stop_notes(stops: list[Candidate], saved: list[Candidate]) -> list[str]:
    """Notes about the stops in the plan. Each starts with one of STOP_NOTES, so a swap can redo them."""
    notes = []
    planned = {c.id for c in stops}
    missed = [c.name for c in saved if c.id not in planned]
    if missed:
        notes.append(
            "Couldn't fit these saved places (closed at the time, too far for your travel limit, over budget, "
            "or no free slot of that kind): " + ", ".join(missed[:4]) + "."
        )
    assumed = [c for c in stops if c.price_known and c.price_basis == "typical"]
    if assumed:
        notes.append(
            "Ticket price not found for "
            + ", ".join(f"{c.name} (assumed ${c.cost_per_person_usd:.0f})" for c in assumed[:4])
            + ". We added a typical NYC price to the total, but the actual price may differ."
        )
    unpriced = [c.name for c in stops if not c.price_known]
    if unpriced:
        notes.append(
            "Price not available, not in the total: "
            + ", ".join(unpriced)
            + ". Check before you go: your real total may be higher."
        )
    return notes


async def refresh_after_swap(itin: Itinerary, req: TripRequest, saved: list[Candidate]) -> Itinerary:
    """Redo everything that describes the stops: receipts, notes, who gets what, the summary."""
    members = [m for m in req.members if m.name in itin.member_fit]  # friends who joined later still need a rebuild
    req = req.model_copy(update={"members": members or req.members})
    stops = [s.candidate for d in itin.days for s in d.stops]
    weather_facts = [f for f in itin.facts if f.key.startswith("weather.")]
    itin.facts = plan_facts(itin.days, itin.total_cost_per_person_usd) + weather_facts
    itin.member_fit, itin.matches = member_fit(stops, req), member_matches(stops, req)
    gone = (*STOP_NOTES, *(f"Skipped {c.name}:" for c in stops))
    itin.warnings = [w for w in itin.warnings if not w.startswith(gone)] + stop_notes(stops, saved)
    try:
        itin.title, itin.narrative, more = await narrate(itin, itin.facts)
        itin.warnings += more
    except Exception as e:  # the swap itself worked: don't lose it over the summary
        log.warning("summary after swap failed: %s", e)
        itin.narrative = "Your plan, with your latest swap."
    itin.built_at = datetime.now(UTC)
    return itin


async def build_itinerary(
    req: TripRequest,
    ranked: list[Neighborhood],
    tally: dict[str, Counter],
    saved: list[Candidate],
    taste: Taste | None = None,  # learned from the group's swipes on places
) -> Itinerary:
    hoods = pick_day_neighborhoods(ranked, tally, req.duration_days)
    saved_ids = {c.id for c in saved}

    pool: dict[str, Candidate] = {}
    for h, cuisines in zip(hoods, cuisine_plan(req, len(hoods)), strict=True):
        for c in await discover_places(req, h, tally, saved_ids, cuisines, taste):
            pool.setdefault(c.id, c)
    for c in saved:  # social saves can be anywhere in NYC, and are must-dos
        c.score = score_candidate(c, req, tally, saved_ids, taste)
        c.required = True
        pool[c.id] = c  # replaces a discovered copy of the same place

    fare_info = routes.subway_fare()
    fare = fare_info["usd"] if fare_info else None

    legs: dict[tuple, Leg | None] = {}  # rebuilding the plan shouldn't pay Google for the same ride twice

    async def travel(*trip):
        if trip not in legs:
            legs[trip] = await routes.directions(*trip)
        leg = legs[trip]
        return leg.model_copy(deep=True) if leg else None  # a copy: the scheduler edits fares

    estimate = estimated_travel(hoods, req.start_location, fare)
    favorites = {i for i, t in tally.items() if t["like"] + t["save"] > len(req.members) / 2}  # most of the group
    compared = 1

    async def plan():
        """The normal plan, unless another draft is better for the least happy person."""
        nonlocal compared
        day_hoods = [(h.id, h.name) for h in hoods]
        ordered = sorted(pool.values(), key=lambda c: -c.score)
        picks = preselect(ordered, req, fare or 0)

        async def draft(travel_fn, lens=None, rules=None):
            return await schedule(
                req, day_hoods, ordered, travel_fn, fare, fare_rules=rules, lens=lens, preselected=picks
            )

        def rank(result) -> tuple:
            return plan_rank(result[0], req, favorites)

        best = await draft(travel, rules=fare_info)
        stops = [s.candidate for d in best[0] for s in d.stops]
        meals = sum(c.kind == "food" for c in stops)
        if min(happiness(stops, req)) == 1 and meals >= trip_meals(req):
            return best  # everyone already gets everything they asked for
        drafts = {}
        for lens in (None, *lenses(req)):
            drafted = await draft(estimate, lens)
            drafts.setdefault(frozenset(s.candidate.id for d in drafted[0] for s in d.stops), (rank(drafted), lens))
        compared = max(compared, len(drafts))
        normal = next(iter(drafts.values()))[0]
        better = sorted((d for d in drafts.values() if d[0] > normal), key=lambda d: d[0], reverse=True)
        for _, lens in better[:FAIR_FINALISTS]:
            best = max(best, await draft(travel, lens, fare_info), key=rank)
        return best

    days, costs, notes = await plan()
    checked: set[str] = set()
    for _ in range(PRICE_CHECK_ROUNDS):
        if not await prices.check_planned([s.candidate for d in days for s in d.stops], checked):
            break
        days, costs, notes = await plan()

    selected = [s.candidate for d in days for s in d.stops]
    facts = plan_facts(days, costs.total)

    warnings = plan_notes(req) + list(notes)
    if fare is None and any(s.leg_in and s.leg_in.fare_usd is None for d in days for s in d.stops):
        warnings.append("Subway fare not set: rides aren't in the total yet. Add it to app/data/fares.json.")
    warnings += stop_notes(selected, saved)
    try:
        lat, lng = hoods[0].lat or 40.7128, hoods[0].lng or -74.0060
        end = req.start_date + timedelta(days=req.duration_days - 1)
        forecast = await weather.daily_forecast(lat, lng, req.start_date, end)
        facts += forecast
        rainy = [f.key.split(".")[1] for f in forecast if weather.is_rainy(f)]
        if rainy:
            warnings.append(f"Rain likely on {', '.join(rainy)}. Consider swapping parks for indoor stops.")
    except Exception as e:
        log.warning("weather unavailable: %s", e)

    itin = Itinerary(
        title="Your NYC plan",
        days=days,
        costs=costs,
        total_cost_per_person_usd=costs.total,
        budget_per_person_usd=req.budget_per_person_usd,
        member_fit=member_fit(selected, req),
        matches=member_matches(selected, req),
        plans_compared=compared,
        warnings=warnings,
        facts=facts,
    )
    title, narrative, more = await narrate(itin, facts)
    itin.title, itin.narrative = title, narrative
    itin.warnings += more
    return itin
