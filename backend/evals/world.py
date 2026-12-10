"""A fake, deterministic NYC for offline evals.

Only the lowest layer is faked: raw Google Places / Routes, events, web price
lookups, weather and the LLM. Everything above it (neighborhood ranking,
discovery, scoring, scheduling, fares, the verifier) is the app's real code, so
the eval tests what ships.

Places are generated per neighborhood from the search text the app sends
("thai restaurants in Harlem, Manhattan, New York"), so new neighborhoods,
cuisines and interests work without editing this file. A scenario can add its
own places and events (`world.places`, `world.events`) for special cases: a
social save across town, a museum closed on Mondays, a $200 tasting menu...

Travel time model: straight-line km between two points, walking under 1 km,
otherwise subway at roughly 6 min + 3.2 min/km, $3 fare.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from contextlib import ExitStack, contextmanager
from datetime import date, timedelta
from typing import Any
from unittest.mock import patch

from app import llm, notes, prompts
from app.models import Fact, Leg, Step, SubwayLine
from app.tools import base, events, places, prices, routes, weather

HOODS: dict[str, tuple[float, float]] = {
    "west-village": (40.7347, -74.0037),
    "soho": (40.7233, -74.0030),
    "lower-east-side": (40.7150, -73.9843),
    "chinatown": (40.7158, -73.9970),
    "chelsea": (40.7465, -74.0014),
    "midtown": (40.7549, -73.9840),
    "upper-west-side": (40.7870, -73.9754),
    "upper-east-side": (40.7736, -73.9566),
    "harlem": (40.8116, -73.9465),
    "dumbo": (40.7033, -73.9881),
    "williamsburg": (40.7081, -73.9571),
    "park-slope": (40.6710, -73.9814),
    "bushwick": (40.6944, -73.9213),
    "coney-island": (40.5755, -73.9707),
    "astoria": (40.7644, -73.9235),
    "long-island-city": (40.7447, -73.9485),
    "flushing": (40.7675, -73.8331),
    "arthur-avenue": (40.8546, -73.8880),
    "st-george": (40.6437, -74.0736),
}
DEFAULT_HOOD_CENTER = (40.7549, -73.9840)  # a neighborhood added later without coordinates here

START_LOCATIONS: dict[str, tuple[float, float]] = {
    "columbia university": (40.8075, -73.9626),
    "times square": (40.7580, -73.9855),
    "union square": (40.7359, -73.9911),
    "grand central": (40.7527, -73.9772),
    "barclays center": (40.6826, -73.9754),
}

PRICE_LEVELS = places.PRICE_LEVELS  # index 0 = $, 3 = $$$$
DAILY = [0, 1, 2, 3, 4, 5, 6]  # Google days: 0 = Sunday


def _h(*parts: Any) -> int:
    """Stable hash (Python's hash() changes between runs)."""
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:8], 16)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def place_id(name: str) -> str:
    """Fake Google place id. Scenarios refer to places by name; votes use this id."""
    return "fake-" + slug(name)


def _periods(days: list[int], open_: str, close: str) -> list[dict]:
    oh, om = map(int, open_.split(":"))
    ch, cm = map(int, close.split(":"))
    overnight = (ch, cm) <= (oh, om)
    return [
        {
            "open": {"day": d, "hour": oh, "minute": om},
            "close": {"day": (d + 1) % 7 if overnight else d, "hour": ch, "minute": cm},
        }
        for d in days
    ]


