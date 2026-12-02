import asyncio
from datetime import date, datetime, time, timedelta

from app.itinerary import is_open, schedule
from app.models import Candidate, Interest, Leg, Member, Step, TripRequest

SAT = date(2026, 12, 5)  # a Saturday


def req(**kw):
    base = dict(
        start_location="Columbia University, New York, NY",
        start_date=SAT,
        duration_days=1,
        max_travel_min=40,
        members=[Member(name="Riya", budget_cap_usd=100, interests=[Interest.museums, Interest.food])],
    )
    base.update(kw)
    return TripRequest(**base)


def cand(id, kind, cost=10.0, hood="dumbo", minutes_away=15, hours=1.0, periods=None, score=1.0, **kw):
    # encode distance in lat so the fake travel function can read it back
    return Candidate(
        id=id, name=id, kind=kind, cost_per_person_usd=cost, duration_hours=hours, neighborhood_id=hood,
        lat=40.7 + minutes_away / 10000, lng=-73.99, open_periods=periods or [], score=score, tags={"museums"}, **kw,
    )


def fake_travel(fare=3.0):
    async def travel(origin, dest, depart, from_name, to_name, key):
        mins = round((dest[0] - 40.7) * 10000) if isinstance(dest, tuple) else 20
        mode = "WALK" if mins <= 10 else "SUBWAY"
        return Leg(from_name=from_name, to_name=to_name, duration_min=mins,
                   fare_usd=0.0 if mode == "WALK" else fare, steps=[Step(mode=mode, minutes=mins)])
    return travel


def run(r, pool, fare=3.0):
    return asyncio.run(schedule(r, [("dumbo", "DUMBO")], pool, fake_travel(fare), fare))


# --------------------------------------------------------------------------- #
def test_is_open_handles_hours_and_overnight():
    # Saturday (Google day 6) 11:00-17:00
    periods = [{"open": {"day": 6, "hour": 11, "minute": 0}, "close": {"day": 6, "hour": 17, "minute": 0}}]
    assert is_open(periods, datetime(2026, 12, 5, 12), datetime(2026, 12, 5, 14))
    assert not is_open(periods, datetime(2026, 12, 5, 16), datetime(2026, 12, 5, 18))
    # Bar open Sat 18:00 -> Sun 02:00
    bar = [{"open": {"day": 6, "hour": 18, "minute": 0}, "close": {"day": 0, "hour": 2, "minute": 0}}]
    assert is_open(bar, datetime(2026, 12, 5, 22), datetime(2026, 12, 5, 23, 30))
    assert is_open([], datetime(2026, 12, 5, 9), datetime(2026, 12, 5, 10))  # unknown hours -> open


def test_never_exceeds_budget():
    pool = [cand(f"m{i}", "activity", cost=30) for i in range(5)] + [cand(f"f{i}", "food", cost=25) for i in range(4)]
    days, costs, _ = run(req(), pool)
    spent = sum(s.candidate.cost_per_person_usd for d in days for s in d.stops)
    fares = sum((s.leg_in.fare_usd or 0) for d in days for s in d.stops) + sum((d.leg_home.fare_usd or 0) for d in days if d.leg_home)
    assert spent + fares <= 100
    assert costs.total == round(spent + fares, 2)


def test_respects_max_travel_time_and_records_why():
    pool = [cand("far", "activity", minutes_away=55, score=5), cand("near", "activity", minutes_away=12)]
    days, _, notes = run(req(), pool)
    names = [s.candidate.name for s in days[0].stops]
    assert "far" not in names and "near" in names
    assert any("far" in n and "over your 40-min limit" in n for n in notes)


def test_skips_closed_places():
    closed_sat = [{"open": {"day": 1, "hour": 9, "minute": 0}, "close": {"day": 1, "hour": 17, "minute": 0}}]  # Mondays only
    pool = [cand("monday-museum", "activity", periods=closed_sat, score=9), cand("open-museum", "activity")]
    days, _, _ = run(req(), pool)
    names = [s.candidate.name for s in days[0].stops]
    assert "monday-museum" not in names and "open-museum" in names


def test_event_lands_at_its_start_time():
    show = cand("show", "event", cost=0, price_known=False, hours=2,
                fixed_start=datetime(2026, 12, 5, 19, 0))
    pool = [show, cand("lunch", "food"), cand("dinner", "food")]
    days, _, _ = run(req(), pool)
    ev = [s for s in days[0].stops if s.candidate.id == "show"]
    assert ev and ev[0].start == datetime(2026, 12, 5, 19, 0)


def test_stops_are_in_time_order_and_within_the_day():
    pool = [cand(f"a{i}", "activity") for i in range(4)] + [cand(f"f{i}", "food") for i in range(3)] + [cand("c", "cafe")]
    days, _, _ = run(req(), pool)
    stops = days[0].stops
    assert all(a.end <= b.start for a, b in zip(stops, stops[1:]))
    assert stops[0].start >= datetime.combine(SAT, time(10, 0))
    assert stops[-1].end <= datetime.combine(SAT, time(21, 0))


def test_multi_day_uses_each_place_once():
    r = req(duration_days=2, members=[Member(name="R", budget_cap_usd=500, interests=[Interest.museums])])
    pool = [cand(f"a{i}", "activity") for i in range(8)] + [cand(f"f{i}", "food") for i in range(6)]
    days, _, _ = asyncio.run(schedule(r, [("dumbo", "DUMBO")], pool, fake_travel(), 3.0))
    ids = [s.candidate.id for d in days for s in d.stops]
    assert len(days) == 2 and len(ids) == len(set(ids))
    assert days[1].date == SAT + timedelta(days=1)


def test_unknown_fare_does_not_block_planning():
    pool = [cand("a", "activity", minutes_away=20), cand("f", "food", minutes_away=20)]
    days, costs, _ = run(req(), pool, fare=None)
    assert days[0].stops
