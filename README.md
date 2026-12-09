# TravelTogether

**An AI group trip planner for New York City that never makes up a fact.**

**Live app:** https://traveltogether-staging-uxawrjsfca-ue.a.run.app

Planning a day out means jumping between Google Maps, social media, event sites, restaurant apps and transit apps, while the group chat never decides. General AI planners invent travel times and prices and can't guarantee a budget. TravelTogether plans real, budget-safe NYC itineraries together:

| Feature | How |
|---|---|
| **Every number has a receipt** | Prices, travel times, ratings and hours come only from APIs, stored as `Fact`s (value, source, timestamp). A **verifier** rejects any AI-written text that contains a number not backed by a Fact. |
| **Swipe to decide** | Swipe right, left or up on NYC neighborhoods, then on restaurants, cafes, parks, museums, bars and live events inside the ones you liked. |
| **Real subway directions** | Step-by-step subway, bus and walking directions between every stop from Google Routes, with real line colors. Out-of-scope services (PATH, LIRR, Metro-North, NJ Transit) are flagged. |
| **Budget and travel limits are guaranteed** | A knapsack optimizer picks the best set of stops, then a scheduler checks opening hours, the group's max travel time per ride, and the budget (keeping a fare in reserve for the ride home). When a stop fails a check, it's swapped and the app says why. |
| **Group mode** | Share an invite link. Friends add their own budget, interests, cuisines and one veto, then vote. The plan fits the tightest budget, and the app compares several drafts and keeps the one fairest to the least happy member. |
| **Organizer notes** | The organizer can write notes like "brunch instead of lunch, done by 4pm". The AI only turns them into fixed settings (start/end time, parts of the day to skip, brunch, things to avoid); the planner applies them. Anything it can't do is listed in the plan's notes. |
| **Learns from a few swipes** | Each member swipes a short deck. Likes and dislikes become tastes (a cuisine, a price band, "museums"), so places nobody voted on are ranked too. |
| **Swap a stop** | Don't like one stop? Pick from up to three replacements that are open, within the travel limit and budget, and still fit the rest of the day. |
| **Social media import** | Paste TikTok links (caption via TikTok's public oEmbed), YouTube links (YouTube Data API), captions, or Instagram screenshots (vision model). Every place is **verified on Google Maps and must be inside NYC** before it's saved. No scraping. |

**Scope (MVP):** the five boroughs only. Trips start and end in NYC. Subway, local buses and walking only.

## Planning a trip with your group

1. **Organizer:** open the [live app](https://traveltogether-staging-uxawrjsfca-ue.a.run.app). Fill in **The trip** (start point, date, days, restaurant prices, and optional **Notes for the plan**) and **You** (name, budget, interests, cuisines, one veto). Press **Start planning**.
2. **Share the invite link:** press **Copy invite link** at the top, or **Copy** in the **Friends and votes** panel. It looks like `…run.app/join/ab12cd34`. Send it to the group chat.
3. **Each friend** opens the link, sees "Join [organizer]'s trip", fills in only the **You** part and presses **Join the trip**. The trip details and the notes are set by the organizer.
4. **Everyone swipes** on neighborhoods, then places: right to like, left to skip, up to save. Anyone can also add places from TikTok, YouTube, captions or screenshots.
5. **Each friend presses Submit my preferences** when they're done. The **Friends and votes** list shows who has submitted and who is still choosing. Votes made after submitting still count.
6. **The organizer presses Build our itinerary** once everyone has submitted. Only the organizer sees this button. Everyone who opens the link sees the same plan.

Good to know:
- Someone who joins after the plan is built isn't in it. The app says so, and the organizer can build again to include them.
- The organizer is whoever created the trip. The app knows you by the name saved in your browser; on another device, type the same name and press "I'm that [name], take me back in". There are no accounts, so this keeps honest friends from mixing things up but isn't security.
- Each browser remembers who you are on a trip, so you can close the link and come back later.
- Only the organizer has the notes box, and notes can't be edited after the trip is created. Everyone's veto counts.

## How it works

```
Browser (HTML/CSS/JS) ──► FastAPI on Cloud Run ──► Firestore (trips, members, votes, saves)
                                │
   1. rank neighborhoods        │ Google Places (find center) + Google Routes (subway time from start)
   2. discover places + events  │ Google Places (cuisine, price, rating, hours) + Real-Time Events Search
   3. score                     │ interests, cuisines, vetoes, votes, social saves
   4. preselect                 │ knapsack optimizer (money + time)
   5. schedule day by day       │ opening hours, max travel per ride, budget, Google Routes directions
   6. narrate + verify          │ LLM summary using only Facts; verifier rejects invented numbers
   7. weather advisory          │ Open-Meteo
```

One Cloud Run service serves both the UI (`/`, `/join/{trip}`) and the API (`/trips…`, docs at `/docs`).
Infra: Terraform (Artifact Registry, Cloud Run staging + prod, Secret Manager, Firestore).
CI/CD: GitLab (lint, Terraform validate, tests, Cloud Build, deploy to staging with smoke tests, manual deploy to prod).

## Repo layout

```
backend/
  app/
    main.py            # API routes + serves the UI
    models.py          # Fact, TripRequest, Neighborhood, Candidate, Leg, Itinerary
    discovery.py       # neighborhood ranking, place + event discovery
    itinerary.py       # day-by-day scheduler with hours / travel / budget checks   ← tested
    optimizer.py       # money + time knapsack                                        ← tested
    scoring.py         # interests, cuisines, vetoes, votes, saves                    ← tested
    notes.py           # organizer's notes -> settings (times, skips, brunch, avoids)  ← tested
    fairness.py        # drafts several plans, keeps the fairest one                  ← tested
    taste.py           # learns tastes from a few swipes, picks the swipe deck        ← tested
    swap.py            # replacements for one stop                                    ← tested
    verifier.py        # rejects ungrounded numbers in AI text                        ← tested
    store.py           # trip storage: in-memory locally, Firestore in the cloud
    agent/pipeline.py  # ties it together and writes the summary
    tools/             # places, routes, events, weather, base (HTTP + cache)
    intake/            # links.py (TikTok/YouTube), screenshot.py, text.py, video.py (stretch)
    data/              # neighborhoods.json (curated list), fares.json (MTA fare, filled in by hand)
    static/            # the UI: index.html, styles.css, app.js (no build step)
    prompts.py, llm.py, config.py
  scripts/smoke_test.py  # checks every data source with your real keys
  tests/
  evals/               # itinerary + social-import evals, see backend/evals/README.md
infra/                 # Terraform
.gitlab-ci.yml
docker-compose.yml
```

## Run locally

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp ../.env.example .env              # add your API keys
pytest -q
python -m scripts.smoke_test         # every data source should say PASS
uvicorn app.main:app --reload --port 8080
```

- App: http://localhost:8080
- Demo mode (sample data, no keys needed): http://localhost:8080/?demo=1
- API docs: http://localhost:8080/docs

Locally, trips are kept in memory and disappear when the server restarts. With Docker: `docker compose up --build`.

Before your first commit: `pip install pre-commit && pre-commit install`, then `ruff check --fix . && ruff format .` in `backend/`.

**Subway fare:** `backend/app/data/fares.json` holds MTA's fare rules, copied by hand (last checked Dec 2, 2026). Re-check it when MTA changes fares.

**Evals** (run before every deploy): `python -m evals.run` (offline, free), `python -m evals.run --live` and `python -m evals.imports` (real APIs, costs a little). See [backend/evals/README.md](backend/evals/README.md).

The itinerary evals are 23 sample trips (budgets, vetoes, votes, closures, social saves, ...). Four of them have organizer notes, and the `notes_followed` rule checks that the plan does what the notes asked, on the right days:

| Trip | Notes | Checked |
|---|---|---|
| `notes_last_day_early` | "the last day finish before 4pm" (3 days) | Only the last day ends by 4pm |
| `notes_brunch_every_day_no_bars` | "brunch instead of lunch every day, and no bars" | Brunch before noon both days, no bars |
| `notes_different_days` | "no dinner on the first day, start at noon on Sunday. we love pizza" | Each day gets only its own change; "pizza" is reported as not applied |
| `notes_no_inferred_skip` | "no museums on Sunday" | Nothing is skipped; reported as not applied |

Offline, each trip includes the AI's answer, so the run is free and always the same. Live, gpt-4o-mini reads the real notes, so a prompt or model change that misreads them fails before deploy.

**Latest run** (December 8, 2026, on `main` at `a8016c3`, the code that's deployed):

| Eval | Result |
|---|---|
| Offline (23 trips) | All pass. 21 soft scores are below the baseline; they came with the Dec 7 group-voting merge and need a look (see the eval README) |
| Live (17 trips, real Google, OpenAI and events data) | All pass, including the 4 notes trips |
| Social import (59 real posts) | 59 of 59 fully right |

Live averages: members get 92% of their interests covered by at least one stop (84% for the least-covered member of each trip), 4.2 stops a day, 91% of meals planned, and every AI summary passed the fact check on its first draft.

## API keys

| Key | Where | Notes |
|---|---|---|
| `OPENAI_API_KEY` | platform.openai.com | summaries, place extraction |
| `GOOGLE_PLACES_API_KEY` | Google Cloud, enable **Places API (New)** | set a billing budget alert |
| `GOOGLE_ROUTES_API_KEY` | Google Cloud, enable **Routes API** | |
| `RAPIDAPI_KEY` | rapidapi.com, subscribe to **Real-Time Events Search** | free tier |
| `YOUTUBE_API_KEY` | Google Cloud, enable **YouTube Data API v3** | optional, only for YouTube links |
| Open-Meteo, TikTok oEmbed | none needed | free |

## Current deployment

The live app runs as the `staging` stack in the Google Cloud project `ieor4577-515217` (us-east1): Cloud Run service `traveltogether-staging`, Firestore for trips, API keys in Secret Manager, Terraform state in `gs://ieor4577-515217-tfstate`. It scales to zero when idle.

This GitHub repo isn't connected to the GitLab pipeline below, so deploys are run by hand. To deploy the current `main` (needs Owner access to the project and `gcloud auth login`):

```bash
SHA=$(git rev-parse --short HEAD)
IMG=us-east1-docker.pkg.dev/ieor4577-515217/traveltogether/backend:$SHA
(cd backend && gcloud builds submit . --tag $IMG --region us-east1 --project ieor4577-515217)
cd infra
terraform init -backend-config="bucket=ieor4577-515217-tfstate" -backend-config="prefix=traveltogether/staging"
terraform apply -var="project_id=ieor4577-515217" -var="region=us-east1" -var="env=staging" -var="backend_image=$IMG"
curl -fsS https://traveltogether-staging-uxawrjsfca-ue.a.run.app/health   # smoke test
```

Health check is `/health`, not `/healthz`: Cloud Run answers paths ending in "z" itself. `backend/.gcloudignore` keeps `.env` and `.venv` out of the Cloud Build upload.

## Deploy (one-time setup)

```bash
PROJECT=your-project-id
gcloud config set project $PROJECT
gsutil mb -l us-east1 gs://$PROJECT-tfstate

cd infra && cp terraform.tfvars.example terraform.tfvars   # edit values
terraform init -backend-config="bucket=$PROJECT-tfstate" -backend-config="prefix=traveltogether/staging"
# First apply creates the registry, secrets and Firestore
terraform apply -target=google_artifact_registry_repository.repo -target=google_secret_manager_secret.s -target=google_firestore_database.trips

# Add each secret's value (repeat for every key, and again with -prod for production)
echo -n "sk-..." | gcloud secrets versions add openai-api-key-staging --data-file=-
```

Then add `GCP_PROJECT_ID`, `GCP_SA_KEY` (base64 service-account JSON) and `TF_STATE_BUCKET` as GitLab CI/CD variables. Every push to `main` deploys staging; prod is a manual button. Deploy staging first: it creates the shared Firestore database.

## Roadmap (Dec 10)

- [x] Trip creation, neighborhood ranking, place and event discovery
- [x] Swipe voting, invite links, group budget and vetoes
- [x] Day-by-day itinerary with subway directions, opening hours, travel and budget checks
- [x] Social import: TikTok, YouTube, captions, screenshots
- [x] Firestore, Terraform, GitLab CI/CD
- [x] Test end to end with real keys (live evals and the deployed app)
- [x] Eval set in CI: 23 offline trips (4 with organizer notes), 17 live trips, 59 social posts
- [x] Fair group plans, taste learning, stop swaps, organizer notes
- [ ] Tune neighborhood tags and visit lengths
- [ ] Stretch: weather swaps, calendar export, Splitwise, trip history, video processing

## Team

| Name | Role | Contributions |
|---|---|---|
| Riya Mhatre | | |
| | | |