def _google_place(
    name: str,
    lat: float,
    lng: float,
    types: list[str],
    *,
    primary: str | None = None,
    price_level: int | None = None,
    price_usd: float | None = None,
    rating: float | None = None,
    hours: dict | None = None,
    address: str | None = None,
) -> dict:
    """A dict shaped like a Places API (New) result, so the app's real parser runs."""
    p: dict[str, Any] = {
        "id": place_id(name),
        "displayName": {"text": name},
        "formattedAddress": address or f"{_h(name) % 400 + 1} Fake St, New York, NY 100{_h(name) % 90 + 10}, USA",
        "location": {"latitude": lat, "longitude": lng},
        "types": types,
        "primaryType": primary or types[0],
        "rating": rating,
        "userRatingCount": 100 + _h(name, "n") % 2000,
        "googleMapsUri": f"https://maps.example/{place_id(name)}",
    }
    if price_level is not None:
        p["priceLevel"] = PRICE_LEVELS[price_level - 1]
    if price_usd is not None:
        p["priceRange"] = {"endPrice": {"units": str(int(price_usd))}}
    if hours:
        p["regularOpeningHours"] = {
            "periods": _periods(hours.get("days", DAILY), hours["open"], hours["close"]),
            "weekdayDescriptions": [f"{hours['open']}-{hours['close']}"],
        }
    return p


def _near(center: tuple[float, float], *seed: Any) -> tuple[float, float]:
    """A point within ~700 m of the neighborhood center."""
    a = _h(*seed, "a") % 1000 / 1000 * 2 * math.pi
    r = 0.002 + _h(*seed, "r") % 1000 / 1000 * 0.004
    return round(center[0] + r * math.sin(a), 6), round(center[1] + r * math.cos(a) * 1.3, 6)


