"""The Holy Ghost: browser REST endpoints and SSE stream (`bridge.py`, Spec 9.3, 9.4)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from app.config import Settings, get_settings
from app.contracts import (
    CurrentCallResponse,
    DailyPulse,
    FrenchNote,
    ParisHeadlineEvent,
    ParisJournalResponse,
    ParisStatusResponse,
    PublicConfigResponse,
    ResetMemoryRequest,
    ResetMemoryResponse,
    UserNotesResponse,
    CallerProfile,
)
from app.db import Database
from app.father import memory
from app.father.pulse import (
    PARIS_TZ,
    get_or_create_daily_pulse,
    get_paris_environment,
    resolve_schedule_state,
)
from app.father.world import presence_override
from app.holy_ghost.sessions import require_session
from app.main import AppError
from app.son.gateways import hash_secret_value

router = APIRouter(prefix="/api", tags=["holy_ghost"])

PUBLIC_GET_LIMIT_PER_MIN = 60
_IP_GET_WINDOWS: dict[str, deque[float]] = defaultdict(deque)


def clear_public_rate_limits() -> None:
    """Clear in-memory public GET rate-limit windows (used in tests)."""
    _IP_GET_WINDOWS.clear()


def _enforce_public_get_rate_limit(request: Request) -> None:
    client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    window = _IP_GET_WINDOWS[client_ip]
    cutoff = now - 60.0
    while window and window[0] < cutoff:
        window.popleft()
    if len(window) >= PUBLIC_GET_LIMIT_PER_MIN:
        raise AppError(429, "rate_limited", "Too many requests. Please slow down.")
    window.append(now)


def _get_settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    return settings if isinstance(settings, Settings) else get_settings()


def _get_db(request: Request) -> Database:
    db = getattr(request.app.state, "db", None)
    if db is None:
        raise AppError(503, "db_unavailable", "Database is not available")
    return db


def format_phone_display(e164: str) -> str:
    """Format an E.164 phone number cleanly for UI display."""
    cleaned = e164.strip()
    m_us = re.fullmatch(r"\+1(\d{3})(\d{3})(\d{4})", cleaned)
    if m_us:
        return f"+1 ({m_us.group(1)}) {m_us.group(2)}-{m_us.group(3)}"
    if cleaned.startswith("+") and len(cleaned) > 7:
        return f"{cleaned[:4]} {cleaned[4:7]} {cleaned[7:]}"
    return cleaned


async def _get_verified_sessions(db: Database, session_id: str) -> list[dict[str, Any]]:
    return await db.select(
        "call_sessions",
        filters={"browser_session_id": session_id, "verified_for_session": True},
        order_by="created_at",
        desc=True,
    )


@router.get("/config", response_model=PublicConfigResponse)
async def get_public_config(request: Request) -> PublicConfigResponse:
    """Return public phone display/E.164 and pairing-code setting."""
    _enforce_public_get_rate_limit(request)
    settings = _get_settings(request)
    e164 = settings.TWILIO_PHONE_NUMBER.strip()
    return PublicConfigResponse(
        marie_phone_display=format_phone_display(e164),
        marie_phone_e164=e164,
        require_pairing_code=settings.REQUIRE_PAIRING_CODE,
    )


@router.get("/paris/status", response_model=ParisStatusResponse)
async def get_paris_status(request: Request) -> ParisStatusResponse:
    """Return Marie's live Paris environment, schedule presence, and daily micro-event."""
    _enforce_public_get_rate_limit(request)
    settings = _get_settings(request)
    db = getattr(request.app.state, "db", None)

    now = datetime.now(PARIS_TZ)
    env = await get_paris_environment(now)
    pulse = await get_or_create_daily_pulse(env.paris_date, db, settings)
    schedule = resolve_schedule_state(now, override=presence_override(pulse.events))

    headline_events = [
        ParisHeadlineEvent(
            thread=str(ev.get("thread") or "paris"),
            headline=str(ev.get("headline") or ""),
        )
        for ev in (pulse.events or [])
        if str(ev.get("headline") or "").strip() and ev.get("thread") != "reading"
    ]

    return ParisStatusResponse(
        date=env.paris_date,
        weekday=env.weekday,
        local_time=env.local_time,
        weather=env.weather,
        temperature=env.temperature,
        time_of_day=env.time_of_day,
        presence_label=schedule.presence_label,
        presence_emoji=schedule.presence_emoji,
        micro_event=pulse.micro_event,
        book_progress=pulse.book_progress,
        headline_events=headline_events,
    )


@router.get("/paris/journal", response_model=ParisJournalResponse)
async def get_paris_journal(request: Request) -> ParisJournalResponse:
    """Return the last 7 daily pulses ordered oldest to newest."""
    _enforce_public_get_rate_limit(request)
    db = _get_db(request)
    rows = await db.select(
        "daily_pulses",
        order_by="paris_date",
        desc=True,
        limit=7,
    )
    entries = [DailyPulse.model_validate(row) for row in reversed(rows)]
    return ParisJournalResponse(entries=entries)


