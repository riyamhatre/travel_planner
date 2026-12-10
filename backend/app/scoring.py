"""Group preference scoring: interests, cuisines, vetoes, votes and social saves."""

from __future__ import annotations

import re
from collections import Counter

from . import taste as tastes
from .models import Candidate, Neighborhood, Swipe, TripRequest

SAVED_BONUS = 1.5  # someone imported this from social media
LIKE_WEIGHT = 1.0
SAVE_WEIGHT = 0.5
DISLIKE_WEIGHT = -1.25
VETO = -100.0  # effectively removes it


def vote_tally(swipes: list[Swipe]) -> dict[str, Counter]:
    """item_id -> Counter({"like": n, "dislike": n, "save": n}); last swipe per member wins."""
    latest: dict[tuple[str, str], str] = {}
    for s in swipes:
        latest[(s.item_id, s.member)] = s.action
    tally: dict[str, Counter] = {}
    for (item_id, _member), action in latest.items():
        tally.setdefault(item_id, Counter())[action] += 1
    return tally


def vote_score(tally: Counter | None) -> float:
    if not tally:
        return 0.0
    return tally["like"] * LIKE_WEIGHT + tally["save"] * SAVE_WEIGHT + tally["dislike"] * DISLIKE_WEIGHT


# Everyday words people type in a veto -> the app's interest tags ("no bars" = no nightlife)
VETO_SYNONYMS = {
    "bar": "nightlife",
    "bars": "nightlife",
    "pub": "nightlife",
    "pubs": "nightlife",
    "club": "nightlife",
    "clubs": "nightlife",
    "clubbing": "nightlife",
    "drinking": "nightlife",
    "drinks": "nightlife",
    "museum": "museums",
    "gallery": "museums",
    "galleries": "museums",
    "park": "nature",
    "parks": "nature",
    "hiking": "nature",
    "outdoors": "nature",
    "shop": "shopping",
    "shops": "shopping",
    "stores": "shopping",
    "malls": "shopping",
    "cafe": "cafes",
    "coffee": "cafes",
}


def veto_terms(veto: str | None) -> set[str]:
    """Whole words of a veto plus the tags they mean. Whole words, so 'no seafood'
    doesn't veto 'food', and 'no bars' does veto nightlife."""
    words = set(re.findall(r"[a-z]+", (veto or "").lower()))
    return words | {VETO_SYNONYMS[w] for w in words if w in VETO_SYNONYMS}


def _names_in(veto: str, name: str) -> bool:
    """The veto mentions this place or neighborhood by name ('not Williamsburg please')."""
    return bool(name.strip()) and re.search(rf"(?<![a-z0-9]){re.escape(name.lower())}(?![a-z0-9])", veto) is not None


def vetoes(req: TripRequest) -> list[str]:
    """Everyone's veto, plus what the organizer's notes say to avoid, lowercased."""
    avoid = req.note_rules.avoid if req.note_rules else []
    return [v.lower() for v in [*(m.veto for m in req.members), *avoid] if v]


def _vetoed(req: TripRequest, name: str, tags: set[str], cuisine: str | None = None) -> bool:
    for veto in vetoes(req):
        terms = veto_terms(veto)
        if terms & set(tags) or (cuisine and cuisine.lower() in terms) or _names_in(veto, name):
            return True
    return False


def score_neighborhood(n: Neighborhood, req: TripRequest, tally: dict[str, Counter]) -> float:
    """A neighborhood is removed only when a veto names it ("not Williamsburg"). Its tags say
    what it HAS, not what it is: "no bars" means no bar in the plan (stops are vetoed one by
    one in score_candidate), not "never go to the West Village". A neighborhood that has the
    vetoed thing ranks a bit lower instead, like one dislike."""
    if any(_names_in(v, n.name) for v in vetoes(req)):
        return VETO
    interest_hits = 0.0
    for m in req.members:
        wanted = {i.value for i in m.interests}
        interest_hits += len(wanted & set(n.tags)) / max(len(wanted), 1)
    score = interest_hits / len(req.members) * 3
    if n.travel_min is not None:
        score -= n.travel_min / req.max_travel_min  # closer is better
    vetoed_tags = sum(len(veto_terms(v) & set(n.tags)) for v in vetoes(req))
    score += vetoed_tags * DISLIKE_WEIGHT
    return round(score + vote_score(tally.get(n.id)), 3)


def score_candidate(
    c: Candidate, req: TripRequest, tally: dict[str, Counter], saved_ids: set[str], taste: tastes.Taste | None = None
) -> float:
    if _vetoed(req, c.name, c.tags, c.cuisine):
        return VETO
    score = 0.0
    for m in req.members:
        wanted = {i.value for i in m.interests}
        score += len(c.tags & wanted) / max(len(req.members), 1)
        # cuisine from Google's place type, so "Nan Xiang" counts as chinese even though
        # its name doesn't say so (name matching alone favored places like "X Pizza")
        if c.kind == "food" and any(cu.lower() == c.cuisine or cu.lower() in c.name.lower() for cu in m.cuisines):
            score += 0.5 / len(req.members)
    if c.rating:
        score += (c.rating - 4.0) * 0.5  # small nudge toward well-rated places
    if c.id in saved_ids:
        score += SAVED_BONUS
    score += tastes.score(c, taste, len(req.members))
    return round(score + vote_score(tally.get(c.id)), 3)


def member_fit(selected: list[Candidate], req: TripRequest) -> dict[str, float]:
    """Share of the itinerary's stops that match each member's interests (0..1).
    Someone who picked nothing is happy with anything."""
    if not selected:
        return {m.name: 0.0 for m in req.members}
    out = {}
    for m in req.members:
        wanted = {i.value for i in m.interests}
        hits = sum(1 for c in selected if c.tags & wanted or not wanted)
        out[m.name] = round(hits / len(selected), 2)
    return out
