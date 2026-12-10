"""Shared HTTP + caching for every data tool.

All tools return `Fact`s, never bare values, so provenance travels with data.
Responses are cached in Redis (keyed by URL + params) to save API spend and
make the demo fast. If Redis isn't running, caching is skipped quietly.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)

_redis: Any = None  # None = not checked yet, False = unavailable


async def _get_redis():
    """Connect once; if Redis isn't reachable, disable caching for this process."""
    global _redis
    if _redis is None:
        try:
            import redis.asyncio as redis

            client = redis.from_url(get_settings().redis_url, socket_connect_timeout=1)
            await client.ping()
            _redis = client
        except Exception:
            log.info("Redis not available; running without cache")
            _redis = False
    return _redis or None


def _cache_key(method: str, url: str, params: Any, body: Any, fields: str | None = None) -> str:
    # `fields` (Google's field mask) is part of the key: asking for more fields must
    # not return an old cached answer without them. API keys are never part of it.
    raw = json.dumps([method, url, params, body, fields], sort_keys=True, default=str)
    return "http:" + hashlib.sha256(raw.encode()).hexdigest()


class APIError(RuntimeError):
    """HTTP error that includes the API's own error message (much easier to debug)."""


async def fetch_json(
    method: str,
    url: str,
    *,
    params: dict | None = None,
    json_body: dict | None = None,
    headers: dict | None = None,
    ttl: int | None = None,
) -> dict:
    key = _cache_key(method, url, params, json_body, (headers or {}).get("X-Goog-FieldMask"))
    r = await _get_redis()
    if r:
        try:
            if (hit := await r.get(key)) is not None:
                return json.loads(hit)
        except Exception as e:  # cache must never break the request
            log.warning("redis get failed: %s", e)

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.request(method, url, params=params, json=json_body, headers=headers)
        if resp.is_error:
            raise APIError(f"{resp.status_code} from {url.split('?')[0]}: {resp.text[:500]}")
        data = resp.json()

    if r:
        try:
            await r.set(key, json.dumps(data), ex=ttl or get_settings().cache_ttl_seconds)
        except Exception as e:
            log.warning("redis set failed: %s", e)
    return data
