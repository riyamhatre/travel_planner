"""Ticket prices for attractions Google Places has no price for (museums etc.).

Google often returns no priceLevel/priceRange for museums and attractions. For
those, we ask OpenAI to search the web for the general adult admission price.

Grounding rules (the LLM never supplies an unsourced fact):
- the answer must quote the page text that states the price, and
- its source URL must be on a site the web search actually opened.
Otherwise the price stays unknown ("Price n/a"). Results, including "not
found", are cached per place in Redis for 30 days so each place costs one lookup.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from urllib.parse import urlsplit

from ..config import get_settings
from ..models import Candidate, Fact
from .base import _get_redis

log = logging.getLogger(__name__)

CACHE_TTL = 60 * 60 * 24 * 30
MAX_LOOKUPS = 5  # per call, highest-scored first: bounds cost and latency
TIMEOUT_S = 25
SOURCE = "Web search estimate (OpenAI)"

PROMPT = """Find the current general adult admission price in USD for "{name}" ({address}).
Use the official website's current tickets/admission/visit page. Ignore press releases, PDFs,
news articles and old pages. Reply ONLY with JSON:
{{"price_usd": number or null, "quote": "exact text from the page that states the price, or null",
"source_url": "URL of that page, or null"}}
If admission is free, use 0 and quote the text saying so. If you cannot find a stated price, use null.
Do not guess."""


_STALE = re.compile(r"\.pdf$|/(press|news|blog|archive)s?(/|$)", re.I)


def _site(url: str | None) -> str:
    """Registered domain, e.g. 'shop.brooklynmuseum.org' -> 'brooklynmuseum.org'."""
    host = (urlsplit(url or "").hostname or "").lower()
    return ".".join(host.split(".")[-2:])


def _clean_url(url: str) -> str:
    return re.sub(r"[?&]utm_source=openai$", "", url)


def parse_answer(text: str, searched: list[str]) -> dict | None:
    """Validate the model's JSON answer. Returns {price_usd, source_url, quote} or None."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        ans = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    price, quote, url = ans.get("price_usd"), ans.get("quote") or "", ans.get("source_url")
    if not isinstance(price, (int, float)) or isinstance(price, bool) or not 0 <= price <= 500:
        return None
    if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https"):
        return None
    if _STALE.search(urlsplit(url).path):
        return None  # press releases / news / PDFs are often years out of date
    if _site(url) not in {_site(s) for s in searched}:
        return None  # source must be a site the search actually opened
    if price == 0:
        if not re.search(r"\bfree\b", quote, re.I):
            return None
    elif not re.search(rf"\$\s?{int(price)}\b", quote):
        return None  # the quote must state this exact price
    return {"price_usd": float(price), "source_url": _clean_url(url), "quote": quote[:200]}


async def lookup_price(name: str, address: str | None) -> dict | None:
    from ..llm import client  # lazy: keeps this module importable without openai configured

    resp = await client().responses.create(
        model=get_settings().openai_model,
        tools=[{"type": "web_search"}],
        include=["web_search_call.action.sources"],
        temperature=0,
        input=PROMPT.format(name=name, address=address or "New York, NY"),
    )
    searched = [
        s.url for o in resp.output if o.type == "web_search_call" for s in (getattr(o.action, "sources", None) or [])
    ]
    return parse_answer(resp.output_text, searched)


async def _cached_lookup(c: Candidate) -> dict | None:
    key = f"price:{c.id}"
    r = await _get_redis()
    if r:
        try:
            if (hit := await r.get(key)) is not None:
                return json.loads(hit)  # may be null: "already looked, nothing found"
        except Exception as e:
            log.warning("redis get failed: %s", e)
    try:
        found = await asyncio.wait_for(lookup_price(c.name, c.address), TIMEOUT_S)
    except Exception as e:  # never cache failures: retry next time
        log.warning("price lookup failed for %s: %s", c.name, e)
        return None
    if r:
        try:
            await r.set(key, json.dumps(found), ex=CACHE_TTL)
        except Exception as e:
            log.warning("redis set failed: %s", e)
    return found


def apply_price(c: Candidate, found: dict) -> None:
    c.facts = [f for f in c.facts if not f.key.endswith(".cost_usd")]  # replaces an assumed price
    c.cost_per_person_usd = found["price_usd"]
    c.price_known = True
    c.price_basis = "web_estimate"
    c.facts.append(
        Fact(
            key=f"place.{c.id}.cost_usd",
            value=found["price_usd"],
            source=f'{SOURCE}: "{found["quote"]}"',
            url=found["source_url"],
        )
    )


def apply_typical(c: Candidate) -> None:
    """No price anywhere: assume a typical NYC admission so the budget isn't understated."""
    c.cost_per_person_usd = c.typical_cost_usd or 0
    c.price_known = True
    c.price_basis = "typical"
    c.facts.append(
        Fact(
            key=f"place.{c.id}.cost_usd",
            value=c.cost_per_person_usd,
            source="Assumed: typical NYC price. No ticket price found, actual cost may differ",
        )
    )


async def check_planned(stops: list[Candidate], checked: set[str]) -> bool:
    """Look up every activity and event that made the plan without a real price. Before
    planning we only look up the top few, so the rest are checked here. Returns True if a
    price changed, which means the plan has to be rebuilt. `checked`: ids already tried."""
    if not get_settings().openai_api_key:
        return False
    todo = [
        c
        for c in stops
        if c.kind in ("activity", "event") and c.id not in checked and (not c.price_known or c.price_basis == "typical")
    ]
    checked.update(c.id for c in todo)
    changed = False
    for c, found in zip(todo, await asyncio.gather(*(_cached_lookup(c) for c in todo)), strict=True):
        if found:
            before = c.cost_per_person_usd if c.price_known else 0
            apply_price(c, found)
            changed = changed or c.cost_per_person_usd != before
    return changed


async def fill_missing_prices(cands: list[Candidate], limit: int = MAX_LOOKUPS) -> None:
    """Fill in prices for unpriced attractions, in place. Never raises.

    1. Web search (sourced) for the top `limit` unpriced attractions.
    2. Anything still unpriced that has a typical price (museums, zoos...) gets
       that typical price, marked as assumed.
    """
    if get_settings().openai_api_key:
        todo = [c for c in cands if not c.price_known and c.kind == "activity"]
        todo = sorted(todo, key=lambda c: c.score, reverse=True)[:limit]
        results = await asyncio.gather(*(_cached_lookup(c) for c in todo))
        for c, found in zip(todo, results, strict=True):
            if found:
                apply_price(c, found)
    for c in cands:
        if not c.price_known and c.typical_cost_usd is not None:
            apply_typical(c)
