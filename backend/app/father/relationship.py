"""Relationship memory per caller: rapport, stage, open loops, promises, and callbacks."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Sequence
from uuid import uuid4

from pydantic import BaseModel, Field

from app.contracts import validate_e164
from app.db import Database, DatabaseError, _is_missing_table_error

logger = logging.getLogger("app.father.relationship")

MIN_RAPPORT = -5
MAX_RAPPORT = 20
MAX_LOOPS_STORED = 20
MAX_OPEN_LOOPS = 10
MAX_MOMENTS = 8
DEFAULT_LOOP_TTL_DAYS = 14
DEFAULT_PROMISE_TTL_DAYS = 21
DEFAULT_CALLBACK_COOLDOWN_HOURS = 12.0

_PHONE_TEXT_RE = re.compile(r"\+\d{6,15}")


class LoopItem(BaseModel):
    """Single tracked conversational loop or mutual promise."""

    id: str
    kind: Literal["loop", "promise_marie", "promise_caller"] = "loop"
    text: str
    status: Literal["open", "resolved", "expired"] = "open"
    opened_at: str
    expires_at: str
    resolved_at: str | None = None


class RelationshipState(BaseModel):
    """Stored relationship memory row for one caller phone number."""

    phone_number: str
    rapport: int = 0
    stage: str = "new"
    call_count: int = 0
    loops: list[LoopItem] = Field(default_factory=list)
    moments: list[str] = Field(default_factory=list)
    last_mood: str | None = None
    last_callback_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def open_loops(self) -> list[LoopItem]:
        return [item for item in self.loops if item.status == "open"]


class CallOutcome(BaseModel):
    """Structured relationship updates extracted after a qualifying call."""

    loops_opened: list[str] = Field(default_factory=list)
    loops_resolved: list[str] = Field(default_factory=list)
    promises_marie: list[str] = Field(default_factory=list)
    promises_caller: list[str] = Field(default_factory=list)
    moments: list[str] = Field(default_factory=list)
    rapport_delta: int = 0
    mood: str | None = None


def _sanitize_text(text: str | None, *, max_len: int = 160) -> str | None:
    from app.father.tools import contains_sensitive_content

    if not text:
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None
    if contains_sensitive_content(cleaned) or _PHONE_TEXT_RE.search(cleaned):
        return None
    return cleaned[:max_len]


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


def _compute_stage(call_count: int, rapport: int) -> str:
    if rapport >= 9 and call_count >= 5:
        return "close"
    if rapport >= 5 and call_count >= 3:
        return "familiar"
    if rapport >= 2 or call_count >= 2:
        return "warming"
    return "new"


def _matches_resolution(loop_text: str, resolved_hint: str) -> bool:
    hint = resolved_hint.strip().lower()
    target = loop_text.strip().lower()
    if not hint or not target:
        return False
    if hint in target or target in hint:
        return True
    hint_words = {w for w in re.findall(r"[a-z0-9à-ÿ]{4,}", hint)}
    target_words = {w for w in re.findall(r"[a-z0-9à-ÿ]{4,}", target)}
    if not hint_words or not target_words:
        return False
    overlap = hint_words & target_words
    return len(overlap) >= 2 or (len(hint_words) == 1 and len(overlap) == 1)


def _is_missing_relationships_error(exc: Exception) -> bool:
    if _is_missing_table_error(exc):
        return True
    cause = getattr(exc, "__cause__", None)
    return cause is not None and _is_missing_table_error(cause)


def _row_to_state(row: dict[str, Any]) -> RelationshipState:
    raw_loops = row.get("loops") or []
    parsed_loops: list[LoopItem] = []
    if isinstance(raw_loops, list):
        for entry in raw_loops:
            if isinstance(entry, dict):
                try:
                    parsed_loops.append(LoopItem.model_validate(entry))
                except Exception:
                    continue
    raw_moments = row.get("moments") or []
    moments = [str(m).strip() for m in raw_moments if str(m).strip()] if isinstance(raw_moments, list) else []
    return RelationshipState(
        phone_number=str(row["phone_number"]),
        rapport=int(row.get("rapport") or 0),
        stage=str(row.get("stage") or "new"),
        call_count=int(row.get("call_count") or 0),
        loops=parsed_loops,
        moments=moments,
        last_mood=row.get("last_mood"),
        last_callback_at=_parse_dt(row.get("last_callback_at")),
        updated_at=_parse_dt(row.get("updated_at")),
    )


async def get_relationship(
    db: Database | None,
    phone_number: str,
) -> RelationshipState | None:
    """Load `relationships` row for `phone_number`, degrading to None if missing/unavailable."""
    if db is None:
        return None
    normalized = validate_e164(phone_number)
    try:
        row = await db.select_one("relationships", filters={"phone_number": normalized})
    except DatabaseError as exc:
        if _is_missing_relationships_error(exc):
            logger.debug("relationships table missing; degrading to None")
            return None
        raise
    if row is None:
        return None
    return _row_to_state(row)


def expire_loops(loops: Sequence[LoopItem], now: datetime) -> list[LoopItem]:
    """Return loop copies with any past-due open loops marked `expired`."""
    ref = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    out: list[LoopItem] = []
    for item in loops:
        if item.status == "open":
            exp = _parse_dt(item.expires_at)
            if exp is not None and exp <= ref:
                out.append(item.model_copy(update={"status": "expired"}))
                continue
        out.append(item)
    return out


async def apply_call_outcome(
    db: Database | None,
    phone_number: str,
    outcome: CallOutcome,
    *,
    now: datetime | None = None,
    callbacks_offered: bool = False,
) -> RelationshipState | None:
    """Apply post-call relationship changes idempotently; returns None if table missing."""
    if db is None:
        return None
    normalized = validate_e164(phone_number)
    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    now_iso = ref_now.isoformat()

    try:
        existing = await get_relationship(db, normalized)
    except DatabaseError as exc:
        if _is_missing_relationships_error(exc):
            return None
        raise

    base = existing or RelationshipState(phone_number=normalized)
    clamped_delta = max(-2, min(2, int(outcome.rapport_delta)))
    new_rapport = max(MIN_RAPPORT, min(MAX_RAPPORT, base.rapport + clamped_delta))
    new_call_count = base.call_count + 1
    new_stage = _compute_stage(new_call_count, new_rapport)

    loops = expire_loops(base.loops, ref_now)

    # Resolve matching open loops
    resolved_hints = [h for h in outcome.loops_resolved if _sanitize_text(h)]
    if resolved_hints:
        updated_loops: list[LoopItem] = []
        for item in loops:
            if item.status == "open" and any(_matches_resolution(item.text, hint) for hint in resolved_hints):
                updated_loops.append(
                    item.model_copy(update={"status": "resolved", "resolved_at": now_iso})
                )
            else:
                updated_loops.append(item)
        loops = updated_loops

    open_lower = {item.text.lower() for item in loops if item.status == "open"}
    new_entries: list[tuple[Literal["loop", "promise_marie", "promise_caller"], str, int]] = []
    for raw in outcome.loops_opened:
        new_entries.append(("loop", raw, DEFAULT_LOOP_TTL_DAYS))
    for raw in outcome.promises_marie:
        new_entries.append(("promise_marie", raw, DEFAULT_PROMISE_TTL_DAYS))
    for raw in outcome.promises_caller:
        new_entries.append(("promise_caller", raw, DEFAULT_PROMISE_TTL_DAYS))

    for kind, raw_text, ttl_days in new_entries:
        cleaned = _sanitize_text(raw_text)
        if not cleaned or cleaned.lower() in open_lower:
            continue
        open_lower.add(cleaned.lower())
        loops.append(
            LoopItem(
                id=uuid4().hex[:12],
                kind=kind,
                text=cleaned,
                status="open",
                opened_at=now_iso,
                expires_at=(ref_now + timedelta(days=ttl_days)).isoformat(),
            )
        )

    open_items = [item for item in loops if item.status == "open"][-MAX_OPEN_LOOPS:]
    closed_items = [item for item in loops if item.status != "open"][-(MAX_LOOPS_STORED - len(open_items)):]
    kept_loops = closed_items + open_items

    moments = list(base.moments)
    seen_moments = {m.lower() for m in moments}
    for raw_moment in outcome.moments:
        cleaned = _sanitize_text(raw_moment)
        if cleaned and cleaned.lower() not in seen_moments:
            seen_moments.add(cleaned.lower())
            moments.append(cleaned)
    moments = moments[-MAX_MOMENTS:]

    cleaned_mood = _sanitize_text(outcome.mood, max_len=80) or base.last_mood
    last_cb = ref_now if callbacks_offered else base.last_callback_at

    payload = {
        "phone_number": normalized,
        "rapport": new_rapport,
        "stage": new_stage,
        "call_count": new_call_count,
        "loops": [item.model_dump(mode="json") for item in kept_loops],
        "moments": moments,
        "last_mood": cleaned_mood,
        "last_callback_at": last_cb.isoformat() if last_cb is not None else None,
        "updated_at": now_iso,
    }
    try:
        rows = await db.upsert("relationships", payload, on_conflict="phone_number")
    except DatabaseError as exc:
        if _is_missing_relationships_error(exc):
            logger.debug("relationships table missing on upsert; skipping")
            return None
        raise
    if rows:
        return _row_to_state(rows[0])
    return _row_to_state(payload)


def pick_callbacks(
    rel: RelationshipState | None,
    now: datetime | None = None,
    *,
    cooldown_hours: float = DEFAULT_CALLBACK_COOLDOWN_HOURS,
    limit: int = 2,
) -> list[str]:
    """Pick at most 2 non-expired, non-sensitive callback candidates if cooldown allows."""
    if rel is None or limit <= 0:
        return []
    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    if rel.last_callback_at is not None:
        last_cb = (
            rel.last_callback_at
            if rel.last_callback_at.tzinfo is not None
            else rel.last_callback_at.replace(tzinfo=timezone.utc)
        )
        if (ref_now - last_cb) < timedelta(hours=cooldown_hours):
            return []

    cap = min(limit, 2)
    active_loops = expire_loops(rel.loops, ref_now)
    # Prioritize promises first, then general open loops.
    priority_order = {"promise_marie": 0, "promise_caller": 1, "loop": 2}
    open_candidates = sorted(
        (item for item in active_loops if item.status == "open"),
        key=lambda item: priority_order.get(item.kind, 3),
    )

    picked: list[str] = []
    for item in open_candidates:
        cleaned = _sanitize_text(item.text)
        if not cleaned:
            continue
        if item.kind == "promise_marie":
            picked.append(f"You promised: {cleaned}")
        elif item.kind == "promise_caller":
            picked.append(f"They promised: {cleaned}")
        else:
            picked.append(cleaned)
        if len(picked) >= cap:
            return picked

    for moment in reversed(rel.moments):
        cleaned = _sanitize_text(moment)
        if cleaned and cleaned not in picked:
            picked.append(f"Shared moment: {cleaned}")
            if len(picked) >= cap:
                break

    return picked


def visible_open_loops(
    rel: RelationshipState | None,
    now: datetime | None = None,
) -> list[str]:
    """Return sanitized open loop strings safe to display in CallerProfile."""
    if rel is None:
        return []
    ref_now = now if now is not None else datetime.now(timezone.utc)
    active = expire_loops(rel.loops, ref_now)
    out: list[str] = []
    for item in active:
        if item.status != "open":
            continue
        cleaned = _sanitize_text(item.text)
        if cleaned:
            out.append(cleaned)
    return out
