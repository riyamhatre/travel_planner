"""Web-search price lookup: only sourced, quoted prices are accepted."""
import asyncio

import pytest

pytest.importorskip("pydantic_settings")

from app.models import Candidate  # noqa: E402
from app.tools import prices  # noqa: E402

MOMA = ["https://www.moma.org/visit/?utm_source=openai"]


def ans(price, quote, url="https://www.moma.org/visit/?utm_source=openai"):
    import json

    return "```json\n" + json.dumps({"price_usd": price, "quote": quote, "source_url": url}) + "\n```"


def test_accepts_quoted_price_from_searched_site():
    got = prices.parse_answer(ans(30, "Adults $30"), MOMA)
    assert got == {"price_usd": 30.0, "source_url": "https://www.moma.org/visit/", "quote": "Adults $30"}


def test_accepts_subdomain_of_searched_site():
    got = prices.parse_answer(ans(16, "General admission: $16", "https://www.brooklynmuseum.org/visit"),
                              ["https://shop.brooklynmuseum.org/?utm_source=openai"])
    assert got and got["price_usd"] == 16


@pytest.mark.parametrize("text, searched", [
    (ans(None, None), MOMA),                                     # nothing found
    (ans(30, "Adults $25"), MOMA),                               # quote doesn't match the price
    (ans(30, "Adult admission"), MOMA),                          # no price in the quote
    (ans(30, "Adults $30", "https://tripadvisor.com/moma"), MOMA),  # site it never opened
    (ans(30, "Adults $30", "javascript://moma.org/x"), MOMA),     # not a web link
    (ans(30, "Adults $30", "https://moma.org/press/docs/x.pdf"), MOMA),  # old press release
    (ans(30, "Adults $30", "https://moma.org/news/2019"), MOMA),  # news page
    (ans(0, "Tickets available"), MOMA),                         # "free" without saying so
    (ans(9999, "$9999"), MOMA),                                  # implausible
    ("I couldn't find it.", MOMA),                               # not JSON
])
def test_rejects_unsourced_or_mismatched(text, searched):
    assert prices.parse_answer(text, searched) is None


def test_free_needs_the_word_free():
    assert prices.parse_answer(ans(0, "Admission is free"), MOMA)["price_usd"] == 0


def _c(id, kind="activity", known=False, score=0.0):
    return Candidate(id=id, name=id, kind=kind, price_known=known, score=score)


def test_fill_missing_only_unpriced_activities_top_n(monkeypatch):
    asked = []

    async def fake_lookup(c):
        asked.append(c.id)
        return {"price_usd": 25.0, "source_url": "https://x.org/", "quote": "$25"} if c.id != "nope" else None

    monkeypatch.setattr(prices, "_cached_lookup", fake_lookup)
    monkeypatch.setattr(prices.get_settings(), "openai_api_key", "sk-test")
    cands = [_c("museum", score=5), _c("nope", score=4), _c("low", score=1), _c("priced", known=True, score=9),
             _c("food", kind="food", score=9)]
    asyncio.run(prices.fill_missing_prices(cands, limit=2))

    assert asked == ["museum", "nope"]  # highest-scored unpriced activities only
    m = cands[0]
    assert m.price_known and m.price_basis == "web_estimate" and m.cost_per_person_usd == 25
    assert m.facts[-1].url == "https://x.org/" and "Web search estimate" in m.facts[-1].source
    assert not cands[1].price_known  # not found, no typical price -> stays "Price n/a"


def test_typical_price_when_web_search_finds_nothing(monkeypatch):
    async def nothing(c):
        return None

    monkeypatch.setattr(prices, "_cached_lookup", nothing)
    monkeypatch.setattr(prices.get_settings(), "openai_api_key", "sk-test")
    museum = _c("museum", score=5)
    museum.typical_cost_usd = 25
    shop = _c("shop", score=4)  # no typical price for shops: stays unknown
    asyncio.run(prices.fill_missing_prices([museum, shop]))

    assert museum.price_known and museum.price_basis == "typical" and museum.cost_per_person_usd == 25
    assert "Assumed" in museum.facts[-1].source
    assert not shop.price_known


