"""Google Places API (New): text search, filters, and place -> Candidate.

Used to (1) find restaurants, cafes, parks, museums etc. in a neighborhood,
(2) resolve neighborhood centers, and (3) verify places extracted from social
media so a place only enters a trip if Google confirms it exists in NYC.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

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
        "places.generativeSummary",
        "places.photos",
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
    "performing_arts_theater": 60,
    "observation_deck": 45,
    "amusement_park": 40,
    "amusement_center": 40,
    "aquarium": 30,
    "comedy_club": 25,
    "zoo": 25,
    "museum": 25,
    "movie_theater": 20,
}
TYPICAL_TOUR_USD = 35  # guided tours: Google just calls them "tourist_attraction", so we go by name


def _is_shop(primary: str | None) -> bool:
    """By primary type only: museums with a gift shop also list "store"."""
    return bool(primary) and (
        primary.endswith(("_store", "_market")) or primary in {"store", "market", "shopping_mall"}
    )


# Google restaurant types -> the cuisines users pick in the app. Other "<x>_restaurant"
# types (greek, peruvian...) keep their own name, so variety checks still work.
_CUISINE_ALIASES = {
    "sushi": "japanese",
    "ramen": "japanese",
    "vegan": "vegetarian",
    "dim_sum": "chinese",
}
_GENERIC_RESTAURANT = {
    "restaurant",
    "fast_food",
    "family",
    "fine_dining",
    "buffet",
    "brunch",
    "breakfast",
    "lunch",
    "dinner",
    "diner",
    "food_court",
    "bar_and_grill",
}
_CUISINE_WORDS = [
    "pizza",
    "sushi",
    "ramen",
    "taco",
    "halal",
    "thai",
    "chinese",
    "mexican",
    "italian",
    "japanese",
    "korean",
    "indian",
    "vegetarian",
    "vegan",
]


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
    if not (
        NYC_BOUNDS["lat"][0] <= lat <= NYC_BOUNDS["lat"][1] and NYC_BOUNDS["lng"][0] <= lng <= NYC_BOUNDS["lng"][1]
    ):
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


async def photo_uri(photo_name: str) -> str | None:
    """Short-lived image link for a Google photo. Asked for by the server, so the API key
    never reaches the browser. Each uncached call is billed as one Places photo."""
    data = await fetch_json(
        "GET",
        f"https://places.googleapis.com/v1/{photo_name}/media",
        params={"maxWidthPx": 800, "skipHttpRedirect": "true"},
        headers={"X-Goog-Api-Key": get_settings().google_places_api_key},
    )
    return data.get("photoUri")


def photo_of(p: dict) -> tuple[str | None, str | None]:
    """(photo reference, photographer) of Google's first photo."""
    photo = (p.get("photos") or [{}])[0]
    credit = ", ".join(a["displayName"] for a in photo.get("authorAttributions") or [] if a.get("displayName"))
    return photo.get("name"), credit or None


def describe(p: dict) -> tuple[str | None, str | None]:
    """(description, disclosure). Google's own editors first, then its AI summary, and only
    then the bare category, which says very little ("Restaurant")."""
    if text := (p.get("editorialSummary") or {}).get("text"):
        return text, None
    gen = p.get("generativeSummary") or {}
    if text := (gen.get("overview") or {}).get("text"):
        return text, (gen.get("disclosureText") or {}).get("text") or "Summarized with Gemini"
    return (p.get("primaryTypeDisplayName") or {}).get("text"), None


# Google sometimes answers "things to do" with buildings nobody visits for fun
# ("One Vanderbilt", an office tower, next to the SUMMIT observatory inside it).
_NOT_A_STOP = {
    "business_center",
    "corporate_office",
    "coworking_space",
    "real_estate_agency",
    "apartment_building",
    "apartment_complex",
    "condominium_complex",
    "housing_complex",
    "hotel",
    "lodging",
    "parking",
    "parking_lot",
    "parking_garage",
    "gas_station",
    "convenience_store",
    "grocery_store",
    "supermarket",
    "drugstore",
    "pharmacy",  # errands, not outings
}


