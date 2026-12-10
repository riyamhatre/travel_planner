"""MTA fare rules: one free transfer within 2 h (not subway->subway), $35 weekly cap."""

from datetime import datetime, timedelta

from app.fares import charge_rides, entries
from app.models import Leg, Step

RULES = {
    "usd": 3.0,
    "transfer_min": 120,
    "cap_usd": 35.0,
    "cap_days": 7,
    "url": "fare",
    "transfer_url": "xfer",
    "cap_url": "cap",
}
T0 = datetime(2026, 12, 5, 10, 0)


def leg(*modes, minutes=10):
    return Leg(
        from_name="a",
        to_name="b",
        duration_min=minutes * len(modes),
        steps=[Step(mode=m, minutes=minutes) for m in modes],
    )


def at(h, m=0):
    return T0 + timedelta(hours=h, minutes=m)


def usd(rides):
    return [c.usd for c in charge_rides(rides, RULES)]


def test_subway_changes_inside_one_leg_are_one_entry():
    assert entries(leg("WALK", "SUBWAY", "WALK", "SUBWAY", "SUBWAY"), T0) == [(at(0, 10), "SUBWAY")]
    assert [m for _, m in entries(leg("BUS", "SUBWAY", "BUS"), T0)] == ["BUS", "SUBWAY", "BUS"]


def test_new_ride_after_a_visit_always_pays():
    # subway -> visit -> subway, and subway -> short visit -> bus: never a transfer
    assert usd([(at(0), leg("SUBWAY")), (at(1), leg("SUBWAY"))]) == [3.0, 3.0]
    assert usd([(at(0), leg("SUBWAY")), (at(0, 30), leg("BUS"))]) == [3.0, 3.0]


def test_transfer_inside_a_single_ride_is_free():
    charges = charge_rides([(at(0), leg("BUS", "SUBWAY"))], RULES)
    assert charges[0].usd == 3.0
    assert "free transfer" in charges[0].reason and charges[0].url == "xfer"
    assert usd([(at(0), leg("SUBWAY", "BUS"))]) == [3.0]
    assert usd([(at(0), leg("BUS", "BUS"))]) == [3.0]


def test_only_one_free_transfer_per_fare():
    # bus (pay) -> subway (free) -> bus (transfer already used: pay)
    assert usd([(at(0), leg("BUS", "SUBWAY", "BUS"))]) == [6.0]


def test_transfer_window_is_two_hours():
    long_bus = Leg(
        from_name="a",
        to_name="b",
        duration_min=130,
        steps=[Step(mode="BUS", minutes=125), Step(mode="SUBWAY", minutes=5)],
    )
    assert usd([(at(0), long_bus)]) == [6.0]


def test_walking_leg_is_free():
    assert usd([(at(0), leg("WALK"))]) == [0.0]


def test_weekly_cap():
    rides = [(T0 + timedelta(hours=3 * i), leg("SUBWAY")) for i in range(14)]
    charges = charge_rides(rides, RULES)
    assert sum(c.usd for c in charges) == 35.0  # 11 x $3 = $33, 12th ride $2, then free
    assert charges[11].usd == 2.0 and charges[12].usd == 0.0
    assert "weekly cap" in charges[13].reason


def test_cap_resets_after_seven_days():
    rides = [(T0 + timedelta(hours=3 * i), leg("SUBWAY")) for i in range(13)]
    rides.append((T0 + timedelta(days=7, hours=1), leg("SUBWAY")))
    assert usd(rides)[-1] == 3.0
