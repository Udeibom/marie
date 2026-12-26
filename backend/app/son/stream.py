"""The Son: Twilio ConversationRelay `/ws/conversation` WebSocket loop (Spec 8.1, 8.3)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from google.genai import types
from twilio.request_validator import RequestValidator
from twilio.rest import Client as TwilioRestClient

from app.config import Settings, get_settings
from app.contracts import (
    CallStartedPayload,
    DailyPulse,
    ParisEnvironment,
    WorldEventPayload,
)
from app.db import Database
from app.father import memory
from app.father.agenda import choose_agenda
from app.father.consequences import get_due_caller_outcomes
from app.father.events import ScheduledCallEvent, can_deliver_call_event, pick_call_event
from app.father.opening import build_opening_hook
from app.father.relationship import RelationshipState, get_relationship, pick_callbacks
from app.father.pulse import (
    PARIS_TZ,
    _select_fallback_pulse,
    classify_time_of_day,
    get_or_create_daily_pulse,
    get_paris_environment,
    get_recent_daily_pulses,
    resolve_schedule_state,
)
from app.father.soul import build_system_prompt
from app.father.world import paris_date_for, presence_override
from app.father.tools import (
    PERSISTENCE_CANCEL_REASON_CANCELLED,
    PERSISTENCE_CANCEL_REASON_TIMEOUT,
    ToolExecutionContext,
    build_gemini_tools,
    execute_tool_call,
)
from app.main import mask_phone
from app.observability import (
    GEN_AI_CONVERSATION_ID,
    GEN_AI_OPERATION_NAME,
    OP_CALLER_TURN,
    OP_EXECUTE_TOOL,
    OP_INVOKE_AGENT,
    PERSISTENCE_FINALIZE_TIMEOUT_MARKER,
    TOOL_STATUS_ACCEPTED,
    TOOL_STATUS_CANCELLED,
    TOOL_STATUS_EXCEPTION,
    TOOL_STATUS_FAILED,
    TOOL_STATUS_TIMEOUT,
    conversation_id_from_call_sid,
    opaque_tool_call_id_from_provider_id,
    set_span_attribute,
    set_span_status,
    start_span,
)
from app.son.chat import build_managed_chat
from app.son.gateways import normalize_e164
from app.son.lifecycle import (
    release_active_call,
    transition_call_status,
)
from app.son.voice import clean_for_tts, verify_call_token

logger = logging.getLogger("app.son.stream")

router = APIRouter(tags=["conversation"])

MAX_HISTORY_TURNS = 24
MAX_OUTPUT_TOKENS_TURN = 220
CHUNK_CHAR_LIMIT = 120

FILLER_DELAY_SECONDS = 6.0
TURN_TIMEOUT_SECONDS = 15.0
SILENCE_NUDGE_1_SECONDS = 20.0
SILENCE_NUDGE_2_SECONDS = 35.0
SILENCE_GOODBYE_SECONDS = 55.0
RECONNECT_GRACE_SECONDS = 5.0
SPEECH_CHARS_PER_SECOND = 14.0
END_SPEECH_BUFFER_SECONDS = 1.0
WRAP_UP_LEAD_SECONDS = 90.0
PERSISTENCE_FINALIZE_CLEANUP_GRACE_SECONDS = 1.0

WRAP_UP_NOTE = (
    "The call is close to its 15-minute limit. Wrap up warmly over your next replies "
    "and say goodbye naturally."
)

FILLER_LINE = "Attends, une seconde..."
FALLBACK_LINES: tuple[str, ...] = (
    "Sorry, the line's terrible, say that again?",
    "Attends, ça a coupé une seconde, tu peux répéter?",
    "Pardon, I lost your voice for a moment, what did you say?",
)
CONSECUTIVE_FAILURE_GOODBYE = (
    "My connection's dying, call me back in a minute, bisous!"
)

_SENTENCE_BOUNDARY_RE = re.compile(r"(?:[.!?…]+[\"'\)\]]*(?:\s+|$)|\n+)")
_FRENCH_ACCENT_RE = re.compile(r"[àâäæçéèêëîïôœùûüÿ]", re.IGNORECASE)
_FRENCH_WORDS_RE = re.compile(
    r"\b(?:allô|bonjour|bonsoir|merci|oui|non|ça|c'est|je|tu|nous|vous|pour|avec|dans|très|alors|enfin|du coup)\b",
    re.IGNORECASE,
)

_CALL_SESSIONS: dict[str, "CallSession"] = {}
_SEMAPHORE_CAPACITY: int | None = None
_CONCURRENCY_SEMAPHORE: asyncio.Semaphore | None = None


def _get_concurrency_semaphore(limit: int) -> asyncio.Semaphore:
    global _SEMAPHORE_CAPACITY, _CONCURRENCY_SEMAPHORE
    if _CONCURRENCY_SEMAPHORE is None or _SEMAPHORE_CAPACITY != limit:
        _SEMAPHORE_CAPACITY = limit
        _CONCURRENCY_SEMAPHORE = asyncio.Semaphore(limit)
    return _CONCURRENCY_SEMAPHORE


def get_active_sessions() -> dict[str, "CallSession"]:
    """Return the active in-memory CallSession registry."""
    return _CALL_SESSIONS


def detect_reply_language(text: str) -> str:
    """Heuristically classify a reply as `fr-FR` or `en-US` for dual-language mode."""
    if not text:
        return "en-US"
    if _FRENCH_ACCENT_RE.search(text):
        return "fr-FR"
    french_hits = len(_FRENCH_WORDS_RE.findall(text))
    if french_hits >= 2:
        return "fr-FR"
    return "en-US"


class SentenceChunker:
    """Flush streamed LLM text on sentence boundaries or at 120-char word boundaries."""

    def __init__(self, max_chars: int = CHUNK_CHAR_LIMIT) -> None:
        self.max_chars = max_chars
        self._buf = ""

    def feed(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._buf += delta
        chunks: list[str] = []

        while self._buf:
            match = _SENTENCE_BOUNDARY_RE.search(self._buf)
            if match is not None:
                end = match.end()
                piece = self._buf[:end]
                self._buf = self._buf[end:]
                if piece:
                    chunks.append(piece)
                continue

            if len(self._buf) >= self.max_chars:
                window = self._buf[: self.max_chars + 1]
                split_at = window.rfind(" ")
                if split_at <= 0:
                    split_at = window.rfind("\t")
                if split_at <= 0:
                    # No whitespace before limit: check if there's whitespace just past limit
                    next_ws = self._buf.find(" ")
                    if next_ws == -1:
                        break
                    split_at = next_ws
                piece = self._buf[: split_at + 1]
                self._buf = self._buf[split_at + 1 :]
                if piece:
                    chunks.append(piece)
                continue

            break

        return chunks

    def flush_remainder(self) -> str:
        rem = self._buf
        self._buf = ""
        return rem


class _BufferedTwilioSender:
    """Buffer one cleaned chunk so `last: true` always rides on a real non-empty token."""

    def __init__(self, websocket: WebSocket, voice_mode: str) -> None:
        self.websocket = websocket
        self.voice_mode = voice_mode
        self._pending: str | None = None
        self.spoken_parts: list[str] = []
        # Called once, right after the first real (non-filler) text frame reaches Twilio.
        self.on_first_send: Callable[[], None] | None = None

    def _build_msg(self, token: str, *, is_last: bool) -> str:
        payload: dict[str, Any] = {
            "type": "text",
            "token": token,
            "last": is_last,
        }
        if self.voice_mode == "dual":
            payload["lang"] = detect_reply_language(token)
        else:
            payload["lang"] = "multi"
        return json.dumps(payload)

    async def _send(self, message: str, *, counts_for_latency: bool = True) -> None:
        await self.websocket.send_text(message)
        if counts_for_latency and self.on_first_send is not None:
            callback, self.on_first_send = self.on_first_send, None
            callback()

    async def send_chunk(self, raw_chunk: str) -> None:
        cleaned = clean_for_tts(raw_chunk, preserve_edges=True)
        if not cleaned or not cleaned.strip():
            return
        if self._pending is not None:
            await self._send(self._build_msg(self._pending, is_last=False))
            self.spoken_parts.append(self._pending)
        self._pending = cleaned

    async def send_immediate_standalone(
        self,
        raw_text: str,
        *,
        is_last: bool = True,
        counts_for_latency: bool = True,
    ) -> None:
        cleaned = clean_for_tts(raw_text, preserve_edges=False)
        if not cleaned:
            return
        await self._send(
            self._build_msg(cleaned, is_last=is_last),
            counts_for_latency=counts_for_latency,
        )
        self.spoken_parts.append(cleaned)

    async def finish(self) -> str:
        if self._pending is not None:
            await self._send(self._build_msg(self._pending, is_last=True))
            self.spoken_parts.append(self._pending)
            self._pending = None
        return "".join(self.spoken_parts).strip()


@dataclass
class TurnTiming:
    """Per-caller-turn monotonic timing context.

    Boundaries (measured, not inferred):
    - caller_prompt_received: completed prompt received by MARIE's WS handler.
    - agent_turn_started: MARIE began processing that turn.
    - first_model_token: first Gemini text delta arrived.
    - first_response_frame_sent: first response text frame was handed to Twilio WS send.
    - generation_completed: turn generation task finished (success/timeout/failure/cancel).

    Not measured: caller speech end -> Twilio STT completion, or Twilio audio playback.
    """

    turn_index: int
    caller_prompt_received: float
    agent_turn_started: float | None = None
    first_model_token: float | None = None
    first_response_frame_sent: float | None = None
    generation_completed: float | None = None

    def mark(self, name: str, at: float | None = None) -> None:
        ts = time.monotonic() if at is None else at
        if getattr(self, name) is None:
            setattr(self, name, ts)

    @staticmethod
    def _ms(start: float | None, end: float | None) -> int | None:
        if start is None or end is None:
            return None
        delta_ms = round((end - start) * 1000)
        return delta_ms if delta_ms >= 0 else None

    def as_span_attributes(self) -> dict[str, int]:
        attrs: dict[str, int] = {}
        mapping = {
            "marie.prompt_to_agent_start_ms": (self.caller_prompt_received, self.agent_turn_started),
            "marie.prompt_to_first_model_output_ms": (self.caller_prompt_received, self.first_model_token),
            "marie.first_model_output_to_first_response_frame_ms": (self.first_model_token, self.first_response_frame_sent),
            "marie.prompt_to_first_response_frame_ms": (self.caller_prompt_received, self.first_response_frame_sent),
            "marie.turn_generation_duration_ms": (self.agent_turn_started, self.generation_completed),
        }
        for key, (start, end) in mapping.items():
            value = self._ms(start, end)
            if value is not None:
                attrs[key] = value
        return attrs


@dataclass
class CallSession:
    """In-memory state for a single live ConversationRelay call."""

    call_sid: str
    phone: str | None
    direction: str
    browser_session_id: str | None = None
    verified_for_session: bool = False
    gemini_chat: Any = None
    history: list[dict[str, str]] = field(default_factory=list)
    transcript: list[dict[str, str]] = field(default_factory=list)
    state: str = "active"
    gen_task: asyncio.Task[None] | None = None
    hangup_after_speech: bool = False
    silence_task: asyncio.Task[None] | None = None
    max_duration_task: asyncio.Task[None] | None = None
    reconnect_task: asyncio.Task[None] | None = None
    event_task: asyncio.Task[None] | None = None
    started_at: float = field(default_factory=time.monotonic)
    spoken_so_far: str = ""
    ws_closed: bool = False
    consecutive_failures: int = 0
    gemini_failures: int = 0
    turns_count: int = 0
    caller_turns_count: int = 0
    last_caller_lang: str = "en"
    voice_mode: str = "multi"
    websocket: WebSocket | None = None
    tool_ctx: ToolExecutionContext | None = None
    acquired_semaphore: bool = False
    finalized: bool = False
    wrap_up_sent: bool = False
    # True when the chat rebuilds its system instruction per request (ManagedGeminiChat).
    notes_via_instruction: bool = False
    # Monotonic timestamps for the first turn: setup, context_ready, first_token, first_audio.
    timings: dict[str, float] = field(default_factory=dict)
    # Per-caller-turn timing contexts keyed by turn index (1-based).
    turn_timings: dict[int, TurnTiming] = field(default_factory=dict)
    callbacks_offered: bool = False
    due_outcome_ids: list[str] = field(default_factory=list)
    scheduled_event: ScheduledCallEvent | None = None
    pending_event_note: str | None = None
    pending_world_event_emit: tuple[str, str] | None = None
    event_delivered: bool = False

    def mark(self, name: str) -> None:
        """Record the first time a call-level latency milestone is reached."""
        self.timings.setdefault(name, time.monotonic())

    def latency_report(self) -> dict[str, int]:
        """Milliseconds between consecutive milestones, plus the total from setup."""
        order = ("setup", "context_ready", "first_token", "first_audio")
        report: dict[str, int] = {}
        previous: float | None = None
        for name in order:
            at = self.timings.get(name)
            if at is None:
                continue
            if previous is not None:
                report[f"{name}_ms"] = round((at - previous) * 1000)
            previous = at
        if "setup" in self.timings and "first_audio" in self.timings:
            report["first_audio_latency_ms"] = round(
                (self.timings["first_audio"] - self.timings["setup"]) * 1000
            )
        return report

    def append_history(self, role: str, text: str) -> None:
        self.history.append({"role": role, "text": text})
        if len(self.history) > MAX_HISTORY_TURNS:
            self.history = self.history[-MAX_HISTORY_TURNS:]

    def append_transcript(self, role: str, text: str) -> None:
        self.transcript.append({"role": role, "text": text})


def validate_ws_twilio_signature(
    settings: Settings,
    path: str,
    query_string: str,
    signature: str | None,
) -> bool:
    """Validate `X-Twilio-Signature` for `/ws/conversation` against the `wss://` URL."""
    if settings.is_development and settings.SKIP_TWILIO_SIGNATURE:
        return True
    token = settings.TWILIO_AUTH_TOKEN.strip()
    host = settings.PUBLIC_HOST.strip()
    if not token or not host or not signature:
        return False
    url = f"wss://{host}{path}"
    if query_string:
        url = f"{url}?{query_string}"
    validator = RequestValidator(token)
    return bool(validator.validate(url, {}, signature))


def _default_gemini_chat_factory(
    settings: Settings,
    system_prompt: str,
) -> Any:
    # The application owns the history (see son/chat.py), so interrupted turns are not lost.
    return build_managed_chat(
        api_key=settings.GEMINI_API_KEY,
        model=settings.GEMINI_MODEL,
        system_prompt=system_prompt,
        tools=build_gemini_tools(),
        max_output_tokens=MAX_OUTPUT_TOKENS_TURN,
        temperature=0.85,
    )


def _default_twilio_rest_ender(settings: Settings, call_sid: str) -> None:
    sid = settings.TWILIO_ACCOUNT_SID.strip()
    token = settings.TWILIO_AUTH_TOKEN.strip()
    if not sid or not token:
        return
    client = TwilioRestClient(sid, token)
    client.calls(call_sid).update(status="completed")


async def _run_with_timeout_fallback(coro: Any, timeout_s: float, fallback: Any, label: str) -> Any:
    try:
        return await asyncio.wait_for(coro, timeout=timeout_s)
    except Exception as exc:
        logger.warning("Setup loader '%s' fell back (%s)", label, exc)
        return fallback


def _fallback_paris_env() -> ParisEnvironment:
    now = datetime.now(PARIS_TZ)
    return ParisEnvironment(
        paris_date=now.date(),
        weekday=now.strftime("%A"),
        local_time=now.strftime("%H:%M"),
        time_of_day=classify_time_of_day(now),
        weather=None,
        temperature=None,
    )


async def _load_setup_context(
    db: Database | None,
    phone: str | None,
    settings: Settings,
    *,
    call_sid: str = "",
) -> tuple[
    ParisEnvironment,
    Any,
    DailyPulse,
    Any,
    list[Any],
    list[Any],
    list[DailyPulse],
    RelationshipState | None,
    list[dict[str, Any]],
]:
    now = datetime.now(PARIS_TZ)
    today_paris = paris_date_for(now)
    fallback_env = _fallback_paris_env()
    fallback_pulse = _select_fallback_pulse(today_paris)

    async def _none() -> None:
        return None

    async def _empty() -> list[Any]:
        return []

    env_task = _run_with_timeout_fallback(
        get_paris_environment(now),
        1.5,
        fallback_env,
        "environment",
    )
    pulse_task = _run_with_timeout_fallback(
        get_or_create_daily_pulse(today_paris, db, settings),
        2.5,
        fallback_pulse,
        "daily_pulse",
    )
    recent_pulses_task = _run_with_timeout_fallback(
        get_recent_daily_pulses(today_paris, db, limit=3) if db is not None else _empty(),
        2.0,
        [],
        "recent_pulses",
    )
    caller_task = _run_with_timeout_fallback(
        memory.get_caller_profile(db, phone) if (db is not None and phone) else _none(),
        2.0,
        None,
        "caller_profile",
    )
    relationship_task = _run_with_timeout_fallback(
        get_relationship(db, phone) if (db is not None and phone) else _none(),
        2.0,
        None,
        "relationship",
    )
    due_outcomes_task = _run_with_timeout_fallback(
        get_due_caller_outcomes(db, phone, current_call_sid=call_sid)
        if (db is not None and phone)
        else _empty(),
        2.0,
        [],
        "due_outcomes",
    )
    summaries_task = _run_with_timeout_fallback(
        memory.get_recent_summaries(db, phone, limit=3) if (db is not None and phone) else _empty(),
        2.0,
        [],
        "summaries",
    )
    notes_task = _run_with_timeout_fallback(
        memory.get_recent_notes(db, phone, limit=5) if (db is not None and phone) else _empty(),
        2.0,
        [],
        "notes",
    )

    env, pulse, recent_pulses, caller, relationship, due_outcomes, summaries, notes = (
        await asyncio.gather(
            env_task,
            pulse_task,
            recent_pulses_task,
            caller_task,
            relationship_task,
            due_outcomes_task,
            summaries_task,
            notes_task,
        )
    )
    schedule = resolve_schedule_state(now, override=presence_override(pulse.events))
    return (
        env,
        schedule,
        pulse,
        caller,
        summaries,
        notes,
        recent_pulses,
        relationship,
        due_outcomes,
    )


def _extract_chunk_text_and_calls(chunk: Any) -> tuple[str, list[Any]]:
    text = getattr(chunk, "text", None) or ""
    calls = list(getattr(chunk, "function_calls", None) or [])
    if not calls and hasattr(chunk, "candidates"):
        for cand in getattr(chunk, "candidates") or []:
            content = getattr(cand, "content", None)
            for part in getattr(content, "parts", None) or []:
                fc = getattr(part, "function_call", None)
                if fc is not None:
                    calls.append(fc)
    return str(text), calls


def _turn_notes(session: "CallSession", settings: Settings | None = None) -> str:
    """Extra system-instruction text for the next Gemini request."""
    notes: list[str] = []
    if session.wrap_up_sent:
        notes.append(WRAP_UP_NOTE)
    if session.pending_event_note and not session.event_delivered:
        max_s = float(settings.MAX_CALL_DURATION_SECONDS) if settings is not None else 900.0
        elapsed_s = max(0.0, time.monotonic() - session.started_at)
        if can_deliver_call_event(
            caller_turns_count=session.caller_turns_count,
            elapsed_seconds=elapsed_s,
            max_duration_seconds=max_s,
            wrap_up_sent=session.wrap_up_sent,
            already_delivered=session.event_delivered,
            final_guard_seconds=WRAP_UP_LEAD_SECONDS,
        ):
            notes.append(session.pending_event_note)
            session.event_delivered = True
            if session.scheduled_event is not None:
                session.pending_world_event_emit = (
                    session.scheduled_event.kind,
                    session.scheduled_event.headline or session.scheduled_event.instruction_note,
                )
        session.pending_event_note = None
    return "\n".join(notes)


def _record_chat_interruption(session: "CallSession", heard: str | None) -> None:
    """Tell Gemini's history what the caller actually heard (no-op for chats without the hook)."""
    record = getattr(session.gemini_chat, "record_interruption", None)
    if not callable(record):
        return
    try:
        record(heard)
    except Exception as exc:  # never let bookkeeping break a live call
        logger.warning("Could not record interruption (call_sid=%s): %s", session.call_sid, exc)


