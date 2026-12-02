# TravelTogether

**An AI group trip planner for New York City that never makes up a fact.**

Planning a day out means jumping between Google Maps, social media, event sites, restaurant apps and transit apps, while the group chat never decides. General AI planners invent travel times and prices and can't guarantee a budget. TravelTogether plans real, budget-safe NYC itineraries together:

| Feature | How |
|---|---|
| **Every number has a receipt** | Prices, travel times, ratings and hours come only from APIs, stored as `Fact`s (value, source, timestamp). A **verifier** rejects any AI-written text that contains a number not backed by a Fact. |
| **Swipe to decide** | Swipe right, left or up on NYC neighborhoods, then on restaurants, cafes, parks, museums, bars and live events inside the ones you liked. |
| **Real subway directions** | Step-by-step subway, bus and walking directions between every stop from Google Routes, with real line colors. Out-of-scope services (PATH, LIRR, Metro-North, NJ Transit) are flagged. |
| **Budget and travel limits are guaranteed** | A knapsack optimizer picks the best set of stops, then a scheduler checks opening hours, the group's max travel time per ride, and the budget (keeping a fare in reserve for the ride home). When a stop fails a check, it's swapped and the app says why. |
| **Group mode** | Share an invite link. Friends add their own budget, interests, cuisines and one veto, then vote. The plan fits the tightest budget and shows how well it fits each person. |
| **Social media import** | Paste TikTok links (caption via TikTok's public oEmbed), YouTube links (YouTube Data API), captions, or Instagram screenshots (vision model). Every place is **verified on Google Maps and must be inside NYC** before it's saved. No scraping. |

**Scope (MVP):** the five boroughs only. Trips start and end in NYC. Subway, local buses and walking only.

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

**Fill in the subway fare:** look up the base fare on MTA's site and put it in `backend/app/data/fares.json`. Until then rides show as "fare n/a" and aren't counted in totals.

## API keys

| Key | Where | Notes |
|---|---|---|
| `OPENAI_API_KEY` | platform.openai.com | summaries, place extraction |
| `GOOGLE_PLACES_API_KEY` | Google Cloud, enable **Places API (New)** | set a billing budget alert |
| `GOOGLE_ROUTES_API_KEY` | Google Cloud, enable **Routes API** | |
| `RAPIDAPI_KEY` | rapidapi.com, subscribe to **Real-Time Events Search** | free tier |
| `YOUTUBE_API_KEY` | Google Cloud, enable **YouTube Data API v3** | optional, only for YouTube links |
| Open-Meteo, TikTok oEmbed | none needed | free |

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
- [ ] Test end to end with real keys; tune neighborhood tags and visit lengths
- [ ] Eval set in CI: 20 trip requests, assert verifier passes and budget holds
- [ ] Stretch: weather swaps, calendar export, Splitwise, trip history, video processing

## Team

| Name | Role | Contributions |
|---|---|---|
| Riya Mhatre | | |
| | | |
