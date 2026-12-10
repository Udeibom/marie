"""Forward-only call lifecycle state machine and active-call tracking."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Awaitable, Callable

from app.contracts import CallStatusPayload
from app.db import Database

logger = logging.getLogger("app.son.lifecycle")

TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "busy", "no_answer"})

STATUS_ORDER: dict[str, int] = {
    "initiated": 0,
    "ringing": 1,
    "answered": 2,
    "active": 3,
    "completed": 4,
    "failed": 4,
    "busy": 4,
    "no_answer": 4,
}

_TWILIO_STATUS_MAP: dict[str, str] = {
    "queued": "initiated",
    "initiated": "initiated",
    "ringing": "ringing",
    "in-progress": "answered",
    "answered": "answered",
    "active": "active",
    "completed": "completed",
    "failed": "failed",
    "canceled": "failed",
    "busy": "busy",
    "no-answer": "no_answer",
    "no_answer": "no_answer",
}

_ACTIVE_CALL_SIDS: set[str] = set()

FinalizeHook = Callable[[str, Database | None], Awaitable[None]]


def normalize_call_status(raw_status: str) -> str:
    """Map Twilio webhook status values to canonical lifecycle states."""
    cleaned = raw_status.strip().lower()
    if cleaned not in _TWILIO_STATUS_MAP:
        raise ValueError(f"Unknown call status: {raw_status!r}")
    return _TWILIO_STATUS_MAP[cleaned]


def is_terminal_status(status: str) -> bool:
    """Return True when `status` is a terminal call lifecycle state."""
    return status in TERMINAL_STATUSES


def can_transition(current: str | None, target: str) -> bool:
    """Return True if moving from `current` to `target` advances strictly forward."""
    if target not in STATUS_ORDER:
        raise ValueError(f"Unsupported target lifecycle status: {target!r}")
    if current is None:
        return True
    normalized_current = _TWILIO_STATUS_MAP.get(current.strip().lower(), current.strip().lower())
    if normalized_current not in STATUS_ORDER:
        return True
    if normalized_current in TERMINAL_STATUSES:
        return False
    return STATUS_ORDER[target] > STATUS_ORDER[normalized_current]


def register_active_call(call_sid: str) -> None:
    """Track an in-progress call SID for concurrency enforcement."""
    if call_sid:
        _ACTIVE_CALL_SIDS.add(call_sid)


def release_active_call(call_sid: str) -> None:
    """Remove a call SID from the active-call tracker."""
    _ACTIVE_CALL_SIDS.discard(call_sid)


def active_call_count() -> int:
    """Return the number of currently active calls tracked in process memory."""
    return len(_ACTIVE_CALL_SIDS)


def clear_active_calls() -> None:
    """Clear tracked active calls (used in tests)."""
    _ACTIVE_CALL_SIDS.clear()


_BROWSER_STATUS_VALUES: frozenset[str] = frozenset(
    {"ringing", "answered", "failed", "busy", "no-answer"}
)


def _to_browser_status(status: str) -> str:
    return "no-answer" if status == "no_answer" else status


async def transition_call_status(
    db: Database | None,
    call_sid: str,
    raw_target_status: str,
    *,
    finalize_hook: FinalizeHook | None = None,
) -> tuple[bool, str]:
    """Idempotently advance a call session's lifecycle state and trigger terminal hooks."""
    target = normalize_call_status(raw_target_status)

    if db is None:
        if target in {"initiated", "ringing", "answered", "active"}:
            register_active_call(call_sid)
        elif is_terminal_status(target):
            release_active_call(call_sid)
            if finalize_hook is not None:
                await finalize_hook(call_sid, None)
        return True, target

    row = await db.select_one("call_sessions", filters={"call_sid": call_sid})
    if row is None:
        logger.info("Ignoring lifecycle update for unknown call session (target=%s)", target)
        if is_terminal_status(target):
            release_active_call(call_sid)
        return False, target

    current = str(row.get("status") or "initiated")
    if not can_transition(current, target):
        return False, current

    now_iso = datetime.now(timezone.utc).isoformat()
    updates: dict[str, object] = {"status": target}
    if target in {"answered", "active"} and row.get("started_at") is None:
        updates["started_at"] = now_iso
    if is_terminal_status(target) and row.get("ended_at") is None:
        updates["ended_at"] = now_iso

    await db.update("call_sessions", updates, filters={"call_sid": call_sid})

    browser_session_id = row.get("browser_session_id")
    browser_status = _to_browser_status(target)
    if browser_session_id and browser_status in _BROWSER_STATUS_VALUES:
        payload = CallStatusPayload(
            call_id=call_sid,
            status=browser_status,  # type: ignore[arg-type]
        ).model_dump(mode="json")
        await db.insert_one(
            "browser_events",
            {
                "session_id": str(browser_session_id),
                "type": "call_status",
                "payload": payload,
            },
        )

    if target in {"initiated", "ringing", "answered", "active"}:
        register_active_call(call_sid)
    elif is_terminal_status(target):
        release_active_call(call_sid)
        if finalize_hook is not None:
            await finalize_hook(call_sid, db)

    return True, target
