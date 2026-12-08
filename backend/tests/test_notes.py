"""The organizer's notes for the plan: read once into settings, then followed by the planner."""

import asyncio
from datetime import time
from types import SimpleNamespace

import pytest

from app import notes
from app.itinerary import day_slots, meals_per_day
from app.models import Member, Neighborhood, NoteRules
from app.scoring import score_candidate, score_neighborhood
from tests.test_itinerary import cand, req, run


def read(out: dict, **kw):
    return notes.apply_read(req(notes="x", **kw), out)


# ---- reading ---------------------------------------------------------------- #
def test_times_meals_and_avoids_become_settings():
    r = read({"day_end": "19:00", "brunch": True, "skip": ["dinner"], "avoid": ["bars"], "unhandled": ["a view"]})
    assert (r.day_start, r.day_end) == (time(10, 0), time(19, 0))
    assert r.note_rules.brunch and r.note_rules.skip == ["dinner"] and r.note_rules.avoid == ["bars"]
    assert notes.plan_notes(r) == [
        "Following your notes: ends by 7:00 PM, brunch instead of lunch, no dinner, avoiding bars.",
        'Couldn\'t apply from your notes: "a view".',
    ]


def test_bad_or_too_short_times_are_reported_not_applied():
    r = read({"day_start": "15:00", "day_end": "16:00"})
    assert (r.day_start, r.day_end) == (time(10, 0), time(21, 0))
    assert "a day shorter than 3 hours" in r.note_rules.unhandled
    r = read({"day_end": "25:99", "skip": ["dessert", "DINNER"]})
    assert r.day_end == time(21, 0) and r.note_rules.skip == ["dinner"]


def test_skipping_what_the_day_already_leaves_out_isnt_reported():
    r = read({"day_end": "16:00", "skip": ["evening", "dinner", "afternoon"]})
    assert r.note_rules.skip == ["afternoon"]
    assert notes.plan_notes(r) == ["Following your notes: ends by 4:00 PM, no afternoon."]


def test_brunch_doesnt_also_skip_itself():
    r = read({"brunch": True, "skip": ["lunch", "morning"]})
    assert r.note_rules.skip == []
    assert [(s[0], s[2]) for s in day_slots(r)][:3] == [
        ("brunch", time(11, 0)),
        ("afternoon", time(12, 45)),
        ("break", time(15, 0)),
    ]


def test_no_notes_no_rules(monkeypatch):
    r = asyncio.run(notes.read_notes(req(notes="  ", note_rules=NoteRules(skip=["dinner"]))))
    assert r.notes is None and r.note_rules is None  # clients can't send their own rules


def test_unreadable_notes_plan_the_usual_day(monkeypatch):
    monkeypatch.setattr(notes, "get_settings", lambda: SimpleNamespace(openai_api_key="k"))

    async def broken(*a, **k):
        raise RuntimeError("AI down")

    monkeypatch.setattr(notes.llm, "json_chat", broken)
    r = asyncio.run(notes.read_notes(req(notes="done by 4pm")))
    assert r.day_end == time(21, 0) and r.note_rules.unread
    assert notes.plan_notes(r) == ["Couldn't read your notes for the plan, so this is the usual day."]


# ---- planning ----------------------------------------------------------------- #
def test_skipping_dinner_and_finishing_early():
    r = read({"day_end": "16:00", "skip": ["dinner"]})
    assert meals_per_day(r) == 1
    pool = [cand(f"m{i}", "activity", cost=5, minutes_away=5) for i in range(6)]
    pool += [cand(f"f{i}", "food", cost=10, minutes_away=5, cuisine=f"c{i}") for i in range(4)]
    days, _, _ = run(r, pool)
    stops = days[0].stops
    assert sum(s.candidate.kind == "food" for s in stops) == 1
    assert all(s.end.time() <= time(16, 0) for s in stops)


def test_brunch_replaces_morning_and_lunch():
    r = read({"brunch": True})
    pool = [cand(f"m{i}", "activity", cost=5, minutes_away=5) for i in range(6)]
    pool += [cand(f"f{i}", "food", cost=10, minutes_away=5, cuisine=f"c{i}") for i in range(4)]
    days, _, _ = run(r, pool)
    first = days[0].stops[0]
    assert first.candidate.kind == "food" and first.start.time() == time(11, 0)


def test_avoid_works_like_a_veto():
    r = read({"avoid": ["museums", "Williamsburg"]})
    assert score_candidate(cand("moma", "activity"), r, {}, set()) == -100
    hood = Neighborhood(id="wb", name="Williamsburg", borough="Brooklyn", tags=[], blurb="")
    assert score_neighborhood(hood, r, {}) == -100


def test_friends_vetoes_still_count_alongside_notes():
    r = read(
        {"avoid": ["bars"]},
        members=[Member(name="A", budget_cap_usd=50), Member(name="B", budget_cap_usd=50, veto="no museums")],
    )
    assert score_candidate(cand("moma", "activity"), r, {}, set()) == -100


# ---- through the API ------------------------------------------------------------ #
@pytest.fixture
def client(monkeypatch):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from app import store
    from app.main import app

    monkeypatch.setattr(store, "_store", store.MemoryStore())
    monkeypatch.setattr(notes, "get_settings", lambda: SimpleNamespace(openai_api_key="k"))
    calls = []

    async def fake_ai(system, text):
        calls.append(text)
        return {"day_end": "16:00", "brunch": True}

    monkeypatch.setattr(notes.llm, "json_chat", fake_ai)
    return TestClient(app), calls


def test_notes_are_read_once_when_the_trip_is_created(client):
    c, calls = client
    trip = {
        "start_location": "Columbia University",
        "start_date": "2026-12-12",
        "members": [{"name": "Ana", "budget_cap_usd": 100}],
        "notes": "brunch, done by 4pm",
    }
    trip_id = c.post("/trips", json=trip).json()["trip_id"]
    c.post(f"/trips/{trip_id}/members", json={"name": "Bo", "budget_cap_usd": 60, "veto": "no bars"})
    r = c.get(f"/trips/{trip_id}").json()["request"]
    assert calls == ["brunch, done by 4pm"]
    assert r["day_end"] == "16:00:00" and r["note_rules"]["brunch"] is True
    assert [m["veto"] for m in r["members"]] == [None, "no bars"]


def test_brunch_day_ending_at_4pm_still_has_an_afternoon():
    """Found live: brunch then nothing, because the afternoon slot (14:15) can't fit a
    2-hour museum before 4pm. Brunch days move the afternoon up."""
    r = read({"brunch": True, "day_end": "16:00"})
    pool = [cand(f"m{i}", "activity", cost=5, minutes_away=15, hours=2.0) for i in range(4)]
    pool += [cand(f"f{i}", "food", cost=10, minutes_away=15, hours=1.25, cuisine=f"c{i}") for i in range(3)]
    days, _, _ = run(r, pool)
    kinds = [s.candidate.kind for s in days[0].stops]
    assert kinds[:2] == ["food", "activity"], kinds
    assert all(s.end.time() <= time(16, 0) for s in days[0].stops)
