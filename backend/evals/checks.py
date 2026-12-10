"""Checks and metrics. Add a new one by writing a function with a decorator.

    @hard("my_rule")             # must hold for every plan; a failure blocks deploy
    def my_rule(ctx) -> list[str]: return ["problem 1", ...]   # [] = pass

    @soft("my_score", better="higher", tol=0.05)   # tracked against evals/baseline.json, warn-only
    def my_score(ctx) -> float | None: return 0.8  # None = not applicable to this scenario

Checks are written independently of the app's own logic where possible, so a
bug in the app isn't hidden by the same bug in the check.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from typing import Any, Literal

from app.itinerary import EVENT_GRACE, day_window, same_place, trip_meals
from app.models import Candidate, Itinerary, Neighborhood, TripRequest
from app.verifier import verify


@dataclass
class Ctx:
    scenario: dict
    mode: Literal["offline", "live"]
    req: TripRequest
    itin: Itinerary
    ranked: list[Neighborhood]
    tally: dict
    saved: list[Candidate]
    verifier_results: list[bool] = field(default_factory=list)  # one per narrative draft
    judge_names: list[str] | None = None  # live: place names an LLM found in the narrative

    @property
    def stops(self):
        return [s for d in self.itin.days for s in d.stops]

    @property
    def expect(self) -> dict:
        return self.scenario.get("expect", {})


@dataclass
class Check:
    name: str
    fn: Callable[[Ctx], Any]
    kind: Literal["hard", "soft"]
    better: Literal["higher", "lower", "info"] = "info"
    tol: float = 0.0
    modes: tuple[str, ...] = ("offline", "live")


REGISTRY: list[Check] = []


def hard(name: str, modes: tuple[str, ...] = ("offline", "live")):
    def deco(fn):
        REGISTRY.append(Check(name, fn, "hard", modes=modes))
        return fn

    return deco


def soft(
    name: str,
    better: Literal["higher", "lower", "info"] = "info",
    tol: float = 0.05,
    modes: tuple[str, ...] = ("offline", "live"),
):
    def deco(fn):
        REGISTRY.append(Check(name, fn, "soft", better=better, tol=tol, modes=modes))
        return fn

    return deco


def _named(name: str, wanted: str) -> bool:
    return same_place(name, wanted) or wanted.lower() in name.lower()


# --------------------------------------------------------------------------- #
# Hard rules
# --------------------------------------------------------------------------- #
# Everyday words people type in a veto -> the app's interest tags
VETO_SYNONYMS = {
    "bar": "nightlife",
    "bars": "nightlife",
    "club": "nightlife",
    "clubs": "nightlife",
    "drinking": "nightlife",
    "museum": "museums",
    "park": "nature",
    "parks": "nature",
    "hiking": "nature",
    "shops": "shopping",
    "malls": "shopping",
    "coffee": "cafes",
    "cafe": "cafes",
}


def _veto_terms(veto: str) -> set[str]:
    words = set(re.findall(r"[a-z]+", veto.lower()))
    return words | {VETO_SYNONYMS[w] for w in words if w in VETO_SYNONYMS}


@hard("vetoes_respected")
def vetoes_respected(ctx: Ctx) -> list[str]:
    """No stop or day neighborhood matches any member's veto, or anything the organizer's notes say
    to avoid (by tag, kind or name, whole words)."""
    out = []
    avoid = ctx.req.note_rules.avoid if ctx.req.note_rules else []
    who = [*((m.name, m.veto) for m in ctx.req.members), *(("The notes", a) for a in avoid)]
    for name, raw in who:
        veto = (raw or "").lower()
        if not veto:
            continue
        m = SimpleNamespace(name=name, veto=raw)
        terms = _veto_terms(veto)
        for d in ctx.itin.days:
            if re.search(rf"\b{re.escape(d.neighborhood.lower())}\b", veto):
                out.append(f"{m.name} vetoed '{m.veto}' but day {d.date} is in {d.neighborhood}")
            for s in d.stops:
                c = s.candidate
                named = re.search(rf"\b{re.escape(c.name.lower())}\b", veto)
                if named or terms & ({*c.tags, c.kind}):
                    out.append(f"{m.name} vetoed '{m.veto}' but the plan has {c.name} ({c.kind}, {sorted(c.tags)})")
    return out


@hard("within_budget")
def within_budget(ctx: Ctx) -> list[str]:
    i = ctx.itin
    out = []
    if i.total_cost_per_person_usd > i.budget_per_person_usd + 0.01:
        out.append(f"total ${i.total_cost_per_person_usd} is over the tightest budget ${i.budget_per_person_usd}")
    if abs(i.costs.total - i.total_cost_per_person_usd) > 0.01:
        out.append(f"cost breakdown adds up to ${i.costs.total}, not the total ${i.total_cost_per_person_usd}")
    stop_costs = sum(s.candidate.cost_per_person_usd for s in ctx.stops if s.candidate.price_known)
    non_transit = i.costs.food + i.costs.activities + i.costs.events
    if abs(stop_costs - non_transit) > 0.01:
        out.append(f"stops cost ${stop_costs:.2f} but food+activities+events is ${non_transit:.2f}")
    if i.budget_per_person_usd != min(m.budget_cap_usd for m in ctx.req.members):
        out.append("budget isn't the tightest member's cap")
    return out


def _open(periods: list[dict], start: datetime, end: datetime) -> bool:
    """Independent re-implementation: is [start, end] inside one opening period?"""
    if not periods:
        return True

    def minute_of_week(day: int, h: int, m: int) -> int:
        return day * 1440 + h * 60 + m

    gday = (start.weekday() + 1) % 7
    s = minute_of_week(gday, start.hour, start.minute)
    length = int((end - start).total_seconds() // 60)
    for p in periods:
        o, c = p.get("open", {}), p.get("close")
        if c is None:
            return True
        om = minute_of_week(o.get("day", 0), o.get("hour", 0), o.get("minute", 0))
        cm = minute_of_week(c.get("day", 0), c.get("hour", 0), c.get("minute", 0))
        if cm <= om:
            cm += 7 * 1440
        for t in (s, s + 7 * 1440):
            if om <= t and t + length <= cm:
                return True
    return False


@hard("open_during_visit")
def open_during_visit(ctx: Ctx) -> list[str]:
    return [
        f"{s.candidate.name} is closed during {s.start:%a %H:%M}-{s.end:%H:%M}"
        for s in ctx.stops
        if s.candidate.kind != "event" and not _open(s.candidate.open_periods, s.start, s.end)
    ]


@hard("travel_limit")
def travel_limit(ctx: Ctx) -> list[str]:
    out = []
    for s in ctx.stops:
        leg = s.leg_in
        if leg is None:
            out.append(f"{s.candidate.name} has no route to it")
        elif leg.out_of_scope:
            out.append(f"{s.candidate.name} needs non-subway/bus transit")
        elif leg.duration_min > ctx.req.max_travel_min:
            out.append(f"{leg.from_name} -> {leg.to_name} is {leg.duration_min} min, limit {ctx.req.max_travel_min}")
    return out


@hard("schedule_consistent")
def schedule_consistent(ctx: Ctx) -> list[str]:
    """Inside the day window, in order, no overlaps, enough time to travel between stops."""
    out = []
    for i, d in enumerate(ctx.itin.days):
        day_start, day_end = (datetime.combine(d.date, t) for t in day_window(ctx.req, i))
        prev_end = day_start
        for s in d.stops:
            c = s.candidate
            if s.start.date() != d.date:
                out.append(f"{c.name} is on {s.start.date()}, listed under {d.date}")
            if s.end <= s.start:
                out.append(f"{c.name} ends before it starts")
            if c.kind != "event" and (s.start < day_start or s.end > day_end):
                out.append(f"{c.name} {s.start:%H:%M}-{s.end:%H:%M} is outside the day window")
            travel = timedelta(minutes=s.leg_in.duration_min if s.leg_in else 0)
            slack = EVENT_GRACE if c.kind == "event" else timedelta(0)
            if s.start + slack < prev_end + travel:
                out.append(f"{c.name} starts {s.start:%H:%M}, but you can't get there before {prev_end + travel:%H:%M}")
            prev_end = s.end
    return out


@hard("no_repeats")
def no_repeats(ctx: Ctx) -> list[str]:
    seen: dict[str, str] = {}
    out = []
    for s in ctx.stops:
        c = s.candidate
        if c.id in seen:
            out.append(f"{c.name} is in the plan twice")
        seen[c.id] = c.name
    return out


@hard("saves_planned_or_explained")
def saves_planned_or_explained(ctx: Ctx) -> list[str]:
    """A social save is either in the plan or named in a warning, never silently dropped."""
    planned = {s.candidate.id for s in ctx.stops}
    text = " ".join(ctx.itin.warnings)
    return [
        f"saved place {c.name} was dropped without a warning"
        for c in ctx.saved
        if c.id not in planned and c.name not in text
    ]


@hard("narrative_grounded")
def narrative_grounded(ctx: Ctx) -> list[str]:
    r = verify(ctx.itin.narrative, ctx.itin.facts)
    return [f"narrative has numbers with no source: {r.ungrounded_numbers}"] if not r.ok else []


@hard("scenario_expectations")
def scenario_expectations(ctx: Ctx) -> list[str]:
    """Per-scenario rules from the scenario file's `expect` block."""
    e = ctx.expect
    names = [s.candidate.name for s in ctx.stops]
    hoods = [d.neighborhood.lower() for d in ctx.itin.days]
    hood_ids = {n.name.lower(): n.id for n in ctx.ranked}
    day_ids = [hood_ids.get(h, h) for h in hoods]
    live = ctx.mode == "live"
    out = []
    # Place names come from the fake world, so name rules only apply offline unless marked live-safe.
    if not live or e.get("names_live_ok"):
        for want in e.get("must_include", []):
            if not any(_named(n, want) for n in names):
                out.append(f"expected {want} in the plan")
        for bad in e.get("must_not_include", []):
            if any(_named(n, bad) for n in names):
                out.append(f"{bad} should not be in the plan")
        for want in e.get("warning_mentions", []):
            if not any(want.lower() in w.lower() for w in ctx.itin.warnings):
                out.append(f"expected a warning mentioning {want!r}")
    for tag in e.get("no_stops_tagged", []):
        for s in ctx.stops:
            if tag in s.candidate.tags or s.candidate.kind == tag:
                out.append(f"{s.candidate.name} is tagged {tag}")
    for hid in e.get("days_in", []):
        if hid not in day_ids:
            out.append(f"expected a day in {hid}, got {day_ids}")
    for hid in e.get("days_not_in", []):
        if hid in day_ids:
            out.append(f"{hid} should not be a day's neighborhood")
    for kind in e.get("kinds_present", []):
        if not any(s.candidate.kind == kind for s in ctx.stops):
            out.append(f"expected at least one {kind} stop")
    if (n := e.get("min_stops_per_day")) is not None:
        for d in ctx.itin.days:
            if len(d.stops) < n:
                out.append(f"{d.date} has {len(d.stops)} stops, expected at least {n}")
    if (n := e.get("days")) is not None and len(ctx.itin.days) != n:
        out.append(f"expected {n} days, got {len(ctx.itin.days)}")
    return out


