"""Fair planner and stop swapping, on the evals' fake NYC."""

import asyncio
from datetime import date

import pytest

pytest.importorskip("httpx")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient  # noqa: E402

from app import store  # noqa: E402
from app.discovery import load_neighborhoods  # noqa: E402
from app.fairness import Lens, happiness, lenses, member_matches, plan_rank  # noqa: E402
from app.itinerary import schedule  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Candidate, DayPlan, ItineraryStop, Leg, Member, TripRequest  # noqa: E402
from evals.world import offline  # noqa: E402

REQ = TripRequest(
    start_location="Columbia University",
    start_date=date(2026, 12, 12),
    members=[
        Member(name="Ana", budget_cap_usd=100, interests=["nature"]),
        Member(name="Ben", budget_cap_usd=100, interests=["museums", "cafes"]),
    ],
)


def stop(id, tags, kind="activity", cost=0.0, score=1.0, **kw):
    return Candidate(
        id=id, name=id, kind=kind, tags=set(tags), cost_per_person_usd=cost, score=score, duration_hours=1, **kw
    )


def days(*stops):
    t = "2026-12-12T12:00"
    return [
        DayPlan(
            date=REQ.start_date, neighborhood="x", stops=[ItineraryStop(candidate=c, start=t, end=t) for c in stops]
        )
    ]


def test_happiness_is_per_person_and_no_picks_means_happy():
    m = member_matches([stop("park", ["nature"]), stop("moma", ["museums"])], REQ)
    assert m["Ben"].got == ["museums"] and m["Ben"].missed == ["cafes"]
    assert happiness([stop("park", ["nature"])], REQ) == [0, 1]
    easy = REQ.model_copy(update={"members": [Member(name="Cy", budget_cap_usd=50)]})
    assert happiness([], easy) == [1]
    assert "museums" not in easy.interests  # nobody asked for a museum


def test_least_happy_person_decides_but_meals_and_favorites_are_safe():
    park, zoo, moma = stop("park", ["nature"]), stop("zoo", ["nature"], score=9), stop("moma", ["museums"])
    lunch = stop("lunch", ["food"], "food")
    assert plan_rank(days(park, moma), REQ, set()) > plan_rank(days(park, zoo), REQ, set())
    assert plan_rank(days(park, lunch), REQ, set()) > plan_rank(days(park, moma), REQ, set())
    assert plan_rank(days(park, zoo), REQ, {"zoo"}) > plan_rank(days(park, moma), REQ, {"zoo"})


def test_lens_favors_the_person_left_out_but_not_a_disliked_place():
    ben = Lens(frozenset({"Ben"}))
    assert ben.bonus(stop("moma", ["museums"]), REQ, set()) > ben.bonus(stop("park", ["nature"]), REQ, set())
    assert ben.bonus(stop("moma", ["museums"], score=-1), REQ, set()) == 0
    assert Lens().bonus(stop("moma", ["museums"]), REQ, {"nature"}) > 0  # Ben has nothing yet
    assert len(set(lenses(REQ))) == len(lenses(REQ)) == 8


def test_a_lens_changes_the_draft():
    async def travel(a, b, depart, from_name, to_name, key):
        return Leg(from_name=from_name, to_name=to_name, duration_min=10, fare_usd=0)

    solo = REQ.model_copy(
        update={"members": [Member(name="Ben", budget_cap_usd=30, interests=["museums", "shopping"])]}
    )
    pool = [
        stop("tour", ["shopping"], cost=28, score=5),
        stop("museum", ["museums"], cost=15, score=1),
        stop("shop", ["shopping"], cost=15, score=1),
    ]
    plain = asyncio.run(schedule(solo, [("x", "X")], pool, travel, 0))[0]
    saving = asyncio.run(schedule(solo, [("x", "X")], pool, travel, 0, lens=Lens(thrifty=True)))[0]
    assert plan_rank(plain, solo, set()) <= plan_rank(saving, solo, set())


# ---- swap ------------------------------------------------------------------- #
TRIP = {
    "start_location": "Columbia University",
    "start_date": "2026-12-12",
    "duration_days": 2,
    "members": [
        {"name": "Ana", "budget_cap_usd": 150, "interests": ["food", "nature", "shopping"]},
        {"name": "Ben", "budget_cap_usd": 150, "interests": ["museums"]},
    ],
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(store, "_store", store.MemoryStore())
    with offline({"request": TRIP}, {n.id: n.name for n in load_neighborhoods()}):
        yield TestClient(app)


def _plan(client):
    trip_id = client.post("/trips", json=TRIP).json()["trip_id"]
    return trip_id, client.post(f"/trips/{trip_id}/itinerary").json()


def _ids(plan):
    return [s["candidate"]["id"] for d in plan["days"] for s in d["stops"]]


def test_every_swap_offered_works_and_changes_only_that_stop(client):
    trip_id, plan = _plan(client)
    tried = 0
    for old in _ids(plan):
        options = client.get(f"/trips/{trip_id}/swap", params={"stop": old}).json()
        assert len(options) <= 3
        if not options:
            continue
        tried += 1
        new = options[0]["candidate"]
        body = {"stop_id": old, "new_id": new["id"], "built_at": plan["built_at"]}
        before, plan = plan, client.post(f"/trips/{trip_id}/swap", json=body).json()
        assert _ids(plan) == [new["id"] if i == old else i for i in _ids(before)]
        assert plan["total_cost_per_person_usd"] == options[0]["total_cost_per_person_usd"] <= 150
        assert client.get(f"/trips/{trip_id}").json()["itinerary"] == plan  # friends get it
        for d in plan["days"]:
            for a, b in zip(d["stops"], d["stops"][1:], strict=False):
                assert a["end"] <= b["start"]
    assert tried >= 4


def test_meals_are_swapped_for_meals(client):
    trip_id, plan = _plan(client)
    meal = next(s["candidate"]["id"] for d in plan["days"] for s in d["stops"] if s["candidate"]["kind"] == "food")
    options = client.get(f"/trips/{trip_id}/swap", params={"stop": meal}).json()
    assert options and all(o["candidate"]["kind"] == "food" for o in options)


def test_swap_wont_overwrite_a_friends_change(client):
    trip_id, plan = _plan(client)
    old, new = next(
        (i, o[0]["candidate"]["id"])
        for i in _ids(plan)
        if (o := client.get(f"/trips/{trip_id}/swap", params={"stop": i}).json())
    )
    client.post(f"/trips/{trip_id}/itinerary")  # a friend rebuilds
    r = client.post(f"/trips/{trip_id}/swap", json={"stop_id": old, "new_id": new, "built_at": plan["built_at"]})
    assert r.status_code == 409
    assert client.get(f"/trips/{trip_id}/swap", params={"stop": "nope"}).status_code == 404