def _estimate_speech_seconds(text: str) -> float:
    if not text:
        return 0.0
    return max(0.0, len(text) / SPEECH_CHARS_PER_SECOND)


async def _end_call_cleanly(
    session: CallSession,
    settings: Settings,
    *,
    spoken_text: str,
    rest_ender: Callable[[Settings, str], None],
    speech_wait_scale: float = 1.0,
) -> None:
    wait_s = (_estimate_speech_seconds(spoken_text) + END_SPEECH_BUFFER_SECONDS) * speech_wait_scale
    if wait_s > 0:
        await asyncio.sleep(wait_s)
    if session.websocket is not None and not session.ws_closed:
        with suppress(Exception):
            await session.websocket.send_text(json.dumps({"type": "end"}))
    with suppress(Exception):
        await asyncio.to_thread(rest_ender, settings, session.call_sid)


def _retrieve_task_exception(task: asyncio.Task[None]) -> None:
    if task.done() and not task.cancelled():
        try:
            task.exception()
        except Exception:
            pass


async def _drain_persistence_after_cancel(
    ctx: ToolExecutionContext,
    tasks: list[asyncio.Task[None]],
    *,
    reason: str,
    grace_seconds: float,
) -> None:
    """Cancel persistence tasks and wait for a finite grace period.

    A coroutine can suppress its own cancellation and keep running after this
    returns. This function cannot force termination; it preserves attribution
    so a late successful database return is never reported as succeeded.
    """

    targets = [task for task in tasks if not task.done()]
    for task in targets:
        ctx.persistence_cancel_reasons[id(task)] = reason
        if reason == PERSISTENCE_CANCEL_REASON_TIMEOUT:
            task.cancel(PERSISTENCE_FINALIZE_TIMEOUT_MARKER)
        else:
            task.cancel()
    try:
        if targets:
            await asyncio.wait(set(targets), timeout=grace_seconds)
    except asyncio.CancelledError:
        for task in tasks:
            _retrieve_task_exception(task)
        raise
    for task in tasks:
        _retrieve_task_exception(task)
    for task in targets:
        if not task.done():
            ctx.persistence_stragglers.add(id(task))


