"""Google Places API (New): text search, filters, and place -> Candidate.

Used to (1) find restaurants, cafes, parks, museums etc. in a neighborhood,
(2) resolve neighborhood centers, and (3) verify places extracted from social
media so a place only enters a trip if Google confirms it exists in NYC.
"""
from __future__ import annotations

import re

from ..config import get_settings
from ..models import Candidate, Fact
from .base import fetch_json

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
FIELDS = ",".join(
    [
        "places.id",
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.types",
        "places.primaryType",
        "places.primaryTypeDisplayName",
        "places.priceLevel",
        "places.priceRange",
        "places.rating",
        "places.userRatingCount",
        "places.editorialSummary",
        "places.regularOpeningHours",
        "places.googleMapsUri",
    ]
)

PRICE_LEVELS = [
    "PRICE_LEVEL_INEXPENSIVE",
    "PRICE_LEVEL_MODERATE",
    "PRICE_LEVEL_EXPENSIVE",
    "PRICE_LEVEL_VERY_EXPENSIVE",
]
# Used only when Google gives a price LEVEL but no price RANGE. Shown as an ESTIMATE.
PRICE_LEVEL_USD = {
    "PRICE_LEVEL_FREE": 0,
    "PRICE_LEVEL_INEXPENSIVE": 15,
    "PRICE_LEVEL_MODERATE": 35,
    "PRICE_LEVEL_EXPENSIVE": 70,
    "PRICE_LEVEL_VERY_EXPENSIVE": 120,
}

# Last resort when neither Google nor a web search finds a ticket price: a typical NYC
# adult admission, so the budget reserves money instead of counting $0. Shown as
# "assumed" with a warning. Checked in order (most specific first). Art galleries are
# left out on purpose: most NYC galleries are free.
TYPICAL_ADMISSION_USD = {
    "amusement_park": 40,
    "aquarium": 30,
    "zoo": 25,
    "museum": 25,
}

# Google restaurant types -> the cuisines users pick in the app. Other "<x>_restaurant"
# types (greek, peruvian...) keep their own name, so variety checks still work.
_CUISINE_ALIASES = {
    "sushi": "japanese", "ramen": "japanese",
    "vegan": "vegetarian",
    "dim_sum": "chinese",
}
_GENERIC_RESTAURANT = {"restaurant", "fast_food", "family", "fine_dining", "buffet", "brunch", "breakfast",
                       "lunch", "dinner", "diner", "food_court", "bar_and_grill"}
_CUISINE_WORDS = ["pizza", "sushi", "ramen", "taco", "halal", "thai", "chinese", "mexican",
                  "italian", "japanese", "korean", "indian", "vegetarian", "vegan"]


def cuisine_of(types: list[str], primary: str | None = None, name: str = "") -> str | None:
    """'pizza' for a pizza_restaurant, 'japanese' for a ramen_restaurant, etc."""
    for t in [primary or "", *types]:
        if t.endswith("_restaurant"):
            c = t.removesuffix("_restaurant")
            if c not in _GENERIC_RESTAURANT:
                return _CUISINE_ALIASES.get(c, c)
    if "pizza" in (primary or ""):  # e.g. "pizza_delivery"
        return "pizza"
    low = name.lower()  # last resort: "Joe's Pizza", "Halal Guys"
    word = next((w for w in _CUISINE_WORDS if re.search(rf"\b{w}", low)), None)
    return {"taco": "mexican", **_CUISINE_ALIASES}.get(word, word) if word else None


# NYC bounding box (five boroughs), used to reject places outside the city
NYC_BOUNDS = {"lat": (40.477, 40.918), "lng": (-74.260, -73.700)}
_NY_STATE = re.compile(r",\s*NY\b")


def in_nyc(lat: float | None, lng: float | None, address: str | None = None) -> bool:
    """Inside the five boroughs? The bounding box also covers parts of New Jersey,
    so we also exclude everything west of the Hudson north of Staten Island, and
    require a New York State address when we have one."""
    if lat is None or lng is None:
        return False
    if not (NYC_BOUNDS["lat"][0] <= lat <= NYC_BOUNDS["lat"][1] and NYC_BOUNDS["lng"][0] <= lng <= NYC_BOUNDS["lng"][1]):
        return False
    if lng < -74.03 and lat > 40.652:  # Jersey City, Hoboken, Bayonne...
        return False
    return address is None or bool(_NY_STATE.search(address))


