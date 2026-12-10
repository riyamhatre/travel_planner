"""TravelTogether API + UI.

UI:   GET /                  the app
      GET /health            health check (smoke tests)
      GET /join/{trip_id}    invite link (same app, opens the trip)
API:  POST /trips                         create a trip (organizer's preferences)
      GET  /trips/{id}                    trip state: members, votes, saves, itinerary
      POST /trips/{id}/members            a friend joins with their preferences
      POST /trips/{id}/submit             a friend is done choosing (the organizer builds)
      GET  /trips/{id}/destinations       ranked NYC neighborhoods to swipe on
      GET  /trips/{id}/places?hood=ID     places + events in a neighborhood to swipe on
      GET  /trips/{id}/deck               the few cards most worth swiping for one member
      GET  /trips/{id}/photo?item=ID      photo of a neighborhood or place
      POST /trips/{id}/swipes             like / dislike / save
      POST /trips/{id}/import             social links, captions, screenshots
      POST /trips/{id}/itinerary          build the day-by-day plan
      GET  /trips/{id}/swap?stop=ID       up to 3 places that could replace one stop
      POST /trips/{id}/swap               replace it
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import taste
from .agent.pipeline import build_itinerary, pick_day_neighborhoods, refresh_after_swap
from .config import get_settings
from .discovery import discover_places, load_neighborhoods, rank_neighborhoods
from .intake.social import import_places
from .models import Candidate, Itinerary, Member, Neighborhood, Swipe, TripRequest
from .notes import read_notes
from .scoring import score_candidate, score_neighborhood, vote_tally
from .store import get_store
from .swap import find_stop, swap_options
from .tools import places as google_places

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)
DECK_SIZE = {"destination": 5, "place": 8}  # cards per round; "Show more" deals another round
MAX_DECK_HOODS = 3  # long trips: search at most this many neighborhoods per round
app = FastAPI(title="TravelTogether", version="0.2.0")

STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def always_check_for_updates(request: Request, call_next):
    """Browsers may keep the page's files, but must ask if they changed. Otherwise people
    keep seeing the old app after a deploy."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith(("/static/", "/join/")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/", include_in_schema=False)
