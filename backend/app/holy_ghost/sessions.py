"""The Holy Ghost: anonymous browser session management (`POST /api/session`, Spec 9.1)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request, Response

from app.config import Settings, get_settings
from app.contracts import SessionResponse
from app.db import Database
from app.main import AppError

router = APIRouter(prefix="/api", tags=["session"])

SESSION_COOKIE_NAME = "pw_session"
SESSION_TTL_SECONDS = 7 * 24 * 60 * 60


def hash_session_token(raw_token: str) -> str:
    """Compute the SHA-256 hex digest stored in `web_sessions.token_hash`."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _get_settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    return settings if isinstance(settings, Settings) else get_settings()


def _get_db(request: Request) -> Database:
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise AppError(503, "db_unavailable", "Database is not available")
    return db


def _parse_iso_dt(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


async def _lookup_valid_session(db: Database, raw_token: str | None) -> dict[str, object] | None:
    if not raw_token or not raw_token.strip():
        return None
    token_hash = hash_session_token(raw_token.strip())
    row = await db.select_one("web_sessions", filters={"token_hash": token_hash})
    if row is None:
        return None
    exp = _parse_iso_dt(row.get("expires_at"))
    if exp is None or exp <= datetime.now(timezone.utc):
        return None
    return row


async def require_session(request: Request) -> str:
    """FastAPI dependency returning the verified `web_sessions.id` or raising 401."""
    db = _get_db(request)
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    row = await _lookup_valid_session(db, raw_token)
    if row is None:
        raise AppError(401, "unauthorized", "Valid browser session is required")
    return str(row["id"])


@router.post("/session", response_model=SessionResponse)
async def create_or_refresh_session(request: Request, response: Response) -> SessionResponse:
    """Create (or refresh) an anonymous HttpOnly browser session cookie."""
    settings = _get_settings(request)
    db = _get_db(request)
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(seconds=SESSION_TTL_SECONDS)).isoformat()

    existing_token = request.cookies.get(SESSION_COOKIE_NAME)
    existing_row = await _lookup_valid_session(db, existing_token)

    if existing_row is not None and existing_token:
        await db.update(
            "web_sessions",
            {"expires_at": expires_at},
            filters={"id": str(existing_row["id"])},
        )
        token_to_set = existing_token.strip()
    else:
        token_to_set = secrets.token_urlsafe(32)
        await db.insert_one(
            "web_sessions",
            {
                "token_hash": hash_session_token(token_to_set),
                "expires_at": expires_at,
            },
        )

    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token_to_set,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        max_age=SESSION_TTL_SECONDS,
        path="/",
    )
    return SessionResponse(ok=True)
