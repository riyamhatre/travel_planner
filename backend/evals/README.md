# Evals

Two questions, checked before every deploy:

1. **Are the plans good?** Itinerary evals run the real planning pipeline on test trips
   (`scenarios/`) and check every plan.
2. **Is the AI part accurate?** The verifier is checked on every plan. The social import is
   checked against hand-labeled posts (`import_cases/`).

## Running them

All commands run from `backend/`.

| Command | What it does | Cost |
|---|---|---|
| `python -m evals.run` | Itinerary evals on a fake NYC (`world.py`). Deterministic. | Free, ~1 s |
| `python -m evals.run --live` | Same scenarios against the real Google, events and OpenAI APIs | A few cents per scenario |
| `python -m evals.imports` | Social import accuracy on `import_cases/cases.json` (real LLM and Google) | About 1¢ per case |
| `pytest` | Also runs every offline scenario, and checks that each check catches what it should | Free |

The reports are written to `evals/reports/*-latest.md`, which lists every plan, warning and score.

**In CI**, the `eval` job runs offline on every push. `eval-live` is a manual button on
`main`: press it before deploying to prod.

## What's checked

**Hard rules** must hold for every plan. If one breaks, the run exits with code 1 and blocks the deploy.
- `vetoes_respected`: nothing a member vetoed. Matches whole words, plus everyday synonyms ("bars" → nightlife).
- `within_budget`: total ≤ the tightest member's cap, and the breakdown adds up.
- `open_during_visit`: every place is open for the whole visit.
- `travel_limit`: no ride is longer than the group's limit, and no PATH/LIRR rides.
- `schedule_consistent`: stops are in order, don't overlap, fit the day, and leave enough time to travel between them.
- `no_repeats`: no place appears twice.
- `saves_planned_or_explained`: each social save is in the plan or named in a warning.
- `narrative_grounded`: every number in the summary has a source.
- `scenario_expectations`: the scenario's own `expect` rules (below).

**Soft scores** are warn-only. They're compared with `baseline.json`, and a drop beyond the
tolerance exits with code 2, which CI shows as a warning without blocking.
- `interest_coverage_min`: fairness. How well the *least-served* member's interests are covered.
- `interest_coverage_avg`, `member_fit_gap`: average coverage, and the gap between the best- and worst-served member.
- `liked_destinations_used`, `disliked_items_in_plan`: how well the plan follows the group's votes.
- `travel_share`: share of the day spent on the train.
- `stops_per_day`, `cuisine_variety`, `unpriced_stops`.
- `narrative_first_draft_ok`, `narrative_fallback_used`: how often the LLM's summary needs a retry, or falls back to the plain summary.
- `narrative_unknown_names` (live only): an LLM judge lists the place names in the summary, and any name that isn't a planned stop is counted. The verifier only checks numbers, so this catches made-up places.
- `budget_used`, `warnings`: info only, never compared.

A warning also fires when `app/data/fares.json` hasn't been re-checked for 90 days.

## Adding things when you add features

**A new test trip:** add `scenarios/<name>.json`. Nothing else to register.

```jsonc
{
  "description": "One line: what could go wrong here",
  "request": { /* a TripRequest, as the API takes it */ },
  "votes": [{"member": "A", "item": "harlem", "action": "like"},                  // neighborhood id
            {"member": "A", "kind": "place", "item": "Harlem Korean Kitchen", "action": "dislike"}],
  "saves": [{"name": "Golden Steam Dumplings", "area": "Chinatown"}],            // social imports
  "world": {                                                                      // offline only
    "places": [{"name": "...", "hood": "chinatown", "types": ["chinese_restaurant", "restaurant", "food"],
                "price_level": 1, "price_usd": 30, "hours": {"days": [0,2,3,4,5,6], "open": "10:00", "close": "21:00"}}],
    "events": [{"name": "...", "hood": "harlem", "day_offset": 0, "time": "19:30"}],
    "llm_bad_drafts": 1,                                                          // LLM invents numbers N times
    "notes_answer": {"days": [{"day": 1}, {"day": 2, "day_end": "16:00"}],      // offline: what the AI reads
                     "avoid": ["bars"], "unhandled": []}                          // from request.notes
  },
  "expect": {
    "days": 2, "min_stops_per_day": 3,
    "must_include": ["..."], "must_not_include": ["..."], "warning_mentions": ["..."],
    "no_stops_tagged": ["nightlife"], "kinds_present": ["food"],
    "days_in": ["harlem"], "days_not_in": ["astoria"],
    // organizer notes (request.notes). Day numbers start at 1; times are "HH:MM"
    "notes_say": ["the last day", "ends by 4:00 PM"],  // in "Following your notes: ..."
    "notes_dont_say": ["every day"], "notes_unhandled": ["pizza"],  // in "Couldn't apply from your notes: ..."
    "day_ends_by": {"2": "16:00"}, "day_starts_at_or_after": {"2": "12:00"},
    "day_runs_past": {"1": "17:00"},                    // this day wasn't cut short by mistake
    "no_food_from": {"1": "17:00"}, "brunch_on": [1, 2]
  },
  "live": false,                    // skip in --live (e.g. it relies on fake places)
  "known_issue": "why it fails"     // optional, see below
}
```

