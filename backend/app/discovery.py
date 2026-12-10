"""Destination and place discovery.

1. rank_neighborhoods: curated NYC neighborhoods, each resolved on Google Maps,
   with real subway/bus travel time from the trip's start location. Anything
   over the group's max travel time is filtered out.
2. discover_places: restaurants, cafes, parks, museums, bars and live events in
   a neighborhood, filtered by the group's interests, cuisines and price level.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from .itinerary import day_window
from .models import Candidate, Fact, Neighborhood, SubwayLine, TripRequest
from .scoring import score_candidate, score_neighborhood
from .taste import Taste
from .tools import events, places, prices, routes

log = logging.getLogger(__name__)
DATA = Path(__file__).parent / "data" / "neighborhoods.json"

# interest -> (search text, candidate kind, typical visit length in hours, apply price filter?)
INTEREST_QUERIES: dict[str, tuple[str, str, float, bool]] = {
    "cafes": ("cafes", "cafe", 0.75, True),
    "nature": ("parks and gardens", "activity", 1.5, False),
    "museums": ("museums", "activity", 2.0, False),
    "shopping": ("shops and markets", "activity", 1.25, False),
    "entertainment": ("things to do", "activity", 2.0, False),
    "nightlife": ("bars", "nightlife", 1.5, True),
}
MEAL_HOURS = 1.25
TIGHT_DAILY_BUDGET_USD = 150  # per person: below this, also look for the cheapest restaurants


def load_neighborhoods() -> list[Neighborhood]:
    raw = json.loads(DATA.read_text())["neighborhoods"]
    return [Neighborhood(**n) for n in raw]


async def _locate(n: Neighborhood) -> Neighborhood:
    res = await places.search(f"{n.name}, {n.borough}, New York, NY", limit=1)
    if res:
        loc = res[0].get("location", {})
        n.lat, n.lng = loc.get("latitude"), loc.get("longitude")
        n.photo_name, n.photo_credit = places.photo_of(res[0])
    return n


async def _travel(n: Neighborhood, req: TripRequest) -> Neighborhood:
    if n.lat is None:
        return n
    depart = datetime.combine(req.start_date, day_window(req, 0)[0])
    leg = await routes.directions(req.start_location, (n.lat, n.lng), depart, "Start", n.name, f"hood.{n.id}")
    if leg:
        n.travel_min = leg.duration_min
        seen: dict[str, SubwayLine] = {}
        for s in leg.steps:
            if s.line and s.line.name not in seen:
                seen[s.line.name] = s.line
        n.lines = list(seen.values())
        n.facts = [
            Fact(key=f"hood.{n.id}.travel_min", value=leg.duration_min, source="Google Routes (subway/bus/walk)"),
            *leg.facts[1:],
        ]
    return n


async def rank_neighborhoods(req: TripRequest, tally: dict[str, Counter]) -> list[Neighborhood]:
    hoods = load_neighborhoods()
    sem = asyncio.Semaphore(6)

    async def prep(n: Neighborhood) -> Neighborhood:
        async with sem:
            try:
                return await _travel(await _locate(n), req)
            except Exception as e:  # one bad lookup shouldn't sink the list
                log.warning("neighborhood %s failed: %s", n.id, e)
                return n

    hoods = await asyncio.gather(*(prep(n) for n in hoods))
    reachable = [n for n in hoods if n.travel_min is not None and n.travel_min <= req.max_travel_min]
    for n in reachable:
        n.score = score_neighborhood(n, req, tally)
    return sorted((n for n in reachable if n.score > -50), key=lambda n: n.score, reverse=True)


async def discover_places(
    req: TripRequest,
    hood: Neighborhood,
    tally: dict[str, Counter],
    saved_ids: set[str],
    cuisines: list[str] | None = None,  # which cuisines to search here (default: first 3 picks)
    taste: Taste | None = None,
) -> list[Candidate]:
    if hood.lat is None:
        hood = await _locate(hood)
    where = f"in {hood.name}, {hood.borough}, New York"
    jobs: list[tuple[str, str, set[str], float, int | None, str | None]] = []

    # Meals are always needed; cuisine picks shape the search
    picks = req.cuisines[:3] if cuisines is None else cuisines
    for cuisine in picks or ["restaurants"]:
        q = "restaurants" if cuisine == "restaurants" else f"{cuisine} restaurants"
        # Google's top 10 can all be pricey (Midtown: $50-90 each), so a tight budget also
        # searches the cheapest level, or there is no lunch the group could afford
        tight = req.budget_per_person_usd / req.duration_days < TIGHT_DAILY_BUDGET_USD
        for level in sorted({req.max_price_level, 1} if tight else {req.max_price_level}, reverse=True):
            jobs.append(
                (f"{q} {where}", "food", {"food"}, MEAL_HOURS, level, None if cuisine == "restaurants" else cuisine)
            )
    for interest in sorted(req.interests):  # sorted: same trip -> same plan, on every server
        if interest in INTEREST_QUERIES:
            text, kind, hours, price_filter = INTEREST_QUERIES[interest]
            jobs.append(
                (f"{text} {where}", kind, {interest}, hours, req.max_price_level if price_filter else None, None)
            )

    async def run(job):
        text, kind, tags, hours, price_level, cuisine = job
        found = await places.search(text, hood.lat, hood.lng, radius_m=1500, max_price_level=price_level)
        out = [places.to_candidate(p, kind, set(tags), hood.id, hours) for p in found if places.worth_a_stop(p, kind)]
        for c in out:  # Google gave no cuisine type: trust the search that found it
            if kind == "food" and not c.cuisine and cuisine:
                c.cuisine = cuisine
        return out

    results = await asyncio.gather(*(run(j) for j in jobs), return_exceptions=True)
    merged: dict[str, Candidate] = {}
    for r in results:
        if isinstance(r, Exception):
            log.warning("place search failed: %s", r)
            continue
        for c in r:
            if not places.in_nyc(c.lat, c.lng, c.address):
                continue
            if c.id in merged:
                merged[c.id].tags |= c.tags
            else:
                merged[c.id] = c

    # Live events in the area during the trip
    if "entertainment" in req.interests or "nightlife" in req.interests:
        end = req.start_date + timedelta(days=req.duration_days - 1)
        try:
            for e in await events.events_search(f"{hood.name}, {hood.borough}", req.start_date, end):
                if (c := events.to_candidate(e, hood.id)) and c.id not in merged:
                    merged[c.id] = c
        except Exception as e:
            log.warning("events unavailable: %s", e)

    out = list(merged.values())
    for c in out:
        c.score = score_candidate(c, req, tally, saved_ids, taste)
    # Google has no price for many museums/attractions: look up the top few on the web
    await prices.fill_missing_prices(out)
    return sorted((c for c in out if c.score > -50), key=lambda c: c.score, reverse=True)
