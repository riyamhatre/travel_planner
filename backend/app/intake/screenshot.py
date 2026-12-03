"""Social import: screenshots, captions and links -> Google-verified NYC places.

Video support (stretch): extract keyframes with ffmpeg scene detection and pass
them in as images, plus a Whisper transcript as extra text. See video.py.
"""
from __future__ import annotations

from pydantic import BaseModel

from .. import llm, prompts
from ..models import Candidate
from ..tools import places, prices
from .text import ExtractedPlace

_TAGS = {
    "food": {"food"},
    "cafe": {"cafes"},
    "nightlife": {"nightlife"},
    "park": {"nature"},
    "museum": {"museums"},
    "art_gallery": {"museums"},
    "store": {"shopping"},
    "shopping_mall": {"shopping"},
    "tourist_attraction": {"entertainment"},
}


class VerifiedPlace(BaseModel):
    extracted: ExtractedPlace
    verified: bool
    candidate: Candidate | None = None


async def extract_from_images(images: list[bytes], extra_text: str = "") -> list[ExtractedPlace]:
    prompt = "Identify the NYC places in these images."
    if extra_text:
        prompt += f"\nCaption or transcript:\n{extra_text}"
    data = await llm.json_vision(prompts.EXTRACT_PLACES_SYSTEM, prompt, images)
    return [ExtractedPlace(**p, source="Screenshot") for p in data.get("places", [])]


def _kind_of(t: str) -> str | None:
    if t in {"cafe", "coffee_shop", "tea_house"} or t.endswith("_cafe"):
        return "cafe"
    if t in {"bar", "night_club", "pub"} or t.endswith(("_bar", "_pub")):
        return "nightlife"
    if t in {"restaurant", "food", "meal_takeaway", "bakery"} or t.endswith("_restaurant"):
        return "food"
    return None


def _kind_and_tags(types: list[str], primary: str | None = None) -> tuple[str, set[str]]:
    # Google's primary type is the place's main category (Dead Rabbit: a bar, even
    # though it also lists "restaurant"). Without it, check cafe before food: cafes
    # almost always also carry the "food" type.
    kind = (primary and _kind_of(primary)) or next(
        (k for k in ("cafe", "food", "nightlife") if any(_kind_of(t) == k for t in types)), "activity"
    )
    tags: set[str] = set(_TAGS.get(kind, set()))
    for t in types:
        tags |= _TAGS.get(t, set())
    return kind, tags or {"entertainment"}


async def verify_all(extracted: list[ExtractedPlace]) -> list[VerifiedPlace]:
    out: list[VerifiedPlace] = []
    seen: set[str] = set()
    for e in extracted:
        match = await places.verify_place(e.name, e.area_hint or "New York, NY")
        if not match:
            out.append(VerifiedPlace(extracted=e, verified=False))
            continue
        if match["id"] in seen:
            continue
        seen.add(match["id"])
        kind, tags = _kind_and_tags(match.get("types", []), match.get("primaryType"))
        c = places.to_candidate(match, kind, tags, neighborhood_id=None, duration_h=1.25 if kind == "food" else 1.5)
        c.description = c.description or f"Saved from {e.source.lower()}"
        out.append(VerifiedPlace(extracted=e, verified=True, candidate=c))
    await prices.fill_missing_prices([v.candidate for v in out if v.candidate])
    return out
