"""Social import verification: Google's result must be the place the post named."""

import asyncio

import pytest

from app.tools import places

NYC = {"latitude": 40.715, "longitude": -73.993}


def gp(name, loc=NYC, address="1 Main St, New York, NY 10002, USA"):
    return {"id": name, "displayName": {"text": name}, "location": loc, "formattedAddress": address}


@pytest.mark.parametrize(
    "query, google, same",
    [
        ("Prosperity Dumpling", "Tasty Dumpling", False),  # found by the import eval: wrong restaurant saved
        ("Prosperity Dumpling", "Prosperity Dumpling", True),
        ("The Met", "The Metropolitan Museum of Art", True),
        ("MoMA", "The Museum of Modern Art", True),
        ("katz deli", "Katz's Delicatessen", True),
        ("Levain", "Levain Bakery", True),
        ("Joe's Pizza", "Prince Street Pizza", False),
        ("Pizza Place", "Joe's Pizza", False),
        ("Red's Eats", "Red Hook Lobster Pound", False),
        ("Metropolitan Museum", "The Met Cloisters", False),
    ],
)
def test_name_matches(query, google, same):
    assert places.name_matches(query, google) is same


def test_verify_skips_a_different_place_and_takes_the_named_one(monkeypatch):
    async def search(q, *a, **k):
        return [gp("Tasty Dumpling"), gp("Prosperity Dumpling")]

    monkeypatch.setattr(places, "search", search)
    assert asyncio.run(places.verify_place("Prosperity Dumpling", "Chinatown"))["id"] == "Prosperity Dumpling"


def test_verify_returns_nothing_rather_than_a_wrong_place(monkeypatch):
    async def search(q, *a, **k):
        return [gp("Tasty Dumpling")]

    monkeypatch.setattr(places, "search", search)
    assert asyncio.run(places.verify_place("Prosperity Dumpling", "Chinatown")) is None


def test_verify_still_rejects_places_outside_nyc(monkeypatch):
    async def search(q, *a, **k):
        return [gp("Red's Eats", {"latitude": 44.0, "longitude": -69.66}, "41 Water St, Wiscasset, ME 04578, USA")]

    monkeypatch.setattr(places, "search", search)
    assert asyncio.run(places.verify_place("Red's Eats", "Maine")) is None


# --- found by the import eval, round 2 ------------------------------------------------ #
def at(name, lat, lng, address, types=("restaurant",)):
    return {
        "id": f"{name}|{address}",
        "displayName": {"text": name},
        "location": {"latitude": lat, "longitude": lng},
        "formattedAddress": address,
        "types": list(types),
    }


UWS = at("Vanessa's Dumpling House", 40.783, -73.978, "452 Amsterdam Ave, New York, NY 10024, USA")
LES = at("Vanessa's Dumpling House", 40.716, -73.991, "118A Eldridge St, New York, NY 10002, USA")


@pytest.mark.parametrize(
    "query, google, same",
    [
        ("Mini Konbini", "Mini Market ミニマーケット - Times Square", False),  # two-word names need both words
        ("Shangai 21", "Shanghai 21", True),  # small typo is fine
        ("Shu Jiao Fuzhou", "Shu Jiao Fu Zhou", True),
        ("Jing Feng Fish Balls", "Jing Feng Fish Ball Inc.", True),
        ("Tokyoya", "Tokyo Ya", True),  # name written from the @handle: spacing differs
    ],
)
def test_name_matches_round_2(query, google, same):
    assert places.name_matches(query, google) is same


def test_address_in_post_picks_the_branch(monkeypatch):
    async def search(q, *a, **k):
        return [UWS, LES]  # Google ranks the other branch first

    monkeypatch.setattr(places, "search", search)
    assert asyncio.run(places.verify_place("Vanessa's Dumpling House", "Chinatown", "118A Eldridge St")) is LES


def test_street_only_hint_picks_the_branch(monkeypatch):
    carmine = at("Joe's Pizza", 40.730, -74.002, "7 Carmine St, New York, NY 10014, USA")
    bway = at("Joe's Pizza", 40.754, -73.987, "1435 Broadway, New York, NY 10018, USA")

    async def search(q, *a, **k):
        return [bway, carmine]

    monkeypatch.setattr(places, "search", search)
    assert asyncio.run(places.verify_place("Joe's Pizza", "New York, NY", "Carmine St")) is carmine
    assert asyncio.run(places.verify_place("Joe's Pizza", "Chinatown")) is bway  # a neighborhood isn't a street


