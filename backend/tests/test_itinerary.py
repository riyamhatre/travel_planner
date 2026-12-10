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
        id=id,
        name=id,
        kind=kind,
        cost_per_person_usd=cost,
        duration_hours=hours,
        neighborhood_id=hood,
        lat=40.7 + minutes_away / 10000,
        lng=-73.99,
        open_periods=periods or [],
        score=score,
        tags={"museums"},
        **kw,
    )


def fake_travel(fare=3.0):
    async def travel(origin, dest, depart, from_name, to_name, key):
        mins = round((dest[0] - 40.7) * 10000) if isinstance(dest, tuple) else 20
        mode = "WALK" if mins <= 10 else "SUBWAY"
        return Leg(
            from_name=from_name,
            to_name=to_name,
            duration_min=mins,
            fare_usd=0.0 if mode == "WALK" else fare,
            steps=[Step(mode=mode, minutes=mins)],
        )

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
    fares = sum((s.leg_in.fare_usd or 0) for d in days for s in d.stops) + sum(
        (d.leg_home.fare_usd or 0) for d in days if d.leg_home
    )
    assert spent + fares <= 100
    assert costs.total == round(spent + fares, 2)


def test_respects_max_travel_time_and_records_why():
    pool = [cand("far", "activity", minutes_away=55, score=5), cand("near", "activity", minutes_away=12)]
    days, _, notes = run(req(), pool)
    names = [s.candidate.name for s in days[0].stops]
    assert "far" not in names and "near" in names
    assert any("far" in n and "over your 40-min limit" in n for n in notes)


def test_skips_closed_places():
    closed_sat = [
        {"open": {"day": 1, "hour": 9, "minute": 0}, "close": {"day": 1, "hour": 17, "minute": 0}}
    ]  # Mondays only
    pool = [cand("monday-museum", "activity", periods=closed_sat, score=9), cand("open-museum", "activity")]
    days, _, _ = run(req(), pool)
    names = [s.candidate.name for s in days[0].stops]
    assert "monday-museum" not in names and "open-museum" in names


def test_event_lands_at_its_start_time():
    show = cand("show", "event", cost=0, price_known=False, hours=2, fixed_start=datetime(2026, 12, 5, 19, 0))
    pool = [show, cand("lunch", "food"), cand("dinner", "food")]
    days, _, _ = run(req(), pool)
    ev = [s for s in days[0].stops if s.candidate.id == "show"]
    assert ev and ev[0].start == datetime(2026, 12, 5, 19, 0)


def test_stops_are_in_time_order_and_within_the_day():
    pool = (
        [cand(f"a{i}", "activity") for i in range(4)] + [cand(f"f{i}", "food") for i in range(3)] + [cand("c", "cafe")]
    )
    days, _, _ = run(req(), pool)
    stops = days[0].stops
    assert all(a.end <= b.start for a, b in zip(stops, stops[1:], strict=False))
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


# ---- imported must-dos and no repeats ---------------------------------------- #
from app.itinerary import same_place  # noqa: E402


def test_same_place_matches_branches_not_generic_words():
    assert same_place("Champion Pizza", "Champion Pizza Ditmars")
    assert same_place("Joe's Pizza", "Joe's Pizza - Broadway")
    assert same_place("The Dead Rabbit", "Dead Rabbit")
    assert same_place("Holiday Themed Open Mic", "Holiday Themed Open Mic")  # repeat event
    assert not same_place("Joe's Pizza", "Prince Street Pizza")
    assert not same_place("Pizza", "Pizza Hut")  # a bare common word is not a brand
    assert not same_place("Nan Xiang", "Xi'an Famous Foods")


def test_imported_place_beats_closer_and_better_scored():
    near = cand("Near Pizza", "food", minutes_away=12, score=5)
    saved = cand("Joes Pizza", "food", minutes_away=35, hood=None, score=1, required=True)
    days, _, _ = run(req(max_travel_min=40), [near, saved])
    food = [s.candidate.name for d in days for s in d.stops if s.candidate.kind == "food"]
    assert food[0] == "Joes Pizza"  # first meal slot goes to the saved place


