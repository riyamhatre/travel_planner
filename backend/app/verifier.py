"""Verifier: every number in the LLM's narrative must trace back to a Fact.

Run this on the final plan text before showing it. If it fails, either
regenerate the narrative or strip the offending sentences.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .models import Fact, VerificationResult

# Money ($42, $42.50), times (7:15, 7:15pm), percentages, and plain numbers.
_NUMBER_RE = re.compile(r"\$?\d+(?:[.,:]\d+)?\s*(?:%|am|pm)?", re.IGNORECASE)

# Numbers that are fine without a source (small counts like "2 friends", "day 1").
_ALLOWED_SMALL_INTS = {str(i) for i in range(0, 11)}


def _normalize(token: str) -> str:
    t = token.lower().replace("$", "").replace(",", "").replace(" ", "")
    t = t.removesuffix("am").removesuffix("pm").removesuffix("%")
    if re.fullmatch(r"\d+\.0+", t):
        t = t.split(".")[0]
    return t


def _fact_values(facts: Iterable[Fact]) -> set[str]:
    values: set[str] = set()

    def add(v: Any) -> None:
        if isinstance(v, bool) or v is None:
            return
        if isinstance(v, (int, float)):
            values.add(_normalize(f"{v:.2f}"))
            values.add(_normalize(str(round(v))))
            values.add(_normalize(str(v)))
        elif isinstance(v, str):
            for m in _NUMBER_RE.findall(v):
                values.add(_normalize(m))
        elif isinstance(v, dict):
            for x in v.values():
                add(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                add(x)

    for f in facts:
        add(f.value)
    return values


def verify(narrative: str, facts: list[Fact]) -> VerificationResult:
    grounded = _fact_values(facts)
    ungrounded = []
    for token in _NUMBER_RE.findall(narrative):
        norm = _normalize(token)
        if not norm or norm in _ALLOWED_SMALL_INTS:
            continue
        if norm not in grounded:
            ungrounded.append(token.strip())
    return VerificationResult(ok=not ungrounded, ungrounded_numbers=ungrounded)