def _hhmm(v: str) -> time:
    h, m = v.split(":")
    return time(int(h), int(m))


@hard("notes_followed")
def notes_followed(ctx: Ctx) -> list[str]:
    """The plan does what the organizer's notes asked, on the right days. Rules come from the
    scenario's `expect` block; day numbers start at 1 ("3" = the third day)."""
    e = ctx.expect
    if not ctx.req.notes:
        return []
    out = []
    warnings = ctx.itin.warnings
    if any(w.startswith("Couldn't read your notes") for w in warnings):
        return ["the notes couldn't be read, so the usual day was planned"]
    applied = next((w for w in warnings if w.startswith("Following your notes")), "")
    unhandled = next((w for w in warnings if w.startswith("Couldn't apply from your notes")), "")
    for want in e.get("notes_say", []):
        if want.lower() not in applied.lower():
            out.append(f"expected the plan's notes to say {want!r}, got {applied!r}")
    for want in e.get("notes_unhandled", []):
        if want.lower() not in unhandled.lower():
            out.append(f"expected {want!r} to be reported as not applied, got {unhandled!r}")
    for bad in e.get("notes_dont_say", []):
        if bad.lower() in applied.lower():
            out.append(f"the plan's notes say {bad!r}, which the notes didn't ask for: {applied!r}")

    def stops(n: str):
        i = int(n) - 1
        return [s for s in ctx.itin.days[i].stops if s.candidate.kind != "event"] if i < len(ctx.itin.days) else None

    for n, t in e.get("day_ends_by", {}).items():
        for s in stops(n) or []:
            if s.end.time() > _hhmm(t):
                out.append(f"day {n}: {s.candidate.name} ends at {s.end:%H:%M}, after {t}")
    for n, t in e.get("day_starts_at_or_after", {}).items():
        for s in stops(n) or []:
            if s.start.time() < _hhmm(t):
                out.append(f"day {n}: {s.candidate.name} starts at {s.start:%H:%M}, before {t}")
    for n, t in e.get("day_runs_past", {}).items():  # the notes didn't cut this day short
        if not any(s.end.time() > _hhmm(t) for s in stops(n) or []):
            out.append(f"day {n} ends by {t}, but the notes didn't ask for that day to end early")
    for n, t in e.get("no_food_from", {}).items():
        for s in stops(n) or []:
            if s.candidate.kind == "food" and s.start.time() >= _hhmm(t):
                out.append(f"day {n}: {s.candidate.name} at {s.start:%H:%M}, but the notes skip that meal")
    for n in e.get("brunch_on", []):
        food = [s for s in stops(str(n)) or [] if s.candidate.kind == "food"]
        if not food or food[0].start.time() >= time(12, 0):
            out.append(
                f"day {n}: expected brunch before noon, first meal is "
                + (f"at {food[0].start:%H:%M}" if food else "missing")
            )
        elif any(time(12, 0) <= s.start.time() < time(15, 0) for s in food[1:]):
            out.append(f"day {n}: brunch and a lunch too")
    return out


