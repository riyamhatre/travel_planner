"""Learn tastes from a few swipes, so nobody has to swipe on everything.

- learn:     each member's likes and dislikes become a taste per feature (a cuisine, a
             price band, "museums"...). Liking one ramen place lifts other Japanese places.
- score:     how well a place nobody has voted on fits the group's learned tastes.
- pick_deck: the few cards most worth swiping: good options that are also different from
             each other and from what this member already voted on, so each swipe teaches more.

Plain arithmetic, no LLM: the same votes always give the same result.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TypeVar

from .models import Candidate, Neighborhood, Swipe

TASTE_WEIGHT = 1.0  # a strong learned taste is worth a bit less than one direct like
NOVELTY_WEIGHT = 1.0  # how much a card that teaches something new beats a slightly better-scored one
REPEAT_PENALTY = 0.4  # per card of the same group already in the deck: mixes food, cafes, activities

T = TypeVar("T", Candidate, Neighborhood)
Taste = dict[str, dict[str, float]]  # member -> feature -> -1 (dislikes) .. 1 (likes)


def features(item: Candidate | Neighborhood) -> list[str]:
    """What a vote on this card says about someone. Never "food" itself: skipping one
    restaurant doesn't mean skipping dinner."""
    if isinstance(item, Neighborhood):
        return [f"borough:{item.borough}", *sorted(f"tag:{t}" for t in item.tags)]
    if item.kind == "food":
        out = [f"cuisine:{item.cuisine}"] if item.cuisine else []
        if item.price_known:
            usd = item.cost_per_person_usd
            out.append("price:low" if usd <= 20 else "price:mid" if usd <= 40 else "price:high")
        return out
    return sorted(f"tag:{t}" for t in item.tags)


def learn(swipes: Iterable[Swipe]) -> Taste:
    """Only votes on places and events: skipping Midtown says nothing about museums."""
    latest = {(s.member, s.item_id): s for s in swipes if s.kind != "destination"}  # last swipe wins
    sums: dict[str, dict[str, list[int]]] = {}
    for s in latest.values():
        for f in s.features:
            sums.setdefault(s.member, {}).setdefault(f, []).append(-1 if s.action == "dislike" else 1)
    # +2: one swipe is a hint (0.33), several that agree are a pattern
    return {m: {f: sum(v) / (len(v) + 2) for f, v in by_f.items()} for m, by_f in sums.items()}


def score(c: Candidate, taste: Taste | None, n_members: int) -> float:
    """Averaged over the whole group, so the person who swipes most doesn't count more."""
    feats = features(c)
    if not taste or not feats:
        return 0.0
    fit = sum(sum(t.get(f, 0.0) for f in feats) / len(feats) for t in taste.values())
    return TASTE_WEIGHT * fit / max(n_members, 1)


def pick_deck(items: list[T], n: int, seen: Iterable[str], group: Callable[[T], str]) -> list[T]:
    """Pick up to n cards, one at a time. `seen`: features this member already voted on."""
    known = set(seen)
    left, deck, names, groups = list(items), [], set(), []

    def value(item: T) -> float:
        feats = features(item)
        novelty = sum(f not in known for f in feats) / len(feats) if feats else 0.0
        return item.score + NOVELTY_WEIGHT * novelty - REPEAT_PENALTY * groups.count(group(item))

    while left and len(deck) < n:
        best = max(left, key=value)
        left.remove(best)
        if best.name.lower() in names:
            continue  # another branch of a place that's already in the deck
        deck.append(best)
        names.add(best.name.lower())
        groups.append(group(best))
        known.update(features(best))
    return deck
