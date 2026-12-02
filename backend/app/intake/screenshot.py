"""Social import: screenshots, captions and links -> Google-verified NYC places.

Video support (stretch): extract keyframes with ffmpeg scene detection and pass
them in as images, plus a Whisper transcript as extra text. See video.py.
"""
from __future__ import annotations

from pydantic import BaseModel

from .. import llm, prompts
from ..models import Candidate
from ..tools import places
from .text import ExtractedPlace

# Google place types -> our candidate kinds
_KIND = [
    ({"restaurant", "food", "meal_takeaway", "bakery"}, "food"),
    ({"cafe", "coffee_shop"}, "cafe"),
    ({"bar", "night_club"}, "nightlife"),
]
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


def _kind_and_tags(types: list[str]) -> tuple[str, set[str]]:
    kind = "activity"
    for keys, k in _KIND:
        if keys & set(types):
            kind = k
            break
    tags: set[str] = set()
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
        kind, tags = _kind_and_tags(match.get("types", []))
        c = places.to_candidate(match, kind, tags, neighborhood_id=None, duration_h=1.25 if kind == "food" else 1.5)
        c.description = c.description or f"Saved from {e.source.lower()}"
        out.append(VerifiedPlace(extracted=e, verified=True, candidate=c))
    return out