def test_web_price_wins_over_typical(monkeypatch):
    async def found(c):
        return {"price_usd": 30.0, "source_url": "https://moma.org/", "quote": "$30"}

    monkeypatch.setattr(prices, "_cached_lookup", found)
    monkeypatch.setattr(prices.get_settings(), "openai_api_key", "sk-test")
    museum = _c("museum")
    museum.typical_cost_usd = 25
    asyncio.run(prices.fill_missing_prices([museum]))
    assert museum.cost_per_person_usd == 30 and museum.price_basis == "web_estimate"


def test_typical_price_works_without_openai_key(monkeypatch):
    monkeypatch.setattr(prices.get_settings(), "openai_api_key", "")
    museum = _c("museum")
    museum.typical_cost_usd = 25
    asyncio.run(prices.fill_missing_prices([museum]))
    assert museum.price_basis == "typical" and museum.cost_per_person_usd == 25


def test_places_sets_typical_only_for_paid_attractions():
    from app.tools import places

    def p(types, **extra):
        return {"id": "x", "displayName": {"text": "X"}, "types": types, "location": {"latitude": 40.7, "longitude": -74.0}, **extra}

    assert places.to_candidate(p(["museum", "tourist_attraction"]), "activity", set(), None, 2).typical_cost_usd == 25
    assert places.to_candidate(p(["art_gallery"]), "activity", set(), None, 2).typical_cost_usd is None  # galleries: mostly free
    assert places.to_candidate(p(["park"]), "activity", set(), None, 2).cost_per_person_usd == 0  # free park, unchanged
    # Google files "Museum of Nostalgia" as a toy_store: the name still marks it as a museum
    nostalgia = p(["toy_store", "store"], displayName={"text": "Museum of Nostalgia"})
    assert places.to_candidate(nostalgia, "activity", set(), None, 2).typical_cost_usd == 25
    assert places.to_candidate(nostalgia, "food", set(), None, 2).typical_cost_usd is None  # only attractions
    priced = p(["museum"], priceRange={"endPrice": {"units": "30"}})
    assert places.to_candidate(priced, "activity", set(), None, 2).typical_cost_usd is None  # Google price wins


def test_tours_and_shows_reserve_money_and_shops_are_free():
    from app.tools import places

    def c(name, types, kind="activity"):
        p = {"id": name, "displayName": {"text": name}, "types": types, "primaryType": types[0]}
        return places.to_candidate(p, kind, set(), None, 2)

    tour = c("ExperienceFirst Greenwich Village walking tour", ["tourist_attraction"])
    assert not tour.price_known and tour.typical_cost_usd == places.TYPICAL_TOUR_USD
    assert c("Apollo Theater", ["performing_arts_theater", "tourist_attraction"]).typical_cost_usd == 60
    shop = c("The Locavore Variety Store", ["general_store", "food_store", "store"])
    assert shop.price_known and shop.cost_per_person_usd == 0
    landmark = c("Door to Nowhere", ["tourist_attraction"])
    assert not landmark.price_known and landmark.typical_cost_usd is None  # could be free: stays unknown


def test_planned_stops_get_checked_once_and_replace_assumed_prices(monkeypatch):
    asked = []

    async def lookup(name, address):
        asked.append(name)
        return {"price_usd": 49.0, "source_url": "https://x.com/t", "quote": "$49"} if name == "tour" else None

    async def no_redis():
        return None

    monkeypatch.setattr(prices, "lookup_price", lookup)
    monkeypatch.setattr(prices, "_get_redis", no_redis)
    monkeypatch.setattr(prices, "get_settings", lambda: type("S", (), {"openai_api_key": "test"})())
    tour, park = _c("tour"), _c("landmark")
    tour.typical_cost_usd = 35
    prices.apply_typical(tour)
    checked: set[str] = set()
    assert asyncio.run(prices.check_planned([tour, park], checked))  # price changed: plan again
    assert tour.cost_per_person_usd == 49 and tour.price_basis == "web_estimate"
    assert [f.value for f in tour.facts if f.key.endswith(".cost_usd")] == [49]
    assert not asyncio.run(prices.check_planned([tour, park], checked))
    assert sorted(asked) == ["landmark", "tour"]
