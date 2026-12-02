terraform {
  required_version = ">= 1.6"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.0" }
  }
  # Remote state so the whole team + CI share it. Create the bucket once by hand:
  #   gsutil mb -l us-east1 gs://<project-id>-tfstate
  backend "gcs" {
    prefix = "traveltogether"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  apis = [
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com",
    "cloudbuild.googleapis.com",
    "places.googleapis.com",
    "routes.googleapis.com",
    "firestore.googleapis.com",
    "youtube.googleapis.com",
  ]
  secrets = ["openai-api-key", "google-places-api-key", "google-routes-api-key", "rapidapi-key", "youtube-api-key"]
  name    = "traveltogether-${var.env}"
}

resource "google_project_service" "apis" {
  for_each           = toset(local.apis)
  service            = each.value
  disable_on_destroy = false
}

# ---- Container registry --------------------------------------------------- #
resource "google_artifact_registry_repository" "repo" {
  location      = var.region
  repository_id = "traveltogether"
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

# ---- Secrets (values added once via `gcloud secrets versions add`) -------- #
resource "google_secret_manager_secret" "s" {
  for_each  = toset(local.secrets)
  secret_id = "${each.value}-${var.env}"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

# ---- Trip storage (Firestore) --------------------------------------------- #
# A project has one (default) database, so only the staging stack creates it.
# Staging and prod keep trips in separate collections (trips-staging, trips-prod).
resource "google_firestore_database" "trips" {
  count       = var.env == "staging" ? 1 : 0
  name        = "(default)"
  location_id = "nam5"
  type        = "FIRESTORE_NATIVE"
  depends_on  = [google_project_service.apis]

  lifecycle {
    prevent_destroy = true # holds everyone's trips
  }
}

# ---- Runtime identity ----------------------------------------------------- #
resource "google_service_account" "run" {
  account_id   = "${local.name}-run"
  display_name = "TravelTogether ${var.env} Cloud Run"
}

resource "google_secret_manager_secret_iam_member" "access" {
  for_each  = google_secret_manager_secret.s
  secret_id = each.value.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.run.email}"
}

resource "google_project_iam_member" "firestore_user" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.run.email}"
}

# ---- App (UI + API) ------------------------------------------------------- # -------------------------------------------------------------- #
resource "google_cloud_run_v2_service" "backend" {
  name                = local.name # serves both the UI (/) and the API
  location            = var.region
  deletion_protection = false

  template {
    service_account = google_service_account.run.email
    timeout         = "180s"
    scaling {
      min_instance_count = var.env == "prod" ? 1 : 0 # warm instance for the live demo
      max_instance_count = 3
    }
    containers {
      image = var.backend_image
      resources {
        limits = { cpu = "1", memory = "1Gi" }
      }
      env {
        name  = "ENV"
        value = var.env
      }
      env {
        name  = "STORE_BACKEND"
        value = "firestore"
      }
      env {
        name  = "TRIPS_COLLECTION"
        value = "trips-${var.env}"
      }
      dynamic "env" {
        for_each = {
          OPENAI_API_KEY        = "openai-api-key"
          GOOGLE_PLACES_API_KEY = "google-places-api-key"
          GOOGLE_ROUTES_API_KEY = "google-routes-api-key"
          RAPIDAPI_KEY          = "rapidapi-key"
          YOUTUBE_API_KEY       = "youtube-api-key"
        }
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.s[env.value].secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }
  depends_on = [google_secret_manager_secret_iam_member.access, google_firestore_database.trips]
}

# Public access (class demo).
resource "google_cloud_run_v2_service_iam_member" "public" {
  name     = google_cloud_run_v2_service.backend.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# Optional: Memorystore Redis (via a Serverless VPC connector) for the API cache.
# Without it the app simply runs uncached.