**A new rule or score:** write one function in `checks.py`:

```python
@hard("reservation_times_respected")          # list of problems, [] = pass
def reservation_times_respected(ctx): ...

@soft("walking_minutes", better="lower", tol=5)  # a number, or None if not applicable
def walking_minutes(ctx): ...
```

Then add a test to `tests/test_evals.py` that plants the problem and asserts the check catches it.

**A new external API:** fake it in `world.py` → `offline()`. The offline run raises an error
if anything tries to call the network for real, so you'll notice if you forget.

**A new neighborhood:** add its coordinates to `HOODS` in `world.py`. Its places are generated automatically.

**You changed scoring on purpose and the scores moved:** look at the report, and if the new plans
are better, run `python -m evals.run --update-baseline` and commit `baseline.json` with your change.

**Known issues:** a scenario with `"known_issue": "..."` still runs and its failures appear in the
report, but they don't block. Once the bug is fixed the report says *"remove the known_issue marker"*.
Then delete the marker, so the scenario protects against the bug coming back.

## Collecting social import examples

The import eval is only as good as its examples. Aim for **30–50 real posts**. The 8 in
`cases.json` are hand-written seeds that show the format, not real posts.

**Where to get them:** the posts your team and test users actually save. Scroll TikTok,
Instagram and YouTube for NYC food and things-to-do content, and save whatever you'd send
to a friend. Real posts are messier than anything you'd write yourself, and that's the point.

