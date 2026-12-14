"""The Son: Twilio ConversationRelay `/ws/conversation` WebSocket loop (Spec 8.1, 8.3)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types
from twilio.request_validator import RequestValidator
from twilio.rest import Client as TwilioRestClient

from app.config import Settings, get_settings
from app.contracts import (
    CallStartedPayload,
    DailyPulse,
    ParisEnvironment,
)
from app.db import Database
from app.father import memory
from app.father.pulse import (
    PARIS_TZ,
    _select_fallback_pulse,
    classify_time_of_day,
    get_or_create_daily_pulse,
    get_paris_environment,
    resolve_schedule_state,
)
from app.father.soul import build_system_prompt
from app.father.tools import (
    ToolExecutionContext,
    build_gemini_tools,
    execute_tool_call,
)
from app.main import mask_phone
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

    async def send_chunk(self, raw_chunk: str) -> None:
        cleaned = clean_for_tts(raw_chunk, preserve_edges=True)
        if not cleaned or not cleaned.strip():
            return
        if self._pending is not None:
            await self.websocket.send_text(self._build_msg(self._pending, is_last=False))
            self.spoken_parts.append(self._pending)
        self._pending = cleaned

    async def send_immediate_standalone(self, raw_text: str, *, is_last: bool = True) -> None:
        cleaned = clean_for_tts(raw_text, preserve_edges=False)
        if not cleaned:
            return
        await self.websocket.send_text(self._build_msg(cleaned, is_last=is_last))
        self.spoken_parts.append(cleaned)

    async def finish(self) -> str:
        if self._pending is not None:
            await self.websocket.send_text(self._build_msg(self._pending, is_last=True))
            self.spoken_parts.append(self._pending)
            self._pending = None
        return "".join(self.spoken_parts).strip()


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
    started_at: float = field(default_factory=time.monotonic)
    spoken_so_far: str = ""
    ws_closed: bool = False
    consecutive_failures: int = 0
    gemini_failures: int = 0
    turns_count: int = 0
    last_caller_lang: str = "en"
    voice_mode: str = "multi"
    websocket: WebSocket | None = None
    tool_ctx: ToolExecutionContext | None = None
    acquired_semaphore: bool = False
    finalized: bool = False
    wrap_up_sent: bool = False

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
    api_key = settings.GEMINI_API_KEY.strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=build_gemini_tools(),
        max_output_tokens=MAX_OUTPUT_TOKENS_TURN,
        temperature=0.85,
    )
    return client.aio.chats.create(model=settings.GEMINI_MODEL, config=config)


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
) -> tuple[ParisEnvironment, Any, DailyPulse, Any, list[Any], list[Any]]:
    now = datetime.now(PARIS_TZ)
    fallback_env = _fallback_paris_env()
    schedule = resolve_schedule_state(now)
    fallback_pulse = _select_fallback_pulse(now.date())

    async def _none() -> None:
        return None

    async def _empty() -> list[Any]:
        return []

    env_task = _run_with_timeout_fallback(
        get_paris_environment(now),
        3.5,
        fallback_env,
        "environment",
    )
    pulse_task = _run_with_timeout_fallback(
        get_or_create_daily_pulse(now.date(), db, settings),
        4.0,
        fallback_pulse,
        "daily_pulse",
    )
    caller_task = _run_with_timeout_fallback(
        memory.get_caller_profile(db, phone) if (db is not None and phone) else _none(),
        3.0,
        None,
        "caller_profile",
    )
    summaries_task = _run_with_timeout_fallback(
        memory.get_recent_summaries(db, phone, limit=3) if (db is not None and phone) else _empty(),
        3.0,
        [],
        "summaries",
    )
    notes_task = _run_with_timeout_fallback(
        memory.get_recent_notes(db, phone, limit=5) if (db is not None and phone) else _empty(),
        3.0,
        [],
        "notes",
    )

    env, pulse, caller, summaries, notes = await asyncio.gather(
        env_task,
        pulse_task,
        caller_task,
        summaries_task,
        notes_task,
    )
    return env, schedule, pulse, caller, summaries, notes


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
    for task in (session.gen_task, session.silence_task, session.max_duration_task, session.reconnect_task):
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
        with suppress(Exception):
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True),
                timeout=3.0,
            )

    if db is not None:
        with suppress(Exception):
            await memory.finalize_call(db, session.call_sid, transcript_snapshot)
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
                session.wrap_up_sent = True
                if session.gemini_chat is not None:
                    with suppress(Exception):
                        # Keep wrap-up guidance internal for next turn via prompt context
                        session.append_history(
                            "system",
                            "[Wrap up warmly soon; the call is approaching its 15-minute limit.]",
                        )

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


async def _stream_gemini_message(
    session: CallSession,
    message: Any,
    sender: _BufferedTwilioSender,
    chunker: SentenceChunker,
    db: Database | None,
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
                    for ready in chunker.feed(delta_text):
                        await sender.send_chunk(ready)
                        session.spoken_so_far = "".join(sender.spoken_parts)
                if calls:
                    function_calls.extend(calls)
        except Exception as exc:
            if (
                not retried_503
                and not sender.spoken_parts
                and sender._pending is None
                and ("503" in str(exc) or "UNAVAILABLE" in str(exc).upper())
            ):
                retried_503 = True
                await asyncio.sleep(0.25)
                continue
            raise

        if not function_calls:
            break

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
            tool_result = await execute_tool_call(
                fc_name,
                fc_args,
                session.tool_ctx,
                db,
                defer_persistence=True,
            )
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
) -> None:
    if session.websocket is None or session.ws_closed:
        return

    sender = _BufferedTwilioSender(session.websocket, session.voice_mode)
    chunker = SentenceChunker()
    session.spoken_so_far = ""
    filler_sent = False

    async def _filler_watcher() -> None:
        nonlocal filler_sent
        try:
            await asyncio.sleep(filler_delay * time_scale)
            if not sender.spoken_parts and sender._pending is None and not session.ws_closed:
                filler_sent = True
                await sender.send_immediate_standalone(FILLER_LINE, is_last=False)
        except asyncio.CancelledError:
            return

    filler_task = asyncio.create_task(_filler_watcher())
    try:
        effective_input = prompt_text
        if session.wrap_up_sent:
            effective_input = (
                f"{prompt_text}\n\n[Internal note: wrap up the call warmly soon.]"
            )
        await asyncio.wait_for(
            _stream_gemini_message(session, effective_input, sender, chunker, db),
            timeout=turn_timeout * time_scale,
        )
        rem = chunker.flush_remainder()
        if rem:
            await sender.send_chunk(rem)
        spoken_text = await sender.finish()
        if not spoken_text and not filler_sent:
            raise RuntimeError("Empty response from Gemini")

        session.consecutive_failures = 0
        session.turns_count += 1
        session.append_history("assistant", spoken_text)
        session.append_transcript("marie", spoken_text)
        logger.info(
            "Marie spoke turn (call_sid=%s, turn=%s, chars=%s)",
            session.call_sid,
            session.turns_count,
            len(spoken_text),
        )

        if session.hangup_after_speech:
            await _end_call_cleanly(
                session,
                settings,
                spoken_text=spoken_text,
                rest_ender=rest_ender,
                speech_wait_scale=time_scale,
            )
            await _finalize_session(session, db, settings, semaphore)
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
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(
            "Gemini turn generation failed (call_sid=%s): %s",
            session.call_sid,
            exc,
        )
        session.consecutive_failures += 1
        session.gemini_failures += 1

        if session.consecutive_failures >= 3:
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

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            msg_type = msg.get("type")

            if msg_type == "setup":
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

                env, schedule, pulse, caller, summaries, notes = await _load_setup_context(
                    db, phone, settings
                )
                system_prompt = build_system_prompt(
                    env, schedule, pulse, caller, summaries, notes
                )

                chat = None
                try:
                    chat = chat_factory(settings, system_prompt)
                except Exception as exc:
                    logger.warning("Gemini chat initialization failed on setup: %s", exc)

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
                    tool_ctx=ToolExecutionContext(
                        call_sid=call_sid,
                        phone_number=phone,
                        browser_session_id=(
                            browser_session_id if verified_for_session else None
                        ),
                    ),
                )
                _CALL_SESSIONS[call_sid] = session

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

                _schedule_max_duration_timer(
                    session,
                    db,
                    settings,
                    semaphore,
                    rest_ender,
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

                heard = str(msg.get("utteranceUntilInterrupt") or session.spoken_so_far or "").strip()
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


@router.websocket("/ws/conversation")
async def conversation_websocket(websocket: WebSocket) -> None:
    """Production ConversationRelay WebSocket endpoint."""
    settings = getattr(websocket.app.state, "settings", None)
    resolved_settings = settings if isinstance(settings, Settings) else get_settings()
    db = getattr(websocket.app.state, "db", None)
    await handle_conversation_socket(websocket, resolved_settings, db)
