"""Central settings loaded from the repo-root `.env` (env vars take precedence)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    google_genai_use_vertexai: bool = True
    google_cloud_project: str = ""
    google_cloud_location: str = "us-central1"
    gemini_live_model: str = "gemini-live-2.5-flash-native-audio"
    gemini_fallback_live_model: str = "gemini-live-2.5-flash-native-audio"
    gemini_text_model: str = "gemini-2.5-flash"

    storage_backend: Literal["firestore", "sqlite"] = "firestore"
    sqlite_path: Path = BACKEND_DIR / "kisansetu.db"

    gcs_patti_bucket: str = ""
    static_dir: Path = BACKEND_DIR / "static"
    public_base_url: str = "http://localhost:8000"

    enable_model_armor: bool = False
    max_session_seconds: int = 180
    idle_timeout_seconds: int = 30

    whatsapp_mode: str = "mock_plus_webhook"
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_api_version: str = "v21.0"

    duplicate_window_seconds: int = 120


@lru_cache
def get_settings() -> Settings:
    return Settings()
