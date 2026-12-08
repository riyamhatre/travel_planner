"""The organizer's notes for the plan ("brunch instead of lunch, done by 4pm").

The AI only reads the notes into a few fixed settings (NoteRules + the day's start and end).
The planner then applies them like any other setting, so the plan itself stays rule-based.
Read once, when the trip is created, so building, rebuilding and swapping all agree.
"""

from __future__ import annotations

import logging
import re
from datetime import time
from typing import get_args

from . import llm, prompts
from .config import get_settings
from .itinerary import BRUNCH_DAY, SLOTS
from .models import NoteRules, Slot, TripRequest

log = logging.getLogger(__name__)
MIN_DAY_HOURS = 3  # a shorter day can't hold a plan: such a time request is left unapplied
SLOT_NAMES = set(get_args(Slot))


def _time(v: object) -> time | None:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(v or "").strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None
    return time(int(m[1]), int(m[2]))


def _clock(t: time) -> str:
    """time(16, 0) -> '4:00 PM'"""
    return f"{(t.hour % 12) or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def _words(items: object) -> list[str]:
    return [str(x).strip()[:60] for x in items if str(x).strip()][:8] if isinstance(items, list) else []


def apply_read(req: TripRequest, out: dict) -> TripRequest:
    """The trip with what the AI read from the notes applied. Anything that doesn't fit the
    settings (bad times, unknown parts of the day) is reported, never guessed at."""
    rules = NoteRules(unhandled=_words(out.get("unhandled")))
    start, end = _time(out.get("day_start")) or req.day_start, _time(out.get("day_end")) or req.day_end
    if (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute) < MIN_DAY_HOURS * 60:
        if start != req.day_start or end != req.day_end:
            rules.unhandled.insert(0, f"a day shorter than {MIN_DAY_HOURS} hours")
        start, end = req.day_start, req.day_end
    if start != req.day_start:
        rules.applied.append(f"starts at {_clock(start)}")
    if end != req.day_end:
        rules.applied.append(f"ends by {_clock(end)}")
    rules.brunch = out.get("brunch") is True
    if rules.brunch:
        rules.applied.append("brunch instead of lunch")
    skip = out.get("skip") if isinstance(out.get("skip"), list) else []
    # only parts of the day that would happen: "done by 4pm" already leaves out the evening
    starts = {name: t for name, _, t in (BRUNCH_DAY if rules.brunch else SLOTS)}
    rules.skip = [
        s
        for s in dict.fromkeys(str(x).lower() for x in skip)
        if s in SLOT_NAMES and s in starts and start <= starts[s] < end
    ]
    if rules.skip:
        rules.applied.append("no " + " or ".join(rules.skip))
    rules.avoid = _words(out.get("avoid"))
    if rules.avoid:
        rules.applied.append("avoiding " + ", ".join(rules.avoid))
    return req.model_copy(update={"day_start": start, "day_end": end, "note_rules": rules})


async def read_notes(req: TripRequest) -> TripRequest:
    """The trip with its notes read and applied. No notes: unchanged."""
    text = (req.notes or "").strip()
    if not text:
        return req.model_copy(update={"notes": None, "note_rules": None})
    if not get_settings().openai_api_key:
        return req.model_copy(update={"note_rules": NoteRules(unread=True)})
    try:
        out = await llm.json_chat(prompts.READ_NOTES_SYSTEM, text)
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
        out.append("Following your notes: " + ", ".join(rules.applied) + ".")
    if rules.unhandled:
        out.append("Couldn't apply from your notes: " + ", ".join(f'"{u}"' for u in rules.unhandled) + ".")
    return out