async def search(
    query: str,
    lat: float | None = None,
    lng: float | None = None,
    radius_m: int = 1500,
    max_price_level: int | None = None,
    limit: int = 10,
) -> list[dict]:
    body: dict = {"textQuery": query, "maxResultCount": limit}
    if lat is not None and lng is not None:
        body["locationBias"] = {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": radius_m}}
    if max_price_level:
        body["priceLevels"] = PRICE_LEVELS[:max_price_level]
    data = await fetch_json(
        "POST",
        SEARCH_URL,
        json_body=body,
        headers={"X-Goog-Api-Key": get_settings().google_places_api_key, "X-Goog-FieldMask": FIELDS},
    )
    return data.get("places", [])


def _price(p: dict) -> tuple[float | None, str]:
    """Per-person cost and where it came from. Prefers Google's real price range."""
    pr = p.get("priceRange") or {}
    hi, lo = pr.get("endPrice"), pr.get("startPrice")
    if hi and hi.get("units"):
        return float(hi["units"]), "Google Places price range (upper end)"
    if lo and lo.get("units"):
        return float(lo["units"]), "Google Places price range (lower end)"
    if (lvl := p.get("priceLevel")) in PRICE_LEVEL_USD:
        return float(PRICE_LEVEL_USD[lvl]), "Estimate from Google price level"
    return None, ""


def to_candidate(p: dict, kind: str, tags: set[str], neighborhood_id: str | None, duration_h: float) -> Candidate:
    pid = p["id"]
    url = p.get("googleMapsUri")
    src = "Google Places"
    name = p["displayName"]["text"]
    loc = p.get("location", {})
    facts = [
        Fact(key=f"place.{pid}.name", value=name, source=src, url=url),
        Fact(key=f"place.{pid}.address", value=p.get("formattedAddress"), source=src, url=url),
    ]
    if p.get("rating") is not None:
        facts.append(
            Fact(key=f"place.{pid}.rating", value=f"{p['rating']} ({p.get('userRatingCount', 0)} reviews)", source=src, url=url)
        )
    hours = (p.get("regularOpeningHours") or {}).get("weekdayDescriptions")
    if hours:
        facts.append(Fact(key=f"place.{pid}.hours", value=hours, source=src, url=url))

    cost, cost_src = _price(p)
    # parks, plazas etc. with no price info are free; for restaurants/bars unknown means unknown
        # Public parks and plazas with no price info are free. Anything else with no
    # price (museums, attractions, restaurants) stays UNKNOWN, never assumed free.
    types = set(p.get("types", []))
    paid_types = {"museum", "art_gallery", "amusement_park", "aquarium", "zoo", "tourist_attraction", "movie_theater"}
    free_kind = kind == "activity" and bool({"park", "plaza", "playground"} & types) and not (paid_types & types)

    if cost is None and free_kind:
        cost, cost_src = 0.0, "Free public space (Google Places type)"
    typical = None
    if cost is None:
        typical = next((usd for t, usd in TYPICAL_ADMISSION_USD.items() if t in types), None)
        # Google sometimes files museums under other types (e.g. "Museum of Nostalgia" is a
        # toy_store). Reserving money that turns out unneeded is the safer mistake.
        if typical is None and kind == "activity" and re.search(r"\bmuseum\b", name, re.I):
            typical = TYPICAL_ADMISSION_USD["museum"]
    if cost is not None:
        facts.append(Fact(key=f"place.{pid}.cost_usd", value=cost, source=cost_src, url=url))

    return Candidate(
        id=pid,
        name=name,
        kind=kind,  # type: ignore[arg-type]
        tags=tags,
        neighborhood_id=neighborhood_id,
        lat=loc.get("latitude"),
        lng=loc.get("longitude"),
        address=p.get("formattedAddress"),
        cost_per_person_usd=cost or 0,
        price_known=cost is not None,
        typical_cost_usd=typical,
        cuisine=cuisine_of(p.get("types", []), p.get("primaryType"), name) if kind == "food" else None,
        duration_hours=duration_h,
        open_periods=(p.get("regularOpeningHours") or {}).get("periods", []),
        rating=p.get("rating"),
        description=(p.get("editorialSummary") or {}).get("text") or (p.get("primaryTypeDisplayName") or {}).get("text"),
        facts=facts,
    )


async def verify_place(name: str, area_hint: str = "New York, NY") -> dict | None:
    """Best Google match for an extracted place name, only if it's inside NYC."""
    for p in await search(f"{name}, {area_hint}", limit=3):
        loc = p.get("location", {})
        if in_nyc(loc.get("latitude"), loc.get("longitude"), p.get("formattedAddress")):
            return p
    return None