@router.get("/calls/current", response_model=CurrentCallResponse)
async def get_current_call(
    request: Request,
    session_id: str = Depends(require_session),
) -> CurrentCallResponse:
    """Return status and start time of this browser session's latest call."""
    settings = _get_settings(request)
    db = _get_db(request)
    latest = await db.select_one(
        "call_sessions",
        filters={"browser_session_id": session_id},
        order_by="created_at",
        desc=True,
    )
    if latest is None:
        return CurrentCallResponse()
    raw_sid = str(latest["call_sid"])
    return CurrentCallResponse(
        status=str(latest.get("status") or ""),
        started_at=latest.get("started_at"),
        call_id=hash_secret_value(raw_sid, settings)[:16],
    )


@router.get("/user/me/profile", response_model=CallerProfile)
async def get_my_profile(
    request: Request,
    session_id: str = Depends(require_session),
) -> CallerProfile:
    """Return Marie's remembered profile for the session's verified phone number."""
    db = _get_db(request)
    verified = await _get_verified_sessions(db, session_id)
    if not verified:
        raise AppError(404, "no_verified_call", "No verified call found for this session")

    phone = str(verified[0]["phone_number"])
    profile = await memory.get_caller_profile(db, phone)
    if profile is None:
        raise AppError(404, "caller_not_found", "Caller profile not found")
    return profile


@router.get("/user/me/notes", response_model=UserNotesResponse)
async def get_my_notes(
    request: Request,
    session_id: str = Depends(require_session),
) -> UserNotesResponse:
    """Return French notes from calls verified for this browser session, newest first."""
    db = _get_db(request)
    verified = await _get_verified_sessions(db, session_id)
    if not verified:
        return UserNotesResponse(notes=[])

    call_sids = [str(row["call_sid"]) for row in verified if row.get("call_sid")]
    if not call_sids:
        return UserNotesResponse(notes=[])

    rows = await db.select(
        "french_notes",
        operators=[("call_sid", "in", call_sids)],
        order_by="created_at",
        desc=True,
    )
    notes = [FrenchNote.model_validate(row) for row in rows]
    return UserNotesResponse(notes=notes)


@router.delete("/user/me/reset", response_model=ResetMemoryResponse)
async def reset_my_memory(
    body: ResetMemoryRequest,
    request: Request,
    session_id: str = Depends(require_session),
) -> ResetMemoryResponse:
    """Reset Marie's memory for the verified phone owned by this browser session."""
    _ = body.confirm
    db = _get_db(request)
    verified = await _get_verified_sessions(db, session_id)
    if not verified:
        raise AppError(404, "no_verified_call", "No verified call found for this session")

    phone = str(verified[0]["phone_number"])
    await memory.reset_caller_memory(db, phone)
    return ResetMemoryResponse(ok=True)


def _parse_after_id(request: Request, after: int | None) -> int:
    candidates = [0]
    if after is not None and after >= 0:
        candidates.append(after)
    last_event_header = request.headers.get("last-event-id")
    if last_event_header and last_event_header.strip().isdigit():
        candidates.append(int(last_event_header.strip()))
    return max(candidates)


def format_sse_event(row: dict[str, Any]) -> str:
    """Format a `browser_events` row into SSE wire format with `id`, `event`, and `data`."""
    event_id = int(row["id"])
    event_type = str(row["type"])
    envelope = {
        "id": event_id,
        "type": event_type,
        "payload": row.get("payload") or {},
        "created_at": row.get("created_at"),
    }
    return f"id: {event_id}\nevent: {event_type}\ndata: {json.dumps(envelope, default=str)}\n\n"


async def stream_session_events(
    db: Database,
    session_id: str,
    *,
    last_id: int = 0,
    poll_interval: float = 1.0,
    keepalive_interval: float = 15.0,
    max_cycles: int | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames for `session_id` only, replaying newer rows and polling DB."""
    cursor = last_id
    last_keepalive = time.monotonic()
    cycles = 0

    while True:
        rows = await db.select(
            "browser_events",
            filters={"session_id": session_id},
            operators=[("id", "gt", cursor)],
            order_by="id",
            desc=False,
        )
        for row in rows:
            row_id = int(row["id"])
            if row_id > cursor:
                cursor = row_id
            yield format_sse_event(row)
            last_keepalive = time.monotonic()

        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break

        now = time.monotonic()
        if now - last_keepalive >= keepalive_interval:
            yield ": keepalive\n\n"
            last_keepalive = now

        await asyncio.sleep(poll_interval)


@router.get("/events")
async def sse_events(
    request: Request,
    after: int | None = Query(default=None, ge=0),
    session_id: str = Depends(require_session),
) -> StreamingResponse:
    """Server-Sent Events stream scoped strictly to the caller's browser session."""
    db = _get_db(request)
    last_id = _parse_after_id(request, after)

    async def _event_generator() -> AsyncIterator[str]:
        try:
            async for chunk in stream_session_events(db, session_id, last_id=last_id):
                if await request.is_disconnected():
                    break
                yield chunk
        except asyncio.CancelledError:
            return

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
