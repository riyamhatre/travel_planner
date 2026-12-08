"""The organizer's notes for the plan: read once into per-day settings, then followed by the planner."""

import asyncio
import json
from datetime import time
from types import SimpleNamespace

import pytest

from app import notes
from app.itinerary import day_slots, day_window, meals_per_day, trip_meals
from app.models import Member, Neighborhood, NoteRules
from app.scoring import score_candidate, score_neighborhood
from tests.test_itinerary import cand, req, run

ALL_PARTS = "morning lunch afternoon break dinner evening"  # notes that mention every part of the day


def read(day: dict | None = None, *, days: list[dict] | None = None, avoid=(), unhandled=(), text=ALL_PARTS, **kw):
    """What the AI would answer: one day's settings, or a list for every day."""
    out = {
        "days": days if days is not None else [{"day": 1, **(day or {})}],
        "avoid": list(avoid),
        "unhandled": list(unhandled),
    }
    return notes.apply_read(req(notes=text, **kw), out)


def pool(hours=1.0, minutes_away=5):
    out = [cand(f"m{i}", "activity", cost=5, minutes_away=minutes_away, hours=hours) for i in range(8)]
    return out + [
        cand(f"f{i}", "food", cost=10, minutes_away=minutes_away, hours=1.25, cuisine=f"c{i}") for i in range(6)
    ]


# ---- reading ---------------------------------------------------------------- #
def test_times_meals_and_avoids_become_settings():
    r = read({"day_end": "19:00", "brunch": True, "skip": ["dinner"]}, avoid=["bars"], unhandled=["a view"])
    assert day_window(r, 0) == (time(10, 0), time(19, 0))
    assert (r.day_start, r.day_end) == (time(10, 0), time(21, 0))  # the trip's own hours are untouched
    d = r.note_rules.days[0]
    assert d.brunch and d.skip == ["dinner"] and r.note_rules.avoid == ["bars"]
    assert notes.plan_notes(r) == [
        "Following your notes: ends by 7:00 PM, brunch instead of lunch, no dinner; avoiding bars.",
        'Couldn\'t apply from your notes: "a view".',
    ]


def test_only_the_last_day_ends_early():
    """Found live: "finish before 4pm on the last day" ended every day at 4pm."""
    r = read(days=[{"day": 1}, {"day": 2}, {"day": 3, "day_end": "16:00"}], duration_days=3)
    assert [day_window(r, d)[1] for d in range(3)] == [time(21, 0), time(21, 0), time(16, 0)]
    assert notes.plan_notes(r) == ["Following your notes: the last day (Mon, Dec 7): ends by 4:00 PM."]
    days, _, _ = asyncio.run(_schedule(r))
    assert any(s.end.time() > time(16, 0) for s in days[0].stops)
    assert all(s.end.time() <= time(16, 0) for s in days[2].stops)


def test_every_day_and_some_days():
    same = {"day_end": "18:00"}
    r = read(days=[{"day": 1, **same}, {"day": 2, **same, "brunch": True}], duration_days=2)
    assert notes.plan_notes(r) == [
        "Following your notes: Sat, Dec 5: ends by 6:00 PM; the last day (Sun, Dec 6): ends by 6:00 PM, brunch instead of lunch."
    ]
    r = read(days=[{"day": 1, **same}, {"day": 2, **same}], duration_days=2)
    assert notes.plan_notes(r) == ["Following your notes: every day: ends by 6:00 PM."]


def test_a_part_of_the_day_is_skipped_only_if_the_notes_mention_it():
    """Found with the real AI: "no museums on Sunday" came back as skipping Sunday morning."""
    r = read(days=[{"day": 1}, {"day": 2, "skip": ["morning"]}], text="no museums on Sunday", duration_days=2)
    assert r.note_rules.days == []
    r = read({"skip": ["evening", "dinner"]}, text="no dinner, we're home by night")
    assert r.note_rules.days[0].skip == ["evening", "dinner"]


def test_days_as_an_object_are_read_too():
    """Found with the real AI: it sometimes answers {"days": {"1": {...}, "2": {...}}}."""
    r = notes.apply_read(
        req(notes="x", duration_days=2), {"days": {"1": {"day": 1}, "2": {"day": 2, "day_end": "16:00"}}}
    )
    assert day_window(r, 1)[1] == time(16, 0) and day_window(r, 0)[1] == time(21, 0)


def test_days_the_ai_leaves_out_stay_as_usual():
    r = read(days=[{"day": 2, "skip": ["dinner"]}, {"day": "x"}, "junk"], duration_days=2)
    assert meals_per_day(r, 0) == 2 and meals_per_day(r, 1) == 1 and trip_meals(r) == 3
    assert read(days=[{"day": 1}, {"day": 2}], duration_days=2).note_rules.days == []  # nothing changed


def test_bad_or_too_short_times_are_reported_not_applied():
    r = read({"day_start": "15:00", "day_end": "16:00"})
    assert day_window(r, 0) == (time(10, 0), time(21, 0))
    assert "a day shorter than 3 hours" in r.note_rules.unhandled
    r = read(days=[{"day": 1}, {"day": 2, "day_end": "11:00"}], duration_days=2)
    assert r.note_rules.unhandled == ["the last day (Sun, Dec 6): shorter than 3 hours"]
    r = read({"day_end": "25:99", "skip": ["dessert", "DINNER"]})
    assert day_window(r, 0)[1] == time(21, 0) and r.note_rules.days[0].skip == ["dinner"]


