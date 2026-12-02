from app.models import Fact
from app.verifier import verify

FACTS = [
    Fact(key="leg.out.fare_usd", value=17.75, source="Google Routes"),
    Fact(key="leg.out.duration_min", value=82, source="Google Routes"),
    Fact(key="weather.2026-12-05", value={"high_f": 41, "low_f": 30, "precip_pct": 70}, source="Open-Meteo"),
    Fact(key="leg.out.segment", value={"departs": "5:42pm"}, source="Google Routes"),
]


def test_grounded_narrative_passes():
    text = "Take the 5:42pm train ($17.75, about 82 minutes). Saturday highs of 41 with a 70% chance of rain."
    assert verify(text, FACTS).ok


def test_invented_price_fails():
    r = verify("Dinner at Joe's is about $45 per person.", FACTS)
    assert not r.ok
    assert "$45" in r.ungrounded_numbers


def test_small_counts_allowed():
    assert verify("Day 2: the 3 of you head to the museum.", FACTS).ok
