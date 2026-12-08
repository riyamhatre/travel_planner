"""The organizer's notes for the plan ("brunch instead of lunch, done by 4pm on the last day").

The AI reads the notes, with the trip's dates, into fixed settings for each day (start, end,
parts to skip, brunch) plus things to avoid for the whole trip. The planner then applies them
like any other setting, so the plan itself stays rule-based. Read once, when the trip is
created, so building, rebuilding and swapping all agree.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, time, timedelta
from typing import get_args

from . import llm, prompts
from .config import get_settings
from .itinerary import BRUNCH_DAY, SLOTS
from .models import DayRules, NoteRules, Slot, TripRequest

log = logging.getLogger(__name__)
MIN_DAY_HOURS = 3  # a shorter day can't hold a plan: such a time request is left unapplied
SLOT_NAMES = set(get_args(Slot))
# A part of the day is skipped only if the notes mention it: the AI tends to read
# "no museums on Sunday" as "no morning", because mornings are for sights.
SLOT_WORDS = {"evening": ("evening", "night"), "break": ("break", "coffee")}


def _time(v: object) -> time | None:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(v or "").strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None
    return time(int(m[1]), int(m[2]))


def _clock(t: time) -> str:
    """time(16, 0) -> '4:00 PM'"""
    return f"{(t.hour % 12) or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def _date(d: date) -> str:
    """date(2026, 12, 13) -> 'Sun, Dec 13'"""
    return f"{d:%a}, {d:%b} {d.day}"


def _words(items: object) -> list[str]:
    return [str(x).strip()[:60] for x in items if str(x).strip()][:8] if isinstance(items, list) else []


def trip_days(req: TripRequest) -> list[dict]:
    """What the AI is told about the days, so "Sunday" or "the last day" can be placed."""
    n = req.duration_days
    days = []
    for i in range(n):
        d = req.start_date + timedelta(days=i)
        days.append({"day": i + 1, "date": _date(d), **({"last_day": True} if n > 1 and i == n - 1 else {})})
    return days


def _day_label(req: TripRequest, i: int) -> str:
    d = _date(req.start_date + timedelta(days=i))
    return f"the last day ({d})" if req.duration_days > 1 and i == req.duration_days - 1 else d


def _changes(dr: DayRules) -> list[str]:
    out = []
    if dr.day_start:
        out.append(f"starts at {_clock(dr.day_start)}")
    if dr.day_end:
        out.append(f"ends by {_clock(dr.day_end)}")
    if dr.brunch:
        out.append("brunch instead of lunch")
    if dr.skip:
        out.append("no " + " or ".join(dr.skip))
    return out


def _mentioned(slot: str, text: str) -> bool:
    return any(re.search(rf"\b{w}", text) for w in SLOT_WORDS.get(slot, (slot,)))


def _read_day(req: TripRequest, x: dict, label: str, unhandled: list[str]) -> DayRules:
    """One day's settings from the AI's answer. Bad times are reported, never guessed at."""
    start, end = _time(x.get("day_start")) or req.day_start, _time(x.get("day_end")) or req.day_end
    if (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute) < MIN_DAY_HOURS * 60:
        if start != req.day_start or end != req.day_end:
            unhandled.append(f"{label}shorter than {MIN_DAY_HOURS} hours")
        start, end = req.day_start, req.day_end
    brunch = x.get("brunch") is True
    # only parts of the day that would happen: "done by 4pm" already leaves out the evening
    starts = {name: t for name, _, t in (BRUNCH_DAY if brunch else SLOTS)}
    skip = x.get("skip") if isinstance(x.get("skip"), list) else []
    return DayRules(
        day_start=start if start != req.day_start else None,
        day_end=end if end != req.day_end else None,
        skip=[
            s
            for s in dict.fromkeys(str(v).lower() for v in skip)
            if s in SLOT_NAMES and s in starts and start <= starts[s] < end and _mentioned(s, (req.notes or "").lower())
        ],
        brunch=brunch,
    )


def apply_read(req: TripRequest, out: dict) -> TripRequest:
    """The trip with what the AI read from the notes. Days the AI left out stay as usual."""
    rules = NoteRules(unhandled=_words(out.get("unhandled")), avoid=_words(out.get("avoid")))
    answer = out.get("days")
    answer = list(answer.values()) if isinstance(answer, dict) else answer if isinstance(answer, list) else []
    by_day = {int(x["day"]): x for x in answer if isinstance(x, dict) and str(x.get("day", "")).isdigit()}
    n = req.duration_days
    days = []
    for i in range(n):
        label = f"{_day_label(req, i)}: " if n > 1 else "a day "  # "a day shorter than 3 hours"
        days.append(_read_day(req, by_day.get(i + 1, {}), label, rules.unhandled))
    rules.unhandled = list(dict.fromkeys(rules.unhandled))
    if any(_changes(d) for d in days):
        rules.days = days
    # "every day: ends by 4:00 PM" or "the last day (Sun, Dec 13): ends by 4:00 PM"
    groups: dict[tuple[str, ...], list[int]] = {}
    for i, d in enumerate(rules.days):
        if c := tuple(_changes(d)):
            groups.setdefault(c, []).append(i)
    for changes, idx in groups.items():
        if n == 1:
            rules.applied.append(", ".join(changes))
        elif len(idx) == n:
            rules.applied.append("every day: " + ", ".join(changes))
        else:
            rules.applied.append(", ".join(_day_label(req, i) for i in idx) + ": " + ", ".join(changes))
    if rules.avoid:
        rules.applied.append("avoiding " + ", ".join(rules.avoid))
    return req.model_copy(update={"note_rules": rules})


async def read_notes(req: TripRequest) -> TripRequest:
    """The trip with its notes read and applied. No notes: unchanged."""
    text = (req.notes or "").strip()
    if not text:
        return req.model_copy(update={"notes": None, "note_rules": None})
    if not get_settings().openai_api_key:
        return req.model_copy(update={"note_rules": NoteRules(unread=True)})
    try:
        out = await llm.json_chat(prompts.READ_NOTES_SYSTEM, json.dumps({"notes": text, "trip_days": trip_days(req)}))
    except Exception as e:  # the trip still works without its notes
        log.warning("couldn't read trip notes: %s", e)
        return req.model_copy(update={"note_rules": NoteRules(unread=True)})
    return apply_read(req, out)


def plan_notes(req: TripRequest) -> list[str]:
    """Lines for the plan's notes saying what was done with the organizer's notes."""
    rules = req.note_rules
    if not rules:
        return []
    if rules.unread:
        return ["Couldn't read your notes for the plan, so this is the usual day."]
    out = []
    if rules.applied:
        out.append("Following your notes: " + "; ".join(rules.applied) + ".")
    if rules.unhandled:
        out.append("Couldn't apply from your notes: " + ", ".join(f'"{u}"' for u in rules.unhandled) + ".")
    return out
