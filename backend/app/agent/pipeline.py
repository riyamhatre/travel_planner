"""Itinerary pipeline:

  pick days' neighborhoods (votes, then ranking)
  -> gather places + events in them (+ the group's social saves)
  -> score with interests, cuisines, vetoes and votes
  -> schedule day by day with real subway/bus legs, hours, budget, travel limit
  -> LLM writes a short summary using ONLY numbers from the receipts
  -> verifier rejects any ungrounded number (one retry, then a plain summary)
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import timedelta

from .. import llm, prompts
from ..discovery import discover_places
from ..itinerary import cuisine_plan, schedule
from ..models import Candidate, Fact, Itinerary, Neighborhood, TripRequest
from ..scoring import member_fit, score_candidate, vote_score
from ..tools import routes, weather
from ..verifier import verify

log = logging.getLogger(__name__)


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
        {"day": i + 1, "area": d.neighborhood, "stops": [s.candidate.name for s in d.stops]} for i, d in enumerate(itin.days)
    ]
    fact_lines = [{"key": f.key, "value": f.value} for f in facts]
    payload = json.dumps({"days": stops, "total_usd": itin.total_cost_per_person_usd, "FACTS": fact_lines}, default=str)
    warnings: list[str] = []
    for attempt in range(2):
        out = await llm.json_chat(prompts.NARRATE_SYSTEM, payload)
        result = verify(out.get("narrative", ""), facts)
        if result.ok:
            return out.get("title", "Your NYC plan"), out["narrative"], warnings
        log.warning("verifier rejected narrative (attempt %d): %s", attempt, result.ungrounded_numbers)
        payload += f"\nYour last draft used ungrounded numbers {result.ungrounded_numbers}. Remove them."
    warnings.append("Summary simplified: the AI draft contained numbers we couldn't verify.")
    areas = ", ".join(dict.fromkeys(d.neighborhood for d in itin.days))
    return "Your NYC plan", f"A plan around {areas}, built from live maps, transit and event data.", warnings


async def build_itinerary(
    req: TripRequest,
    ranked: list[Neighborhood],
    tally: dict[str, Counter],
    saved: list[Candidate],
) -> Itinerary:
    hoods = pick_day_neighborhoods(ranked, tally, req.duration_days)
    saved_ids = {c.id for c in saved}

    pool: dict[str, Candidate] = {}
    for h, cuisines in zip(hoods, cuisine_plan(req, len(hoods)), strict=True):
        for c in await discover_places(req, h, tally, saved_ids, cuisines):
            pool.setdefault(c.id, c)
    for c in saved:  # social saves can be anywhere in NYC, and are must-dos
        c.score = score_candidate(c, req, tally, saved_ids)
        c.required = True
        pool[c.id] = c  # replaces a discovered copy of the same place

    fare_info = routes.subway_fare()
    fare = fare_info["usd"] if fare_info else None

    async def travel(origin, dest, depart, from_name, to_name, key):
        return await routes.directions(origin, dest, depart, from_name, to_name, key)

    days, costs, notes = await schedule(
        req, [(h.id, h.name) for h in hoods], sorted(pool.values(), key=lambda c: -c.score), travel, fare,
        fare_rules=fare_info,
    )

    selected = [s.candidate for d in days for s in d.stops]
    facts: list[Fact] = []
    for d in days:
        for s in d.stops:
            facts += s.candidate.facts + (s.leg_in.facts if s.leg_in else [])
        if d.leg_home:
            facts += d.leg_home.facts
    facts.append(Fact(key="trip.total_usd", value=costs.total, source="TravelTogether budget calculation"))

    warnings = list(notes)
    if fare is None and any(s.leg_in and s.leg_in.fare_usd is None for d in days for s in d.stops):
        warnings.append("Subway fare not set: rides aren't in the total yet. Add it to app/data/fares.json.")
    stops = [s.candidate for d in days for s in d.stops]
    planned = {c.id for c in stops}
    missed = [c.name for c in saved if c.id not in planned]
    if missed:
        warnings.append(
            "Couldn't fit these saved places (closed at the time, too far for your travel limit, over budget, "
            "or no free slot of that kind): " + ", ".join(missed[:4]) + "."
        )
    assumed = [c for c in stops if c.price_known and c.price_basis == "typical"]
    if assumed:
        warnings.append(
            "Ticket price not found for "
            + ", ".join(f"{c.name} (assumed ${c.cost_per_person_usd:.0f})" for c in assumed[:4])
            + ". We added a typical NYC admission to the total, but the actual price may differ."
        )
    unpriced = [c.name for c in stops if not c.price_known]
    if unpriced:
        warnings.append("Price not available, not in the total: " + ", ".join(unpriced[:4]) + ".")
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
        warnings=warnings,
        facts=facts,
    )
    title, narrative, more = await narrate(itin, facts)
    itin.title, itin.narrative = title, narrative
    itin.warnings += more
    return itin
