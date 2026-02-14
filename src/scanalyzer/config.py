"""
Configuration loaded from environment variables / .env file.
"""
from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProvider(str, Enum):
    anthropic = "anthropic"
    openai = "openai"
    google = "google"


class FileHandlingMode(str, Enum):
    copy = "copy"
    move = "move"
    copy_then_delete = "copy_then_delete"


class LogLevel(str, Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── LLM ──────────────────────────────────────────────────────────────────
    llm_provider: LLMProvider = LLMProvider.anthropic
    # Model names default to the inexpensive/capable option for each provider
    anthropic_model: str = "claude-haiku-4-5-20250929"
    openai_model: str = "gpt-4o-mini"
    google_model: str = "gemini-1.5-flash"

    anthropic_api_key: Optional[str] = None
    openai_api_key: Optional[str] = None
    google_api_key: Optional[str] = None

    # How many PDF pages (rendered as images) to send to the LLM.
    # Text-based PDFs will always send the full extracted text regardless.
    llm_max_image_pages: int = 3

    # ── Family ───────────────────────────────────────────────────────────────
    # Comma-separated list of family member names for the LLM to recognise
    family_members: str = ""

    @property
    def family_members_list(self) -> list[str]:
        return [m.strip() for m in self.family_members.split(",") if m.strip()]

    # ── Folders ───────────────────────────────────────────────────────────────
    input_folder: str = "/data/input"
    output_folder: str = "/data/output"
    error_folder: str = "/data/errors"

    # ── File handling ─────────────────────────────────────────────────────────
    file_handling_mode: FileHandlingMode = FileHandlingMode.copy
    # For copy_then_delete: delete the original after this many days (0 = immediately)
    delete_after_days: int = Field(default=30, ge=0)

    # ── Processing ────────────────────────────────────────────────────────────
    poll_interval_seconds: int = Field(default=60, ge=5)
    max_retries: int = Field(default=3, ge=0)
    # Seconds to wait before the first retry; doubles each attempt
    retry_backoff_seconds: int = Field(default=60, ge=1)

    # ── Email notifications ───────────────────────────────────────────────────
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None   # Gmail app password
    notify_email: Optional[str] = None    # destination address

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_user and self.smtp_password and self.notify_email)

    # ── Database ──────────────────────────────────────────────────────────────
    db_path: str = "/data/scanalyzer.db"

    # ── Logging ───────────────────────────────────────────────────────────────
    log_level: LogLevel = LogLevel.INFO

    # ── Validation ────────────────────────────────────────────────────────────
    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalise_provider(cls, v: str) -> str:
        return v.lower()

    @field_validator("file_handling_mode", mode="before")
    @classmethod
    def _normalise_mode(cls, v: str) -> str:
        return v.lower()


# Singleton – import this everywhere
settings = Settings()