async def _finalize_session(
    session: CallSession,
    db: Database | None,
    settings: Settings,
    semaphore: asyncio.Semaphore,
) -> None:
    if session.finalized:
        return
    session.finalized = True

    current_task = asyncio.current_task()
    for task in (
        session.gen_task,
        session.silence_task,
        session.max_duration_task,
        session.reconnect_task,
        session.event_task,
    ):
        if task is not None and not task.done() and task is not current_task:
            task.cancel()

    duration_s = round(max(0.0, time.monotonic() - session.started_at), 2)
    logger.info(
        "Call usage summary (call_sid=%s, duration_s=%s, turns=%s, gemini_failures=%s)",
        session.call_sid,
        duration_s,
        session.turns_count,
        session.gemini_failures,
    )

    transcript_snapshot = list(session.transcript)
    session.transcript.clear()

    if session.tool_ctx is not None and session.tool_ctx.pending_tasks:
        pending = list(session.tool_ctx.pending_tasks)
        try:
            await asyncio.wait(set(pending), timeout=3.0)
        except asyncio.CancelledError:
            await _drain_persistence_after_cancel(
                session.tool_ctx,
                pending,
                reason=PERSISTENCE_CANCEL_REASON_CANCELLED,
                grace_seconds=PERSISTENCE_FINALIZE_CLEANUP_GRACE_SECONDS,
            )
            raise
        for task in pending:
            _retrieve_task_exception(task)
        still_pending = [task for task in pending if not task.done()]
        if still_pending:
            await _drain_persistence_after_cancel(
                session.tool_ctx,
                still_pending,
                reason=PERSISTENCE_CANCEL_REASON_TIMEOUT,
                grace_seconds=PERSISTENCE_FINALIZE_CLEANUP_GRACE_SECONDS,
            )

    if db is not None:
        with suppress(Exception):
            finalize_kwargs: dict[str, Any] = {}
            if session.callbacks_offered:
                finalize_kwargs["callbacks_offered"] = True
            if session.due_outcome_ids:
                finalize_kwargs["delivered_outcome_ids"] = list(session.due_outcome_ids)
            await memory.finalize_call(
                db, session.call_sid, transcript_snapshot, **finalize_kwargs
            )
        with suppress(Exception):
            await transition_call_status(db, session.call_sid, "completed")

    _CALL_SESSIONS.pop(session.call_sid, None)
    release_active_call(session.call_sid)
    if session.acquired_semaphore:
        session.acquired_semaphore = False
        semaphore.release()


