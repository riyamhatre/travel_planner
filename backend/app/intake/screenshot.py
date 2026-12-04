"""Social import: screenshots, captions and links -> Google-verified NYC places.

Video support (stretch): extract keyframes with ffmpeg scene detection and pass
them in as images, plus a Whisper transcript as extra text. See video.py.
"""
from __future__ import annotations

import math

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


def _latlng(p: dict) -> tuple[float, float] | None:
    loc = p.get("location") or {}
    return (loc["latitude"], loc["longitude"]) if "latitude" in loc and "longitude" in loc else None


CLUSTER_KM = 2.0  # the post's other places must be this close together to count as "one area"


def _cluster(options: list[list[dict]]) -> list[tuple[float, float]]:
    """Locations of the post's unambiguous places, if there are 2+ and they're close together
    (a food-hall crawl). One place, or places spread across the city, say nothing about which
    branch of a chain the post means."""
    anchors = [ll for opts in options if len(opts) == 1 and (ll := _latlng(opts[0]))]
    if len(anchors) < 2:
        return []
    spread = max(math.dist((a[0], a[1] * 0.76), (b[0], b[1] * 0.76)) for a in anchors for b in anchors) * 111
    return anchors if spread <= CLUSTER_KM else []


def pick_branches(options: list[list[dict]]) -> list[dict | None]:
    """One Google place per extracted name. A chain with several matching branches and no
    address in the post gets the branch nearest the post's other places when those form one
    area (a Chelsea Market food crawl means the Chelsea Market Los Tacos); otherwise Google's
    best match."""
    anchors = _cluster(options)
    if not anchors:
        return [opts[0] if opts else None for opts in options]
    lat = sum(a[0] for a in anchors) / len(anchors)
    lng = sum(a[1] for a in anchors) / len(anchors)

    def dist(p: dict) -> float:
        ll = _latlng(p)
        return math.inf if ll is None else (ll[0] - lat) ** 2 + ((ll[1] - lng) * 0.76) ** 2  # 0.76 = cos(40.7°)

    return [None if not opts else opts[0] if len(opts) == 1 else min(opts, key=dist) for opts in options]


async def verify_all(extracted: list[ExtractedPlace]) -> list[VerifiedPlace]:
    out: list[VerifiedPlace] = []
    seen: set[str] = set()
    options = [await places.find_branches(e.name, e.area_hint or "New York, NY", e.address) for e in extracted]
    # A chain with several branches: Google's first page may not include the local one, so
    # search once more around the post's other places before picking.
    anchors = _cluster(options)
    if anchors:
        center = (sum(a[0] for a in anchors) / len(anchors), sum(a[1] for a in anchors) / len(anchors))
        for i, e in enumerate(extracted):
            if len(options[i]) > 1:
                nearby = await places.find_branches(e.name, e.area_hint or "New York, NY", e.address, near=center)
                known = {p["id"] for p in options[i]}
                options[i] += [p for p in nearby if p["id"] not in known]
    for e, match in zip(extracted, pick_branches(options), strict=True):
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
