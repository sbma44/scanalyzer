"""
Configuration loaded from environment variables / .env file.
"""
from __future__ import annotations

import re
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
    # Supports two formats:
    #   Simple:  FAMILY_MEMBERS=Tom,Steph,James
    #   Grouped: FAMILY_MEMBERS=(Tom,Thomas,Tommy),(Steph,Stephanie),(James,Win)
    # In grouped format the first name is canonical; aliases are shown to the LLM
    # and detected names are normalised back to the canonical form in output.
    family_members: str = ""

    @property
    def family_members_groups(self) -> list[list[str]]:
        """Returns a list of alias groups; the first name in each group is canonical."""
        raw = self.family_members.strip()
        if not raw:
            return []
        if "(" in raw:
            groups = []
            for match in re.finditer(r"\(([^)]+)\)", raw):
                names = [n.strip() for n in match.group(1).split(",") if n.strip()]
                if names:
                    groups.append(names)
            return groups
        # Flat format: each name is its own single-element group
        return [[n.strip()] for n in raw.split(",") if n.strip()]

    @property
    def family_members_list(self) -> list[str]:
        """Returns the canonical (first) name for each family member."""
        return [group[0] for group in self.family_members_groups]

    def canonical_name(self, name: str) -> str | None:
        """Map a detected name (any alias) to its canonical name, or None if not found."""
        name_lower = name.lower().strip()
        for group in self.family_members_groups:
            if any(alias.lower() == name_lower for alias in group):
                return group[0]
        return None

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

    # ── Organisation ──────────────────────────────────────────────────────────
    # Semicolon-separated category definitions used to bootstrap top-level
    # output folders and constrain LLM classification.
    # Format:
    #   STARTER_CATEGORIES=home:Household documents;school:School paperwork;art
    # Category descriptions are optional but recommended.
    starter_categories: str = (
        "car:Vehicle ownership and maintenance documents;"
        "house:Home, property, and utility documents;"
        "dental:Dental care and insurance documents;"
        "medical:General healthcare and insurance documents;"
        "school:School paperwork and student records;"
        "art:Children artwork and creative projects;"
        "misc:Fallback for anything that does not fit other categories"
    )

    @property
    def starter_categories_list(self) -> list[tuple[str, str]]:
        """
        Returns ordered (category, description) pairs parsed from STARTER_CATEGORIES.
        Invalid/empty entries are ignored. Ensures `misc` always exists.
        """
        parsed: list[tuple[str, str]] = []
        seen: set[str] = set()

        for raw_entry in self.starter_categories.split(";"):
            entry = raw_entry.strip()
            if not entry:
                continue

            raw_name, sep, raw_desc = entry.partition(":")
            name = re.sub(r"[^\w-]+", "_", raw_name.strip().lower()).strip("_")
            if not name or name in seen:
                continue

            desc = raw_desc.strip() if sep else ""
            parsed.append((name, desc))
            seen.add(name)

        if "misc" not in seen:
            parsed.append(("misc", "Fallback for anything that does not fit other categories"))

        return parsed

    @property
    def starter_category_names(self) -> list[str]:
        return [name for name, _ in self.starter_categories_list]

    # Categories listed here are organised by detected family member rather than
    # by document type.  A subfolder is created per member (e.g. art/ellie/);
    # documents with no detected member stay in the category root.
    # The type-grouper is skipped entirely for these categories.
    member_organized_categories: str = "art"

    @property
    def member_organized_categories_list(self) -> list[str]:
        return [c.strip().lower() for c in self.member_organized_categories.split(",") if c.strip()]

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