def _schedule_silence_timer(
    session: CallSession,
    db: Database | None,
    settings: Settings,
    semaphore: asyncio.Semaphore,
    rest_ender: Callable[[Settings, str], None],
    *,
    last_spoken_text: str,
    time_scale: float = 1.0,
) -> None:
    if session.silence_task is not None and not session.silence_task.done():
        session.silence_task.cancel()

    async def _silence_worker() -> None:
        try:
            tts_tail = _estimate_speech_seconds(last_spoken_text) * time_scale
            if tts_tail > 0:
                await asyncio.sleep(tts_tail)

            await asyncio.sleep(SILENCE_NUDGE_1_SECONDS * time_scale)
            if session.ws_closed or session.hangup_after_speech or session.websocket is None:
                return
            nudge1 = (
                "Allô? Tu es toujours là?"
                if session.last_caller_lang.startswith("fr")
                else "Hey, are you still there?"
            )
            sender = _BufferedTwilioSender(session.websocket, session.voice_mode)
            await sender.send_immediate_standalone(nudge1, is_last=True)

            await asyncio.sleep((SILENCE_NUDGE_2_SECONDS - SILENCE_NUDGE_1_SECONDS) * time_scale)
            if session.ws_closed or session.hangup_after_speech or session.websocket is None:
                return
            nudge2 = (
                "Allô? Je t'entends plus, tu m'entends?"
                if session.last_caller_lang.startswith("fr")
                else "I lost you for a second, can you still hear me?"
            )
            await sender.send_immediate_standalone(nudge2, is_last=True)

            await asyncio.sleep((SILENCE_GOODBYE_SECONDS - SILENCE_NUDGE_2_SECONDS) * time_scale)
            if session.ws_closed or session.hangup_after_speech or session.websocket is None:
                return
            bye = (
                "Bon, je crois que la ligne a coupé. Rappelle-moi quand tu veux, bisous!"
                if session.last_caller_lang.startswith("fr")
                else "Looks like the line dropped. Call me back anytime, bisous!"
            )
            await sender.send_immediate_standalone(bye, is_last=True)
            session.hangup_after_speech = True
            await _end_call_cleanly(
                session,
                settings,
                spoken_text=bye,
                rest_ender=rest_ender,
                speech_wait_scale=time_scale,
            )
            await _finalize_session(session, db, settings, semaphore)
        except asyncio.CancelledError:
            return

    session.silence_task = asyncio.create_task(_silence_worker())


def _schedule_max_duration_timer(
    session: CallSession,
    db: Database | None,
    settings: Settings,
    semaphore: asyncio.Semaphore,
    rest_ender: Callable[[Settings, str], None],
    *,
    time_scale: float = 1.0,
) -> None:
    if session.max_duration_task is not None and not session.max_duration_task.done():
        session.max_duration_task.cancel()

    async def _max_duration_worker() -> None:
        try:
            max_s = float(settings.MAX_CALL_DURATION_SECONDS)
            wrap_wait = max(0.0, max_s - WRAP_UP_LEAD_SECONDS) * time_scale
            if wrap_wait > 0:
                await asyncio.sleep(wrap_wait)
                # The next Gemini request carries WRAP_UP_NOTE (see `_turn_notes`).
                session.wrap_up_sent = True

            remaining = min(max_s, WRAP_UP_LEAD_SECONDS) * time_scale
            if remaining > 0:
                await asyncio.sleep(remaining)

            if session.ws_closed or session.finalized or session.websocket is None:
                return
            bye = "I really have to run now, it was lovely talking with you. À bientôt!"
            sender = _BufferedTwilioSender(session.websocket, session.voice_mode)
            await sender.send_immediate_standalone(bye, is_last=True)
            session.hangup_after_speech = True
            await _end_call_cleanly(
                session,
                settings,
                spoken_text=bye,
                rest_ender=rest_ender,
                speech_wait_scale=time_scale,
            )
            await _finalize_session(session, db, settings, semaphore)
        except asyncio.CancelledError:
            return

    session.max_duration_task = asyncio.create_task(_max_duration_worker())