def test_areas_are_not_places(monkeypatch):
    async def search(q, *a, **k):
        return [at("Flushing", 40.767, -73.833, "Flushing, Queens, NY, USA", ("sublocality_level_1", "political"))]

    monkeypatch.setattr(places, "search", search)
    assert asyncio.run(places.verify_place("Flushing", "Queens")) is None


def test_chain_branch_nearest_the_posts_other_places():
    from app.intake.screenshot import pick_branches

    chelsea_stall = at("Los Mariscos", 40.7424, -74.0061, "409 W 15th St, New York, NY 10011, USA")
    tacos_times_sq = at("LOS TACOS No.1", 40.7570, -73.9880, "229 W 43rd St, New York, NY 10036, USA")
    tacos_chelsea = at("LOS TACOS No.1", 40.7423, -74.0060, "75 9th Ave, New York, NY 10011, USA")
    noodles = at("Very Fresh Noodles", 40.7425, -74.0058, "409 W 15th St, New York, NY 10011, USA")
    picked = pick_branches([[tacos_times_sq, tacos_chelsea], [chelsea_stall], [noodles], []])
    assert picked == [tacos_chelsea, chelsea_stall, noodles, None]
    assert pick_branches([[tacos_times_sq, tacos_chelsea]]) == [tacos_times_sq]  # nothing to compare: Google's pick


def test_chain_searches_again_near_the_posts_other_places(monkeypatch):
    from app.intake import screenshot
    from app.intake.text import ExtractedPlace

    stall = at("Los Mariscos", 40.7424, -74.0061, "409 W 15th St, New York, NY 10011, USA")
    hudson = at("LOS TACOS No.1", 40.7540, -74.0000, "508 W 34th St, New York, NY 10001, USA")
    times_sq = at("LOS TACOS No.1", 40.7570, -73.9880, "229 W 43rd St, New York, NY 10036, USA")
    chelsea = at("LOS TACOS No.1", 40.7423, -74.0060, "75 9th Ave, New York, NY 10011, USA")

    noodles = at("Very Fresh Noodles", 40.7425, -74.0058, "409 W 15th St, New York, NY 10011, USA")

    async def search(q, lat=None, lng=None, *a, **k):
        if q.startswith("Los Mariscos"):
            return [stall]
        if q.startswith("Very Fresh"):
            return [noodles]
        return [chelsea, hudson] if lat is not None else [hudson, times_sq]  # local branch only when biased

    async def no_prices(cands):
        return None

    monkeypatch.setattr(places, "search", search)
    monkeypatch.setattr(screenshot.prices, "fill_missing_prices", no_prices)
    got = asyncio.run(
        screenshot.verify_all(
            [
                ExtractedPlace(name="Los Tacos No. 1"),
                ExtractedPlace(name="Los Mariscos"),
                ExtractedPlace(name="Very Fresh Noodles"),
            ]
        )
    )
    assert got[0].candidate.address.startswith("75 9th Ave")


def test_one_far_away_place_doesnt_pick_the_branch():
    """Russ & Daughters Cafe + the High Line: one other place says nothing about the branch."""
    from app.intake.screenshot import pick_branches

    high_line = at("The High Line", 40.748, -74.005, "New York, NY 10011, USA", ("park",))
    orchard = at("Russ & Daughters Cafe", 40.719, -73.989, "127 Orchard St, New York, NY 10002, USA")
    hudson = at("Russ & Daughters", 40.754, -74.001, "502 W 34th St, New York, NY 10001, USA")
    assert pick_branches([[orchard, hudson], [high_line]])[0] is orchard


def test_exact_name_wins_among_branches(monkeypatch):
    shop = at("Russ & Daughters", 40.754, -74.001, "502 W 34th St, New York, NY 10001, USA")
    cafe = at("Russ & Daughters Cafe", 40.719, -73.989, "127 Orchard St, New York, NY 10002, USA")

    async def search(q, *a, **k):
        return [shop, cafe]

    monkeypatch.setattr(places, "search", search)
    assert asyncio.run(places.find_branches("Russ & Daughters Cafe")) == [cafe]
    both = [
        at("LOS TACOS No.1", 40.75, -74.0, "508 W 34th St, New York, NY"),
        at("LOS TACOS No.1", 40.74, -74.0, "75 9th Ave, New York, NY"),
    ]

    async def chain(q, *a, **k):
        return both

    monkeypatch.setattr(places, "search", chain)
    assert asyncio.run(places.find_branches("Los Tacos No. 1")) == both  # same-name branches all stay


def test_ferry_route_is_a_place():
    assert not places.is_area({"types": ["route"]})