**A good mix** (roughly):
- ~40% easy: one place, clearly named in the caption
- ~20% several places in one post ("5 dumpling spots in Chinatown")
- ~15% screenshots, especially Instagram (the app can't read Instagram links), with the place
  only on the image: signage, a location tag, text overlay
- ~10% chains, where the right branch matters (Joe's Pizza Carmine St vs. Broadway)
- ~15% posts that should import *nothing*: vibes or POV posts, brands, places outside NYC, closed places

**How to label one:** look the place up on Google Maps and use the name Maps shows.

```bash
# caption you copied
python -m evals.imports add --type caption --input "katz deli pastrami is unreal" \
    --expect "Katz's Delicatessen @ Houston" --alias "Katz's Deli"

# TikTok or YouTube link
python -m evals.imports add --type link --input "https://www.tiktok.com/@someone/video/123" \
    --expect "Nom Wah Tea Parlor @ Doyers" --expect "Prosperity Dumpling @ Eldridge"

# screenshot (the file is copied into import_cases/files/)
python -m evals.imports add --type screenshot --file ~/Desktop/IMG_1234.PNG --expect "Levain Bakery"

# a post with no NYC place in it
python -m evals.imports add --type caption --input "POV: NYC rent 💀" --expect none
```

- `@ words` is optional. Those words must appear in Google's address exactly as Google writes it
  ("5th Ave", not "Fifth"), so use it to pick the right branch of a chain.
- `--alias` adds another name for the `--expect` just before it ("The Met"). In a post with
  several places, put each alias right after its own place.
- A place that's fine to save but not required (the food court a stall is in) goes in the case's
  `"also_ok": [{"name": "Tangram"}]` in `cases.json`: saving it isn't counted as wrong.
- A hard case you've decided not to fix yet: add `"known_issue": "why"` to it in `cases.json`. It still
  runs and shows as ⚠️, but isn't counted in the headline numbers or warnings.
- If Google has no match for a place, saving nothing is the right answer: leave it out of `expected`.
- Fixed a label? `python -m evals.imports --rescore` re-scores the last run without calling any API.
- Adding the same post twice is skipped, so a script of `add` commands is safe to re-run.
- `--note` records why the case is interesting.

**Privacy:** only keep screenshots you're fine committing to the repo. Crop out other people's
usernames, faces and DMs.

**Reading the result:**
- *saved correctly* is the headline number, and the eval warns below 80%.
- *wrong places saved* is the most harmful failure, because it puts a place the post never meant
  into someone's trip. The eval warns above 0.
- *lost at Google verification*: the LLM found the name, but Google matched it to nothing or
  to something outside NYC.
- *links that couldn't be read*: TikTok blocked the request. This is a different problem from a wrong answer.

## What the evals found (December 2026)

The first rounds of evals found these problems. Each fix has a regression test, so the bug
can't quietly come back.

### Itinerary planning (offline evals)

| Problem | Example | Fix |
|---|---|---|
| A veto matched parts of words | "no seafood" removed **all** food, because "seafood" contains the tag "food" | Vetoes match whole words (`app/scoring.py`) |
| Vetoes only understood the app's tag names | "no bars or clubs" still planned a cocktail bar | Everyday words map to tags: bars/clubs/pubs → nightlife, coffee → cafes, ... |
| One fan outvoted the group | Astoria got a day with 1 like and 3 dislikes | A neighborhood counts as liked only if likes + saves outnumber dislikes (`pipeline.pick_day_neighborhoods`) |
| Day 1 spent the whole budget | $150 for 2 days: 4 stops on day 1, 1 on day 2. With $25, day 2 was empty | Each day gets an even share of what's left, plus 25% slack; unspent money rolls over. Saved must-do places may use the whole budget (`itinerary.Budget`) |
| A category veto removed whole neighborhoods | "no bars" removed 5 of 19 neighborhoods (West Village, Harlem, ...); "no parks" removed 10 | Only a veto that names a neighborhood removes it. Otherwise the veto removes matching stops, and a neighborhood that has the vetoed thing ranks lower, like one dislike (`scoring.score_neighborhood`) |
| The same trip gave a different plan after a server restart | Searches ran in an order that changed every time the server restarted | Searches run in sorted order (`discovery.discover_places`) |

Side effect of the budget fix: with $25 for 2 days, the plan has free stops both days and no meal.
Two days of subway fares leave $13, and the cheapest meal is $15.

### Social import (live evals, 60 real posts)

| Round | Saved correctly | Wrong places saved |
|---|---|---|
| First run | 80% | 9 |
| After fixing our own labels and scoring | 91% | 5 |
| After the fixes below | 97% | 1 (an outfit post, see below) |
| Final run, all fixes | **99%**, then 100% after the Tokyo Ya fix | **0** |

| Problem | Example | Fix |
|---|---|---|
| Google's top result was accepted even when it was a different place | "Prosperity Dumpling" saved as **Tasty Dumpling** | Google's name must match the post's name (`places.name_matches`). If nothing matches, nothing is saved |
| The name check was too loose for two-word names | "Mini Konbini" matched "Mini Market" on "mini" alone | Two-word names must match both words; small typos ("Shangai 21") are still fine |
| Neighborhoods were saved as if they were places | "Flushing" was saved from a caption | Google results that are areas (neighborhoods, towns) are skipped (`places.is_area`) |
| Wrong branch of a chain | Caption said "118A Eldridge St", the app saved Vanessa's on the Upper West Side | The AI now extracts addresses and streets from posts, and they pick the branch (`places.find_branches`) |
| Wrong branch when the post gives no address | A Chelsea Market food crawl saved the Times Square Los Tacos | When 2+ other places in the post are within 2 km of each other, the nearest branch wins, with one extra search near them (`screenshot.pick_branches`) |
| Names written differently by the AI were missed | "@tokyoya.astoria" was read as "Tokyoya", but Google says "Tokyo Ya" | Names that differ only in spacing match |
| That rule misfired on its first version | Russ & Daughters **Cafe** + the High Line → the Hudson Yards shop | A branch whose name matches exactly wins, and "nearest" needs 2+ places close together |

Smaller things:
- **Our own labels were sometimes wrong.** Usually the street word was wrong ("Fifth" vs Google's "5th Ave"),
  or Google listed the place on another street. Always check a ❌ against the "saved" column before changing code.
- **The eval's name comparison was too strict at first** ("LOS TACOS No.1" vs "Los Tacos No. 1"). Fixed in `evals/imports.py`.

### Runs for the organizer-notes release (December 8, 2026)

The organizer can now write notes for the plan ("brunch instead of lunch, done by 4pm on the last
day"), read into settings for each day. Only the organizer can build; friends submit when they're done.
The evals were run on the first version of the notes (`d6b6aa5`), on the final version (`82b1312`),
after the brunch fix and per-day notes, and again after the four notes trips were added (`a8016c3`,
same app code as `82b1312`):

| Eval | First version | Final version | With notes trips |
|---|---|---|---|
| Offline | 19 trips: no hard rule broken, 21 soft scores below `baseline.json`, in 8 trips | Same, every score identical | 23 trips: all pass, the same 21 soft scores |
| Live | 13 trips: PASS, including the 4 veto trips | 13 trips: PASS | 17 trips: PASS, including the 4 notes trips read by the real AI |
| Social import (59 posts) | 59 of 59 fully right (29 captions, 24 links, 6 screenshots) | 59 of 59 | 59 of 59 |

Live soft scores move a little between runs because the real data changes:

| Live mean | Final version (13 trips) | With notes trips (17 trips) |
|---|---|---|
| Interest coverage, least-covered member | 0.87 | 0.84 |
| Interest coverage, average | 0.95 | 0.92 |
| Member fit gap (lower is better) | 0.38 | 0.38 |
| Stops per day | 4.3 | 4.2 |
| Meals planned | 0.88 | 0.91 |
| Summary passed the fact check on the first draft | 100% | 100% |

The two live runs average different trips: the notes trips have shorter days on purpose (an early
end, a late start, a skipped dinner), which pulls stops per day down a little.

The 21 lower soft scores aren't caused by the notes: the offline run gives exactly the same scores
without them. They came with the group-voting merge (fair plans, stop swaps, short decks). Most are
interest coverage (12) and member fit gap (4); also cuisine variety (2), stops per day (2) and
travel share (1). The trips are `veto_nightlife` and `monday_closures` (4 each), `group_votes_majority`,
`social_saves_must_do` and `veto_neighborhood` (3 each), `save_out_of_reach` (2), and
`big_group_fairness` and `long_trip_variety` (1 each). `baseline.json` wasn't updated: someone should
check in the report whether these plans are really worse before running `--update-baseline`.

Trying real notes with the real AI (gpt-4o-mini) found three problems, now fixed and tested: the AI
sometimes returned the days in another format, read "before 4pm" as 15:59, and read "no museums on
Sunday" as skipping Sunday morning (a part of the day is now skipped only if the notes mention it).

### Trips with organizer notes (added December 8, 2026)

Four eval trips now have notes, checked by the `notes_followed` rule (and `vetoes_respected` for
what the notes say to avoid). The eval reads the notes the same way creating a trip does. Offline,
the scenario's `world.notes_answer` stands in for the AI; live, gpt-4o-mini reads the real words, so
a prompt or model change that misreads notes fails the live run.

| Trip | Notes | Checks |
|---|---|---|
| `notes_last_day_early` | "the last day finish before 4pm" (3 days) | Only day 3 ends by 4pm; days 1-2 run past 5pm |
| `notes_brunch_every_day_no_bars` | "brunch instead of lunch every day, and no bars" | Brunch before noon both days, no lunch too, no bars |
| `notes_different_days` | "no dinner on the first day, start at noon on Sunday. we love pizza" | No dinner Saturday, Sunday starts at noon, "pizza" reported as not applied |
| `notes_no_inferred_skip` | "no museums on Sunday" | Nothing skipped, reported as not applied |

All four pass offline and live. To be sure the rule catches mistakes, it was also run against broken
versions: the old "every day ends at 4pm" bug, a planner that ignores notes, no guard against inferred
skips, and an AI that misses "no bars" or the brunch. Each one failed the rule.

### Known and open
- **Pixiee Meals** (known hard case): the post names it only as `@pixieemealss`. The app ignores handles
  and hashtags on purpose, because they're usually the creator. The TikTok location tag names a lounge
  at the same address, so the app saves that.
- **Outfit and brand posts are unstable:** "my new fit from @aritzia #soho" saved the Aritzia SoHo store
  in one run and nothing in the next. This is the AI answering differently each time. If it keeps happening,
  tell the AI that brands someone is wearing or using aren't places to go.
- **Members left out (partly fixed):** in 4 of 18 test trips, at least one member's interests got no stops at
  all, usually the museum or entertainment fan, because those cost money and parks are free. The scheduler now
  prefers stops for members nothing covers yet (`FAIRNESS_BONUS`, about as strong as two likes), which fixed 2 of
  the 4. The other 2 can't be fixed by scheduling: there isn't enough money (`tight_budget`: $25 for 2 days;
  `big_group_fairness`: six people with one interest each would need about $92 on a $90 budget). The trade-off:
  a museum ticket can use up the money that would have paid for dinner that day.
