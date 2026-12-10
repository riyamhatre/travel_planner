"""Social media link import: get the post's text without scraping.

- TikTok:    the public video page embeds the caption and the tagged location as
             JSON. (TikTok's oEmbed endpoint stopped returning captions, so it's
             only a fallback now.) If TikTok blocks the request, we ask for a
             screenshot or the pasted caption.
- YouTube:   YouTube Data API v3 returns title + description (API key only).
- Instagram: its API needs Meta app review, so we ask for a screenshot or the
             pasted caption instead.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import parse_qs, urlparse

import httpx

from ..config import get_settings
from ..tools.base import fetch_json
from .text import ImportText

log = logging.getLogger(__name__)

_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
_TIKTOK_DATA = re.compile(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', re.S)


class LinkNotSupported(ValueError):
    """The link can't be read directly; the message tells the user what to do instead."""


def platform(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if "tiktok.com" in host:
        return "tiktok"
    if "youtube.com" in host or "youtu.be" in host:
        return "youtube"
    if "instagram.com" in host:
        return "instagram"
    return "other"


def youtube_id(url: str) -> str | None:
    u = urlparse(url)
    if "youtu.be" in u.netloc:
        return u.path.strip("/").split("/")[0] or None
    if u.path.startswith(("/shorts/", "/embed/", "/live/")):
        return u.path.split("/")[2] or None
    return (parse_qs(u.query).get("v") or [None])[0]


def parse_tiktok_page(html: str) -> str:
    """Caption + tagged location from a TikTok video page, as plain text ('' if absent)."""
    m = _TIKTOK_DATA.search(html or "")
    if not m:
        return ""
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return ""
    item = (((data.get("__DEFAULT_SCOPE__") or {}).get("webapp.video-detail") or {}).get("itemInfo") or {}).get(
        "itemStruct"
    ) or {}
    parts = [(item.get("desc") or "").strip()]
    poi = item.get("poi") or {}
    if poi.get("name"):
        where = ", ".join(x for x in (poi.get("name"), poi.get("address")) if x)
        parts.append(f"Tagged location: {where}")
    return "\n".join(p for p in parts if p)


async def _tiktok_text(url: str) -> str:
    try:  # follows share links like tiktok.com/t/... and vm.tiktok.com/...
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers=_BROWSER_HEADERS) as client:
            resp = await client.get(url)
        if text := parse_tiktok_page(resp.text):
            return text
        log.info("TikTok page had no caption (status %s)", resp.status_code)
    except httpx.HTTPError as e:
        log.warning("TikTok page fetch failed: %s", e)
    try:  # fallback: oEmbed used to return the caption as "title"
        data = await fetch_json("GET", "https://www.tiktok.com/oembed", params={"url": url}, ttl=24 * 3600)
        return (data.get("title") or "").strip()
    except Exception as e:
        log.warning("TikTok oEmbed failed: %s", e)
        return ""


async def fetch_link_text(url: str) -> ImportText:
    kind = platform(url)
    if kind == "tiktok":
        text = await _tiktok_text(url)
        if not text:
            raise LinkNotSupported(
                "Couldn't read that TikTok's caption. Add a screenshot or paste the caption instead."
            )
        return ImportText(text=text, source="TikTok caption", url=url)
    if kind == "youtube":
        key = get_settings().youtube_api_key
        vid = youtube_id(url)
        if not key:
            raise LinkNotSupported(
                "YouTube import isn't set up yet (missing YOUTUBE_API_KEY). Paste the description instead."
            )
        if not vid:
            raise LinkNotSupported("That doesn't look like a YouTube video link.")
        data = await fetch_json(
            "GET",
            "https://www.googleapis.com/youtube/v3/videos",
            params={"part": "snippet", "id": vid, "key": key},
            ttl=24 * 3600,
        )
        items = data.get("items") or []
        if not items:
            raise LinkNotSupported("That YouTube video is private or doesn't exist.")
        sn = items[0]["snippet"]
        return ImportText(
            text=f"{sn.get('title', '')}\n{sn.get('description', '')}", source="YouTube title and description", url=url
        )
    if kind == "instagram":
        raise LinkNotSupported("Instagram links can't be read directly. Add a screenshot or paste the caption.")
    raise LinkNotSupported(
        "Only TikTok and YouTube links can be read. For other posts, add a screenshot or paste the text."
    )


_URL = re.compile(r"https?://\S+")


def split_links(text: str) -> tuple[list[str], str]:
    """Pull URLs out of pasted text; return (urls, remaining text)."""
    urls = _URL.findall(text or "")
    return urls, _URL.sub(" ", text or "").strip()
