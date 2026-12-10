"""Weather via Open-Meteo (free, no API key)."""

from __future__ import annotations

from datetime import date

from ..models import Fact
from .base import fetch_json

URL = "https://api.open-meteo.com/v1/forecast"


async def daily_forecast(lat: float, lng: float, start: date, end: date) -> list[Fact]:
    data = await fetch_json(
        "GET",
        URL,
        params={
            "latitude": lat,
            "longitude": lng,
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "temperature_unit": "fahrenheit",
            "timezone": "America/New_York",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        },
        ttl=60 * 60,
    )
    d = data.get("daily", {})
    facts = []
    for i, day in enumerate(d.get("time", [])):
        facts.append(
            Fact(
                key=f"weather.{day}",
                value={
                    "high_f": d["temperature_2m_max"][i],
                    "low_f": d["temperature_2m_min"][i],
                    "precip_pct": d["precipitation_probability_max"][i],
                },
                source="Open-Meteo",
                url="https://open-meteo.com",
            )
        )
    return facts


def is_rainy(fact: Fact, threshold_pct: int = 60) -> bool:
    return (fact.value.get("precip_pct") or 0) >= threshold_pct