def test_imported_place_still_respects_travel_limit():
    saved = cand("Far Pizza", "food", minutes_away=60, hood=None, required=True)
    days, _, notes = run(req(max_travel_min=40), [saved, cand("Near Pizza", "food")])
    names = [s.candidate.name for d in days for s in d.stops]
    assert "Far Pizza" not in names and any("Far Pizza" in n for n in notes)


def test_no_chain_branch_twice():
    pool = [
        cand("Champion Pizza Ditmars", "food", score=5),
        cand("Champion Pizza", "food", score=4),
        cand("Other Diner", "food", score=1),
    ]
    days, _, _ = run(req(), pool)
    names = [s.candidate.name for d in days for s in d.stops]
    assert sum(n.startswith("Champion Pizza") for n in names) == 1


def test_repeat_event_not_scheduled_twice():
    def ev(id, day, h):
        return cand(id, "event", cost=0, fixed_start=datetime.combine(day, time(h)), hours=1.0, price_known=False)

    first = ev("ev1", SAT, 13)
    first.name = "Flip Circus"
    second = ev("ev2", SAT + timedelta(days=1), 13)
    second.name = "Flip Circus"
    days, _, _ = run(req(duration_days=2), [first, second, cand("f1", "food"), cand("f2", "food")])
    assert sum(s.candidate.name == "Flip Circus" for d in days for s in d.stops) == 1


# ---- cuisine variety ----------------------------------------------------------- #
def _meals(days):
    return [[s.candidate.name for s in d.stops if s.candidate.kind == "food"] for d in days]


def _food_pool():
    return [
        cand("Pizza A", "food", score=5, cuisine="pizza"),
        cand("Pizza B", "food", score=4.5, cuisine="pizza"),
        cand("Pizza C", "food", score=4, cuisine="pizza"),
        cand("Pizza D", "food", score=3.5, cuisine="pizza"),
        cand("Thai A", "food", score=1, cuisine="thai"),
        cand("Thai B", "food", score=0.9, cuisine="thai"),
        cand("Taco A", "food", score=0.8, cuisine="mexican"),
        cand("Taco B", "food", score=0.7, cuisine="mexican"),
    ]


def _member(cuisines):
    return [Member(name="Riya", budget_cap_usd=200, interests=[Interest.food], cuisines=cuisines)]


def test_no_same_cuisine_twice_in_one_day():
    days, _, _ = run(req(members=_member(["pizza", "thai", "mexican"])), _food_pool())
    meals = _meals(days)[0]
    assert len(meals) >= 2
    assert sum(n.startswith("Pizza") for n in meals) == 1


def test_same_cuisine_ok_on_different_days():
    days, _, _ = run(req(duration_days=2, members=_member(["pizza", "thai", "mexican"])), _food_pool())
    per_day = [sum(n.startswith("Pizza") for n in d) for d in _meals(days)]
    assert per_day == [1, 1]  # pizza each day, never twice in a day


def test_single_cuisine_pick_allows_repeats():
    days, _, _ = run(req(members=_member(["pizza"])), _food_pool())
    assert sum(n.startswith("Pizza") for n in _meals(days)[0]) >= 2


# ---- search only as many cuisines as there are meals --------------------------- #
from app.itinerary import cuisine_plan, meals_per_day  # noqa: E402

FIVE = ["pizza", "chinese", "thai", "mexican", "indian"]


def test_meals_per_day_follows_the_day_window():
    assert meals_per_day(req()) == 2  # 10:00-21:00: lunch + dinner
    assert meals_per_day(req(day_start=time(14, 0))) == 1  # starts after lunch


def test_one_day_searches_only_two_cuisines():
    assert cuisine_plan(req(members=_member(FIVE)), 1) == [["pizza", "chinese"]]


def test_multi_day_rotates_through_all_picks():
    assert cuisine_plan(req(duration_days=3, members=_member(FIVE)), 3) == [
        ["pizza", "chinese"],
        ["thai", "mexican"],
        ["indian", "pizza"],
    ]


def test_same_neighborhood_two_days_gets_four_meals_worth():
    assert cuisine_plan(req(duration_days=2, members=_member(FIVE)), 1) == [["pizza", "chinese", "thai", "mexican"]]


