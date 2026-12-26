"""Gemini chat whose history belongs to the application, not to the SDK.

Why this exists: the SDK's `AsyncChat.send_message_stream` records a turn only after its stream is
fully consumed. When a caller interrupts Marie, the generation task is cancelled mid-stream, so
Gemini lost both the caller's question and Marie's partial reply, and it never learned what the
caller actually heard. Here the history is explicit:

* `_committed`: finished turns, always valid for Gemini (roles alternate, every function call is
  followed by its function response).
* `_inflight`: the turn being generated right now (caller text, then optionally a model function
  call, the function response, and so on). It only joins `_committed` when the turn completes, or
  when `record_interruption()` closes it with what the caller really heard.

The public surface matches what `stream.py` already uses (`send_message_stream`), so the fake chats
used in the existing tests keep working. `record_interruption` and `turn_notes_provider` are optional
extras that `stream.py` reaches for with `getattr`.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, Sequence

from google import genai
from google.genai import types

from app.observability import (
    GEN_AI_PROVIDER_NAME,
    GEN_AI_REQUEST_MODEL,
    OP_GENERATE_CONTENT,
    extract_gemini_usage,
    set_span_attribute,
    set_span_status,
    start_span,
)

logger = logging.getLogger("app.son.chat")

INTERRUPTED_MARKER = "[interrupted]"

# Generous on purpose: a call is capped at 15 minutes, and trimming earlier than the SDK chat did
# would make Marie forget the start of a normal call. This only bounds pathological growth.
MAX_CHAT_CONTENTS = 160

StreamFn = Callable[[list[types.Content], str], Awaitable[AsyncIterator[Any]] | AsyncIterator[Any]]


# --------------------------------------------------------------------------- content helpers


def _text_content(role: str, text: str) -> types.Content:
    return types.Content(role=role, parts=[types.Part.from_text(text=text)])


def _has_function_call(content: types.Content) -> bool:
    return any(part.function_call is not None for part in content.parts or [])


def _is_user_text(content: types.Content) -> bool:
    """A caller message (not a function response)."""
    return (
        content.role == "user"
        and bool(content.parts)
        and all(part.function_response is None for part in content.parts or [])
    )


def _is_text_part(part: types.Part) -> bool:
    return bool(part.text) and not part.thought and part.function_call is None


def _interrupted_text(heard: str) -> str:
    return f"{heard} {INTERRUPTED_MARKER}" if heard else INTERRUPTED_MARKER


def _chunk_parts(chunk: Any) -> list[types.Part]:
    """Original model parts of one streamed chunk (keeps thought signatures intact)."""
    candidates = getattr(chunk, "candidates", None)
    if candidates:
        content = getattr(candidates[0], "content", None)
        parts = getattr(content, "parts", None)
        if parts:
            return [part for part in parts if not getattr(part, "thought", False)]

    # Test doubles and minimal chunks expose only `.text` / `.function_calls`.
    parts: list[types.Part] = []
    text = getattr(chunk, "text", None)
    if text:
        parts.append(types.Part.from_text(text=str(text)))
    for call in getattr(chunk, "function_calls", None) or []:
        parts.append(
            types.Part(
                function_call=types.FunctionCall(
                    name=str(getattr(call, "name", "") or ""),
                    args=dict(getattr(call, "args", None) or {}),
                    id=getattr(call, "id", None),
                )
            )
        )
    return parts


def _merge_text_parts(parts: Sequence[types.Part]) -> list[types.Part]:
    merged: list[types.Part] = []
    for part in parts:
        if merged and _is_text_part(part) and _is_text_part(merged[-1]):
            previous = merged[-1]
            merged[-1] = types.Part(
                text=(previous.text or "") + (part.text or ""),
                thought_signature=part.thought_signature or previous.thought_signature,
            )
        else:
            merged.append(part)
    return merged


def _merge_adjacent_user_text(contents: Sequence[types.Content]) -> list[types.Content]:
    """Gemini wants alternating roles; two caller messages in a row become one turn."""
    merged: list[types.Content] = []
    for content in contents:
        if merged and _is_user_text(merged[-1]) and _is_user_text(content):
            merged[-1] = types.Content(
                role="user",
                parts=list(merged[-1].parts or []) + list(content.parts or []),
            )
        else:
            merged.append(content)
    return merged


def _rewrite_group(group: Sequence[types.Content], heard: str) -> list[types.Content]:
    """Turn the model side of one exchange into: function pairs untouched, spoken text = `heard`.

    Spoken words are collapsed into a single final model turn. Function calls and responses stay
    in place (the tools really ran), but model text is stripped from the call turns so the same
    words are not stored twice.
    """
    rewritten: list[types.Content] = []
    for content in group[:-1] if group and group[-1].role == "model" else group:
        if content.role == "model":
            call_parts = [part for part in content.parts or [] if part.function_call is not None]
            if call_parts:
                rewritten.append(types.Content(role="model", parts=call_parts))
        else:
            rewritten.append(content)
    rewritten.append(_text_content("model", _interrupted_text(heard)))
    return rewritten


# --------------------------------------------------------------------------- the chat


class ManagedGeminiChat:
    """Drop-in replacement for the SDK chat with an application-owned history."""

    def __init__(
        self,
        stream_fn: StreamFn,
        system_prompt: str,
        *,
        max_contents: int = MAX_CHAT_CONTENTS,
        request_kind_provider: Callable[[], str | None] | None = None,
        span_attributes_provider: Callable[[], Mapping[str, Any] | None] | None = None,
        model: str | None = None,
    ) -> None:
        self._stream_fn = stream_fn
        self.system_prompt = system_prompt
        # Optional hook: extra instructions rebuilt for every request (wrap-up, events, mood).
        self.turn_notes_provider: Callable[[], str] | None = None
        self.request_kind_provider = request_kind_provider
        self.span_attributes_provider = span_attributes_provider
        # Optional hook: distinguishes timeout-caused cancellation from normal interruption.
        # Values: "interrupted" (default) | "timeout".
        self.cancel_reason_provider: Callable[[], str | None] | None = None
        self.model = model
        self._max_contents = max_contents
        self._committed: list[types.Content] = []
        self._inflight: list[types.Content] = []
        self._tail_rewritten = False

    # ---- inspection -------------------------------------------------------------------------

    def get_history(self) -> list[types.Content]:
        """Committed turns plus the turn in progress (diagnostics and tests)."""
        return list(self._committed) + list(self._inflight)

    # ---- sending ----------------------------------------------------------------------------

    async def send_message_stream(
        self, message: str | Sequence[types.Part]
    ) -> AsyncIterator[Any]:
        """Start a turn (caller text) or continue one (function responses) and return the stream."""
        self._begin(message)
        return self._run()

    def _begin(self, message: str | Sequence[types.Part]) -> None:
        if isinstance(message, str):
            if self._inflight:
                self._abandon_inflight()
            self._inflight = [_text_content("user", message)]
            self._tail_rewritten = False
            return

        if not self._inflight or not _has_function_call(self._inflight[-1]):
            raise RuntimeError("Function response sent without a pending function call")
        self._inflight.append(types.Content(role="user", parts=list(message)))

    async def _run(self) -> AsyncIterator[Any]:
        contents = _merge_adjacent_user_text(self._committed + self._inflight)
        span_attrs: dict[str, Any] = {
            "gen_ai.operation.name": "chat",
            "marie.span.kind": "model",
            GEN_AI_PROVIDER_NAME: "gcp.gemini",
        }
        if self.model:
            span_attrs[GEN_AI_REQUEST_MODEL] = self.model
        request_kind = self.request_kind_provider() if self.request_kind_provider else None
        if request_kind:
            span_attrs["marie.gemini.request_kind"] = request_kind
        extra = self.span_attributes_provider() if self.span_attributes_provider else None
        if extra:
            for key, value in extra.items():
                if value is not None:
                    span_attrs[key] = value

        with start_span("gen_ai.generate_content", op=OP_GENERATE_CONTENT, attributes=span_attrs) as span:
            latest_usage = None
            span_ok = False
            try:
                raw = self._stream_fn(contents, self._instruction())
                stream = await raw if inspect.isawaitable(raw) else raw

                collected: list[types.Part] = []
                async for chunk in stream:
                    usage = extract_gemini_usage(chunk)
                    if usage is not None:
                        latest_usage = usage
                    collected.extend(_chunk_parts(chunk))
                    yield chunk

                # Reached only when the stream finished: a cancelled or failed turn records nothing here.
                parts = _merge_text_parts(collected)
                if not parts:
                    span_ok = True
                    return
                self._inflight.append(types.Content(role="model", parts=parts))
                if not any(part.function_call is not None for part in parts):
                    self._commit_inflight()
                span_ok = True
            except asyncio.CancelledError:
                # Cancellation can mean normal caller interruption or timeout
                # (asyncio.wait_for cancels the inner task). Never swallow it.
                # Sentry SDK 3.1.0 SpanStatus only exposes OK/ERROR, so use an
                # explicit attribute for distinction and keep span status non-error
                # only for non-timeout interruption.
                reason = None
                if self.cancel_reason_provider is not None:
                    try:
                        reason = self.cancel_reason_provider()
                    except Exception:
                        reason = None
                if reason == "timeout":
                    set_span_attribute(span, "marie.turn.outcome", "timeout")
                    span_ok = False
                else:
                    span_ok = True
                raise
            except Exception:
                reason = None
                if self.cancel_reason_provider is not None:
                    try:
                        reason = self.cancel_reason_provider()
                    except Exception:
                        reason = None
                if reason == "timeout":
                    # Cleanup exception during timeout-initiated cancellation.
                    set_span_attribute(span, "marie.turn.outcome", "timeout")
                    span_ok = False
                elif reason == "interrupted":
                    # Cleanup exception during external interruption/cancellation;
                    # preserve non-failure interruption semantics.
                    span_ok = True
                else:
                    span_ok = False
                raise
            finally:
                set_span_status(span, ok=span_ok)
                if latest_usage is not None:
                    for key, value in latest_usage.as_attributes().items():
                        set_span_attribute(span, key, value)

    def _instruction(self) -> str:
        notes = (self.turn_notes_provider() if self.turn_notes_provider else "") or ""
        notes = notes.strip()
        return f"{self.system_prompt}\n\n{notes}" if notes else self.system_prompt

    # ---- interruptions ----------------------------------------------------------------------

    def record_interruption(self, heard_text: str | None) -> None:
        """Make history say what the caller actually heard before cutting Marie off.

        * Turn still being generated: close it with the heard text.
        * Turn already finished (speech is slower than generation, the usual case): rewrite
          Marie's last reply to the heard text.
        Idempotent for repeated interrupt events on the same reply.
        """
        heard = (heard_text or "").strip()

        if self._inflight:
            self._close_inflight_as_interrupted(heard)
            return

        if self._tail_rewritten:
            return
        start = self._last_user_text_index()
        if start is None or start == len(self._committed) - 1:
            return  # Marie has not said anything yet
        group = self._committed[start + 1 :]
        self._committed = self._committed[: start + 1] + _rewrite_group(group, heard)
        self._tail_rewritten = True

    def _close_inflight_as_interrupted(self, heard: str) -> None:
        self._drop_dangling_function_call()
        if not self._inflight:
            return
        user_turn, rest = self._inflight[0], self._inflight[1:]
        self._inflight = [user_turn, *_rewrite_group(rest, heard)]
        self._commit_inflight()
        self._tail_rewritten = True

    def _abandon_inflight(self) -> None:
        """A new caller turn arrived while the previous one never finished (failure, timeout)."""
        self._drop_dangling_function_call()
        if len(self._inflight) <= 1:
            # Only the caller's words exist. Keep them; the next message merges into this turn.
            self._commit_inflight()
            return
        self._close_inflight_as_interrupted("")

    def _drop_dangling_function_call(self) -> None:
        if self._inflight and self._inflight[-1].role == "model" and _has_function_call(self._inflight[-1]):
            self._inflight.pop()

    def undo_pending_input(self) -> None:
        """Roll back the user/function-response turn added by a failed send before retrying."""
        if not self._inflight:
            return
        last = self._inflight[-1]
        if _is_user_text(last) or any(
            part.function_response is not None for part in last.parts or []
        ):
            self._inflight.pop()

    # ---- bookkeeping ------------------------------------------------------------------------

    def _commit_inflight(self) -> None:
        self._committed = _merge_adjacent_user_text(self._committed + self._inflight)
        self._inflight = []
        self._tail_rewritten = False
        self._trim()

    def _last_user_text_index(self) -> int | None:
        for index in range(len(self._committed) - 1, -1, -1):
            if _is_user_text(self._committed[index]):
                return index
        return None

    def _trim(self) -> None:
        """Drop the oldest exchanges, cutting only where a caller turn starts (keeps pairs intact)."""
        if len(self._committed) <= self._max_contents:
            return
        starts = [i for i, content in enumerate(self._committed) if _is_user_text(content)]
        if not starts:
            return
        cut = starts[-1]
        for start in starts:
            if len(self._committed) - start <= self._max_contents:
                cut = start
                break
        self._committed = self._committed[cut:]


# --------------------------------------------------------------------------- production factory

_SHARED_CLIENTS: dict[str, Any] = {}


def clear_gemini_client_cache() -> None:
    """Clear cached `genai.Client` instances (primarily for tests)."""
    _SHARED_CLIENTS.clear()


def warm_gemini_client(api_key: str) -> Any:
    """Return a cached `genai.Client` for `api_key`, creating it once on startup."""
    cleaned = api_key.strip()
    if not cleaned:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    client = _SHARED_CLIENTS.get(cleaned)
    if client is None:
        client = genai.Client(api_key=cleaned)
        _SHARED_CLIENTS[cleaned] = client
    return client


def build_managed_chat(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    tools: list[types.Tool],
    max_output_tokens: int,
    temperature: float,
    client: Any = None,
) -> ManagedGeminiChat:
    """Create the chat Marie uses on live calls (real Gemini streaming)."""
    if client is None:
        client = warm_gemini_client(api_key)

    async def _stream(contents: list[types.Content], instruction: str) -> AsyncIterator[Any]:
        config = types.GenerateContentConfig(
            system_instruction=instruction,
            tools=tools,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            # Tools are executed by stream.py (it needs call ids, deferral and hang-up handling).
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        return await client.aio.models.generate_content_stream(
            model=model, contents=contents, config=config
        )

    return ManagedGeminiChat(_stream, system_prompt, model=model)
