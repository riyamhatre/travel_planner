"""Live events via RapidAPI "Real-Time Events Search".

This API returns no ticket prices, so event costs are marked unknown: they are
shown with a ticket link and flagged, never silently counted as free.
"""

from __future__ import annotations

import textwrap
from datetime import date, datetime

from ..config import get_settings
from ..models import Candidate, Fact
from .base import fetch_json
from .places import in_nyc

HOST = "real-time-events-search.p.rapidapi.com"
URL = f"https://{HOST}/search-events"


def _date_window(start: date) -> str:
    days_out = (start - date.today()).days
    if days_out <= 0:
        return "today"
    if days_out == 1:
        return "tomorrow"
    if days_out <= 7:
        return "week"
    if days_out <= 14:
        return "next_week"
    return "month"


async def _search(text: str, date_filter: str) -> list[dict]:
    data = await fetch_json(
        "GET",
        URL,
        params={"query": text, "date": date_filter, "is_virtual": "false", "start": 0},
        headers={"x-rapidapi-key": get_settings().rapidapi_key, "x-rapidapi-host": HOST},
        ttl=60 * 60,
    )
    return data.get("data", []) or []


async def events_search(area: str, start: date, end: date, query: str = "events") -> list[dict]:
    """Events in `area` (e.g. "Williamsburg, Brooklyn") between start and end dates."""
    date_filter = _date_window(start)
    events = await _search(f"{query} in {area}", date_filter)
    if not events:
        events = await _search(f"{query} in New York", date_filter)
    keep = []
    for e in events:
        st = (e.get("start_time") or "")[:10]
        if st and start.isoformat() <= st <= end.isoformat():
            keep.append(e)
    return keep


def to_candidate(e: dict, neighborhood_id: str | None) -> Candidate | None:
    venue = e.get("venue") or {}
    lat, lng = venue.get("latitude"), venue.get("longitude")
    if lat is not None and not in_nyc(lat, lng, venue.get("full_address")):
        return None  # outside the five boroughs
    try:
        start = datetime.fromisoformat((e.get("start_time") or "").replace(" ", "T"))
    except ValueError:
        return None
    eid = str(e.get("event_id") or e.get("name"))
    src = "Real-Time Events Search (RapidAPI)"
    url = e.get("link")
    thumb = e.get("thumbnail") or ""
    tickets = [t.get("link") for t in (e.get("ticket_links") or []) if t.get("link")]
    facts = [
        Fact(key=f"event.{eid[:12]}.name", value=e.get("name"), source=src, url=url),
        Fact(key=f"event.{eid[:12]}.start", value=e.get("start_time"), source=src, url=url),
        Fact(key=f"event.{eid[:12]}.venue", value=venue.get("name"), source=src, url=url),
    ]
    if tickets:
        facts.append(Fact(key=f"event.{eid[:12]}.tickets", value=tickets[0], source=src, url=tickets[0]))
    return Candidate(
        id=eid,
        name=e.get("name", "Event"),
        kind="event",
        tags={"entertainment"},
        neighborhood_id=neighborhood_id,
        lat=lat,
        lng=lng,
        address=venue.get("full_address"),
        cost_per_person_usd=0,
        price_known=False,
        duration_hours=2.0,
        fixed_start=start.replace(tzinfo=None),
        description=textwrap.shorten(e.get("description") or "", 200, placeholder="…", break_on_hyphens=False) or None,
        photo_url=thumb if thumb.startswith("https://") else None,
        ticket_url=tickets[0] if tickets else url,
        facts=facts,
    )
