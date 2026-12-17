"""Private caller advice persistence, eligibility checks, and delivery tracking (Phase 6)."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence
from uuid import uuid4

from app.contracts import validate_e164
from app.db import Database, DatabaseError, _is_missing_table_error
from app.father import memory
from app.father.world import THREADS, resolve_outcome

logger = logging.getLogger("app.father.consequences")

_PHONE_TEXT_RE = re.compile(r"\+\d{6,15}")


def _is_missing_caller_threads_error(exc: Exception) -> bool:
    if _is_missing_table_error(exc):
        return True
    cause = getattr(exc, "__cause__", None)
    return cause is not None and _is_missing_table_error(cause)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(raw: Any) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _sanitize_quote(quote: str) -> str:
    from app.father.tools import contains_sensitive_content

    cleaned = " ".join(quote.strip().split())
    if not cleaned:
        raise ValueError("quote cannot be empty")
    if contains_sensitive_content(cleaned) or _PHONE_TEXT_RE.search(cleaned):
        raise ValueError("Sensitive personal data is not allowed in advice quotes")
    return cleaned[:180]


async def record_caller_advice(
    db: Database | None,
    *,
    call_sid: str,
    phone_number: str,
    thread: str,
    action: str,
    stance: str,
    quote: str,
    rapport_at_time: int = 0,
    stage: str = "",
    delay_seconds: int = 180,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Resolve and store a private `caller_threads` advice record; never modifies world tables."""
    if thread not in THREADS or not THREADS[thread].advice_actions:
        raise ValueError(f"Unknown or non-advisable thread: {thread!r}")
    normalized = validate_e164(phone_number)
    cleaned_quote = _sanitize_quote(quote)
    outcome = resolve_outcome(
        THREADS[thread],
        action,
        stance,
        rapport=rapport_at_time,
        stage=stage,
    )

    if db is None:
        return None

    ref_now = now if now is not None else _utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    due_at = ref_now + timedelta(seconds=max(0, int(delay_seconds)))

    await memory.get_or_create_caller(db, normalized)
    payload = {
        "id": str(uuid4()),
        "phone_number": normalized,
        "call_sid": call_sid,
        "thread": thread,
        "action": action,
        "stance": stance,
        "quote": cleaned_quote,
        "rapport_at_time": int(rapport_at_time),
        "due_at": due_at.isoformat(),
        "outcome": outcome,
        "delivered_at": None,
        "created_at": ref_now.isoformat(),
    }
    try:
        return await db.insert_one("caller_threads", payload)
    except DatabaseError as exc:
        if _is_missing_caller_threads_error(exc):
            logger.debug("caller_threads table missing; skipping advice persistence")
            return None
        raise


async def get_due_caller_outcomes(
    db: Database | None,
    phone_number: str,
    *,
    current_call_sid: str,
    now: datetime | None = None,
    limit: int = 2,
) -> list[dict[str, Any]]:
    """Return due, undelivered outcomes for `phone_number` from earlier calls."""
    if db is None:
        return []
    normalized = validate_e164(phone_number)
    ref_now = now if now is not None else _utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    try:
        rows = await db.select(
            "caller_threads",
            filters={"phone_number": normalized, "delivered_at": None},
            order_by="created_at",
            desc=False,
        )
    except DatabaseError as exc:
        if _is_missing_caller_threads_error(exc):
            logger.debug("caller_threads table missing; returning no due outcomes")
            return []
        raise

    due: list[dict[str, Any]] = []
    for row in rows:
        if str(row.get("call_sid") or "") == current_call_sid:
            continue
        due_dt = _parse_dt(row.get("due_at"))
        if due_dt is None or due_dt > ref_now:
            continue
        due.append(row)
        if len(due) >= limit:
            break
    return due


async def mark_outcomes_delivered(
    db: Database | None,
    outcome_ids: Sequence[str],
    *,
    current_call_sid: str,
    now: datetime | None = None,
) -> None:
    """Mark loaded due outcomes delivered (never marking rows created by `current_call_sid`)."""
    if db is None or not outcome_ids:
        return
    ref_now = now if now is not None else _utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    delivered_iso = ref_now.isoformat()

    for item_id in outcome_ids:
        if not item_id:
            continue
        try:
            await db.update(
                "caller_threads",
                {"delivered_at": delivered_iso},
                filters={"id": item_id, "delivered_at": None},
                operators=(("call_sid", "neq", current_call_sid),),
            )
        except DatabaseError as exc:
            if _is_missing_caller_threads_error(exc):
                return
            raise
