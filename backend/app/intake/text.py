"""Shared types + text extraction for social imports."""

from __future__ import annotations

from pydantic import BaseModel

from .. import llm, prompts


class ImportText(BaseModel):
    text: str
    source: str  # "TikTok caption", "Pasted caption", ...
    url: str | None = None


class ExtractedPlace(BaseModel):
    name: str
    area_hint: str | None = None
    address: str | None = None  # street address or street written in the post: picks the right branch
    type: str = ""
    evidence: str = ""
    source: str = ""


async def extract_from_text(item: ImportText) -> list[ExtractedPlace]:
    if not item.text.strip():
        return []
    data = await llm.json_chat(prompts.EXTRACT_PLACES_TEXT_SYSTEM, item.text[:4000])
    return [ExtractedPlace(**p, source=item.source) for p in data.get("places", [])]
