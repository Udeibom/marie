"""The Father's Gemini tool declarations, Pydantic validation, and executor (Spec 7.4)."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from google.genai import types
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.contracts import (
    FrenchLevel,
    FrenchNotePayload,
    MemoryNotePayload,
    ToolResult,
)
from app.db import Database
from app.father import consequences, memory
from app.father.world import ADVICE_STANCES, THREADS
from app.observability import (
    OP_PERSISTENCE_OUTCOME,
    PERSISTENCE_FINALIZE_TIMEOUT_MARKER,
    PERSISTENCE_STATUS_CANCELLED,
    PERSISTENCE_STATUS_FAILED,
    PERSISTENCE_STATUS_SUCCEEDED,
    PERSISTENCE_STATUS_TIMEOUT,
    set_span_attribute,
    set_span_status,
    start_span,
)

logger = logging.getLogger("app.father.tools")

MAX_NOTES_PER_CALL = 8
PERSISTENCE_CANCEL_REASON_TIMEOUT = "timeout"
PERSISTENCE_CANCEL_REASON_CANCELLED = "cancelled"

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


_ADVISABLE_THREADS: tuple[str, ...] = tuple(
    key for key, td in THREADS.items() if td.advice_actions
)
_ALL_ADVICE_ACTIONS: tuple[str, ...] = tuple(
    dict.fromkeys(
        action
        for td in THREADS.values()
        for action in td.advice_actions
    )
)


class LogAdviceArgs(BaseModel):
    """Validated arguments for `log_advice`."""

    thread: str = Field(min_length=1, max_length=40)
    action: str = Field(min_length=1, max_length=40)
    stance: str = Field(min_length=1, max_length=20)
    quote: str = Field(min_length=1, max_length=180)

    @field_validator("thread")
    @classmethod
    def _check_thread(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned not in _ADVISABLE_THREADS:
            raise ValueError(f"Unsupported thread for advice: {cleaned!r}")
        return cleaned

    @field_validator("action")
    @classmethod
    def _check_action(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned not in _ALL_ADVICE_ACTIONS:
            raise ValueError(f"Unsupported advice action: {cleaned!r}")
        return cleaned

    @field_validator("stance")
    @classmethod
    def _check_stance(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned not in ADVICE_STANCES:
            raise ValueError(f"Unsupported stance: {cleaned!r}")
        return cleaned

    @field_validator("quote")
    @classmethod
    def _check_quote(cls, value: str) -> str:
        cleaned = " ".join(value.strip().split())
        if not cleaned:
            raise ValueError("quote cannot be empty")
        if contains_sensitive_content(cleaned):
            raise ValueError("Sensitive personal data is not allowed in advice quotes")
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
    types.FunctionDeclaration(
        name="log_advice",
        description=(
            "Log concrete caller advice about an active personal dilemma (such as the lighting dispute) "
            "only when it clearly fits one of the allowed actions. Call alongside speaking, never instead of speaking."
        ),
        parameters=types.Schema(
            type=types.Type.OBJECT,
            properties={
                "thread": types.Schema(
                    type=types.Type.STRING,
                    enum=list(_ADVISABLE_THREADS),
                    description="Thread the advice addresses.",
                ),
                "action": types.Schema(
                    type=types.Type.STRING,
                    enum=list(_ALL_ADVICE_ACTIONS),
                    description="Closest action from that thread's menu.",
                ),
                "stance": types.Schema(
                    type=types.Type.STRING,
                    enum=list(ADVICE_STANCES),
                    description="Marie's honest in-character stance toward trying this advice.",
                ),
                "quote": types.Schema(
                    type=types.Type.STRING,
                    description="Short sanitized paraphrase of the caller's advice (<=180 chars).",
                ),
            },
            required=["thread", "action", "stance", "quote"],
        ),
    ),
)


def build_gemini_tools() -> list[types.Tool]:
    """Return Marie's Gemini Tool declarations."""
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
    persistence_cancel_reasons: dict[int, str] = field(default_factory=dict)
    persistence_stragglers: set[int] = field(default_factory=set)
    rapport: int = 0
    world_stage: str = ""
    consequence_delay_seconds: int = 180
    now_provider: Callable[[], datetime] | None = None
    logged_advice_keys: set[tuple[str, str]] = field(default_factory=set)