def _schedule_call_event_timer(
    session: CallSession,
    settings: Settings,
    *,
    time_scale: float = 1.0,
) -> None:
    if session.event_task is not None and not session.event_task.done():
        session.event_task.cancel()
    if session.scheduled_event is None or session.event_delivered:
        return

    event = session.scheduled_event

    async def _event_worker() -> None:
        try:
            await asyncio.sleep(event.delay_seconds * time_scale)
            while not session.ws_closed and not session.finalized and not session.hangup_after_speech:
                if session.event_delivered or session.pending_event_note is not None:
                    return
                elapsed_s = max(0.0, time.monotonic() - session.started_at)
                cutoff = max(
                    0.0,
                    (float(settings.MAX_CALL_DURATION_SECONDS) - WRAP_UP_LEAD_SECONDS) * time_scale,
                )
                if session.wrap_up_sent or elapsed_s >= cutoff:
                    return
                # Never arm during an interrupted or in-flight generation turn, and wait for >=2 caller turns.
                gen_busy = session.gen_task is not None and not session.gen_task.done()
                if session.caller_turns_count >= 2 and not gen_busy:
                    session.pending_event_note = event.instruction_note
                    return
                await asyncio.sleep(max(0.01, min(0.5 * time_scale, 0.25)))
        except asyncio.CancelledError:
            return

    session.event_task = asyncio.create_task(_event_worker())


async def _stream_gemini_message(
    session: CallSession,
    message: Any,
    sender: _BufferedTwilioSender,
    chunker: SentenceChunker,
    db: Database | None,
    *,
    turn_state: dict[str, Any] | None = None,
    turn_timing: TurnTiming | None = None,
    tool_call_id_secret: str = "",
    conversation_id: str | None = None,
) -> None:
    pending_input: Any = message
    retried_503 = False
    while True:
        function_calls: list[Any] = []
        try:
            raw_stream = session.gemini_chat.send_message_stream(pending_input)
            stream = await raw_stream if inspect.isawaitable(raw_stream) else raw_stream
            async for chunk in stream:
                delta_text, calls = _extract_chunk_text_and_calls(chunk)
                if delta_text:
                    session.mark("first_token")
                    if turn_timing is not None:
                        turn_timing.mark("first_model_token")
                    for ready in chunker.feed(delta_text):
                        await sender.send_chunk(ready)
                        session.spoken_so_far = "".join(sender.spoken_parts)
                if calls:
                    function_calls.extend(calls)
        except Exception as exc:
            if (
                not retried_503
                and not sender.spoken_parts
                and ("503" in str(exc) or "UNAVAILABLE" in str(exc).upper())
            ):
                retried_503 = True
                # Discard unsent buffered text so the retry does not concatenate partial output.
                sender._pending = None
                chunker.flush_remainder()
                undo = getattr(session.gemini_chat, "undo_pending_input", None)
                if callable(undo):
                    undo()
                await asyncio.sleep(0.25)
                continue
            raise

        if not function_calls:
            break
        if turn_state is not None:
            turn_state["had_tool_call"] = True

        response_parts: list[types.Part] = []
        for fc in function_calls:
            fc_name = str(getattr(fc, "name", "") or "")
            fc_args = dict(getattr(fc, "args", None) or {})
            fc_id = getattr(fc, "id", None)
            if session.tool_ctx is None:
                session.tool_ctx = ToolExecutionContext(
                    call_sid=session.call_sid,
                    phone_number=session.phone,
                    browser_session_id=(
                        session.browser_session_id if session.verified_for_session else None
                    ),
                )
            tool_call_id = opaque_tool_call_id_from_provider_id(
                provider_call_id=fc_id,
                secret=tool_call_id_secret,
            )
            tool_attrs: dict[str, Any] = {
                GEN_AI_OPERATION_NAME: "execute_tool",
                "gen_ai.tool.name": fc_name,
                "gen_ai.tool.type": "function",
                "marie.span.kind": "tool",
            }
            if tool_call_id is not None:
                tool_attrs["gen_ai.tool.call.id"] = tool_call_id
            if conversation_id is not None:
                tool_attrs[GEN_AI_CONVERSATION_ID] = conversation_id
            with start_span(
                "gen_ai.execute_tool",
                op=OP_EXECUTE_TOOL,
                attributes=tool_attrs,
            ) as tool_span:
                try:
                    tool_result = await execute_tool_call(
                        fc_name,
                        fc_args,
                        session.tool_ctx,
                        db,
                        defer_persistence=True,
                        persistence_parent_span=tool_span,
                    )
                except asyncio.CancelledError:
                    if turn_state is not None and turn_state.get("cancel_reason") == "timeout":
                        set_span_attribute(tool_span, "marie.tool.status", TOOL_STATUS_TIMEOUT)
                        set_span_status(tool_span, ok=False)
                    else:
                        set_span_attribute(tool_span, "marie.tool.status", TOOL_STATUS_CANCELLED)
                        set_span_status(tool_span, ok=True)
                    raise
                except Exception:
                    set_span_attribute(tool_span, "marie.tool.status", TOOL_STATUS_EXCEPTION)
                    set_span_status(tool_span, ok=False)
                    raise
                if bool(getattr(tool_result, "ok", False)):
                    set_span_attribute(tool_span, "marie.tool.status", TOOL_STATUS_ACCEPTED)
                    set_span_status(tool_span, ok=True)
                else:
                    set_span_attribute(tool_span, "marie.tool.status", TOOL_STATUS_FAILED)
                    set_span_status(tool_span, ok=False)
            if session.tool_ctx.hangup_after_speech:
                session.hangup_after_speech = True
            response_parts.append(
                types.Part.from_function_response(
                    name=fc_name,
                    response=tool_result.model_dump(),
                    id=fc_id,
                )
            )
        pending_input = response_parts
        if session.gemini_chat is not None and hasattr(session.gemini_chat, "request_kind_provider"):
            session.gemini_chat.request_kind_provider = lambda: "tool_result"