class FakeWorld:
    def __init__(self, scenario: dict, hood_names: dict[str, str]):
        self.scenario = scenario
        self.hood_by_name = {v.lower(): k for k, v in hood_names.items()}
        world = scenario.get("world", {})
        self.extra_places: list[dict] = world.get("places", [])
        self.events: list[dict] = world.get("events", [])
        self.llm_bad_drafts = int(world.get("llm_bad_drafts", 0))  # ungrounded first drafts, to test the retry
        self.llm_calls = 0
        self.start = date.fromisoformat(scenario["request"]["start_date"])

    # ---- geography ------------------------------------------------------- #
    def center(self, hood_id: str) -> tuple[float, float]:
        return HOODS.get(hood_id, DEFAULT_HOOD_CENTER)

    def coords(self, p: Any) -> tuple[float, float]:
        if isinstance(p, tuple):
            return p
        low = str(p).lower()
        for key, c in START_LOCATIONS.items():
            if key in low:
                return c
        return START_LOCATIONS["times square"]

    def _hood_in(self, text: str) -> str | None:
        """'thai restaurants in Harlem, Manhattan, New York' -> 'harlem'."""
        m = re.search(r" in (.+?), ", text)
        return self.hood_by_name.get(m.group(1).lower()) if m else None

    # ---- Places ---------------------------------------------------------- #
    def _extra(self, spec: dict) -> dict:
        center = self.center(spec.get("hood", "midtown"))
        lat, lng = spec.get("lat"), spec.get("lng")
        if lat is None:
            lat, lng = _near(center, spec["name"])
        return _google_place(
            spec["name"],
            lat,
            lng,
            spec.get("types", ["tourist_attraction"]),
            primary=spec.get("primary"),
            price_level=spec.get("price_level"),
            price_usd=spec.get("price_usd"),
            rating=spec.get("rating", 4.5),
            hours=spec.get("hours"),
            address=spec.get("address"),
        )

    def _generated(self, hood: str, what: str, cuisine: str | None, max_price_level: int | None) -> list[dict]:
        c = self.center(hood)
        title = hood.replace("-", " ").title()
        out: list[dict] = []

        def add(name: str, types: list[str], **kw: Any) -> None:
            lat, lng = _near(c, name)
            kw.setdefault("rating", round(3.9 + _h(name, "rt") % 10 / 10, 1))
            out.append(_google_place(name, lat, lng, types, **kw))

        if what == "restaurants":
            mix = [cuisine] * 3 if cuisine else ["italian", "american", "mexican", "korean"]
            for i, cu in enumerate(mix):
                name = f"{title} {cu.title()} {['Kitchen', 'House', 'Table', 'Diner'][i]}"
                lvl = 1 + _h(name, "lvl") % 3
                closed_monday = _h(name, "mon") % 4 == 0
                add(
                    name,
                    [f"{cu}_restaurant", "restaurant", "food"],
                    price_level=lvl,
                    hours={"days": [0, 2, 3, 4, 5, 6] if closed_monday else DAILY, "open": "11:30", "close": "22:00"},
                )
        elif what == "cafes":
            for suffix in ("Coffee", "Espresso Bar", "Tea Room"):
                add(
                    f"{title} {suffix}",
                    ["cafe", "food"],
                    primary="cafe",
                    price_level=1,
                    hours={"open": "07:00", "close": "18:00"},
                )
        elif what == "parks and gardens":
            for suffix in ("Park", "Community Garden"):
                add(f"{title} {suffix}", ["park"])
        elif what == "museums":
            add(
                f"Museum of {title}",
                ["museum", "tourist_attraction"],
                price_usd=30,
                hours={"days": [0, 3, 4, 5, 6], "open": "10:00", "close": "17:00"},
            )  # closed Mon + Tue
            add(
                f"{title} Historical Society",
                ["museum"],  # no price listed: the app assumes a typical one
                hours={"open": "10:00", "close": "17:30"},
            )
        elif what == "shops and markets":
            add(f"{title} Market", ["market", "store"], price_level=1, hours={"open": "09:00", "close": "19:00"})
            add(f"{title} Vintage", ["store"], hours={"days": [0, 2, 3, 4, 5, 6], "open": "11:00", "close": "19:00"})
        elif what == "things to do":
            add(f"{title} Escape Room", ["tourist_attraction"], price_usd=40, hours={"open": "12:00", "close": "23:00"})
            add(
                f"{title} Walking Tour", ["tourist_attraction"], price_usd=25, hours={"open": "10:00", "close": "16:00"}
            )
        elif what == "bars":
            for suffix in ("Tavern", "Cocktail Club", "Wine Bar"):
                add(
                    f"{title} {suffix}",
                    ["bar"],
                    primary="bar",
                    price_level=2,
                    hours={"open": "17:00", "close": "02:00"},
                )
        if max_price_level:
            out = [p for p in out if "priceLevel" not in p or PRICE_LEVELS.index(p["priceLevel"]) < max_price_level]
        return out

    async def places_search(self, query: str, lat=None, lng=None, radius_m=1500, max_price_level=None, limit=10):
        q = query.strip()
        # Named lookups: a scenario's own places (social saves) or a neighborhood center
        for spec in self.extra_places:
            if q.lower().startswith(spec["name"].lower()):
                return [self._extra(spec)]
        if limit <= 3 and " in " not in q:
            first = q.split(",")[0].lower()
            if first in self.hood_by_name:
                lat_, lng_ = self.center(self.hood_by_name[first])
                return [
                    {
                        "id": f"hood-{first}",
                        "displayName": {"text": first},
                        "location": {"latitude": lat_, "longitude": lng_},
                    }
                ]
            return []  # verify_place on something that doesn't exist
        hood = self._hood_in(q)
        if not hood:
            return []
        what = q.split(" in ")[0].lower()
        cuisine = None
        if what.endswith("restaurants") and what != "restaurants":
            cuisine, what = what.removesuffix(" restaurants").strip(), "restaurants"
        found = self._generated(hood, what, cuisine, max_price_level)
        kind_types = {
            "restaurants": "restaurant",
            "cafes": "cafe",
            "parks and gardens": "park",
            "museums": "museum",
            "shops and markets": "store",
            "things to do": "tourist_attraction",
            "bars": "bar",
        }
        wanted_type = kind_types.get(what)
        for spec in self.extra_places:  # scenario places show up in matching searches in their neighborhood
            if spec.get("hood") == hood and wanted_type and any(wanted_type in t for t in spec.get("types", [])):
                found.append(self._extra(spec))
        return found[:limit]

    # ---- Routes ---------------------------------------------------------- #
    async def directions(self, origin, destination, depart_at, from_name, to_name, key):
        a, b = self.coords(origin), self.coords(destination)
        km = routes.km_between(a, b) or 0.0
        if km <= 1.0:
            mins, fare, steps = round(km * 13) + 1, 0.0, [Step(mode="WALK", minutes=round(km * 13) + 1)]
        else:
            mins = round(6 + km * 3.2)
            fare = 3.0
            line = "A" if _h(from_name, to_name) % 2 else "4"
            steps = [
                Step(mode="WALK", minutes=4),
                Step(mode="SUBWAY", minutes=mins - 6, line=SubwayLine(name=line)),
                Step(mode="WALK", minutes=2),
            ]
        facts = [
            Fact(key=f"leg.{key}.duration_min", value=mins, source="Fake routes (offline eval)"),
            Fact(key=f"leg.{key}.km", value=round(km, 1), source="Fake routes (offline eval)"),
        ]
        return Leg(
            from_name=from_name, to_name=to_name, duration_min=mins, fare_usd=fare or None, steps=steps, facts=facts
        )

    # ---- Events ---------------------------------------------------------- #
    async def events_search(self, area: str, start: date, end: date, query: str = "events"):
        hood = self.hood_by_name.get(area.split(",")[0].strip().lower())
        out = []
        for e in self.events:
            if e.get("hood") != hood:
                continue
            day = self.start + timedelta(days=e.get("day_offset", 0))
            lat, lng = _near(self.center(hood), e["name"])
            out.append(
                {
                    "event_id": "evt-" + slug(e["name"]),
                    "name": e["name"],
                    "start_time": f"{day.isoformat()} {e.get('time', '19:00')}:00",
                    "venue": {
                        "name": e.get("venue", "Fake Hall"),
                        "latitude": lat,
                        "longitude": lng,
                        "full_address": "1 Fake Ave, New York, NY 10001",
                    },
                    "link": "https://events.example/" + slug(e["name"]),
                }
            )
        return out

    # ---- LLM ------------------------------------------------------------- #
    async def json_chat(self, system: str, user: str, model: str | None = None) -> dict:
        self.llm_calls += 1
        if system == prompts.READ_NOTES_SYSTEM:  # the scenario says what the AI would read from its notes
            if "notes_answer" not in self.scenario.get("world", {}):
                raise RuntimeError("Scenario has request.notes but no world.notes_answer for the offline AI")
            return self.scenario["world"]["notes_answer"]
        if system != prompts.NARRATE_SYSTEM:
            return {}
        payload, _ = json.JSONDecoder().raw_decode(user)
        areas = list(dict.fromkeys(d["area"] for d in payload["days"]))
        names = [s for d in payload["days"] for s in d["stops"]][:2]
        text = f"A plan around {', '.join(areas)}" + (f", with stops like {' and '.join(names)}" if names else "") + "."
        text += f" Total per person: ${payload['total_usd']}."
        if self.llm_calls <= self.llm_bad_drafts:
            text += " Expect a 4.9-star brunch for $17."  # numbers that are in no Fact
        return {"title": f"{len(payload['days'])} days in NYC", "narrative": text}


