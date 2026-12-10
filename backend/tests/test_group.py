"""Group trips through the API: friends' votes stay separate and everyone gets the plan."""

import re

import pytest

pytest.importorskip("httpx")
pytest.importorskip("multipart")

from fastapi.testclient import TestClient  # noqa: E402

from app import store  # noqa: E402
from app.discovery import load_neighborhoods  # noqa: E402
from app.main import app  # noqa: E402
from app.tools import places  # noqa: E402
from evals.world import offline  # noqa: E402

TRIP = {
    "start_location": "Columbia University",
    "start_date": "2026-12-12",
    "members": [{"name": "Ana", "budget_cap_usd": 100, "interests": ["food", "museums"]}],
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(store, "_store", store.MemoryStore())
    with offline({"request": TRIP}, {n.id: n.name for n in load_neighborhoods()}):
        yield TestClient(app)


def _swipe(client, trip_id, member, action, item="harlem", kind="destination"):
    body = {"member": member, "item_id": item, "kind": kind, "action": action, "name": item}
    assert client.post(f"/trips/{trip_id}/swipes", json=body).status_code == 200


def _deck(client, trip_id, member, kind, **params):
    return client.get(f"/trips/{trip_id}/deck", params={"member": member, "kind": kind, **params}).json()


def test_friends_vote_on_the_same_card(client):
    trip_id = client.post("/trips", json=TRIP).json()["trip_id"]
    client.post(f"/trips/{trip_id}/members", json={"name": "Ben", "budget_cap_usd": 60})
    card = _deck(client, trip_id, "Ana", "destination")["cards"][0]["id"]

    _swipe(client, trip_id, "Ana", "like", card)
    assert card not in [c["id"] for c in _deck(client, trip_id, "Ana", "destination")["cards"]]
    assert card in [c["id"] for c in _deck(client, trip_id, "Ben", "destination")["cards"]]

    _swipe(client, trip_id, "Ben", "dislike", card)
    votes = client.get(f"/trips/{trip_id}").json()["votes"]
    assert votes[card] == {"like": 1, "dislike": 1, "name": card}


def test_decks_are_short_and_varied(client):
    trip_id = client.post("/trips", json=TRIP).json()["trip_id"]
    hoods = _deck(client, trip_id, "Ana", "destination")
    assert len(hoods["cards"]) == 5 and hoods["more"]
    places = _deck(client, trip_id, "Ana", "place", hood="harlem")
    assert len(places["cards"]) <= 8
    assert {"food", "activity"} <= {c["kind"] for c in places["cards"]}


def test_new_friends_interests_get_cards(client):
    trip_id = client.post("/trips", json=TRIP).json()["trip_id"]
    before = {c["id"] for c in client.get(f"/trips/{trip_id}/places", params={"hood": "harlem"}).json()}
    client.post(
        f"/trips/{trip_id}/members",
        json={"name": "Ben", "budget_cap_usd": 60, "interests": ["cafes"], "cuisines": ["thai"]},
    )
    after = client.get(f"/trips/{trip_id}/places", params={"hood": "harlem"}).json()
    assert any(c["kind"] == "cafe" for c in after)
    assert before <= {c["id"] for c in after}  # cards Ana is swiping on don't vanish


def test_same_name_is_refused_and_keeps_the_first_person(client):
    trip_id = client.post("/trips", json=TRIP).json()["trip_id"]
    r = client.post(f"/trips/{trip_id}/members", json={"name": "  ana ", "budget_cap_usd": 20})
    assert r.status_code == 409 and "already on this trip" in r.json()["detail"]
    members = client.get(f"/trips/{trip_id}").json()["request"]["members"]
    assert [(m["name"], m["budget_cap_usd"]) for m in members] == [("Ana", 100)]


def test_photo_only_for_this_trips_cards(client, monkeypatch):
    async def uri(name):
        return f"https://img.example/{name}"

    monkeypatch.setattr("app.tools.places.photo_uri", uri)
    trip_id = client.post("/trips", json=TRIP).json()["trip_id"]
    client.get(f"/trips/{trip_id}/destinations")
    store._store._trips[trip_id]["destinations"][0].update(id="with-photo", photo_name="places/x/photos/y")
    ok = client.get(f"/trips/{trip_id}/photo", params={"item": "with-photo"}, follow_redirects=False)
    assert ok.headers["location"] == "https://img.example/places/x/photos/y"
    assert client.get(f"/trips/{trip_id}/photo", params={"item": "places/other/photos/z"}).status_code == 404


def test_friends_get_the_latest_plan(client):
    trip_id = client.post("/trips", json=TRIP).json()["trip_id"]
    first = client.post(f"/trips/{trip_id}/itinerary").json()
    assert client.get(f"/trips/{trip_id}").json()["itinerary"]["built_at"] == first["built_at"]

    client.post(f"/trips/{trip_id}/members", json={"name": "Ben", "budget_cap_usd": 60})
    second = client.post(f"/trips/{trip_id}/itinerary").json()
    assert second["built_at"] > first["built_at"]
    assert set(second["member_fit"]) == {"Ana", "Ben"}
    assert second["total_cost_per_person_usd"] <= 60


@pytest.mark.parametrize("budget, levels", [(100, {1, 2}), (500, {2})])
def test_tight_budgets_also_search_cheap_restaurants(client, monkeypatch, budget, levels):
    searched = set()
    real = places.search

    async def spy(query, *args, max_price_level=None, **kw):
        if query.startswith("restaurants in"):
            searched.add(max_price_level)
        return await real(query, *args, max_price_level=max_price_level, **kw)

    monkeypatch.setattr(places, "search", spy)
    trip = {**TRIP, "members": [{"name": "Ana", "budget_cap_usd": budget, "interests": ["food"]}]}
    trip_id = client.post("/trips", json=trip).json()["trip_id"]
    _deck(client, trip_id, "Ana", "place", neighborhood="harlem")
    client.post(f"/trips/{trip_id}/itinerary", json={})
    assert searched == levels


def test_page_links_to_fingerprinted_files(client):
    """Old saved copies of the script can't be paired with a new page."""
    for path in ("/", "/join/abc"):
        html = client.get(path).text
        for name in ("app.js", "styles.css"):
            link = re.search(rf"/static/{re.escape(name)}\?v=[0-9a-f]{{8}}", html)
            assert link and client.get(link.group()).status_code == 200


def test_friends_submit_when_done(client):
    trip_id = client.post("/trips", json=TRIP).json()["trip_id"]
    client.post(f"/trips/{trip_id}/members", json={"name": "Ben", "budget_cap_usd": 60})
    assert client.get(f"/trips/{trip_id}").json()["submitted"] == []
    assert client.post(f"/trips/{trip_id}/submit", json={"member": "ben"}).json() == {"submitted": ["Ben"]}
    assert client.post(f"/trips/{trip_id}/submit", json={"member": "Ben"}).json() == {
        "submitted": ["Ben"]
    }  # twice: once
    assert client.get(f"/trips/{trip_id}").json()["submitted"] == ["Ben"]
    assert client.post(f"/trips/{trip_id}/submit", json={"member": "Zoe"}).status_code == 404
