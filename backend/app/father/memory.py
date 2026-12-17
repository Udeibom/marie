"""The Father's memory helpers over Supabase Postgres (Spec 7.3)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Sequence

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.contracts import (
    CallDirection,
    CallEndedPayload,
    CallerProfile,
    CallSummaryItem,
    FrenchLevel,
    FrenchNote,
    validate_e164,
)
from app.db import Database, DatabaseError, _is_missing_table_error
from app.father import relationship as relationship_mod

logger = logging.getLogger("app.father.memory")

MAX_LIFE_FACTS = 15


async def get_or_create_caller(db: Database, phone_number: str) -> dict[str, Any]:
    """Fetch or create a `callers` row for an E.164 phone number."""
    normalized = validate_e164(phone_number)
    existing = await db.select_one("callers", filters={"phone_number": normalized})
    if existing is not None:
        return existing

    await db.upsert(
        "callers",
        {"phone_number": normalized},
        on_conflict="phone_number",
        ignore_duplicates=True,
    )
    row = await db.select_one("callers", filters={"phone_number": normalized})
    if row is None:
        raise RuntimeError("Failed to create or fetch caller row")
    return row


async def touch_last_called(db: Database, phone_number: str) -> None:
    """Update `last_called_at` on a caller record."""
    normalized = validate_e164(phone_number)
    now_iso = datetime.now(timezone.utc).isoformat()
    await db.update(
        "callers",
        {"last_called_at": now_iso},
        filters={"phone_number": normalized},
    )


async def get_recent_summaries(
    db: Database,
    phone_number: str,
    limit: int = 3,
) -> list[CallSummaryItem]:
    """Return up to `limit` most recent non-empty call summaries for a caller."""
    normalized = validate_e164(phone_number)
    rows = await db.select(
        "call_sessions",
        columns="started_at,created_at,summary",
        filters={"phone_number": normalized},
        order_by="created_at",
        desc=True,
        limit=max(limit * 3, limit),
    )
    items: list[CallSummaryItem] = []
    for row in rows:
        summary_text = (row.get("summary") or "").strip()
        if not summary_text:
            continue
        raw_dt = row.get("started_at") or row.get("created_at")
        if raw_dt is None:
            continue
        items.append(CallSummaryItem(date=raw_dt, summary=summary_text))
        if len(items) >= limit:
            break
    return items


async def get_recent_notes(
    db: Database,
    phone_number: str,
    limit: int = 5,
) -> list[FrenchNote]:
    """Return up to `limit` most recent French notes for a caller, newest first."""
    normalized = validate_e164(phone_number)
    rows = await db.select(
        "french_notes",
        filters={"phone_number": normalized},
        order_by="created_at",
        desc=True,
        limit=limit,
    )
    return [FrenchNote.model_validate(row) for row in rows]


async def get_caller_profile(
    db: Database,
    phone_number: str,
    *,
    summary_limit: int = 3,
) -> CallerProfile | None:
    """Return a sanitized `CallerProfile` for `phone_number`, or None if unknown."""
    normalized = validate_e164(phone_number)
    row = await db.select_one("callers", filters={"phone_number": normalized})
    if row is None:
        return None

    summaries = await get_recent_summaries(db, normalized, limit=summary_limit)
    raw_facts = row.get("life_facts") or []
    facts = [str(item) for item in raw_facts if str(item).strip()]
    rel = await relationship_mod.get_relationship(db, normalized)
    open_loops = relationship_mod.visible_open_loops(rel)
    return CallerProfile(
        name=row.get("name"),
        city=row.get("city"),
        french_level=row.get("french_level") or "beginner",
        life_facts=facts,
        open_loops=open_loops,
        calls=summaries,
        last_called_at=row.get("last_called_at"),
    )


async def create_call_session(
    db: Database,
    call_sid: str,
    phone_number: str,
    direction: CallDirection,
    browser_session_id: str | None = None,
    *,
    pairing_code_hash: str | None = None,
    verified_for_session: bool = False,
) -> dict[str, Any]:
    """Create (or return existing) `call_sessions` row linked to a caller."""
    normalized = validate_e164(phone_number)
    await get_or_create_caller(db, normalized)

    existing = await db.select_one("call_sessions", filters={"call_sid": call_sid})
    if existing is not None:
        return existing

    payload: dict[str, Any] = {
        "call_sid": call_sid,
        "phone_number": normalized,
        "direction": direction,
        "browser_session_id": browser_session_id,
        "pairing_code_hash": pairing_code_hash,
        "verified_for_session": verified_for_session,
        "status": "initiated",
    }
    return await db.insert_one("call_sessions", payload)


async def get_call_session(db: Database, call_sid: str) -> dict[str, Any] | None:
    """Fetch a `call_sessions` row by `call_sid`."""
    if not call_sid.strip():
        return None
    return await db.select_one("call_sessions", filters={"call_sid": call_sid.strip()})


async def save_french_note(
    db: Database,
    call_sid: str,
    mistake: str,
    correction: str,
    explanation: str,
) -> dict[str, Any]:
    """Persist a French correction note linked to `call_sid` and its caller."""
    session = await get_call_session(db, call_sid)
    if session is None:
        raise ValueError(f"Unknown call_sid for save_french_note: {call_sid!r}")

    phone_number = validate_e164(str(session["phone_number"]))
    payload = {
        "phone_number": phone_number,
        "call_sid": call_sid,
        "mistake": mistake.strip(),
        "correction": correction.strip(),
        "explanation": explanation.strip(),
    }
    return await db.insert_one("french_notes", payload)


async def update_caller_fact(
    db: Database,
    phone_number: str,
    *,
    name: str | None = None,
    city: str | None = None,
    new_fact: str | None = None,
    french_level: FrenchLevel | None = None,
) -> dict[str, Any]:
    """Update non-empty caller fields and append deduplicated `new_fact` (capped at 15)."""
    normalized = validate_e164(phone_number)
    caller = await get_or_create_caller(db, normalized)

    updates: dict[str, Any] = {}
    if name is not None and name.strip():
        updates["name"] = name.strip()
    if city is not None and city.strip():
        updates["city"] = city.strip()
    if french_level is not None:
        updates["french_level"] = french_level

    if new_fact is not None and new_fact.strip():
        cleaned_fact = new_fact.strip()
        existing_facts = [
            str(item).strip() for item in (caller.get("life_facts") or []) if str(item).strip()
        ]
        existing_lower = {fact.lower() for fact in existing_facts}
        if cleaned_fact.lower() not in existing_lower:
            existing_facts.append(cleaned_fact)
            updates["life_facts"] = existing_facts[-MAX_LIFE_FACTS:]

    if not updates:
        return caller

    updated = await db.update("callers", updates, filters={"phone_number": normalized})
    return updated[0] if updated else caller


async def _delete_optional_table(db: Database, table: str, phone_number: str) -> None:
    try:
        await db.delete(table, filters={"phone_number": phone_number})
    except DatabaseError as exc:
        if _is_missing_table_error(exc) or (
            exc.__cause__ is not None and _is_missing_table_error(exc.__cause__)
        ):
            return
        raise


async def reset_caller_memory(db: Database, phone_number: str) -> None:
    """Erase notes, summaries, relationship memory, caller threads, and personal memory."""
    normalized = validate_e164(phone_number)
    await db.delete("french_notes", filters={"phone_number": normalized})
    await _delete_optional_table(db, "relationships", normalized)
    await _delete_optional_table(db, "caller_threads", normalized)
    await db.update(
        "call_sessions",
        {"summary": None},
        filters={"phone_number": normalized},
    )
    await db.update(
        "callers",
        {
            "name": None,
            "city": None,
            "french_level": "beginner",
            "life_facts": [],
            "last_called_at": None,
        },
        filters={"phone_number": normalized},
    )


async def claim_call_finalization(db: Database, call_sid: str) -> dict[str, Any] | None:
    """Atomically claim finalization once (`WHERE finalized_at IS NULL RETURNING *`)."""
    now_iso = datetime.now(timezone.utc).isoformat()
    rows = await db.update(
        "call_sessions",
        {"finalized_at": now_iso},
        filters={"call_sid": call_sid, "finalized_at": None},
    )
    return rows[0] if rows else None


class _CallSummarySchema(BaseModel):
    summary: str = Field(min_length=5, max_length=700)
    new_facts: list[str] = Field(default_factory=list, max_length=3)
    french_level: FrenchLevel | None = None
    loops_opened: list[str] = Field(default_factory=list, max_length=3)
    loops_resolved: list[str] = Field(default_factory=list, max_length=3)
    promises_marie: list[str] = Field(default_factory=list, max_length=2)
    promises_caller: list[str] = Field(default_factory=list, max_length=2)
    moments: list[str] = Field(default_factory=list, max_length=2)
    rapport_delta: int = Field(default=0, ge=-2, le=2)
    mood: str | None = Field(default=None, max_length=80)


async def _summarize_transcript_with_gemini(
    transcript: Sequence[dict[str, str]],
    settings: Settings,
    *,
    gemini_client: Any = None,
) -> _CallSummarySchema:
    api_key = settings.GEMINI_API_KEY.strip()
    if not api_key and gemini_client is None:
        raise RuntimeError("GEMINI_API_KEY is not configured")

    convo_lines = [
        f"{turn.get('role', 'caller')}: {turn.get('text', '')}"
        for turn in transcript
        if str(turn.get("text") or "").strip()
    ]
    prompt = (
        "Summarize this French/English phone call with Marie Moreau.\n"
        "Output JSON:\n"
        "- summary: 2-4 concise sentences on what they discussed and any follow-ups Marie promised.\n"
        "- new_facts: 0-3 stable non-sensitive facts clearly stated by the caller (omit health, finances, passwords, card numbers, emails, phone numbers, exact addresses, or third-party private info).\n"
        "- french_level: optional update ('beginner', 'intermediate', or 'advanced').\n"
        "- loops_opened: 0-3 ongoing conversational threads or plans to follow up on later (non-sensitive).\n"
        "- loops_resolved: 0-3 earlier threads that wrapped up during this call.\n"
        "- promises_marie: 0-2 concrete things Marie promised to do or check.\n"
        "- promises_caller: 0-2 concrete things the caller promised to try or share.\n"
        "- moments: 0-2 memorable shared laughs or warm moments from the call.\n"
        "- rapport_delta: integer from -2 (hostile/rude) to +2 (warm connection).\n"
        "- mood: short 1-3 word description of how the call felt.\n\n"
        "Transcript:\n" + "\n".join(convo_lines)
    )
    client = gemini_client or genai.Client(api_key=api_key)
    response = await client.aio.models.generate_content(
        model=settings.GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=_CallSummarySchema,
            temperature=0.3,
            max_output_tokens=600,
        ),
    )
    raw = (getattr(response, "text", None) or "").strip()
    return _CallSummarySchema.model_validate(json.loads(raw))


async def finalize_call(
    db: Database,
    call_sid: str,
    transcript: Sequence[dict[str, str]] | None = None,
    *,
    settings: Settings | None = None,
    gemini_client: Any = None,
    callbacks_offered: bool = False,
    delivered_outcome_ids: Sequence[str] | None = None,
) -> bool:
    """Idempotently finalize a call once, summarize if >=2 caller turns, and emit `call_ended`."""
    claimed = await claim_call_finalization(db, call_sid)
    if claimed is None:
        return False

    from app.father import consequences
    from app.father.tools import contains_sensitive_content

    resolved_settings = settings or get_settings()
    turns = list(transcript or [])
    caller_turns = [t for t in turns if t.get("role") == "caller" and str(t.get("text") or "").strip()]
    phone_number = claimed.get("phone_number")

    if len(caller_turns) >= 2:
        summary_text: str
        filtered_facts: list[str] = []
        updated_level: FrenchLevel | None = None
        outcome: relationship_mod.CallOutcome | None = None
        try:
            parsed = await _summarize_transcript_with_gemini(
                turns,
                resolved_settings,
                gemini_client=gemini_client,
            )
            summary_text = parsed.summary.strip()
            updated_level = parsed.french_level
            for fact in parsed.new_facts[:3]:
                cleaned = fact.strip()
                if cleaned and not contains_sensitive_content(cleaned):
                    filtered_facts.append(cleaned)
            outcome = relationship_mod.CallOutcome(
                loops_opened=list(parsed.loops_opened),
                loops_resolved=list(parsed.loops_resolved),
                promises_marie=list(parsed.promises_marie),
                promises_caller=list(parsed.promises_caller),
                moments=list(parsed.moments),
                rapport_delta=max(-2, min(2, int(parsed.rapport_delta))),
                mood=parsed.mood,
            )
        except Exception as exc:
            logger.warning("Gemini summary failed for call_sid=%s, storing fallback: %s", call_sid, exc)
            summary_text = "Spoke briefly with Marie on Paris-World."

        await db.update(
            "call_sessions",
            {"summary": summary_text},
            filters={"call_sid": call_sid},
        )
        if phone_number:
            if updated_level is not None and not filtered_facts:
                await update_caller_fact(db, str(phone_number), french_level=updated_level)
            for idx, fact in enumerate(filtered_facts):
                await update_caller_fact(
                    db,
                    str(phone_number),
                    new_fact=fact,
                    french_level=updated_level if idx == 0 else None,
                )
            if outcome is not None:
                await relationship_mod.apply_call_outcome(
                    db,
                    str(phone_number),
                    outcome,
                    callbacks_offered=callbacks_offered,
                )
        if delivered_outcome_ids:
            await consequences.mark_outcomes_delivered(
                db,
                delivered_outcome_ids,
                current_call_sid=call_sid,
            )

    browser_session_id = claimed.get("browser_session_id")
    verified = bool(claimed.get("verified_for_session"))
    if browser_session_id and verified:
        notes_count = await db.count("french_notes", filters={"call_sid": call_sid})
        payload = CallEndedPayload(call_id=call_sid, notes_count=notes_count).model_dump(mode="json")
        await db.insert_one(
            "browser_events",
            {
                "session_id": str(browser_session_id),
                "type": "call_ended",
                "payload": payload,
            },
        )

    return True