class _OfflineSettings:
    openai_api_key = "offline"


async def _no_price(*a, **k):
    return None


async def _no_weather(*a, **k):
    return []


def _no_network(*a, **k):
    raise RuntimeError("Offline eval tried to call a real API. Fake it in evals/world.py.")


@contextmanager
def offline(scenario: dict, hood_names: dict[str, str]):
    """Swap every external call for the fake world while the block runs."""
    w = FakeWorld(scenario, hood_names)
    with ExitStack() as stack:
        stack.enter_context(patch.object(base, "_redis", False))
        for mod in (places, routes, events, weather, prices):
            if hasattr(mod, "fetch_json"):
                stack.enter_context(patch.object(mod, "fetch_json", _no_network))
        stack.enter_context(patch.object(places, "search", w.places_search))
        stack.enter_context(patch.object(routes, "directions", w.directions))
        stack.enter_context(patch.object(events, "events_search", w.events_search))
        stack.enter_context(patch.object(prices, "lookup_price", _no_price))
        stack.enter_context(patch.object(weather, "daily_forecast", _no_weather))
        stack.enter_context(patch.object(llm, "json_chat", w.json_chat))
        stack.enter_context(patch.object(notes, "get_settings", lambda: _OfflineSettings()))  # "has a key": read notes
        stack.enter_context(patch.object(llm, "json_vision", _no_network))
        yield w