def test_fewer_picks_than_meals_and_no_picks():
    assert cuisine_plan(req(members=_member(["thai"])), 1) == [["thai"]]
    assert cuisine_plan(req(members=_member([])), 2) == [[], []]  # -> generic "restaurants" search


def test_budget_is_paced_across_days():
    """Day 1 can't spend what day 2 needs: each day gets an even share of what's left."""
    r = req(duration_days=2, members=[Member(name="R", budget_cap_usd=60, interests=[Interest.museums])])
    pool = [cand(f"m{i}", "activity", cost=15, minutes_away=5) for i in range(8)]  # unpaced: 3 on day 1, 0 on day 2
    days, costs, _ = asyncio.run(schedule(r, [("dumbo", "DUMBO")], pool, fake_travel(), 3.0))
    assert all(d.stops for d in days), [len(d.stops) for d in days]
    assert costs.total <= 60


def test_required_place_may_use_later_days_share():
    r = req(duration_days=2, members=[Member(name="R", budget_cap_usd=80, interests=[Interest.food])])
    pool = [cand("tasting-menu", "food", cost=60, minutes_away=5, required=True)]
    days, _, _ = asyncio.run(schedule(r, [("dumbo", "DUMBO")], pool, fake_travel(), 3.0))
    assert any(s.candidate.id == "tasting-menu" for d in days for s in d.stops)


def test_every_member_gets_a_stop_they_care_about():
    """Parks score higher here, but the museum fan should still get a museum when it fits."""
    r = req(
        members=[
            Member(name="Park fan", budget_cap_usd=100, interests=[Interest.nature]),
            Member(name="Art fan", budget_cap_usd=100, interests=[Interest.museums]),
        ]
    )
    parks = [cand(f"park{i}", "activity", cost=0, score=2.0) for i in range(4)]  # a clear but ordinary lead
    for p in parks:
        p.tags = {"nature"}
    museum = cand("museum", "activity", cost=20, score=1.0)  # tags={"museums"}
    days, _, _ = run(r, [*parks, museum])
    assert "museum" in [s.candidate.id for d in days for s in d.stops]


def _names(days):
    return [s.candidate.name for d in days for s in d.stops]


def test_expensive_activity_does_not_cost_the_group_its_meals():
    pool = [
        cand("observatory", "activity", cost=44, score=5),
        cand("free-museum", "activity", cost=0),
        cand("lunch", "food", cost=20),
        cand("dinner", "food", cost=20),
    ]
    names = _names(run(req(members=[Member(name="Riya", budget_cap_usd=70)]), pool)[0])
    assert {"lunch", "dinner", "free-museum"} <= set(names) and "observatory" not in names
    rich = req(members=[Member(name="Riya", budget_cap_usd=150)])
    assert {"lunch", "dinner", "observatory"} <= set(_names(run(rich, pool)[0]))  # enough money: do it all


def test_fancy_lunch_leaves_money_for_dinner():
    pool = [cand("fancy", "food", cost=60, score=5), cand("noodles", "food", cost=18), cand("tacos", "food", cost=15)]
    names = _names(run(req(members=[Member(name="Riya", budget_cap_usd=80)]), pool)[0])
    assert set(names) == {"noodles", "tacos"}


def test_saves_for_a_cheap_dinner_when_most_restaurants_are_pricey():
    pool = [
        cand("exhibit", "activity", cost=25, score=5),
        cand("tacos", "food", cost=20),
        cand("noodles", "food", cost=20),
        *(cand(f"bistro{i}", "food", cost=70) for i in range(10)),
    ]
    names = _names(run(req(members=[Member(name="Riya", budget_cap_usd=65)]), pool)[0])
    assert {"tacos", "noodles"} <= set(names) and "exhibit" not in names


def test_tiny_budget_still_gets_one_meal_and_says_so():
    pool = [
        cand("noodles", "food", cost=18),
        cand("tacos", "food", cost=18),
        cand("museum", "activity", cost=15, score=5),
    ]
    days, _, notes = run(req(members=[Member(name="Riya", budget_cap_usd=30)]), pool)
    assert len(_names(days)) == 1 and _names(days)[0] in ("noodles", "tacos")
    assert any("couldn't fit one meal" in n for n in notes)