@app.get("/join/{trip_id}", include_in_schema=False)
def index(trip_id: str | None = None) -> HTMLResponse:
    """The page, with a fingerprint on its script and styles (app.js?v=1a2b3c4d). A changed file
    gets a new address, so a browser can't pair this page with an old saved copy."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "styles.css"):
        version = hashlib.sha256((STATIC_DIR / name).read_bytes()).hexdigest()[:8]
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={version}"')
    return HTMLResponse(html)


@app.get("/health")
@app.get("/healthz", include_in_schema=False)  # Cloud Run reserves paths ending in "z": use /health there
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
    return vote_tally(_swipes(trip))


def _swipes(trip: dict) -> list[Swipe]:
    return [Swipe(**s) for s in trip.get("swipes", [])]


def _find_item(trip: dict, item_id: str) -> Candidate | Neighborhood | None:
    """A neighborhood or place this trip has already looked up."""
    for n in trip.get("destinations") or []:
        if n["id"] == item_id:
            return Neighborhood(**n)
    for found in (trip.get("places") or {}).values():
        for c in found:
            if c["id"] == item_id:
                return Candidate(**c)
    return None


def _saved(trip: dict) -> list[Candidate]:
    return [Candidate(**c) for c in trip.get("saved", [])]


# ---- trips ---------------------------------------------------------------- #
@app.post("/trips")
async def create_trip(req: TripRequest) -> dict:
    req = await read_notes(req)  # the organizer's notes become settings once, here
    trip_id = await get_store().create(
        {
            "request": req.model_dump(mode="json"),
            "swipes": [],
            "saved": [],
            "destinations": None,
            "places": {},
            "itinerary": None,
        }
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
        "submitted": trip.get("submitted", []),  # members done choosing (the organizer builds after)
    }


@app.post("/trips/{trip_id}/members")
async def join_trip(trip_id: str, member: Member) -> dict:
    trip = await _trip(trip_id)
    req = _req(trip)
    if taken := next((m.name for m in req.members if m.name.lower() == member.name.lower()), None):
        raise HTTPException(409, f"{taken} is already on this trip. Add a last initial so friends can tell you apart.")
    req.members.append(member)
    # preferences changed: rankings must be rescored (travel times stay cached)
    await get_store().update(trip_id, {"request": req.model_dump(mode="json")})
    return {"members": [m.name for m in req.members], "budget_per_person_usd": req.budget_per_person_usd}


class SubmitRequest(BaseModel):
    member: str


@app.post("/trips/{trip_id}/submit")
async def submit_preferences(trip_id: str, body: SubmitRequest) -> dict:
    """A friend is done: preferences, swipes and imports are in. Only tells the organizer
    (who builds the plan); votes made afterwards still count."""
    trip = await _trip(trip_id)
    name = next((m.name for m in _req(trip).members if m.name.lower() == body.member.lower()), None)
    if not name:
        raise HTTPException(404, f"{body.member} isn't on this trip.")
    if name not in trip.get("submitted", []):
        await get_store().append(trip_id, "submitted", name)
    return {"submitted": [*dict.fromkeys([*trip.get("submitted", []), name])]}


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
    req, tally, learned = _req(trip), _tally(trip), taste.learn(_swipes(trip))
    saved_ids = {c.id for c in _saved(trip)}
    old = [Candidate(**c) for c in (trip.get("places") or {}).get(hood) or []]
    # search again after a friend joins with new interests, so they get cards for them too
    wanted = ",".join([*sorted(req.interests), "|", *req.cuisines[:3]])
    if old and (trip.get("places_for") or {}).get(hood) == wanted:
        found = old
        for c in found:
            c.score = score_candidate(c, req, tally, saved_ids, learned)
        return sorted(found, key=lambda c: c.score, reverse=True)
    known = {n["id"]: n for n in (trip.get("destinations") or [])}
    base = {n.id: n for n in load_neighborhoods()}
    if hood not in base:
        raise HTTPException(404, "Unknown neighborhood.")
    n = Neighborhood(**known[hood]) if hood in known else base[hood]
    found = await discover_places(req, n, tally, saved_ids, taste=learned)
    new_ids = {c.id for c in found}
    for c in old:  # friends may be swiping on these right now
        if c.id not in new_ids:
            c.score = score_candidate(c, req, tally, saved_ids, learned)
            found.append(c)
    places = {**(trip.get("places") or {}), hood: [c.model_dump(mode="json") for c in found]}
    places_for = {**(trip.get("places_for") or {}), hood: wanted}
    await get_store().update(trip_id, {"places": places, "places_for": places_for})
    return found


@app.get("/trips/{trip_id}/deck")
async def deck(trip_id: str, member: str, kind: Literal["destination", "place"], hood: str | None = None) -> dict:
    """A short round of cards this member hasn't voted on. Places come from `hood`, or from
    the neighborhoods the plan would use right now, so no swipe is spent on a place the
    group won't be near."""
    ranked = await destinations(trip_id)
    trip = await _trip(trip_id)
    mine = [s for s in _swipes(trip) if s.member == member]
    voted = {s.item_id for s in mine}
    seen = {f for s in mine if (s.kind == "destination") == (kind == "destination") for f in s.features}
    if kind == "destination":
        items = [n for n in ranked if n.id not in voted]
        cards = taste.pick_deck(items, DECK_SIZE[kind], seen, group=lambda n: n.borough)
    else:
        days = min(_req(trip).duration_days, MAX_DECK_HOODS)
        hoods = [hood] if hood else [n.id for n in pick_day_neighborhoods(ranked, _tally(trip), days)]
        pool: dict[str, Candidate] = {}
        for h in hoods:  # one at a time: each search is saved on the trip
            for c in await places_in(trip_id, h):
                if c.id not in voted and c.score > -50:  # -50: vetoed
                    pool.setdefault(c.id, c)
        items = list(pool.values())
        cards = taste.pick_deck(items, DECK_SIZE[kind], seen, group=lambda c: c.kind)
    return {"cards": [c.model_dump(mode="json") for c in cards], "more": len(items) > len(cards)}