async def _run_turn_generation(
    session: CallSession,
    prompt_text: str,
    db: Database | None,
    settings: Settings,
    semaphore: asyncio.Semaphore,
    rest_ender: Callable[[Settings, str], None],
    *,
    filler_delay: float = FILLER_DELAY_SECONDS,
    turn_timeout: float = TURN_TIMEOUT_SECONDS,
    time_scale: float = 1.0,
    turn_timing: TurnTiming | None = None,
    turn_index: int | None = None,
) -> None:
    if session.websocket is None or session.ws_closed:
        return

    if turn_timing is not None:
        turn_timing.mark("agent_turn_started")

    turn_outcome = "completed"
    agent_turn_index = turn_index if turn_index is not None else (session.turns_count + 1)
    turn_attrs: dict[str, Any] = {
        "gen_ai.operation.name": "invoke_agent",
        "marie.span.kind": "agent",
        "marie.turn.index": agent_turn_index,
    }
    conversation_id: str | None = None
    call_sid = session.call_sid
    secret = settings.APP_SECRET_KEY
    if call_sid and secret.strip():
        try:
            conversation_id = conversation_id_from_call_sid(
                call_sid=call_sid,
                secret=secret,
            )
        except Exception:
            conversation_id = None
    if conversation_id is not None:
        turn_attrs[GEN_AI_CONVERSATION_ID] = conversation_id

    caller_turn_attrs: dict[str, Any] = {
        "marie.span.kind": "turn",
        "marie.turn.index": agent_turn_index,
    }
    if conversation_id is not None:
        caller_turn_attrs[GEN_AI_CONVERSATION_ID] = conversation_id

    caller_turn_span_cm = (
        start_span("marie.caller_turn", op=OP_CALLER_TURN, attributes=caller_turn_attrs)
        if turn_timing is not None
        else nullcontext()
    )

    with caller_turn_span_cm as caller_turn_span:
        with start_span("invoke_agent marie", op=OP_INVOKE_AGENT, attributes=turn_attrs) as turn_span:
            # Provide safe request-kind context for model spans created during this turn.
            request_kind = "continuation" if session.history else "initial"
            turn_state: dict[str, Any] = {"had_tool_call": False, "cancel_reason": None}
            if session.gemini_chat is not None and hasattr(session.gemini_chat, "request_kind_provider"):
                session.gemini_chat.request_kind_provider = lambda rk=request_kind: rk
            if session.gemini_chat is not None and hasattr(session.gemini_chat, "cancel_reason_provider"):
                session.gemini_chat.cancel_reason_provider = lambda: turn_state.get("cancel_reason")
            chat = session.gemini_chat
            prev_span_attrs_provider = None
            our_span_attrs_provider = None
            if chat is not None and hasattr(chat, "span_attributes_provider"):
                prev_span_attrs_provider = chat.span_attributes_provider
                if conversation_id is not None:
                    our_span_attrs_provider = lambda cid=conversation_id: {
                        GEN_AI_CONVERSATION_ID: cid
                    }
                else:
                    our_span_attrs_provider = lambda: None
                chat.span_attributes_provider = our_span_attrs_provider

            sender = _BufferedTwilioSender(session.websocket, session.voice_mode)

            def _on_first_send() -> None:
                # Call-level marker remains for existing latency logs (first spoken turn only).
                session.mark("first_audio")
                if turn_timing is not None:
                    turn_timing.mark("first_response_frame_sent")

            sender.on_first_send = _on_first_send
            chunker = SentenceChunker()
            session.spoken_so_far = ""
            filler_sent = False

            async def _filler_watcher() -> None:
                nonlocal filler_sent
                try:
                    await asyncio.sleep(filler_delay * time_scale)
                    if not sender.spoken_parts and sender._pending is None and not session.ws_closed:
                        filler_sent = True
                        await sender.send_immediate_standalone(
                            FILLER_LINE, is_last=False, counts_for_latency=False
                        )
                except asyncio.CancelledError:
                    return

            filler_task = asyncio.create_task(_filler_watcher())
            try:
                effective_input = prompt_text
                if session.wrap_up_sent and not session.notes_via_instruction:
                    # Chats without a system-instruction hook (test doubles) still get the note inline.
                    effective_input = f"{prompt_text}\n\n[Internal note: {WRAP_UP_NOTE}]"
                gen_task = asyncio.create_task(
                    _stream_gemini_message(
                        session,
                        effective_input,
                        sender,
                        chunker,
                        db,
                        turn_state=turn_state,
                        turn_timing=turn_timing,
                        tool_call_id_secret=settings.APP_SECRET_KEY,
                        conversation_id=conversation_id,
                    )
                )
                try:
                    await asyncio.wait_for(asyncio.shield(gen_task), timeout=turn_timeout * time_scale)
                except asyncio.TimeoutError:
                    # Mark timeout before cancelling the inner task so model span
                    # can distinguish timeout from normal caller interruption.
                    turn_state["cancel_reason"] = "timeout"
                    gen_task.cancel()
                    try:
                        await gen_task
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        # Preserve the original timeout classification; cleanup error is
                        # secondary and must not replace the timeout.
                        logger.warning("Gemini task raised during timeout cleanup", exc_info=True)
                    raise
                except asyncio.CancelledError:
                    # External interruption/cancellation: cancel inner task and propagate.
                    turn_state["cancel_reason"] = "interrupted"
                    if not gen_task.done():
                        gen_task.cancel()
                    try:
                        await gen_task
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        # Preserve the original external cancellation.
                        logger.warning("Gemini task raised during cancellation cleanup", exc_info=True)
                    raise
                if (
                    session.pending_world_event_emit is not None
                    and db is not None
                    and session.browser_session_id
                    and session.verified_for_session
                ):
                    ev_thread, ev_headline = session.pending_world_event_emit
                    session.pending_world_event_emit = None
                    with suppress(Exception):
                        await db.insert_one(
                            "browser_events",
                            {
                                "session_id": session.browser_session_id,
                                "type": "world_event",
                                "payload": WorldEventPayload(
                                    call_id=session.call_sid,
                                    thread=ev_thread,
                                    headline=ev_headline,
                                ).model_dump(mode="json"),
                            },
                        )
                else:
                    session.pending_world_event_emit = None
                rem = chunker.flush_remainder()
                if rem:
                    await sender.send_chunk(rem)
                spoken_text = await sender.finish()
                if not spoken_text and not filler_sent:
                    raise RuntimeError("Empty response from Gemini")
                if turn_timing is not None:
                    turn_timing.mark("generation_completed")

                session.consecutive_failures = 0
                session.turns_count += 1
                if session.turns_count == 1:
                    logger.info(
                        "First turn latency (call_sid=%s, %s)",
                        session.call_sid,
                        ", ".join(f"{k}={v}" for k, v in session.latency_report().items()),
                    )
                session.append_history("assistant", spoken_text)
                session.append_transcript("marie", spoken_text)
                logger.info(
                    "Marie spoke turn (call_sid=%s, turn=%s, chars=%s)",
                    session.call_sid,
                    session.turns_count,
                    len(spoken_text),
                )

                had_tool_call = bool(turn_state.get("had_tool_call"))
                if session.hangup_after_speech:
                    await _end_call_cleanly(
                        session,
                        settings,
                        spoken_text=spoken_text,
                        rest_ender=rest_ender,
                        speech_wait_scale=time_scale,
                    )
                    await _finalize_session(session, db, settings, semaphore)
                    set_span_attribute(turn_span, "marie.turn.has_text", bool(spoken_text.strip()))
                    set_span_attribute(turn_span, "marie.turn.has_tool_call", had_tool_call)
                    set_span_attribute(turn_span, "marie.turn.outcome", turn_outcome)
                    set_span_status(turn_span, ok=True)
                    return

                _schedule_silence_timer(
                    session,
                    db,
                    settings,
                    semaphore,
                    rest_ender,
                    last_spoken_text=spoken_text,
                    time_scale=time_scale,
                )
                set_span_attribute(turn_span, "marie.turn.has_text", bool(spoken_text.strip()))
                set_span_attribute(turn_span, "marie.turn.has_tool_call", had_tool_call)
                set_span_attribute(turn_span, "marie.turn.outcome", turn_outcome)
                set_span_status(turn_span, ok=True)
            except asyncio.CancelledError:
                turn_outcome = "interrupted"
                set_span_attribute(turn_span, "marie.turn.has_tool_call", bool(turn_state.get("had_tool_call")))
                set_span_attribute(turn_span, "marie.turn.outcome", turn_outcome)
                set_span_status(turn_span, ok=True)
                raise
            except Exception as exc:
                if isinstance(exc, asyncio.TimeoutError):
                    turn_outcome = "timeout"
                else:
                    turn_outcome = "failed"
                set_span_attribute(turn_span, "marie.turn.has_tool_call", bool(turn_state.get("had_tool_call")))
                set_span_attribute(turn_span, "marie.turn.outcome", turn_outcome)
                set_span_status(turn_span, ok=False)
                logger.warning(
                    "Gemini turn generation failed (call_sid=%s): %s",
                    session.call_sid,
                    exc,
                )
                session.consecutive_failures += 1
                session.gemini_failures += 1

                # Fallback/goodbye are not Gemini-generated response text.
                # Keep call-level first_audio semantics, but do not mark per-turn
                # first_response_frame_sent unless real Gemini text was sent.
                if sender.on_first_send is not None:
                    sender.on_first_send = lambda: session.mark("first_audio")

                if session.consecutive_failures >= 3:
                    if turn_timing is not None:
                        turn_timing.mark("generation_completed")
                    await sender.send_immediate_standalone(CONSECUTIVE_FAILURE_GOODBYE, is_last=True)
                    session.hangup_after_speech = True
                    await _end_call_cleanly(
                        session,
                        settings,
                        spoken_text=CONSECUTIVE_FAILURE_GOODBYE,
                        rest_ender=rest_ender,
                        speech_wait_scale=time_scale,
                    )
                    await _finalize_session(session, db, settings, semaphore)
                    return

                fallback_line = FALLBACK_LINES[(session.consecutive_failures - 1) % len(FALLBACK_LINES)]
                await sender.send_immediate_standalone(fallback_line, is_last=True)
                _schedule_silence_timer(
                    session,
                    db,
                    settings,
                    semaphore,
                    rest_ender,
                    last_spoken_text=fallback_line,
                    time_scale=time_scale,
                )
            finally:
                filler_task.cancel()
                with suppress(asyncio.CancelledError):
                    await filler_task
                if turn_timing is not None:
                    turn_timing.mark("generation_completed")
                    for key, value in turn_timing.as_span_attributes().items():
                        set_span_attribute(caller_turn_span, key, value)
                    set_span_attribute(caller_turn_span, "marie.turn.outcome", turn_outcome)
                    set_span_status(caller_turn_span, ok=turn_outcome in {"completed", "interrupted"})
                if (
                    chat is not None
                    and our_span_attrs_provider is not None
                    and getattr(chat, "span_attributes_provider", None) is our_span_attrs_provider
                ):
                    chat.span_attributes_provider = prev_span_attrs_provider