# --------------------------------------------------------------------------- #
# Soft metrics (warn-only, compared to evals/baseline.json)
# --------------------------------------------------------------------------- #
def _coverage(ctx: Ctx) -> dict[str, float]:
    """Share of each member's interests that at least one stop covers."""
    plan_tags = {t for s in ctx.stops for t in s.candidate.tags}
    out = {}
    for m in ctx.req.members:
        wanted = {i.value for i in m.interests}
        if wanted:
            out[m.name] = len(wanted & plan_tags) / len(wanted)
    return out


@soft("interest_coverage_min", better="higher")
def interest_coverage_min(ctx: Ctx) -> float | None:
    """Fairness: how well the least-served member's interests are covered (0..1)."""
    cov = _coverage(ctx)
    return round(min(cov.values()), 3) if cov else None


@soft("interest_coverage_avg", better="higher")
def interest_coverage_avg(ctx: Ctx) -> float | None:
    cov = _coverage(ctx)
    return round(sum(cov.values()) / len(cov), 3) if cov else None


@soft("member_fit_gap", better="lower")
def member_fit_gap(ctx: Ctx) -> float | None:
    """Gap between the best- and worst-served member, using the app's own member_fit."""
    fit = ctx.itin.member_fit
    return round(max(fit.values()) - min(fit.values()), 3) if len(fit) > 1 else None


