"""End-to-end pipeline test with every external API faked."""

import asyncio
from datetime import date

import pytest

pytest.importorskip("httpx")
pytest.importorskip("pydantic_settings")
pytest.importorskip("openai")

from app.agent import pipeline  # noqa: E402
from app.models import Candidate, Interest, Leg, Member, Neighborhood, Step, Swipe, TripRequest  # noqa: E402
from app.scoring import vote_tally  # noqa: E402

REQ = TripRequest(
    start_location="Columbia University, New York, NY",
    start_date=date(2026, 12, 5),
    duration_days=2,
    max_travel_min=45,
    members=[
        Member(name="Riya", budget_cap_usd=90, interests=[Interest.museums, Interest.food]),
        Member(name="Sam", budget_cap_usd=70, interests=[Interest.nature], veto="no nightlife"),
    ],
)
HOODS = [
    Neighborhood(
        id="dumbo",
        name="DUMBO",
        borough="Brooklyn",
        tags=["nature"],
        blurb="",
        lat=40.70,
        lng=-73.99,
        travel_min=38,
        score=2,
    ),
    Neighborhood(
        id="astoria",
        name="Astoria",
        borough="Queens",
        tags=["food"],
        blurb="",
        lat=40.77,
        lng=-73.92,
        travel_min=41,
        score=1,
    ),
    Neighborhood(
        id="harlem",
        name="Harlem",
        borough="Manhattan",
        tags=["food"],
        blurb="",
        lat=40.81,
        lng=-73.95,
        travel_min=12,
        score=3,
    ),
]


def place(id, kind, hood, cost, tags):
    return Candidate(
        id=id,
        name=id,
        kind=kind,
        neighborhood_id=hood,
        cost_per_person_usd=cost,
        tags=set(tags),
        lat=40.75,
        lng=-73.95,
        duration_hours=1.25,
    )


@pytest.fixture
def fakes(monkeypatch):
    async def discover(req, hood, tally, saved_ids, cuisines=None, taste=None):
        return [
            place(f"{hood.id}-museum", "activity", hood.id, 20, ["museums"]),
            place(f"{hood.id}-park", "activity", hood.id, 0, ["nature"]),
            place(f"{hood.id}-lunch", "food", hood.id, 15, ["food"]),
            place(f"{hood.id}-dinner", "food", hood.id, 25, ["food"]),
            place(f"{hood.id}-bar", "nightlife", hood.id, 12, ["nightlife"]),
        ]

    async def directions(origin, dest, depart, from_name, to_name, key):
        return Leg(
            from_name=from_name, to_name=to_name, duration_min=20, fare_usd=3.0, steps=[Step(mode="SUBWAY", minutes=20)]
        )

    async def forecast(*a, **k):
        return []

    async def chat(system, payload):
        return {"title": "Two days out", "narrative": "Museums, parks and good food across two neighborhoods."}

    monkeypatch.setattr(pipeline, "discover_places", discover)
    monkeypatch.setattr(pipeline.routes, "directions", directions)
    monkeypatch.setattr(pipeline.routes, "subway_fare", lambda: {"usd": 3.0, "agency": "MTA", "url": None})
    monkeypatch.setattr(pipeline.weather, "daily_forecast", forecast)
    monkeypatch.setattr(pipeline.llm, "json_chat", chat)


def test_liked_neighborhoods_are_used_first():
    tally = vote_tally(
        [
            Swipe(member="Sam", item_id="dumbo", kind="destination", action="like"),
            Swipe(member="Riya", item_id="astoria", kind="destination", action="save"),
        ]
    )
    picked = pipeline.pick_day_neighborhoods(HOODS, tally, 2)
    assert [h.id for h in picked] == ["dumbo", "astoria"]


def test_build_itinerary_end_to_end(fakes):
    tally = vote_tally([Swipe(member="Sam", item_id="dumbo", kind="destination", action="like")])
    itin = asyncio.run(pipeline.build_itinerary(REQ, HOODS, tally, saved=[]))
    assert len(itin.days) == 2
    assert itin.days[0].neighborhood == "DUMBO"
    assert itin.total_cost_per_person_usd <= REQ.budget_per_person_usd == 70
    names = [s.candidate.name for d in itin.days for s in d.stops]
    assert not any(n.endswith("-bar") for n in names)  # Sam vetoed nightlife
    assert itin.narrative and itin.member_fit.keys() == {"Riya", "Sam"}


def test_one_fan_cant_outvote_the_group():
    votes = [Swipe(member="Riya", item_id="astoria", kind="destination", action="like")]
    votes += [Swipe(member=m, item_id="astoria", kind="destination", action="dislike") for m in ("Sam", "Kai", "Lee")]
    picked = pipeline.pick_day_neighborhoods(HOODS, vote_tally(votes), 3)
    assert "astoria" not in [h.id for h in picked]