async def handle_conversation_socket(
    websocket: WebSocket,
    settings: Settings,
    db: Database | None,
    *,
    chat_factory: Callable[[Settings, str], Any] = _default_gemini_chat_factory,
    rest_ender: Callable[[Settings, str], None] = _default_twilio_rest_ender,
    filler_delay: float = FILLER_DELAY_SECONDS,
    turn_timeout: float = TURN_TIMEOUT_SECONDS,
    reconnect_grace: float = RECONNECT_GRACE_SECONDS,
    time_scale: float = 1.0,
) -> None:
    """Handle one Twilio ConversationRelay WebSocket connection lifecycle."""
    signature = websocket.headers.get("x-twilio-signature")
    query_bytes = websocket.scope.get("query_string", b"")
    query_string = query_bytes.decode("utf-8") if isinstance(query_bytes, bytes) else ""
    if not validate_ws_twilio_signature(
        settings, "/ws/conversation", query_string, signature
    ):
        logger.warning("Rejected /ws/conversation handshake: invalid X-Twilio-Signature")
        await websocket.close(code=1008)
        return

    await websocket.accept()
    semaphore = _get_concurrency_semaphore(settings.MAX_CONCURRENT_CALLS)
    session: CallSession | None = None
    # True only between acquiring a concurrency permit and handing it to a CallSession.
    permit_held = False

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            msg_type = msg.get("type")

            if msg_type == "setup":
                setup_started = time.monotonic()
                call_sid = str(msg.get("callSid") or "").strip()
                custom = dict(msg.get("customParameters") or {})
                call_token = str(custom.get("callToken") or "")
                direction = str(custom.get("direction") or msg.get("direction") or "inbound")
                conn_type = str(msg.get("connectionType") or "initial")

                if not call_sid or not verify_call_token(call_token, call_sid, settings):
                    logger.warning("Rejected setup due to invalid callToken (call_sid=%s)", call_sid)
                    await websocket.close(code=1008)
                    return

                if conn_type == "reconnect" and call_sid in _CALL_SESSIONS:
                    session = _CALL_SESSIONS[call_sid]
                    if session.reconnect_task is not None and not session.reconnect_task.done():
                        session.reconnect_task.cancel()
                    session.ws_closed = False
                    session.websocket = websocket
                    sender = _BufferedTwilioSender(websocket, session.voice_mode)
                    resume_line = "Allô? Sorry, the line cut for a second. Where were we?"
                    await sender.send_immediate_standalone(resume_line, is_last=True)
                    _schedule_silence_timer(
                        session,
                        db,
                        settings,
                        semaphore,
                        rest_ender,
                        last_spoken_text=resume_line,
                        time_scale=time_scale,
                    )
                    continue

                if semaphore.locked():
                    logger.warning("Max concurrent calls reached on WebSocket setup")
                    await websocket.close(code=1013)
                    return

                await semaphore.acquire()
                acquired = True
                permit_held = True

                raw_phone = msg.get("to") if direction == "outbound" else msg.get("from")
                phone = normalize_e164(str(raw_phone or ""))
                session_row = (
                    await memory.get_call_session(db, call_sid)
                    if db is not None
                    else None
                )
                if phone is None and session_row is not None:
                    phone = normalize_e164(str(session_row.get("phone_number") or ""))

                browser_session_id = (
                    str(session_row["browser_session_id"])
                    if session_row and session_row.get("browser_session_id")
                    else None
                )
                verified_for_session = bool(
                    session_row and session_row.get("verified_for_session")
                )

                if db is not None and phone is not None and session_row is None:
                    session_row = await memory.create_call_session(
                        db,
                        call_sid,
                        phone,
                        "outbound" if direction == "outbound" else "inbound",
                    )

                logger.info(
                    "ConversationRelay setup (call_sid=%s, dir=%s, caller=%s)",
                    call_sid,
                    direction,
                    mask_phone(phone or "anonymous"),
                )

                (
                    env,
                    schedule,
                    pulse,
                    caller,
                    summaries,
                    notes,
                    recent_pulses,
                    relationship,
                    due_outcomes,
                ) = await _load_setup_context(db, phone, settings, call_sid=call_sid)
                agenda = choose_agenda(schedule, pulse.events, relationship)
                callbacks_offered = bool(
                    relationship is not None and pick_callbacks(relationship)
                )
                due_outcome_ids = [
                    str(item["id"]) for item in due_outcomes if item.get("id")
                ]
                lighting_stage = ""
                for ev in pulse.events:
                    if ev.get("thread") == "lighting":
                        lighting_stage = str(ev.get("stage") or "")
                        break
                opening_hook = build_opening_hook(
                    env,
                    schedule,
                    pulse,
                    caller=caller,
                    summaries=summaries,
                    due_outcomes=due_outcomes,
                )
                system_prompt = build_system_prompt(
                    env,
                    schedule,
                    pulse,
                    caller,
                    summaries,
                    notes,
                    recent_pulses=recent_pulses,
                    agenda=agenda,
                    relationship=relationship,
                    due_outcomes=due_outcomes,
                    opening_hook=opening_hook,
                )
                context_ready_at = time.monotonic()

                chat = None
                try:
                    chat = chat_factory(settings, system_prompt)
                except Exception as exc:
                    logger.warning("Gemini chat initialization failed on setup: %s", exc)

                scheduled_event = pick_call_event(schedule, pulse.events, relationship, call_sid)
                session = CallSession(
                    call_sid=call_sid,
                    phone=phone,
                    direction=direction,
                    browser_session_id=browser_session_id,
                    verified_for_session=verified_for_session,
                    gemini_chat=chat,
                    voice_mode=settings.VOICE_MODE,
                    websocket=websocket,
                    acquired_semaphore=acquired,
                    callbacks_offered=callbacks_offered,
                    due_outcome_ids=due_outcome_ids,
                    scheduled_event=scheduled_event,
                    tool_ctx=ToolExecutionContext(
                        call_sid=call_sid,
                        phone_number=phone,
                        browser_session_id=(
                            browser_session_id if verified_for_session else None
                        ),
                        rapport=relationship.rapport if relationship is not None else 0,
                        world_stage=lighting_stage,
                        consequence_delay_seconds=settings.CONSEQUENCE_DELAY_SECONDS,
                    ),
                )
                _CALL_SESSIONS[call_sid] = session
                permit_held = False  # the session now owns the permit
                if chat is not None and hasattr(chat, "turn_notes_provider"):
                    chat.turn_notes_provider = lambda s=session, st=settings: _turn_notes(s, st)
                    session.notes_via_instruction = True
                session.timings["setup"] = setup_started
                session.timings["context_ready"] = context_ready_at

                if db is not None:
                    await transition_call_status(db, call_sid, "active")
                    if phone is not None:
                        with suppress(Exception):
                            await memory.touch_last_called(db, phone)
                    if browser_session_id and verified_for_session:
                        with suppress(Exception):
                            await db.insert_one(
                                "browser_events",
                                {
                                    "session_id": browser_session_id,
                                    "type": "call_started",
                                    "payload": CallStartedPayload(call_id=call_sid).model_dump(
                                        mode="json"
                                    ),
                                },
                            )
                        for ev in pulse.events:
                            ev_thread = str(ev.get("thread") or "")
                            ev_headline = str(ev.get("headline") or "").strip()
                            if ev_thread in {"lighting", "ines", "lucas"} and ev_headline:
                                with suppress(Exception):
                                    await db.insert_one(
                                        "browser_events",
                                        {
                                            "session_id": browser_session_id,
                                            "type": "world_event",
                                            "payload": WorldEventPayload(
                                                call_id=call_sid,
                                                thread=ev_thread,
                                                headline=ev_headline,
                                            ).model_dump(mode="json"),
                                        },
                                    )

                _schedule_max_duration_timer(
                    session,
                    db,
                    settings,
                    semaphore,
                    rest_ender,
                    time_scale=time_scale,
                )
                _schedule_call_event_timer(
                    session,
                    settings,
                    time_scale=time_scale,
                )

                opening_instruction = (
                    "The call just connected. Deliver your opening line naturally according to your prompt."
                    if conn_type != "reconnect"
                    else "The call reconnected briefly. Re-greet warmly and continue."
                )
                session.gen_task = asyncio.create_task(
                    _run_turn_generation(
                        session,
                        opening_instruction,
                        db,
                        settings,
                        semaphore,
                        rest_ender,
                        filler_delay=filler_delay,
                        turn_timeout=turn_timeout,
                        time_scale=time_scale,
                    )
                )

            elif msg_type == "prompt":
                if session is None or session.hangup_after_speech:
                    continue
                if not msg.get("last"):
                    continue
                voice_prompt = str(msg.get("voicePrompt") or "").strip()
                if not voice_prompt:
                    continue

                prompt_received_at = time.monotonic()
                lang = str(msg.get("lang") or "").strip()
                if lang:
                    session.last_caller_lang = lang
                logger.info(
                    "Caller prompt received (call_sid=%s, lang=%s, chars=%s)",
                    session.call_sid,
                    lang or "unknown",
                    len(voice_prompt),
                )

                if session.silence_task is not None and not session.silence_task.done():
                    session.silence_task.cancel()

                if session.gen_task is not None and not session.gen_task.done():
                    session.gen_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await session.gen_task
                    # The caller spoke over a reply that was still being generated.
                    _record_chat_interruption(session, session.spoken_so_far)

                session.caller_turns_count += 1
                turn_timing = TurnTiming(
                    turn_index=session.caller_turns_count,
                    caller_prompt_received=prompt_received_at,
                )
                session.turn_timings[session.caller_turns_count] = turn_timing
                session.append_history("caller", voice_prompt)
                session.append_transcript("caller", voice_prompt)

                session.gen_task = asyncio.create_task(
                    _run_turn_generation(
                        session,
                        voice_prompt,
                        db,
                        settings,
                        semaphore,
                        rest_ender,
                        filler_delay=filler_delay,
                        turn_timeout=turn_timeout,
                        time_scale=time_scale,
                        turn_timing=turn_timing,
                        turn_index=session.caller_turns_count,
                    )
                )

            elif msg_type == "interrupt":
                if session is None or session.hangup_after_speech:
                    continue
                logger.info("Caller interrupted turn (call_sid=%s)", session.call_sid)
                if session.gen_task is not None and not session.gen_task.done():
                    session.gen_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await session.gen_task

                # Twilio reports exactly what was played. An empty value means nothing was heard,
                # so only fall back to what we sent when the field is absent altogether.
                if "utteranceUntilInterrupt" in msg:
                    heard = str(msg.get("utteranceUntilInterrupt") or "").strip()
                else:
                    heard = (session.spoken_so_far or "").strip()
                _record_chat_interruption(session, heard)
                if heard:
                    marker_text = f"{heard} [interrupted]"
                    session.append_history("assistant", marker_text)
                    session.append_transcript("marie", marker_text)
                session.spoken_so_far = ""
                _schedule_silence_timer(
                    session,
                    db,
                    settings,
                    semaphore,
                    rest_ender,
                    last_spoken_text="",
                    time_scale=time_scale,
                )

            elif msg_type == "error":
                desc = str(msg.get("description") or "")
                logger.warning("ConversationRelay error event: %s", desc)

    except WebSocketDisconnect:
        if session is not None and not session.finalized:
            session.ws_closed = True
            for task in (session.gen_task, session.silence_task):
                if task is not None and not task.done():
                    task.cancel()

            async def _wait_reconnect_then_finalize() -> None:
                try:
                    await asyncio.sleep(reconnect_grace * time_scale)
                    if session.ws_closed and not session.finalized:
                        await _finalize_session(session, db, settings, semaphore)
                except asyncio.CancelledError:
                    return

            session.reconnect_task = asyncio.create_task(_wait_reconnect_then_finalize())
    except Exception:
        # Anything other than a normal disconnect (database error during setup, malformed
        # frame, bug) must not leave a concurrency permit or a live session behind.
        logger.exception(
            "ConversationRelay socket crashed (call_sid=%s)",
            session.call_sid if session is not None else "unknown",
        )
        if session is not None and not session.finalized:
            session.ws_closed = True
            with suppress(Exception):
                await _finalize_session(session, db, settings, semaphore)
        elif session is None and permit_held:
            permit_held = False
            semaphore.release()
        raise


@router.websocket("/ws/conversation")
async def conversation_websocket(websocket: WebSocket) -> None:
    """Production ConversationRelay WebSocket endpoint."""
    settings = getattr(websocket.app.state, "settings", None)
    resolved_settings = settings if isinstance(settings, Settings) else get_settings()
    db = getattr(websocket.app.state, "db", None)
    await handle_conversation_socket(websocket, resolved_settings, db)