def test_skipping_what_the_day_already_leaves_out_isnt_reported():
    r = read({"day_end": "16:00", "skip": ["evening", "dinner", "afternoon"]})
    assert r.note_rules.days[0].skip == ["afternoon"]
    assert notes.plan_notes(r) == ["Following your notes: ends by 4:00 PM, no afternoon."]


def test_brunch_doesnt_also_skip_itself():
    r = read({"brunch": True, "skip": ["lunch", "morning"]})
    assert r.note_rules.days[0].skip == []
    assert [(s[0], s[2]) for s in day_slots(r, 0)][:3] == [
        ("brunch", time(11, 0)),
        ("afternoon", time(12, 45)),
        ("break", time(15, 0)),
    ]


def test_the_ai_is_told_the_trip_dates():
    assert notes.trip_days(req(duration_days=2)) == [
        {"day": 1, "date": "Sat, Dec 5"},
        {"day": 2, "date": "Sun, Dec 6", "last_day": True},
    ]


def test_no_notes_no_rules():
    r = asyncio.run(notes.read_notes(req(notes="  ", note_rules=NoteRules(avoid=["food"]))))
    assert r.notes is None and r.note_rules is None  # clients can't send their own rules


def test_unreadable_notes_plan_the_usual_day(monkeypatch):
    monkeypatch.setattr(notes, "get_settings", lambda: SimpleNamespace(openai_api_key="k"))

    async def broken(*a, **k):
        raise RuntimeError("AI down")

    monkeypatch.setattr(notes.llm, "json_chat", broken)
    r = asyncio.run(notes.read_notes(req(notes="done by 4pm")))
    assert day_window(r, 0) == (time(10, 0), time(21, 0)) and r.note_rules.unread
    assert notes.plan_notes(r) == ["Couldn't read your notes for the plan, so this is the usual day."]


# ---- planning ----------------------------------------------------------------- #
async def _schedule(r):
    from app.itinerary import schedule
    from tests.test_itinerary import fake_travel

    return await schedule(r, [("dumbo", "DUMBO")], pool(), fake_travel(), 3.0)


def test_skipping_dinner_and_finishing_early():
    r = read({"day_end": "16:00", "skip": ["dinner"]})
    assert meals_per_day(r, 0) == 1
    days, _, _ = run(r, pool())
    stops = days[0].stops
    assert sum(s.candidate.kind == "food" for s in stops) == 1
    assert all(s.end.time() <= time(16, 0) for s in stops)


def test_brunch_replaces_morning_and_lunch():
    days, _, _ = run(read({"brunch": True}), pool())
    first = days[0].stops[0]
    assert first.candidate.kind == "food" and first.start.time() == time(11, 0)


def test_brunch_day_ending_at_4pm_still_has_an_afternoon():
    """Found live: brunch then nothing, because the afternoon slot (14:15) can't fit a
    2-hour museum before 4pm. Brunch days move the afternoon up."""
    days, _, _ = run(read({"brunch": True, "day_end": "16:00"}), pool(hours=2.0, minutes_away=15))
    kinds = [s.candidate.kind for s in days[0].stops]
    assert kinds[:2] == ["food", "activity"], kinds
    assert all(s.end.time() <= time(16, 0) for s in days[0].stops)


def test_avoid_works_like_a_veto():
    r = read(avoid=["museums", "Williamsburg"])
    assert score_candidate(cand("moma", "activity"), r, {}, set()) == -100
    hood = Neighborhood(id="wb", name="Williamsburg", borough="Brooklyn", tags=[], blurb="")
    assert score_neighborhood(hood, r, {}) == -100


def test_friends_vetoes_still_count_alongside_notes():
    r = read(
        avoid=["bars"],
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
        calls.append(json.loads(text))
        return {"days": [{"day": 1}, {"day": 2, "day_end": "16:00", "brunch": True}]}

    monkeypatch.setattr(notes.llm, "json_chat", fake_ai)
    return TestClient(app), calls


def test_notes_are_read_once_when_the_trip_is_created(client):
    c, calls = client
    trip = {
        "start_location": "Columbia University",
        "start_date": "2026-12-12",
        "duration_days": 2,
        "members": [{"name": "Ana", "budget_cap_usd": 100}],
        "notes": "brunch on the last day, done by 4pm",
    }
    trip_id = c.post("/trips", json=trip).json()["trip_id"]
    c.post(f"/trips/{trip_id}/members", json={"name": "Bo", "budget_cap_usd": 60, "veto": "no bars"})
    r = c.get(f"/trips/{trip_id}").json()["request"]
    assert calls == [
        {
            "notes": "brunch on the last day, done by 4pm",
            "trip_days": [{"day": 1, "date": "Sat, Dec 12"}, {"day": 2, "date": "Sun, Dec 13", "last_day": True}],
        }
    ]
    assert r["day_end"] == "21:00:00"
    assert r["note_rules"]["days"][1]["day_end"] == "16:00:00" and r["note_rules"]["days"][1]["brunch"] is True
    assert [m["veto"] for m in r["members"]] == [None, "no bars"]
