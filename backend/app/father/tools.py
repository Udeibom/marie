"""The Father's Gemini tool declarations, Pydantic validation, and executor (Spec 7.4)."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from google.genai import types
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.contracts import FrenchLevel, FrenchNotePayload, ToolResult
from app.db import Database
from app.father import memory

logger = logging.getLogger("app.father.tools")

MAX_NOTES_PER_CALL = 8

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_DIGIT_RUN_RE = re.compile(r"(?:\d[\s\-().]*){7,}")
_SENSITIVE_KEYWORDS_RE = re.compile(
    r"\b(?:password|passcode|pin\s*code|credit\s*card|debit\s*card|card\s*number|"
    r"cvv|cvc|iban|routing\s*number|bank\s*account|social\s*security|ssn|secret\s*key)\b",
    re.IGNORECASE,
)


def contains_sensitive_content(text: str | None) -> bool:
    """Reject phone/card/ID digit sequences, emails, and credential phrases."""
    if not text:
        return False
    if _EMAIL_RE.search(text):
        return True
    if _DIGIT_RUN_RE.search(text):
        return True
    if _SENSITIVE_KEYWORDS_RE.search(text):
        return True
    return False


class SaveFrenchNoteArgs(BaseModel):
    """Validated arguments for `save_french_note`."""

    mistake: str = Field(min_length=1, max_length=120)
    correction: str = Field(min_length=1, max_length=120)
    explanation: str = Field(min_length=1, max_length=300)

    @field_validator("mistake", "correction", "explanation")
    @classmethod
    def _strip_and_check_sensitive(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be empty")
        if contains_sensitive_content(cleaned):
            raise ValueError("Sensitive personal data is not allowed in notes")
        return cleaned


class UpdateCallerFactArgs(BaseModel):
    """Validated arguments for `update_caller_fact`."""

    name: str | None = Field(default=None, max_length=80)
    city: str | None = Field(default=None, max_length=80)
    new_fact: str | None = Field(default=None, max_length=140)
    french_level: FrenchLevel | None = None

    @field_validator("name", "city", "new_fact")
    @classmethod
    def _clean_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if contains_sensitive_content(cleaned):
            raise ValueError("Sensitive personal data cannot be stored")
        return cleaned


class EndCallArgs(BaseModel):
    """Validated arguments for `end_call`."""

    reason: str = Field(min_length=1, max_length=100)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("reason cannot be empty")
        return cleaned


MARIE_FUNCTION_DECLARATIONS: tuple[types.FunctionDeclaration, ...] = (
    types.FunctionDeclaration(
        name="save_french_note",
        description=(
            "Save a meaningful French correction discussed during the call. "
            "Call alongside speaking, never instead of speaking."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "mistake": types.Schema(
                    type=types.Type.STRING,
                    description="What the caller said (<=120 chars).",
                ),
                "correction": types.Schema(
                    type=types.Type.STRING,
                    description="Natural French phrasing (<=120 chars).",
                ),
                "explanation": types.Schema(
                    type=types.Type.STRING,
                    description="Short plain-English explanation (<=300 chars).",
                ),
            },
            required=["mistake", "correction", "explanation"],
        ),
    ),
    types.FunctionDeclaration(
        name="update_caller_fact",
        description=(
            "Remember a stable non-sensitive fact clearly stated by the caller "
            "(name, city, life fact, or French level)."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "name": types.Schema(type=types.Type.STRING, description="Caller's first name."),
                "city": types.Schema(type=types.Type.STRING, description="Caller's city."),
                "new_fact": types.Schema(
                    type=types.Type.STRING,
                    description="Single concise non-sensitive life fact (<=140 chars).",
                ),
                "french_level": types.Schema(
                    type=types.Type.STRING,
                    enum=["beginner", "intermediate", "advanced"],
                    description="Caller's apparent French level.",
                ),
            },
        ),
    ),
    types.FunctionDeclaration(
        name="end_call",
        description="End the phone call after Marie speaks her goodbye line.",
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "reason": types.Schema(
                    type=types.Type.STRING,
                    description="Short internal reason for ending the call (<=100 chars).",
                ),
            },
            required=["reason"],
        ),
    ),
)


def build_gemini_tools() -> list[types.Tool]:
    """Return the exact three-tool Gemini Tool wrapper for Marie."""
    return [types.Tool(function_declarations=list(MARIE_FUNCTION_DECLARATIONS))]


@dataclass
class ToolExecutionContext:
    """Per-call state tracked while executing Father tools."""

    call_sid: str
    phone_number: str | None = None
    browser_session_id: str | None = None
    saved_note_keys: set[tuple[str, str]] = field(default_factory=set)
    notes_saved_count: int = 0
    hangup_after_speech: bool = False
    end_reason: str | None = None
    pending_tasks: set[asyncio.Task[None]] = field(default_factory=set)


async def _persist_note_bg(
    parsed: SaveFrenchNoteArgs,
    ctx: ToolExecutionContext,
    db: Database,
) -> None:
    try:
        note_row = await memory.save_french_note(
            db,
            ctx.call_sid,
            parsed.mistake,
            parsed.correction,
            parsed.explanation,
        )
        if ctx.browser_session_id:
            event_payload = FrenchNotePayload(
                id=str(note_row["id"]),
                mistake=str(note_row["mistake"]),
                correction=str(note_row["correction"]),
                explanation=str(note_row["explanation"]),
                created_at=note_row["created_at"],
            )
            await db.insert_one(
                "browser_events",
                {
                    "session_id": ctx.browser_session_id,
                    "type": "french_note",
                    "payload": event_payload.model_dump(mode="json"),
                },
            )
    except Exception as exc:
        logger.warning("Background save_french_note persistence failed: %s", exc)


async def _persist_fact_bg(
    parsed: UpdateCallerFactArgs,
    phone_number: str,
    db: Database,
) -> None:
    try:
        await memory.update_caller_fact(
            db,
            phone_number,
            name=parsed.name,
            city=parsed.city,
            new_fact=parsed.new_fact,
            french_level=parsed.french_level,
        )
    except Exception as exc:
        logger.warning("Background update_caller_fact persistence failed: %s", exc)


def _track_bg_task(ctx: ToolExecutionContext, coro: Any) -> None:
    task = asyncio.create_task(coro)
    ctx.pending_tasks.add(task)
    task.add_done_callback(ctx.pending_tasks.discard)


async def execute_tool_call(
    tool_name: str,
    raw_args: dict[str, Any] | None,
    ctx: ToolExecutionContext,
    db: Database | None,
    *,
    defer_persistence: bool = False,
) -> ToolResult:
    """Validate and execute one of Marie's three tools; never raises to callers."""
    args_dict = raw_args if isinstance(raw_args, dict) else {}

    try:
        if tool_name == "save_french_note":
            parsed = SaveFrenchNoteArgs.model_validate(args_dict)
            dedupe_key = (parsed.mistake.lower(), parsed.correction.lower())
            if dedupe_key in ctx.saved_note_keys:
                return ToolResult(ok=True)
            if ctx.notes_saved_count >= MAX_NOTES_PER_CALL:
                return ToolResult(
                    ok=False,
                    error=f"Per-call limit of {MAX_NOTES_PER_CALL} notes reached",
                )

            if db is not None and ctx.phone_number is not None:
                if defer_persistence:
                    _track_bg_task(ctx, _persist_note_bg(parsed, ctx, db))
                else:
                    note_row = await memory.save_french_note(
                        db,
                        ctx.call_sid,
                        parsed.mistake,
                        parsed.correction,
                        parsed.explanation,
                    )
                    if ctx.browser_session_id:
                        event_payload = FrenchNotePayload(
                            id=str(note_row["id"]),
                            mistake=str(note_row["mistake"]),
                            correction=str(note_row["correction"]),
                            explanation=str(note_row["explanation"]),
                            created_at=note_row["created_at"],
                        )
                        await db.insert_one(
                            "browser_events",
                            {
                                "session_id": ctx.browser_session_id,
                                "type": "french_note",
                                "payload": event_payload.model_dump(mode="json"),
                            },
                        )

            ctx.saved_note_keys.add(dedupe_key)
            ctx.notes_saved_count += 1
            return ToolResult(ok=True)

        if tool_name == "update_caller_fact":
            parsed = UpdateCallerFactArgs.model_validate(args_dict)
            if (
                parsed.name is None
                and parsed.city is None
                and parsed.new_fact is None
                and parsed.french_level is None
            ):
                return ToolResult(ok=False, error="No non-empty caller fields provided")

            if db is not None and ctx.phone_number is not None:
                if defer_persistence:
                    _track_bg_task(ctx, _persist_fact_bg(parsed, ctx.phone_number, db))
                else:
                    await memory.update_caller_fact(
                        db,
                        ctx.phone_number,
                        name=parsed.name,
                        city=parsed.city,
                        new_fact=parsed.new_fact,
                        french_level=parsed.french_level,
                    )
            return ToolResult(ok=True)

        if tool_name == "end_call":
            parsed = EndCallArgs.model_validate(args_dict)
            ctx.hangup_after_speech = True
            ctx.end_reason = parsed.reason
            return ToolResult(ok=True)

        logger.warning("Model invoked unknown tool name: %s", tool_name)
        return ToolResult(ok=False, error=f"Unknown tool: {tool_name}")

    except (ValidationError, ValueError) as exc:
        logger.warning("Tool '%s' validation error: %s", tool_name, exc)
        return ToolResult(ok=False, error=str(exc))
    except Exception as exc:
        logger.warning("Tool '%s' execution failed: %s", tool_name, exc)
        return ToolResult(ok=False, error="Tool execution failed")
