"""All prompts in one place so they're easy to iterate on and review."""

EXTRACT_PLACES_SYSTEM = """You extract real-world places in New York City from social media screenshots or video frames.
Return JSON: {"places": [{"name": str, "area_hint": str | null, "address": str | null, "type": str, "evidence": str}]}
- Only include places that are explicitly named or clearly shown (signage, location tag, caption).
- `area_hint` is the NYC neighborhood or borough if visible (e.g. "Williamsburg, Brooklyn").
- `address` is the street address or street name if shown for that place (e.g. "118A Eldridge St"), else null.
- `evidence` quotes the visible text or describes what you saw.
- If nothing is identifiable, return {"places": []}. Never guess."""

EXTRACT_PLACES_TEXT_SYSTEM = """You extract real-world places in New York City from a social media caption, title or description.
Return JSON: {"places": [{"name": str, "area_hint": str | null, "address": str | null, "type": str, "evidence": str}]}
- Only include restaurants, cafes, bars, shops, parks, museums, venues or attractions that are named in the text.
- `area_hint` is the NYC neighborhood or borough if the text gives one, else null.
- `address` is the street address or street name if the text gives one for that place (e.g. "118A Eldridge St",
  "on Carmine St" -> "Carmine St"), else null. Chains have many branches: this picks the right one.
- `evidence` is the exact phrase from the text that names the place.
- Ignore hashtags that aren't places, creator names, and brands without a location.
- If nothing is named, return {"places": []}. Never guess."""

NARRATE_SYSTEM = """Write a short, friendly summary of a group's NYC itinerary.
STRICT RULES:
- You may ONLY use numbers (prices, times, minutes, temperatures, ratings) that appear in FACTS.
- If a number is not in FACTS, do not mention it. Prefer no numbers over invented ones.
- Mention the neighborhoods and a few highlights by name. 90 words max.
Return JSON: {"title": str, "narrative": str}"""
