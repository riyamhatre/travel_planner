# TravelTogether

**Team:** Jiwon Bae (jb5234), Yeonji Baek (yb2662), Nami Jain (nbj2115), Riya Mhatre (rnm2134)

**An AI group trip planner for New York City that never makes up a fact.**

**Live app:** https://traveltogether-staging-uxawrjsfca-ue.a.run.app

**Presentation and demo video:** https://www.youtube.com/watch?v=KW-uY7INIaM

Planning a day out means jumping between Google Maps, social media, event sites, restaurant apps and transit apps, while the group chat never decides. General AI planners invent travel times and prices and can't guarantee a budget. TravelTogether lets a group plan real NYC itineraries together, and every plan stays within the budget.

**Scope:** the five boroughs only. Trips start and end in NYC. Subway, local buses and walking only.

## Team and contributions

| Name | Built | Key files |
|---|---|---|
| **Riya Mhatre** | Core app: FastAPI backend, web UI, GCP infrastructure with Terraform, CI/CD pipeline | `app/main.py`, `app/static/`, `infra/`, `.gitlab-ci.yml` |
| **Jiwon Bae** | Prices and subway fares, social import, organizer notes, the eval suite and the live deploy | `app/fares.py`, `app/intake/`, `app/notes.py`, `evals/` |
| **Yeonji Baek** | Fair group planning, stop swaps, learning tastes from a short swipe deck, meal budgets | `app/fairness.py`, `app/swap.py`, `app/taste.py` |
| **Nami Jain** | Product vision, problem definition, MVP scope, API research, system workflow, evaluation metrics and project roadmap | proposal and slides (TravelTogether) |

## Features