@soft("liked_destinations_used", better="higher")
def liked_destinations_used(ctx: Ctx) -> float | None:
    hood_names = {n.id: n.name for n in ctx.ranked}
    liked = [i for i, t in ctx.tally.items() if i in hood_names and t["like"] + t["save"] > t["dislike"]]
    if not liked:
        return None
    used = {d.neighborhood for d in ctx.itin.days}
    hits = sum(1 for i in liked if hood_names[i] in used)
    return round(hits / min(len(liked), ctx.req.duration_days), 3)


@soft("disliked_items_in_plan", better="lower", tol=0)
def disliked_items_in_plan(ctx: Ctx) -> float | None:
    """Places or neighborhoods in the plan that more members disliked than liked."""
    disliked = {i for i, t in ctx.tally.items() if t["dislike"] > t["like"] + t["save"]}
    if not disliked:
        return None
    hood_ids = {n.name: n.id for n in ctx.ranked}
    in_plan = {s.candidate.id for s in ctx.stops} | {hood_ids.get(d.neighborhood) for d in ctx.itin.days}
    return float(len(disliked & in_plan))


@soft("travel_share", better="lower", tol=0.03)
def travel_share(ctx: Ctx) -> float | None:
    """Minutes in transit / (transit + time at stops). Lower = less time on the train."""
    transit = sum(s.leg_in.duration_min for s in ctx.stops if s.leg_in)
    transit += sum(d.leg_home.duration_min for d in ctx.itin.days if d.leg_home)
    at = sum((s.end - s.start).total_seconds() / 60 for s in ctx.stops)
    return round(transit / (transit + at), 3) if transit + at else None