def _is_timeout_cancellation(exc: BaseException | None) -> bool:
    return isinstance(exc, asyncio.CancelledError) and (
        PERSISTENCE_FINALIZE_TIMEOUT_MARKER in getattr(exc, "args", ())
    )


def _persistence_outcome_for_current_task(
    ctx: ToolExecutionContext,
    exc: BaseException | None = None,
) -> str | None:
    current_task = asyncio.current_task()
    task_id = id(current_task) if current_task is not None else None
    if task_id is not None:
        reason = ctx.persistence_cancel_reasons.get(task_id)
        if reason == PERSISTENCE_CANCEL_REASON_TIMEOUT:
            return PERSISTENCE_STATUS_TIMEOUT
        if reason == PERSISTENCE_CANCEL_REASON_CANCELLED:
            return PERSISTENCE_STATUS_CANCELLED
        if task_id in ctx.persistence_stragglers:
            return PERSISTENCE_STATUS_CANCELLED
        try:
            cancelling = current_task.cancelling()
        except Exception:
            cancelling = 0
        if cancelling > 0:
            if _is_timeout_cancellation(exc):
                return PERSISTENCE_STATUS_TIMEOUT
            return PERSISTENCE_STATUS_CANCELLED
    if _is_timeout_cancellation(exc):
        return PERSISTENCE_STATUS_TIMEOUT
    if isinstance(exc, asyncio.CancelledError):
        return PERSISTENCE_STATUS_CANCELLED
    return None


def _record_persistence_outcome(span: Any, status: str, *, ok: bool) -> None:
    set_span_attribute(span, "marie.persistence.status", status)
    set_span_status(span, ok=ok, description=status)


def _record_cancel_outcome_and_raise(span: Any, status: str, exc: BaseException | None) -> None:
    _record_persistence_outcome(
        span,
        status,
        ok=status == PERSISTENCE_STATUS_CANCELLED,
    )
    if isinstance(exc, asyncio.CancelledError):
        raise
    if status == PERSISTENCE_STATUS_TIMEOUT:
        raise asyncio.CancelledError(PERSISTENCE_FINALIZE_TIMEOUT_MARKER)
    raise asyncio.CancelledError()


async def _persist_note_bg(
    parsed: SaveFrenchNoteArgs,
    ctx: ToolExecutionContext,
    db: Database,
    *,
    parent_span: Any = None,
) -> None:
    with start_span(
        "marie.persistence.outcome",
        op=OP_PERSISTENCE_OUTCOME,
        parent_span=parent_span,
        attributes={
            "marie.span.kind": "persistence",
            "marie.persistence.kind": "french_note",
            "gen_ai.tool.name": "save_french_note",
            "gen_ai.tool.type": "function",
            "marie.persistence.attempt": 1,
        },
    ) as persistence_span:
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
            cancel_status = _persistence_outcome_for_current_task(ctx)
            if cancel_status is not None:
                _record_cancel_outcome_and_raise(persistence_span, cancel_status, None)
            _record_persistence_outcome(persistence_span, PERSISTENCE_STATUS_SUCCEEDED, ok=True)
        except asyncio.CancelledError as exc:
            cancel_status = _persistence_outcome_for_current_task(ctx, exc) or PERSISTENCE_STATUS_CANCELLED
            _record_cancel_outcome_and_raise(persistence_span, cancel_status, exc)
        except Exception as exc:
            cancel_status = _persistence_outcome_for_current_task(ctx, exc)
            if cancel_status is not None:
                _record_cancel_outcome_and_raise(persistence_span, cancel_status, exc)
            _record_persistence_outcome(persistence_span, PERSISTENCE_STATUS_FAILED, ok=False)
            logger.warning("Background save_french_note persistence failed: %s", exc)


async def _emit_memory_note(
    db: Database,
    ctx: ToolExecutionContext,
    text: str,
    *,
    kind: str,
) -> None:
    if not ctx.browser_session_id or not text.strip():
        return
    payload = MemoryNotePayload(
        call_id=ctx.call_sid,
        text=text.strip(),
        kind=kind,
    ).model_dump(mode="json")
    await db.insert_one(
        "browser_events",
        {
            "session_id": ctx.browser_session_id,
            "type": "memory_note",
            "payload": payload,
        },
    )


