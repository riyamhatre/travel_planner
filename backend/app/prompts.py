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

READ_NOTES_SYSTEM = """The organizer of a group's NYC trip wrote notes about how the days should go (every day follows them).
Turn them into settings for the planner. The usual day runs 10:00-21:00 with these parts:
morning (10:30, sight or cafe), lunch (12:30), afternoon (14:15, sight), break (16:15, cafe or sight),
dinner (18:30), evening (20:15, bar or show).
Return JSON with exactly these keys:
- "day_start": "HH:MM" 24-hour if the notes say when to start ("start late" -> "12:00"), else null.
- "day_end": "HH:MM" 24-hour if the notes say when to finish ("done by 4pm" -> "16:00"), else null.
- "skip": parts of the day the notes explicitly say to leave out, from: morning, lunch, afternoon, break,
  dinner, evening. "no dinner" -> ["dinner"], "skip the evening" -> ["evening"]. Never infer a skip:
  "no bars", "no nightlife" or "no clubs" go in avoid only, and the evening stays (it can be a show).
- "brunch": true if they want brunch (it replaces the morning stop and lunch). Don't also skip lunch.
- "avoid": kinds of places, cuisines or neighborhoods they don't want, as short plain words
  ("no bars" -> ["bars"], "nothing in Williamsburg" -> ["Williamsburg"], "no seafood" -> ["seafood"]).
- "unhandled": EVERY other wish in the notes, quoted briefly: things they want to see or eat, places to
  include, vibes ("somewhere with a view", "we love pizza", "near Times Square"). The organizer is told
  these weren't applied, so leave none out. Only skip greetings and filler.
Never invent requests that aren't in the notes. Empty lists and null when unsure."""