@app.get("/trips/{trip_id}/photo", include_in_schema=False)
async def photo(trip_id: str, item: str) -> RedirectResponse:
    """Only photos of this trip's own cards, so the link can't be used to run up our Google bill."""
    found = _find_item(await _trip(trip_id), item)
    uri = None
    if found and found.photo_name:
        try:
            uri = await google_places.photo_uri(found.photo_name)
        except Exception as e:  # a missing photo must never break the card
            log.warning("photo unavailable for %s: %s", item, e)
    if not uri:
        raise HTTPException(404, "No photo.")
    return RedirectResponse(uri, headers={"Cache-Control": "private, max-age=1200"})


@app.post("/trips/{trip_id}/swipes")
async def swipe(trip_id: str, s: Swipe) -> dict:
    item = _find_item(await _trip(trip_id), s.item_id)
    s.features = taste.features(item) if item else []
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
    blobs = []
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    for f in images or []:
        data = await f.read()
        if len(data) > max_bytes:
            raise HTTPException(413, f"{f.filename} is larger than {get_settings().max_upload_mb} MB.")
        blobs.append(data)

    _, verified, notices = await import_places(text, blobs)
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
            422,
            f"No neighborhoods are within {req.max_travel_min} min of your start. "
            "Start a new trip with a longer ride time, under More options.",
        )
    itin = await build_itinerary(req, ranked, tally, _saved(trip), taste.learn(_swipes(trip)))
    await get_store().update(trip_id, {"itinerary": itin.model_dump(mode="json")})
    return itin


class SwapRequest(BaseModel):
    stop_id: str
    new_id: str
    built_at: datetime  # the plan this person was looking at


async def _swaps(trip: dict, stop_id: str, only: str | None = None) -> list[tuple[Candidate, Itinerary]]:
    itin = Itinerary(**trip["itinerary"]) if trip.get("itinerary") else None
    at = find_stop(itin, stop_id) if itin else None
    if not at:
        raise HTTPException(404, "That stop isn't in the plan anymore.")
    hoods = {n.id: n for n in load_neighborhoods()} | {
        n["id"]: Neighborhood(**n) for n in trip.get("destinations") or []
    }
    return await swap_options(
        itin, *at, _req(trip), list(hoods.values()), _tally(trip), _saved(trip), taste.learn(_swipes(trip)), only
    )


@app.get("/trips/{trip_id}/swap")
async def swap_choices(trip_id: str, stop: str) -> list[dict]:
    trip = await _trip(trip_id)
    found = await _swaps(trip, stop)
    return [
        {"candidate": c.model_dump(mode="json"), "total_cost_per_person_usd": p.total_cost_per_person_usd}
        for c, p in found
    ]


@app.post("/trips/{trip_id}/swap", response_model=Itinerary)
async def swap_stop(trip_id: str, body: SwapRequest) -> Itinerary:
    async def check_current() -> dict:
        trip = await _trip(trip_id)
        if not trip.get("itinerary") or Itinerary(**trip["itinerary"]).built_at != body.built_at:
            raise HTTPException(409, "A friend just changed the plan. Take a look at the new one, then try again.")
        return trip

    trip = await check_current()
    found = await _swaps(trip, body.stop_id, only=body.new_id)
    if not found:
        raise HTTPException(409, "That place doesn't fit anymore. Pick another one.")
    itin = await refresh_after_swap(found[0][1], _req(trip), _saved(trip))
    await check_current()  # checking routes takes a few seconds: don't overwrite a friend's change
    await get_store().update(trip_id, {"itinerary": itin.model_dump(mode="json")})
    return itin