def worth_a_stop(p: dict, kind: str) -> bool:
    return kind != "activity" or p.get("primaryType") not in _NOT_A_STOP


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
            Fact(
                key=f"place.{pid}.rating",
                value=f"{p['rating']} ({p.get('userRatingCount', 0)} reviews)",
                source=src,
                url=url,
            )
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
    is_museum = re.search(r"\bmuseum\b", name, re.I)
    if cost is None and kind == "activity" and _is_shop(p.get("primaryType")) and not is_museum:
        cost, cost_src = 0.0, "Free to look around (Google Places type). Anything you buy is extra"
    typical = None
    if cost is None:
        typical = next((usd for t, usd in TYPICAL_ADMISSION_USD.items() if t in types), None)
        # Google sometimes files museums under other types (e.g. "Museum of Nostalgia" is a
        # toy_store). Reserving money that turns out unneeded is the safer mistake.
        if typical is None and kind == "activity" and is_museum:
            typical = TYPICAL_ADMISSION_USD["museum"]
        if typical is None and kind == "activity" and re.search(r"\btours?\b", name, re.I):
            typical = TYPICAL_TOUR_USD
    if cost is not None:
        facts.append(Fact(key=f"place.{pid}.cost_usd", value=cost, source=cost_src, url=url))

    description, description_source = describe(p)
    photo_name, photo_credit = photo_of(p)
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
        description=description,
        description_source=description_source,
        photo_name=photo_name,
        photo_credit=photo_credit,
        facts=facts,
    )


# Words that say what kind of place it is, not which one: sharing only these doesn't make
# two names the same place ("Prosperity Dumpling" is not "Tasty Dumpling").
_GENERIC_NAME_WORDS = {
    "the",
    "a",
    "an",
    "of",
    "and",
    "at",
    "on",
    "in",
    "nyc",
    "new",
    "york",
    "ny",
    "brooklyn",
    "manhattan",
    "queens",
    "restaurant",
    "restaurants",
    "cafe",
    "cafes",
    "coffee",
    "bar",
    "bars",
    "pub",
    "grill",
    "kitchen",
    "house",
    "shop",
    "deli",
    "delicatessen",
    "bakery",
    "pizza",
    "pizzeria",
    "dumpling",
    "dumplings",
    "noodle",
    "noodles",
    "ramen",
    "sushi",
    "tacos",
    "taqueria",
    "burger",
    "burgers",
    "bagel",
    "bagels",
    "tea",
    "parlor",
    "diner",
    "bistro",
    "eatery",
    "co",
    "museum",
    "park",
    "garden",
    "gallery",
    "market",
    "store",
    "club",
    "lounge",
    "hall",
    "center",
    "centre",
    "nyc's",
}


