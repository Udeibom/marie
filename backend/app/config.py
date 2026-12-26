"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PRODUCTION_REQUIRED_FIELDS = (
    "APP_SECRET_KEY",
    "PUBLIC_BASE_URL",
    "TWILIO_ACCOUNT_SID",
    "TWILIO_AUTH_TOKEN",
    "TWILIO_PHONE_NUMBER",
    "GEMINI_API_KEY",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
)


class Settings(BaseSettings):
    """Canonical settings for Paris-World Voice Exchange.

    This module is the sole location in the application that reads
    environment variables.
    """

    model_config = SettingsConfigDict(
        env_file=(".env", "backend/.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_ENV: Literal["development", "production", "test"] = "development"
    APP_SECRET_KEY: str = ""
    PUBLIC_BASE_URL: str = ""
    PUBLIC_HOST: str = ""
    PORT: int = Field(default=7860, ge=1, le=65535)

    SENTRY_DSN: str = ""
    SENTRY_ENVIRONMENT: str = ""
    SENTRY_RELEASE: str = ""
    RENDER_GIT_COMMIT: str = ""
    SENTRY_TRACES_SAMPLE_RATE: float = Field(default=0.0, ge=0.0, le=1.0)

    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_PHONE_NUMBER: str = ""
    SKIP_TWILIO_SIGNATURE: bool = False

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"

    SUPABASE_URL: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""

    VOICE_MODE: Literal["multi", "dual"] = "multi"
    TTS_PROVIDER: str = "ElevenLabs"
    TTS_VOICE: str = ""
    STT_PROVIDER: str = "Deepgram"
    STT_MODEL: str = ""
    INTERRUPT_SENSITIVITY: Literal["high", "medium", "low"] = "low"

    REQUIRE_PAIRING_CODE: bool = True
    OUTBOUND_CALL_LIMIT_PER_HOUR: int = Field(default=3, ge=1)
    GLOBAL_DAILY_CALL_LIMIT: int = Field(default=60, ge=1)
    GLOBAL_DAILY_MINUTES_LIMIT: int = Field(default=240, ge=1)
    MAX_CALL_DURATION_SECONDS: int = Field(default=900, ge=60)
    MAX_CONCURRENT_CALLS: int = Field(default=3, ge=1)
    CONSEQUENCE_DELAY_SECONDS: int = Field(default=180, ge=0)
    OUTBOUND_ALLOWED_COUNTRY_CODES: str = ""
    KILL_SWITCH: bool = False

    DISCLOSURE_FIRST: str = ""
    DISCLOSURE_RETURNING: str = ""

    @model_validator(mode="after")
    def _normalize_and_validate(self) -> "Settings":
        self.PUBLIC_BASE_URL = self.PUBLIC_BASE_URL.strip().rstrip("/")
        self.PUBLIC_HOST = self.PUBLIC_HOST.strip()
        self.SENTRY_RELEASE = self.SENTRY_RELEASE.strip()
        self.RENDER_GIT_COMMIT = self.RENDER_GIT_COMMIT.strip()

        if not self.SENTRY_RELEASE and self.RENDER_GIT_COMMIT:
            self.SENTRY_RELEASE = self.RENDER_GIT_COMMIT

        if self.APP_ENV != "production" and not self.PUBLIC_BASE_URL:
            self.PUBLIC_BASE_URL = "http://localhost:8000"

        if not self.PUBLIC_HOST and self.PUBLIC_BASE_URL:
            parsed = urlparse(self.PUBLIC_BASE_URL)
            self.PUBLIC_HOST = parsed.netloc

        if self.APP_ENV == "production":
            missing = [
                name
                for name in _PRODUCTION_REQUIRED_FIELDS
                if not str(getattr(self, name, "")).strip()
            ]
            if missing:
                raise ValueError(
                    "Missing required configuration for APP_ENV=production: "
                    + ", ".join(missing)
                )
            if self.SKIP_TWILIO_SIGNATURE:
                raise ValueError(
                    "SKIP_TWILIO_SIGNATURE cannot be true when APP_ENV=production"
                )
            parsed_url = urlparse(self.PUBLIC_BASE_URL)
            if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
                raise ValueError(
                    "PUBLIC_BASE_URL must be a valid URL with scheme and host in production"
                )

        return self

    @property
    def is_production(self) -> bool:
        """Return True when running in production mode."""
        return self.APP_ENV == "production"

    @property
    def is_development(self) -> bool:
        """Return True when running in development mode."""
        return self.APP_ENV == "development"

    @property
    def allowed_country_codes(self) -> list[str]:
        """Parse comma-separated OUTBOUND_ALLOWED_COUNTRY_CODES into normalized codes."""
        if not self.OUTBOUND_ALLOWED_COUNTRY_CODES.strip():
            return []
        return [
            code.strip()
            for code in self.OUTBOUND_ALLOWED_COUNTRY_CODES.split(",")
            if code.strip()
        ]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings, loading from the environment."""
    return Settings()


def clear_settings_cache() -> None:
    """Clear the cached Settings instance (primarily for tests)."""
    get_settings.cache_clear()


def read_kill_switch_env() -> bool:
    """Read KILL_SWITCH directly from the process environment for live toggles."""
    raw = os.environ.get("KILL_SWITCH")
    if raw is None:
        return get_settings().KILL_SWITCH
    return raw.strip().lower() in {"1", "true", "yes", "on"}
