"""Smoke test each data source with real API keys.

Run from backend/:   python -m scripts.smoke_test
Each check prints PASS/FAIL so you can see exactly which source is broken.
"""

import asyncio
from datetime import date, datetime, timedelta

from app.config import get_settings
from app.intake import links
from app.tools import events, places, routes, weather

START = "Columbia University, New York, NY"
DUMBO = (40.7033, -73.9881)


async def check(name, coro):
    try:
        result = await coro
        print(f"PASS  {name}")
        return result
    except Exception as e:
        print(f"FAIL  {name}: {type(e).__name__}: {e}")
        return None


async def main():
    start = date.today() + timedelta(days=2)

    res = await check(
        "Places: Thai restaurants in DUMBO, $-$$",
        places.search("thai restaurants in DUMBO, Brooklyn, New York", *DUMBO, max_price_level=2),
    )
    for p in (res or [])[:3]:
        c = places.to_candidate(p, "food", {"food"}, "dumbo", 1.25)
        cost = next((f for f in c.facts if f.key.endswith("cost_usd")), None)
        print(
            f"      -> {c.name} | rating {c.rating} | cost {cost.value if cost else 'n/a'} ({cost.source if cost else '-'})"
            f" | hours known: {bool(c.open_periods)}"
        )

    depart = datetime.combine(start, datetime.min.time()).replace(hour=10)
    leg = await check(
        "Routes: Columbia -> DUMBO by subway", routes.directions(START, DUMBO, depart, "Start", "DUMBO", "smoke")
    )
    if leg:
        print(f"      -> {leg.duration_min} min, fare {leg.fare_usd if leg.fare_usd is not None else 'n/a'}")
        for s in leg.steps:
            if s.line:
                print(f"      -> {s.mode} {s.line.name} ({s.line.color}) {s.from_stop} -> {s.to_stop}, {s.stops} stops")
            else:
                print(f"      -> {s.mode} {s.minutes} min")
        if leg.fare_usd is None:
            print("      !! no fare yet: fill in app/data/fares.json")

    w = await check("Open-Meteo weather", weather.daily_forecast(*DUMBO, start, start))
    for f in w or []:
        print(f"      -> {f.key}: {f.value}")

    ev = await check(
        "RapidAPI events", events.events_search("Williamsburg, Brooklyn", start, start + timedelta(days=1))
    )
    for e in (ev or [])[:3]:
        print(f"      -> {e.get('name')} | {e.get('start_time')} | {(e.get('venue') or {}).get('name')}")

    tt = await check(
        "TikTok link caption (oEmbed)",
        links.fetch_link_text("https://www.tiktok.com/@scout2015/video/6718335390845095173"),
    )
    if tt:
        print(f"      -> {tt.text[:80]!r}")

    if get_settings().youtube_api_key:
        yt = await check(
            "YouTube link title/description", links.fetch_link_text("https://www.youtube.com/watch?v=jNQXAC9IVRw")
        )
        if yt:
            print(f"      -> {yt.text[:80]!r}")
    else:
        print("SKIP  YouTube (no YOUTUBE_API_KEY in .env; optional)")


if __name__ == "__main__":
    asyncio.run(main())
