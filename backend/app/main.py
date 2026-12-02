"""TravelTogether API + UI.

UI:   GET /                  the app
      GET /join/{trip_id}    invite link (same app, opens the trip)
API:  POST /trips                         create a trip (organizer's preferences)
      GET  /trips/{id}                    trip state: members, votes, saves, itinerary
      POST /trips/{id}/members            a friend joins with their preferences
      GET  /trips/{id}/destinations       ranked NYC neighborhoods to swipe on
      GET  /trips/{id}/places?hood=ID     places + events in a neighborhood to swipe on
      POST /trips/{id}/swipes             like / dislike / save
      POST /trips/{id}/import             social links, captions, screenshots
      POST /trips/{id}/itinerary          build the day-by-day plan
"""
from __future__ import annotations

import logging
from collections import Counter
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .agent.pipeline import build_itinerary
from .config import get_settings
from .discovery import discover_places, load_neighborhoods, rank_neighborhoods
from .intake import links, screenshot
from .intake.text import ImportText, extract_from_text
from .models import Candidate, Itinerary, Member, Neighborhood, Swipe, TripRequest
from .scoring import score_candidate, score_neighborhood, vote_tally
from .store import get_store

logging.basicConfig(level=logging.INFO)
app = FastAPI(title="TravelTogether", version="0.2.0")

STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
@app.get("/join/{trip_id}", include_in_schema=False)
def index(trip_id: str | None = None) -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok", "env": get_settings().env}


# ---- helpers -------------------------------------------------------------- #
async def _trip(trip_id: str) -> dict:
    trip = await get_store().get(trip_id)
    if not trip:
        raise HTTPException(404, "Trip not found. Check the invite link.")
    return trip


def _req(trip: dict) -> TripRequest:
    return TripRequest(**trip["request"])


def _tally(trip: dict) -> dict[str, Counter]:
    return vote_tally([Swipe(**s) for s in trip.get("swipes", [])])


def _saved(trip: dict) -> list[Candidate]:
    return [Candidate(**c) for c in trip.get("saved", [])]


# ---- trips ---------------------------------------------------------------- #
@app.post("/trips")
async def create_trip(req: TripRequest) -> dict:
    trip_id = await get_store().create(
        {"request": req.model_dump(mode="json"), "swipes": [], "saved": [], "destinations": None, "places": {}, "itinerary": None}
    )
    return {"trip_id": trip_id, "invite_path": f"/join/{trip_id}"}


@app.get("/trips/{trip_id}")
async def get_trip(trip_id: str) -> dict:
    trip = await _trip(trip_id)
    req = _req(trip)
    names = {s["item_id"]: s.get("name") for s in trip.get("swipes", [])}
    return {
        "trip_id": trip_id,
        "request": trip["request"],
        "budget_per_person_usd": req.budget_per_person_usd,
        "votes": {k: {**dict(v), "name": names.get(k)} for k, v in _tally(trip).items()},
        "saved": trip.get("saved", []),
        "itinerary": trip.get("itinerary"),
    }


@app.post("/trips/{trip_id}/members")
async def join_trip(trip_id: str, member: Member) -> dict:
    trip = await _trip(trip_id)
    req = _req(trip)
    if any(m.name.lower() == member.name.lower() for m in req.members):
        req.members = [member if m.name.lower() == member.name.lower() else m for m in req.members]
    else:
        req.members.append(member)
    # preferences changed: rankings must be rescored (travel times stay cached)
    await get_store().update(trip_id, {"request": req.model_dump(mode="json")})
    return {"members": [m.name for m in req.members], "budget_per_person_usd": req.budget_per_person_usd}


