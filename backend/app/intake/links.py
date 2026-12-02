"""Social media link import: get the post's text without scraping.

- TikTok:    public oEmbed endpoint returns the caption (no key, no app review).
- YouTube:   YouTube Data API v3 returns title + description (API key only).
- Instagram: its API needs Meta app review, so we ask for a screenshot or the
             pasted caption instead.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from ..config import get_settings
from ..tools.base import fetch_json
from .text import ImportText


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


async def fetch_link_text(url: str) -> ImportText:
    kind = platform(url)
    if kind == "tiktok":
        data = await fetch_json("GET", "https://www.tiktok.com/oembed", params={"url": url}, ttl=24 * 3600)
        return ImportText(text=data.get("title") or "", source="TikTok caption", url=url)
    if kind == "youtube":
        key = get_settings().youtube_api_key
        vid = youtube_id(url)
        if not key:
            raise LinkNotSupported("YouTube import isn't set up yet (missing YOUTUBE_API_KEY). Paste the description instead.")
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
        return ImportText(text=f"{sn.get('title', '')}\n{sn.get('description', '')}", source="YouTube title and description", url=url)
    if kind == "instagram":
        raise LinkNotSupported("Instagram links can't be read directly. Add a screenshot or paste the caption.")
    raise LinkNotSupported("Only TikTok and YouTube links can be read. For other posts, add a screenshot or paste the text.")


_URL = re.compile(r"https?://\S+")


def split_links(text: str) -> tuple[list[str], str]:
    """Pull URLs out of pasted text; return (urls, remaining text)."""
    urls = _URL.findall(text or "")
    return urls, _URL.sub(" ", text or "").strip()