async def _persist_fact_bg(
    parsed: UpdateCallerFactArgs,
    phone_number: str,
    ctx: ToolExecutionContext,
    db: Database,
    *,
    parent_span: Any = None,
) -> None:
    with start_span(
        "marie.persistence.outcome",
        op=OP_PERSISTENCE_OUTCOME,
        parent_span=parent_span,
        attributes={
            "marie.span.kind": "persistence",
            "marie.persistence.kind": "caller_fact",
            "gen_ai.tool.name": "update_caller_fact",
            "gen_ai.tool.type": "function",
            "marie.persistence.attempt": 1,
        },
    ) as persistence_span:
        try:
            await memory.update_caller_fact(
                db,
                phone_number,
                name=parsed.name,
                city=parsed.city,
                new_fact=parsed.new_fact,
                french_level=parsed.french_level,
            )
            note_text = _format_fact_note(parsed)
            if note_text:
                await _emit_memory_note(db, ctx, note_text, kind="fact")
            cancel_status = _persistence_outcome_for_current_task(ctx)
            if cancel_status is not None:
                _record_cancel_outcome_and_raise(persistence_span, cancel_status, None)
            _record_persistence_outcome(persistence_span, PERSISTENCE_STATUS_SUCCEEDED, ok=True)
        except asyncio.CancelledError as exc:
            cancel_status = _persistence_outcome_for_current_task(ctx, exc) or PERSISTENCE_STATUS_CANCELLED
            _record_cancel_outcome_and_raise(persistence_span, cancel_status, exc)
        except Exception as exc:
            cancel_status = _persistence_outcome_for_current_task(ctx, exc)
            if cancel_status is not None:
                _record_cancel_outcome_and_raise(persistence_span, cancel_status, exc)
            _record_persistence_outcome(persistence_span, PERSISTENCE_STATUS_FAILED, ok=False)
            logger.warning("Background update_caller_fact persistence failed: %s", exc)


async def _persist_advice_bg(
    parsed: LogAdviceArgs,
    ctx: ToolExecutionContext,
    db: Database,
    now_val: datetime | None,
    *,
    parent_span: Any = None,
) -> None:
    with start_span(
        "marie.persistence.outcome",
        op=OP_PERSISTENCE_OUTCOME,
        parent_span=parent_span,
        attributes={
            "marie.span.kind": "persistence",
            "marie.persistence.kind": "advice",
            "gen_ai.tool.name": "log_advice",
            "gen_ai.tool.type": "function",
            "marie.persistence.attempt": 1,
        },
    ) as persistence_span:
        try:
            assert ctx.phone_number is not None
            row = await consequences.record_caller_advice(
                db,
                call_sid=ctx.call_sid,
                phone_number=ctx.phone_number,
                thread=parsed.thread,
                action=parsed.action,
                stance=parsed.stance,
                quote=parsed.quote,
                rapport_at_time=ctx.rapport,
                stage=ctx.world_stage,
                delay_seconds=ctx.consequence_delay_seconds,
                now=now_val,
            )
            cancel_status = _persistence_outcome_for_current_task(ctx)
            if cancel_status is not None:
                _record_cancel_outcome_and_raise(persistence_span, cancel_status, None)
            if row is None:
                _record_persistence_outcome(persistence_span, PERSISTENCE_STATUS_FAILED, ok=False)
                return
            await _emit_memory_note(db, ctx, parsed.quote, kind="advice")
            cancel_status = _persistence_outcome_for_current_task(ctx)
            if cancel_status is not None:
                _record_cancel_outcome_and_raise(persistence_span, cancel_status, None)
            _record_persistence_outcome(persistence_span, PERSISTENCE_STATUS_SUCCEEDED, ok=True)
        except asyncio.CancelledError as exc:
            cancel_status = _persistence_outcome_for_current_task(ctx, exc) or PERSISTENCE_STATUS_CANCELLED
            _record_cancel_outcome_and_raise(persistence_span, cancel_status, exc)
        except Exception as exc:
            cancel_status = _persistence_outcome_for_current_task(ctx, exc)
            if cancel_status is not None:
                _record_cancel_outcome_and_raise(persistence_span, cancel_status, exc)
            _record_persistence_outcome(persistence_span, PERSISTENCE_STATUS_FAILED, ok=False)
            logger.warning("Background log_advice persistence failed: %s", exc)