def _words(name: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", name.lower().replace("'", "").replace("’", "").replace("&", " and "))


def name_matches(query: str, google_name: str) -> bool:
    """Is Google's place plausibly the one the post named? At least half of the post's
    distinctive words must appear in Google's name (or be a nickname prefix: 'The Met' ->
    Metropolitan), or the post uses the acronym ('MoMA'). All-generic names ('Pizza Place')
    must match exactly. Chains sharing a name ('Joe's Pizza' / 'Joe's Shanghai') still match:
    the search itself ranks the named one first."""
    q, g = _words(query), _words(google_name)
    if not q or not g:
        return False
    if "".join(q) == "".join(g):  # same name, different spacing: "Tokyoya" / "Tokyo Ya"
        return True
    qd = [w for w in q if w not in _GENERIC_NAME_WORDS]
    gd = [w for w in g if w not in _GENERIC_NAME_WORDS]
    if not qd:
        return False  # "Pizza Place": too vague to accept anything but an exact match
    initials = {"".join(x[0] for x in g), "".join(x[0] for x in g if x != "the")}
    if any(len(w) >= 3 and w in initials for w in qd):
        return True

    def hit(w: str) -> bool:
        """Same word, a nickname prefix ('met' -> metropolitan), or a small typo ('shangai' -> shanghai)."""
        if w in gd or (len(w) >= 3 and any(x.startswith(w) for x in gd)):
            return True
        return len(w) >= 5 and any(SequenceMatcher(None, w, x).ratio() >= 0.85 for x in gd)

    # Two-thirds of the distinctive words: a two-word name needs both ('Mini Konbini' is not
    # 'Mini Market'), longer names may differ a little ('Shu Jiao Fuzhou' / 'Shu Jiao Fu Zhou').
    return sum(hit(w) for w in qd) * 3 >= len(qd) * 2


# Google results that are areas, not places you can visit as a stop ("Flushing", "Chinatown")
AREA_TYPES = {
    "locality",
    "sublocality",
    "sublocality_level_1",
    "sublocality_level_2",
    "neighborhood",
    "political",
    "administrative_area_level_1",
    "administrative_area_level_2",
    "colloquial_area",
    "postal_code",
    "country",
}  # not "route": the Staten Island Ferry is one
_STREET_FILLER = {
    "st",
    "street",
    "ave",
    "avenue",
    "blvd",
    "boulevard",
    "rd",
    "road",
    "pl",
    "place",
    "fl",
    "floor",
    "ste",
    "suite",
    "new",
    "york",
    "ny",
    "nyc",
    "usa",
    "e",
    "w",
    "n",
    "s",
    "east",
    "west",
    "north",
    "south",
}


def is_area(p: dict) -> bool:
    return bool(set(p.get("types", [])) & AREA_TYPES)


def address_matches(hint: str | None, google_address: str | None) -> bool:
    """Does an address or street from the post fit Google's address? '118A Eldridge St' -> needs
    118a and eldridge; 'Carmine St' -> needs carmine. A neighborhood ('Chinatown') never matches,
    since Google's addresses don't name neighborhoods."""
    if not hint or not google_address:
        return False
    h, g = _words(hint), set(_words(google_address))
    numbers = [w for w in h if any(ch.isdigit() for ch in w)]
    streets = [w for w in h if not any(ch.isdigit() for ch in w) and w not in _STREET_FILLER]
    if numbers:
        return numbers[0] in g and (not streets or streets[0] in g)
    return (
        bool(streets) and streets[0] in g and any(x in g for x in ("st", "ave", "blvd", "pl", "rd", "street", "avenue"))
    )


async def find_branches(
    name: str, area_hint: str = "New York, NY", address: str | None = None, near: tuple[float, float] | None = None
) -> list[dict]:
    """Every Google result that IS the named place in NYC (one per branch for chains), best
    first. If the post gave an address or street that fits one branch, only that one.
    `near`: search around this point (the post's other places) to surface the local branch."""
    hint = address or area_hint
    out = []
    lat, lng = near if near else (None, None)
    for p in await search(f"{name}, {hint}", lat, lng, radius_m=1500, limit=5):
        loc = p.get("location", {})
        if is_area(p) or not in_nyc(loc.get("latitude"), loc.get("longitude"), p.get("formattedAddress")):
            continue
        if name_matches(name, (p.get("displayName") or {}).get("text", "")):
            out.append(p)
    at_address = [
        p
        for p in out
        if address_matches(address, p.get("formattedAddress")) or address_matches(area_hint, p.get("formattedAddress"))
    ]
    if at_address:
        return at_address[:1]
    # "Russ & Daughters Cafe" is the cafe, not the "Russ & Daughters" shop down the street
    # (only when it narrows things down: branches that all share one name stay, for the branch picker)
    same_name = [p for p in out if _words((p.get("displayName") or {}).get("text", "")) == _words(name)]
    return same_name if same_name and len(same_name) < len(out) else out


async def verify_place(name: str, area_hint: str = "New York, NY", address: str | None = None) -> dict | None:
    """Best Google match for an extracted place name: inside NYC, a place rather than an area,
    AND actually the place named. Google returns its nearest guess when the exact place isn't
    found, so the top result alone could save the wrong restaurant into someone's trip."""
    branches = await find_branches(name, area_hint, address)
    return branches[0] if branches else None
