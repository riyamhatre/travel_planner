"""Charge a whole trip's subway/bus rides with MTA's real fare rules.

While planning, every leg is budgeted at one full fare (never too low). Once the
itinerary is fixed, `charge_rides` re-prices each ride in time order:

- A fare is paid when you enter the system. Consecutive subway steps in one leg
  are in-system transfers (one entry). Every bus boarding is its own entry.
- One free transfer within `transfer_min` (2 h) of paying: subway->bus,
  bus->subway or bus->bus. Re-entering the subway is a new fare.
- Transfers only count WITHIN one ride (one leg to the next stop). After a visit,
  the next ride always pays a new fare, even if MTA would allow a transfer.
- Weekly cap: once `cap_usd` ($35) is paid within `cap_days` (7) of the first tap,
  rides are free for the rest of that window.

Source: app/data/fares.json (copied from mta.info).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .models import DayPlan, Fact, Leg


@dataclass
class Charge:
    usd: float
    reason: str  # human-readable, shown as the fare's source
    url: str | None = None


def entries(leg: Leg, depart: datetime) -> list[tuple[datetime, str]]:
    """(time, mode) for each fare-gate entry in a leg."""
    out: list[tuple[datetime, str]] = []
    t = depart
    prev = None
    for s in leg.steps:
        if s.mode in ("SUBWAY", "BUS") and not (s.mode == "SUBWAY" and prev == "SUBWAY"):
            out.append((t, s.mode))
        if s.mode != "WALK":
            prev = s.mode
        t += timedelta(minutes=s.minutes)
    return out


def charge_rides(rides: list[tuple[datetime, Leg]], rules: dict) -> list[Charge]:
    """One Charge per leg, in the order given (must be chronological)."""
    fare = rules["usd"]
    window = timedelta(minutes=rules.get("transfer_min") or 0)
    cap, cap_days = rules.get("cap_usd"), rules.get("cap_days") or 7

    cap_start: datetime | None = None
    cap_spent = 0.0

    out: list[Charge] = []
    for depart, leg in rides:
        # A ride to a new stop starts a new journey: transfers never carry across a
        # visit (stricter than MTA, which would allow e.g. subway, short stop, bus).
        paid_at: datetime | None = None  # last full-fare tap in this ride
        transfer_left = False
        last_mode: str | None = None
        usd, reasons = 0.0, []
        for t, mode in entries(leg, depart):
            if cap_start is None or t - cap_start >= timedelta(days=cap_days):
                cap_start, cap_spent = t, 0.0  # first tap starts a new cap window
            if transfer_left and paid_at and t - paid_at <= window and not (last_mode == "SUBWAY" and mode == "SUBWAY"):
                transfer_left = False
                reasons.append("free transfer")
            elif cap is not None and cap_spent >= cap - 1e-9:
                reasons.append(f"weekly cap reached (${cap:.0f})")
            else:
                pay = fare if cap is None else min(fare, cap - cap_spent)
                usd += pay
                cap_spent += pay
                paid_at, transfer_left = t, True
                reasons.append(f"${pay:.2f} fare")
            last_mode = mode
        if not reasons:
            out.append(Charge(0.0, "Walking route"))
            continue
        url = (
            rules.get("transfer_url")
            if "free transfer" in reasons
            else rules.get("cap_url")
            if any(r.startswith("weekly") for r in reasons)
            else rules.get("url")
        )
        out.append(Charge(round(usd, 2), "MTA fare rules: " + " + ".join(reasons), url))
    return out


def reprice_trip(days: list[DayPlan], rules: dict) -> float:
    """Re-charge every ride in the itinerary in place. Returns the transit total."""
    rides: list[tuple[datetime, Leg]] = []
    for d in days:
        for s in d.stops:
            if s.leg_in:  # leave as late as possible and still arrive on time
                rides.append((s.start - timedelta(minutes=s.leg_in.duration_min), s.leg_in))
        if d.leg_home and d.stops:
            rides.append((d.stops[-1].end, d.leg_home))

    total = 0.0
    for (_, leg), ch in zip(rides, charge_rides(rides, rules), strict=True):
        leg.fare_usd = ch.usd
        leg.facts = [f for f in leg.facts if not f.key.endswith(".fare_usd")]
        key = leg.facts[0].key.rsplit(".", 1)[0] if leg.facts else "leg"
        leg.facts.append(Fact(key=f"{key}.fare_usd", value=ch.usd, source=ch.reason, url=ch.url))
        total += ch.usd
    return round(total, 2)
