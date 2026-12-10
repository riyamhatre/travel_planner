"""Social import, end to end: links, pasted captions and screenshots -> verified NYC places.

Shared by the API (POST /trips/{id}/import) and the import evals, so the evals
always measure exactly what users get.
"""

from __future__ import annotations

from . import links, screenshot
from .text import ExtractedPlace, ImportText, extract_from_text


async def import_places(
    text: str, images: list[bytes] | None = None
) -> tuple[list[ExtractedPlace], list[screenshot.VerifiedPlace], list[str]]:
    """Returns (what the LLM extracted, what Google verified, notices for the user)."""
    notices: list[str] = []
    extracted: list[ExtractedPlace] = []

    urls, caption = links.split_links(text)
    for url in urls[:5]:
        try:
            extracted += await extract_from_text(await links.fetch_link_text(url))
        except links.LinkNotSupported as e:
            notices.append(str(e))
        except Exception:
            notices.append(f"Couldn't read {url}. Try a screenshot or paste the caption.")
    if caption:
        extracted += await extract_from_text(ImportText(text=caption, source="Pasted caption"))
    if images:
        extracted += await screenshot.extract_from_images(images, extra_text=caption)

    verified = await screenshot.verify_all(extracted)
    return extracted, verified, notices