| Feature | How it works |
|---|---|
| **Every number has a receipt** | Prices, travel times, ratings and hours come only from APIs, stored as `Fact`s (value, source, timestamp). A **verifier** rejects any AI-written text that contains a number not backed by a Fact. |
| **Swipe to decide** | Swipe right, left or up on NYC neighborhoods, then on restaurants, cafes, parks, museums, bars and live events inside the ones you liked. |
| **Learns from a few swipes** | Likes and dislikes become tastes (a cuisine, a price band, "museums"), so places nobody voted on are ranked too. |
| **Group mode** | Share an invite link. Friends add their own budget, interests, cuisines and one veto, then vote. The plan fits the tightest budget, and the app compares several drafts and keeps the one that's fairest to the least happy member. |
| **Budget and travel limits are guaranteed** | A knapsack optimizer picks the best set of stops, then a scheduler checks opening hours, the group's max travel time per ride, and the budget (keeping a fare in reserve for the ride home). A stop that fails a check is swapped, and the app says why. |
| **Real subway directions** | Step-by-step subway, bus and walking directions between every stop from Google Routes, with real line colors. Out-of-scope services (PATH, LIRR, Metro-North, NJ Transit) are flagged. |
| **Organizer notes** | The organizer can write notes like "brunch instead of lunch, done by 4pm". The AI only turns them into fixed settings (start/end time, parts of the day to skip, brunch, things to avoid), and the planner applies them. Anything it can't apply is listed in the plan. |
| **Swap a stop** | Pick from up to three replacements that are open, within the travel limit and budget, and still fit the rest of the day. |
| **Social media import** | Paste TikTok links (TikTok's public oEmbed), YouTube links (YouTube Data API), captions, or Instagram screenshots (vision model). Every place is **verified on Google Maps and must be inside NYC** before it's saved. No scraping. |

## Planning a trip with your group

1. **Organizer:** open the [live app](https://traveltogether-staging-uxawrjsfca-ue.a.run.app). Fill in **The trip** (start point, date, days, restaurant prices, optional **Notes for the plan**) and **You** (name, budget, interests, cuisines, one veto). Press **Start planning**.
2. **Share the invite link:** press **Copy invite link** at the top, or **Copy** in the **Friends and votes** panel (it looks like `…run.app/join/ab12cd34`), and send it to the group chat.
3. **Each friend** opens the link, fills in only the **You** part and presses **Join the trip**. The trip details and notes are set by the organizer.
4. **Everyone swipes** on neighborhoods, then places: right to like, left to skip, up to save. Anyone can also add places from TikTok, YouTube, captions or screenshots.
5. **Each friend presses Submit my preferences.** The **Friends and votes** list shows who has submitted. Votes made after submitting still count.
6. **The organizer presses Build our itinerary** once everyone has submitted. Everyone who opens the link sees the same plan.

Good to know:
- Someone who joins after the plan is built isn't in it. The app says so, and the organizer can build again.
- There are no accounts. The app knows you by the name saved in your browser; on another device, type the same name and press "I'm that [name], take me back in". This keeps honest friends from mixing things up but isn't security.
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

## Repo layout

```
backend/
  app/
    main.py              API routes + serves the UI
    models.py            Fact, TripRequest, Neighborhood, Candidate, Leg, Itinerary
    agent/pipeline.py    runs the steps above and writes the summary
    discovery.py         neighborhood ranking, place + event discovery
    scoring.py           interests, cuisines, vetoes, votes, saves
    optimizer.py         money + time knapsack
    itinerary.py         day-by-day scheduler (hours, travel, budget checks)
    fairness.py          drafts several plans, keeps the fairest
    taste.py             learns tastes from swipes, picks the swipe deck
    notes.py             organizer notes -> settings (times, skips, brunch, avoids)
    swap.py              replacements for one stop
    verifier.py          rejects ungrounded numbers in AI text
    fares.py             MTA fare rules
    store.py             trip storage: in memory locally, Firestore in the cloud
    llm.py, prompts.py, config.py
    tools/               Google Places, Google Routes, events, weather, prices, HTTP cache
    intake/              social import: links (TikTok/YouTube), screenshots, captions
    data/                neighborhoods.json (curated), fares.json (MTA fares, by hand)
    static/              the UI: index.html, styles.css, app.js (no build step)
  tests/                 pytest unit tests
  evals/                 itinerary + social-import evals (see backend/evals/README.md)
  scripts/smoke_test.py  checks every data source with your real keys
  Dockerfile, requirements.txt, .env.example
infra/                   Terraform (Artifact Registry, Cloud Run, Secret Manager, Firestore)
.github/workflows/ci.yml CI on GitHub: lint, Terraform validate, tests, offline evals
.gitlab-ci.yml           full CI/CD pipeline (adds build + deploy to GCP)
docker-compose.yml       local app + Redis cache
```

## Run locally

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                 # add your API keys
pytest -q
python -m scripts.smoke_test         # every data source should say PASS
uvicorn app.main:app --reload --port 8080
```

- App: http://localhost:8080
- Demo mode (sample data, no keys needed): http://localhost:8080/?demo=1
- API docs: http://localhost:8080/docs

Locally, trips are kept in memory and disappear when the server restarts. With Docker: `docker compose up --build`.

Linting: `pip install pre-commit && pre-commit install`, then `ruff check --fix . && ruff format .` in `backend/`.

**Subway fare:** `backend/app/data/fares.json` holds MTA's fare rules, copied by hand. Re-check it when MTA changes fares (the evals warn after 90 days).

### API keys

| Key | Where | Notes |
|---|---|---|
| `OPENAI_API_KEY` | platform.openai.com | summaries, notes, place extraction |
| `GOOGLE_PLACES_API_KEY` | Google Cloud, enable **Places API (New)** | set a billing budget alert |
| `GOOGLE_ROUTES_API_KEY` | Google Cloud, enable **Routes API** | |
| `RAPIDAPI_KEY` | rapidapi.com, subscribe to **Real-Time Events Search** | free tier |
| `YOUTUBE_API_KEY` | Google Cloud, enable **YouTube Data API v3** | optional, only for YouTube links |
| Open-Meteo, TikTok oEmbed | none needed | free |

## Evaluation results

Three evals run before every deploy (commands and details in [backend/evals/README.md](backend/evals/README.md)):

| Eval | What it tests | Result |
|---|---|---|
| Offline itinerary (23 trips) | The real planner on a fake NYC: budgets, vetoes, votes, closures, social saves, organizer notes. Free and deterministic. | All hard rules pass |
| Live itinerary (17 trips) | The same trips on real Google, OpenAI and events data | All hard rules pass |
| Social import (60 real posts) | TikTok/YouTube links, captions and screenshots, labeled by hand | 59 of 59 scored posts fully right (71/71 places, 0 wrong saves); 1 known hard case |

**Plan quality (live averages):** members get 92% of their interests covered by at least one stop (84% for the least-covered member of each trip), 4.2 stops a day, 91% of meals planned, and every AI summary passed the fact check on its first draft.

**Organizer notes:** four trips have notes, and the `notes_followed` rule checks that each change lands on the right day:

| Trip | Notes | Checked |
|---|---|---|
| `notes_last_day_early` | "the last day finish before 4pm" (3 days) | Only the last day ends by 4pm |
| `notes_brunch_every_day_no_bars` | "brunch instead of lunch every day, and no bars" | Brunch before noon both days, no bars |
| `notes_different_days` | "no dinner on the first day, start at noon on Sunday. we love pizza" | Each day gets only its own change; "pizza" is reported as not applied |
| `notes_no_inferred_skip` | "no museums on Sunday" | Nothing is skipped; reported as not applied |

**What the evals caught and we fixed:** vetoes that matched parts of words ("no seafood" removed all food), one fan outvoting the group, day 1 spending the whole budget, category vetoes removing whole neighborhoods, wrong places and wrong chain branches saved from social posts, and the AI misreading notes ("before 4pm" as 15:59). Each fix has a regression test. The full list is in [backend/evals/README.md](backend/evals/README.md#findings).

## Deployment

The live app runs as the `staging` stack in the Google Cloud project `ieor4577-515217` (us-east1): Cloud Run service `traveltogether-staging`, Firestore for trips, API keys in Secret Manager, Terraform state in `gs://ieor4577-515217-tfstate`. It scales to zero when idle.

### Deploy the current `main` by hand

CI on GitHub checks every push, and deploys are run by hand (needs Owner access to the project and `gcloud auth login`):

```bash
SHA=$(git rev-parse --short HEAD)
IMG=us-east1-docker.pkg.dev/ieor4577-515217/traveltogether/backend:$SHA
(cd backend && gcloud builds submit . --tag $IMG --region us-east1 --project ieor4577-515217)
cd infra
terraform init -backend-config="bucket=ieor4577-515217-tfstate" -backend-config="prefix=traveltogether/staging"
terraform apply -var="project_id=ieor4577-515217" -var="region=us-east1" -var="env=staging" -var="backend_image=$IMG"
curl -fsS https://traveltogether-staging-uxawrjsfca-ue.a.run.app/health   # smoke test
```

The health check is `/health`, not `/healthz`: Cloud Run answers paths ending in "z" itself. `backend/.gcloudignore` keeps `.env` and `.venv` out of the Cloud Build upload.

### One-time setup in a new project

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

Deploy staging first: it creates the shared Firestore database.

### CI/CD

**GitHub Actions** (`.github/workflows/ci.yml`, runs on every push and pull request): lint, Terraform validate, unit tests and the offline evals. A broken hard rule in the evals fails the run; soft scores below the baseline only warn. The eval report is attached to each run. It needs no API keys or GCP access.

**GitLab** (`.gitlab-ci.yml`, the full pipeline): the same checks, then builds with Cloud Build, deploys staging with smoke tests, and deploys prod with a manual button. The live evals are a manual button too. To use it, add `GCP_PROJECT_ID`, `GCP_SA_KEY` (base64 service-account JSON) and `TF_STATE_BUCKET` as GitLab CI/CD variables.
