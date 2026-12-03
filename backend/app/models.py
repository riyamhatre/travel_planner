"""Core data models for TravelTogether.

The key idea: every factual value the app shows (price, travel time, rating,
opening hours) is a `Fact` with a source and a fetch timestamp. The LLM is
never allowed to introduce a number that isn't backed by a Fact.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------
class Fact(BaseModel):
    """A single grounded value with its source ("receipt")."""

    key: str  # e.g. "leg.0-1.duration_min", "place.<id>.rating"
    value: Any
    source: str  # e.g. "Google Places", "Google Routes", "MTA fare table"
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    url: str | None = None


# ---------------------------------------------------------------------------
# Trip setup
# ---------------------------------------------------------------------------
class Interest(str, Enum):
    food = "food"
    cafes = "cafes"
    nature = "nature"
    museums = "museums"
    shopping = "shopping"
    entertainment = "entertainment"
    nightlife = "nightlife"


class Member(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    budget_cap_usd: float = Field(gt=0)
    interests: list[Interest] = Field(default_factory=list)
    cuisines: list[str] = Field(default_factory=list)  # e.g. ["thai", "pizza"]
    veto: str | None = None  # free text, e.g. "no clubs"


class TripRequest(BaseModel):
    start_location: str = Field(min_length=2)  # an NYC address or landmark
    start_date: date
    duration_days: int = Field(1, ge=1, le=7)
    day_start: time = time(10, 0)
    day_end: time = time(21, 0)
    max_travel_min: int = Field(45, ge=10, le=120)  # per leg, door to door
    group_size: int = Field(2, ge=1, le=20)
    max_price_level: int = Field(2, ge=1, le=4)  # Google price level: 1 = $, 4 = $$$$
    members: list[Member] = Field(min_length=1)  # members[0] is the organizer

    @property
    def budget_per_person_usd(self) -> float:
        """The plan must fit the tightest member's cap."""
        return min(m.budget_cap_usd for m in self.members)

    @property
    def interests(self) -> set[str]:
        return {i.value for m in self.members for i in m.interests} or {"food", "museums"}

    @property
    def cuisines(self) -> list[str]:
        seen: list[str] = []
        for m in self.members:
            for c in m.cuisines:
                if c.lower() not in seen:
                    seen.append(c.lower())
        return seen


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------
class SubwayLine(BaseModel):
    name: str  # "A", "4", "B62"
    color: str | None = None  # from Google Routes
    text_color: str | None = None
    vehicle: str | None = None  # SUBWAY | BUS


class Neighborhood(BaseModel):
    id: str
    name: str
    borough: str
    tags: list[str]  # curated interest tags
    blurb: str
    lat: float | None = None
    lng: float | None = None
    travel_min: int | None = None  # from start location, Google Routes
    lines: list[SubwayLine] = Field(default_factory=list)
    score: float = 0.0
    facts: list[Fact] = Field(default_factory=list)


class Candidate(BaseModel):
    """Something that can go in the itinerary: a place or an event."""

    id: str
    name: str
    kind: Literal["food", "cafe", "activity", "nightlife", "event"]
    tags: set[str] = Field(default_factory=set)
    neighborhood_id: str | None = None
    lat: float | None = None
    lng: float | None = None
    address: str | None = None
    cost_per_person_usd: float = Field(0, ge=0)
    price_known: bool = True  # False -> cost not counted, flagged in the UI
    # Where the price came from: "listed" (Google / event data), "web_estimate" (sourced web
    # search, shown "est."), or "typical" (nothing found anywhere: a typical NYC price is
    # ASSUMED so the budget isn't understated; shown "assumed" with a warning).
    price_basis: Literal["listed", "web_estimate", "typical"] = "listed"
    typical_cost_usd: float | None = None  # fallback for paid attractions with no price found
    cuisine: str | None = None  # restaurants: "pizza", "thai"... from Google's place type
    duration_hours: float = Field(1.5, ge=0)
    open_periods: list[dict] = Field(default_factory=list)  # Google regularOpeningHours.periods
    fixed_start: datetime | None = None  # events happen at a set time
    rating: float | None = None
    description: str | None = None
    ticket_url: str | None = None
    score: float = 0.0
    required: bool = False
    facts: list[Fact] = Field(default_factory=list)


class Swipe(BaseModel):
    member: str
    item_id: str
    kind: Literal["destination", "place", "event"]
    action: Literal["like", "dislike", "save"]
    name: str | None = None


# ---------------------------------------------------------------------------
# Itinerary
# ---------------------------------------------------------------------------
class Step(BaseModel):
    mode: Literal["WALK", "SUBWAY", "BUS", "OTHER"]
    minutes: int
    line: SubwayLine | None = None
    from_stop: str | None = None
    to_stop: str | None = None
    stops: int | None = None
    headsign: str | None = None
    agency: str | None = None


class Leg(BaseModel):
    from_name: str
    to_name: str
    duration_min: int
    fare_usd: float | None = None  # None = unknown (shown as n/a)
    steps: list[Step] = Field(default_factory=list)
    out_of_scope: bool = False  # used a non-subway/bus service (PATH, LIRR, ...)
    facts: list[Fact] = Field(default_factory=list)


class ItineraryStop(BaseModel):
    candidate: Candidate
    start: datetime
    end: datetime
    leg_in: Leg | None = None


class DayPlan(BaseModel):
    date: date
    neighborhood: str
    stops: list[ItineraryStop] = Field(default_factory=list)
    leg_home: Leg | None = None


class CostBreakdown(BaseModel):
    transit: float = 0
    food: float = 0
    activities: float = 0
    events: float = 0

    @property
    def total(self) -> float:
        return round(self.transit + self.food + self.activities + self.events, 2)


class Itinerary(BaseModel):
    title: str
    narrative: str = ""
    days: list[DayPlan]
    costs: CostBreakdown
    total_cost_per_person_usd: float
    budget_per_person_usd: float
    member_fit: dict[str, float] = Field(default_factory=dict)  # name -> 0..1
    warnings: list[str] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)


class VerificationResult(BaseModel):
    ok: bool
    ungrounded_numbers: list[str] = Field(default_factory=list)