# ---- discovery + votes ---------------------------------------------------- #
@app.get("/trips/{trip_id}/destinations", response_model=list[Neighborhood])
async def destinations(trip_id: str) -> list[Neighborhood]:
    trip = await _trip(trip_id)
    req, tally = _req(trip), _tally(trip)
    if trip.get("destinations"):
        hoods = [Neighborhood(**n) for n in trip["destinations"]]
        for n in hoods:
            n.score = score_neighborhood(n, req, tally)
        return sorted((n for n in hoods if n.score > -50), key=lambda n: n.score, reverse=True)
    hoods = await rank_neighborhoods(req, tally)
    await get_store().update(trip_id, {"destinations": [n.model_dump(mode="json") for n in hoods]})
    return hoods


@app.get("/trips/{trip_id}/places", response_model=list[Candidate])
async def places_in(trip_id: str, hood: str) -> list[Candidate]:
    trip = await _trip(trip_id)
    req, tally = _req(trip), _tally(trip)
    saved_ids = {c.id for c in _saved(trip)}
    cached = (trip.get("places") or {}).get(hood)
    if cached:
        found = [Candidate(**c) for c in cached]
        for c in found:
            c.score = score_candidate(c, req, tally, saved_ids)
        return sorted(found, key=lambda c: c.score, reverse=True)
    known = {n["id"]: n for n in (trip.get("destinations") or [])}
    base = {n.id: n for n in load_neighborhoods()}
    if hood not in base:
        raise HTTPException(404, "Unknown neighborhood.")
    n = Neighborhood(**known[hood]) if hood in known else base[hood]
    found = await discover_places(req, n, tally, saved_ids)
    places = dict(trip.get("places") or {})
    places[hood] = [c.model_dump(mode="json") for c in found]
    await get_store().update(trip_id, {"places": places})
    return found


@app.post("/trips/{trip_id}/swipes")
async def swipe(trip_id: str, s: Swipe) -> dict:
    await _trip(trip_id)
    await get_store().append(trip_id, "swipes", s.model_dump(mode="json"))
    trip = await _trip(trip_id)
    return {"item_id": s.item_id, "votes": dict(_tally(trip).get(s.item_id, Counter()))}


# ---- social import -------------------------------------------------------- #
@app.post("/trips/{trip_id}/import")
async def import_social(
    trip_id: str,
    text: str = Form(""),
    images: list[UploadFile] | None = File(None),
) -> dict:
    """`text` can hold TikTok/YouTube links and/or a pasted caption. `images` are screenshots."""
    await _trip(trip_id)
    notices: list[str] = []
    extracted = []

    urls, caption = links.split_links(text)
    for url in urls[:5]:
        try:
            extracted += await extract_from_text(await links.fetch_link_text(url))
        except links.LinkNotSupported as e:
            notices.append(str(e))
        except Exception:
            notices.append(f"Couldn't read {url}. Try a screenshot or paste the caption.")
    if caption:
        extracted += await extract_from_text(ImportText(text=caption, source="Pasted caption"))

    blobs = []
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    for f in images or []:
        data = await f.read()
        if len(data) > max_bytes:
            raise HTTPException(413, f"{f.filename} is larger than {get_settings().max_upload_mb} MB.")
        blobs.append(data)
    if blobs:
        extracted += await screenshot.extract_from_images(blobs, extra_text=caption)

    verified = await screenshot.verify_all(extracted)
    for v in verified:
        if v.verified and v.candidate:
            await get_store().append(trip_id, "saved", v.candidate.model_dump(mode="json"))
    return {"results": [v.model_dump(mode="json") for v in verified], "notices": notices}


# ---- itinerary ------------------------------------------------------------ #
@app.post("/trips/{trip_id}/itinerary", response_model=Itinerary)
async def make_itinerary(trip_id: str) -> Itinerary:
    trip = await _trip(trip_id)
    req, tally = _req(trip), _tally(trip)
    ranked = await destinations(trip_id)
    if not ranked:
        raise HTTPException(
            422, f"No neighborhoods are within {req.max_travel_min} min of your start. Raise the max travel time."
        )
    itin = await build_itinerary(req, ranked, tally, _saved(trip))
    await get_store().update(trip_id, {"itinerary": itin.model_dump(mode="json")})
    return itin
