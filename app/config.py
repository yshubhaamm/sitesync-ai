"""
SiteSync AI - configuration.

Every value can be overridden with an environment variable prefixed SITESYNC_
(or a local `.env` file) - see `.env.example`. Nothing here is a secret by default.
"""

from __future__ import annotations

from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SITESYNC_", extra="ignore")

    # --- storage -----------------------------------------------------------
    db_path: str = "data/sitesync.db"

    # --- confidence routing (application-level heuristic, NOT a calibrated probability) ---
    #   score >= accept          -> "accepted"
    #   review <= score < accept -> "needs_review"
    #   score < review           -> "rejected"  (kept in the database, never used for reports/progress)
    confidence_accept_threshold: float = Field(default=0.80, ge=0.0, le=1.0)
    confidence_review_threshold: float = Field(default=0.60, ge=0.0, le=1.0)

    # --- duplicate detection -----------------------------------------------
    # Same sender + same normalised text within this many minutes = the same update sent twice.
    dedup_window_minutes: int = Field(default=10, ge=0)

    # --- import limits / parsing --------------------------------------------
    max_upload_bytes: int = Field(default=5_000_000, gt=0)
    max_text_chars: int = Field(default=2_000_000, gt=0)
    # "auto" decides day-first vs month-first from the chat itself; "dmy" / "mdy" force it.
    date_order: str = "auto"

    # Optional JSON file replacing the default milestone template (same shape as DEFAULT_MILESTONES).
    milestones_file: Optional[str] = None

    # --- milestone progress --------------------------------------------------
    # Progress shown for a milestone that has STARTED but has no reported percentage.
    # 0 = we do not invent progress. Raise it only if you accept an estimate.
    started_milestone_percent: float = Field(default=0.0, ge=0.0, le=100.0)
    # Only "accepted" events move milestones by default; set true to also use "needs_review" ones.
    milestones_include_needs_review: bool = False

    # --- optional LLM assist (OFF by default; rules always work without it) ----
    llm_enabled: bool = False
    llm_base_url: str = "https://api.openai.com/v1"       # any OpenAI-compatible endpoint (incl. local servers)
    llm_model: str = "gpt-4o-mini"
    llm_api_key: Optional[str] = None
    llm_timeout_seconds: float = Field(default=20.0, gt=0)
    llm_max_calls_per_import: int = Field(default=50, ge=0)


def confidence_label(score: float, settings: "Settings | None" = None) -> str:
    s = settings or get_settings()
    if score >= s.confidence_accept_threshold:
        return "accepted"
    if score >= s.confidence_review_threshold:
        return "needs_review"
    return "rejected"


_settings_singleton: Settings | None = None


def get_settings() -> Settings:
    global _settings_singleton
    if _settings_singleton is None:
        _settings_singleton = Settings()
    return _settings_singleton