def _format_fact_note(parsed: UpdateCallerFactArgs) -> str:
    parts: list[str] = []
    if parsed.name:
        parts.append(f"Name: {parsed.name}")
    if parsed.city:
        parts.append(f"City: {parsed.city}")
    if parsed.new_fact:
        parts.append(parsed.new_fact)
    if parsed.french_level and not parts:
        parts.append(f"French level: {parsed.french_level}")
    return " · ".join(parts)


def _discard_bg_task(ctx: ToolExecutionContext, task: asyncio.Task[None]) -> None:
    ctx.pending_tasks.discard(task)
    if task.done() and not task.cancelled():
        try:
            task.exception()
        except Exception:
            pass
    ctx.persistence_cancel_reasons.pop(id(task), None)
    ctx.persistence_stragglers.discard(id(task))


def _track_bg_task(ctx: ToolExecutionContext, coro: Any) -> None:
    task = asyncio.create_task(coro)
    ctx.pending_tasks.add(task)
    task.add_done_callback(lambda done: _discard_bg_task(ctx, done))


async def execute_tool_call(
    tool_name: str,
    raw_args: dict[str, Any] | None,
    ctx: ToolExecutionContext,
    db: Database | None,
    *,
    defer_persistence: bool = False,
    persistence_parent_span: Any = None,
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
                    _track_bg_task(ctx, _persist_note_bg(parsed, ctx, db, parent_span=persistence_parent_span))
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
                    _track_bg_task(
                        ctx,
                        _persist_fact_bg(parsed, ctx.phone_number, ctx, db, parent_span=persistence_parent_span),
                    )
                else:
                    await memory.update_caller_fact(
                        db,
                        ctx.phone_number,
                        name=parsed.name,
                        city=parsed.city,
                        new_fact=parsed.new_fact,
                        french_level=parsed.french_level,
                    )
                    note_text = _format_fact_note(parsed)
                    if note_text:
                        await _emit_memory_note(db, ctx, note_text, kind="fact")
            return ToolResult(ok=True)

        if tool_name == "end_call":
            parsed = EndCallArgs.model_validate(args_dict)
            ctx.hangup_after_speech = True
            ctx.end_reason = parsed.reason
            return ToolResult(ok=True)

        if tool_name == "log_advice":
            parsed = LogAdviceArgs.model_validate(args_dict)
            thread_def = THREADS.get(parsed.thread)
            if thread_def is None or parsed.action not in thread_def.advice_actions:
                return ToolResult(
                    ok=False,
                    error=f"Action {parsed.action!r} is not valid for thread {parsed.thread!r}",
                )
            advice_key = (parsed.thread, parsed.action)
            if advice_key in ctx.logged_advice_keys:
                return ToolResult(ok=True)

            now_val = ctx.now_provider() if ctx.now_provider is not None else None
            if db is not None and ctx.phone_number is not None:
                if defer_persistence:
                    _track_bg_task(ctx, _persist_advice_bg(parsed, ctx, db, now_val, parent_span=persistence_parent_span))
                else:
                    row = await consequences.record_caller_advice(
                        db,
                        call_sid=ctx.call_sid,
                        phone_number=ctx.phone_number,
                        thread=parsed.thread,
                        action=parsed.action,
                        stance=parsed.stance,
                        quote=parsed.quote,
                        rapport_at_time=ctx.rapport,
                        stage=ctx.world_stage,
                        delay_seconds=ctx.consequence_delay_seconds,
                        now=now_val,
                    )
                    if row is not None:
                        await _emit_memory_note(db, ctx, parsed.quote, kind="advice")
            ctx.logged_advice_keys.add(advice_key)
            return ToolResult(ok=True)

        logger.warning("Model invoked unknown tool name: %s", tool_name)
        return ToolResult(ok=False, error=f"Unknown tool: {tool_name}")

    except (ValidationError, ValueError) as exc:
        logger.warning("Tool '%s' validation error: %s", tool_name, exc)
        return ToolResult(ok=False, error=str(exc))
    except Exception as exc:
        logger.warning("Tool '%s' execution failed: %s", tool_name, exc)
        return ToolResult(ok=False, error="Tool execution failed")
