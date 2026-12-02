from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    env: str = "local"  # local | staging | prod
    store_backend: str = "memory"  # memory | firestore
    trips_collection: str = "trips-local"
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_vision_model: str = "gpt-4o-mini"
    google_places_api_key: str = ""  # Places API (New)
    google_routes_api_key: str = ""  # Routes API
    youtube_api_key: str = ""  # YouTube Data API v3 (optional: for YouTube link import)
    rapidapi_key: str = ""  # Real-Time Events Search
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 60 * 30
    max_upload_mb: int = 25


@lru_cache
def get_settings() -> Settings:
    return Settings()