@soft("stops_per_day", better="higher", tol=0.25)
def stops_per_day(ctx: Ctx) -> float | None:
    return round(len(ctx.stops) / max(len(ctx.itin.days), 1), 2)


@soft("meals_planned", better="higher")
def meals_planned(ctx: Ctx) -> float | None:
    """Lunches and dinners in the plan / those that fall inside the group's day (1.0 = nobody goes hungry)."""
    wanted = trip_meals(ctx.req)
    return round(sum(s.candidate.kind == "food" for s in ctx.stops) / wanted, 3) if wanted else None


@soft("cuisine_variety", better="higher")
def cuisine_variety(ctx: Ctx) -> float | None:
    """Distinct cuisines / meals across the trip (1.0 = never the same cuisine twice)."""
    meals = [s.candidate.cuisine for s in ctx.stops if s.candidate.kind == "food" and s.candidate.cuisine]
    return round(len(set(meals)) / len(meals), 3) if len(meals) > 1 else None


@soft("unpriced_stops", better="lower", tol=0)
def unpriced_stops(ctx: Ctx) -> float | None:
    return float(sum(1 for s in ctx.stops if not s.candidate.price_known))


@soft("budget_used", better="info")
def budget_used(ctx: Ctx) -> float | None:
    return round(ctx.itin.total_cost_per_person_usd / ctx.itin.budget_per_person_usd, 3)


@soft("warnings", better="info")
def warnings_count(ctx: Ctx) -> float | None:
    return float(len(ctx.itin.warnings))


@soft("narrative_first_draft_ok", better="higher", tol=0)
def narrative_first_draft_ok(ctx: Ctx) -> float | None:
    """1 if the LLM's first summary passed the verifier, 0 if it needed a retry."""
    return float(ctx.verifier_results[0]) if ctx.verifier_results else None


@soft("narrative_fallback_used", better="lower", tol=0)
def narrative_fallback_used(ctx: Ctx) -> float | None:
    """1 if both drafts failed and users got the plain fallback summary."""
    return float(any("Summary simplified" in w for w in ctx.itin.warnings))


@soft("narrative_unknown_names", better="lower", tol=0, modes=("live",))
def narrative_unknown_names(ctx: Ctx) -> float | None:
    """Place names in the summary that aren't planned stops or day neighborhoods (LLM judge, live only).
    The verifier only checks numbers; this catches made-up or wrong places."""
    if ctx.judge_names is None:
        return None
    allowed = [s.candidate.name for s in ctx.stops] + [d.neighborhood for d in ctx.itin.days]
    allowed += ["New York", "NYC", "Manhattan", "Brooklyn", "Queens", "Bronx", "Staten Island", ctx.req.start_location]
    unknown = [n for n in ctx.judge_names if not any(_named(a, n) or _named(n, a) for a in allowed)]
    ctx.scenario.setdefault("_notes", []).extend(f"summary mentions unknown place: {n}" for n in unknown)
    return float(len(unknown))
