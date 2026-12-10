"""Google Routes API: NYC subway / bus / walking directions.

Returns a `Leg` with step-by-step directions and real line colors from Google.
Fares: Google usually doesn't return one for NYC, so we fall back to the flat
MTA fare in app/data/fares.json (filled in by hand from MTA's site).
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ..config import get_settings
from ..models import Fact, Leg, Step, SubwayLine
from .base import fetch_json

URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
NY_TZ = ZoneInfo("America/New_York")
FARES_PATH = Path(__file__).resolve().parent.parent / "data" / "fares.json"
FIELDS = ",".join(
    [
        "routes.duration",
        "routes.travelAdvisory.transitFare",
        "routes.legs.steps.travelMode",
        "routes.legs.steps.staticDuration",
        "routes.legs.steps.transitDetails",
    ]
)
# Anything outside the MVP scope (subway, bus, walking only)
OUT_OF_SCOPE = ("path", "lirr", "long island rail", "metro-north", "nj transit", "amtrak", "ferry")

Place = str | tuple[float, float]  # an address, or (lat, lng)


def to_utc_rfc3339(dt: datetime) -> str:
    """Google needs a timezone. Naive datetimes are treated as New York time.
    Times in the past are moved to 5 minutes from now (Google rejects past times)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=NY_TZ)
    dt = dt.astimezone(UTC)
    soonest = datetime.now(UTC) + timedelta(minutes=5)
    return max(dt, soonest).strftime("%Y-%m-%dT%H:%M:%SZ")


def _waypoint(p: Place) -> dict:
    if isinstance(p, tuple):
        return {"location": {"latLng": {"latitude": p[0], "longitude": p[1]}}}
    return {"address": p}


async def compute_route(origin: Place, destination: Place, depart_at: datetime, mode: str = "TRANSIT") -> dict:
    body: dict = {"origin": _waypoint(origin), "destination": _waypoint(destination), "travelMode": mode}
    if mode == "TRANSIT":
        body["departureTime"] = to_utc_rfc3339(depart_at)
        body["transitPreferences"] = {"allowedTravelModes": ["SUBWAY", "BUS"]}
    data = await fetch_json(
        "POST",
        URL,
        json_body=body,
        headers={"X-Goog-Api-Key": get_settings().google_routes_api_key, "X-Goog-FieldMask": FIELDS},
        ttl=60 * 10,
    )
    routes = data.get("routes", [])
    return routes[0] if routes else {}


def subway_fare() -> dict | None:
    """The flat MTA fare from the hand-maintained table, or None if not filled in yet."""
    try:
        entry = json.loads(FARES_PATH.read_text())["subway_bus"]
    except (OSError, KeyError, json.JSONDecodeError):
        return None
    if entry.get("usd") is None:
        return None
    return {
        "usd": float(entry["usd"]),
        "agency": entry.get("agency"),
        "url": entry.get("source_url"),
        "transfer_min": entry.get("free_transfer_window_min"),
        "transfer_url": entry.get("transfer_source_url"),
        "cap_usd": entry.get("weekly_cap_usd"),
        "cap_days": entry.get("cap_days", 7),
        "cap_url": entry.get("cap_source_url"),
    }


def _minutes(duration: str | None) -> int:
    return round(int((duration or "0s").rstrip("s")) / 60)


def parse_leg(route: dict, from_name: str, to_name: str, key: str) -> Leg | None:
    """Turn a Routes response into a Leg with steps, fare and receipts."""
    if not route:
        return None
    src = "Google Routes"
    steps: list[Step] = []
    out_of_scope = False
    for leg in route.get("legs", []):
        for s in leg.get("steps", []):
            mins = _minutes(s.get("staticDuration"))
            td = s.get("transitDetails")
            if not td:
                # merge consecutive walking steps
                if steps and steps[-1].mode == "WALK":
                    steps[-1].minutes += mins
                else:
                    steps.append(Step(mode="WALK", minutes=mins))
                continue
            line = td.get("transitLine", {})
            vehicle = (line.get("vehicle") or {}).get("type", "")
            agency = ((line.get("agencies") or [{}])[0]).get("name", "")
            stop = td.get("stopDetails", {})
            name = line.get("nameShort") or line.get("name") or ""
            if any(x in f"{agency} {name}".lower() for x in OUT_OF_SCOPE):
                out_of_scope = True
            mode = "SUBWAY" if vehicle in ("SUBWAY", "METRO_RAIL") else "BUS" if "BUS" in vehicle else "OTHER"
            steps.append(
                Step(
                    mode=mode,
                    minutes=mins,
                    line=SubwayLine(
                        name=name, color=line.get("color"), text_color=line.get("textColor"), vehicle=vehicle
                    ),
                    from_stop=(stop.get("departureStop") or {}).get("name"),
                    to_stop=(stop.get("arrivalStop") or {}).get("name"),
                    stops=td.get("stopCount"),
                    headsign=td.get("headsign"),
                    agency=agency,
                )
            )

    duration = _minutes(route.get("duration"))
    facts = [Fact(key=f"{key}.duration_min", value=duration, source=src)]
    rides = sum(1 for s in steps if s.mode in ("SUBWAY", "BUS"))
    fare: float | None
    if rides == 0:
        fare = 0.0  # walking only
        facts.append(Fact(key=f"{key}.fare_usd", value=0, source="Walking route (Google Routes)"))
    elif g := route.get("travelAdvisory", {}).get("transitFare"):
        fare = round(int(g.get("units", 0)) + g.get("nanos", 0) / 1e9, 2)
        facts.append(Fact(key=f"{key}.fare_usd", value=fare, source=src))
    elif f := subway_fare():
        # One full fare per leg while planning (never too low). Once the day is planned,
        # app/fares.py re-charges every ride with MTA's free-transfer and weekly-cap rules.
        fare = f["usd"]
        facts.append(Fact(key=f"{key}.fare_usd", value=fare, source=f"{f['agency']} fare table", url=f["url"]))
    else:
        fare = None

    for i, s in enumerate(steps):
        if s.line:
            facts.append(
                Fact(
                    key=f"{key}.step{i}",
                    value=f"{s.line.name} from {s.from_stop} to {s.to_stop}, {s.stops} stops, {s.minutes} min",
                    source=src,
                )
            )
    return Leg(
        from_name=from_name,
        to_name=to_name,
        duration_min=duration,
        fare_usd=fare,
        steps=steps,
        out_of_scope=out_of_scope,
        facts=facts,
    )


# Walking beats a short ride: no fare, no waiting. Walk if it's this short, or
# not much slower than transit.
WALK_ALWAYS_MIN = 15
WALK_EXTRA_OK_MIN = 6
WALK_CHECK_KM = 2.0  # only check walking for short straight-line distances


def km_between(a: Place, b: Place) -> float | None:
    if not (isinstance(a, tuple) and isinstance(b, tuple)):
        return None
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


async def directions(origin: Place, destination: Place, depart_at: datetime, from_name: str, to_name: str, key: str):
    """Best leg between two points: walking when it's short enough, else subway/bus."""
    walk = None
    km = km_between(origin, destination)
    if km is not None and km <= WALK_CHECK_KM:
        walk = parse_leg(await compute_route(origin, destination, depart_at, "WALK"), from_name, to_name, key)
        if walk and walk.duration_min <= WALK_ALWAYS_MIN:
            return walk
    transit = parse_leg(await compute_route(origin, destination, depart_at), from_name, to_name, key)
    if walk and (not transit or walk.duration_min <= transit.duration_min + WALK_EXTRA_OK_MIN):
        return walk
    return transit
