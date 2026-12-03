"""Group preference scoring: interests, cuisines, vetoes, votes and social saves."""
from __future__ import annotations

from collections import Counter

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


def _vetoed(req: TripRequest, name: str, tags: set[str]) -> bool:
    for m in req.members:
        veto = (m.veto or "").lower()
        if veto and (any(t in veto for t in tags) or name.lower() in veto):
            return True
    return False


def score_neighborhood(n: Neighborhood, req: TripRequest, tally: dict[str, Counter]) -> float:
    if _vetoed(req, n.name, set(n.tags)):
        return VETO
    interest_hits = 0.0
    for m in req.members:
        wanted = {i.value for i in m.interests}
        interest_hits += len(wanted & set(n.tags)) / max(len(wanted), 1)
    score = interest_hits / len(req.members) * 3
    if n.travel_min is not None:
        score -= n.travel_min / req.max_travel_min  # closer is better
    return round(score + vote_score(tally.get(n.id)), 3)


def score_candidate(c: Candidate, req: TripRequest, tally: dict[str, Counter], saved_ids: set[str]) -> float:
    if _vetoed(req, c.name, c.tags):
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
    return round(score + vote_score(tally.get(c.id)), 3)


def member_fit(selected: list[Candidate], req: TripRequest) -> dict[str, float]:
    """Share of the itinerary's stops that match each member's interests (0..1)."""
    if not selected:
        return {m.name: 0.0 for m in req.members}
    out = {}
    for m in req.members:
        wanted = {i.value for i in m.interests}
        hits = sum(1 for c in selected if c.tags & wanted)
        out[m.name] = round(hits / len(selected), 2)
    return out
