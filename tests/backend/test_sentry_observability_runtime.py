"""Stage 3B.1 runtime tracing tests (offline, no Sentry DSN/Gemini network)."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

import app.main  # noqa: F401  # ensure app package init order for test imports
import app.son.chat as chat_mod
from app import observability
from app.config import Settings
from app.father.tools import (
    PERSISTENCE_CANCEL_REASON_CANCELLED,
    PERSISTENCE_CANCEL_REASON_TIMEOUT,
    ToolExecutionContext,
    execute_tool_call,
)
from app.observability import PERSISTENCE_FINALIZE_TIMEOUT_MARKER, start_span

stream_mod = __import__("app.son.stream", fromlist=["_run_turn_generation"])
CallSession = stream_mod.CallSession
_run_turn_generation = stream_mod._run_turn_generation


class SpanRecorder:
    def __init__(self) -> None:
        self.spans: list[dict[str, Any]] = []
        self._stack: list[dict[str, Any]] = []
        self._next_id = 1

    @contextmanager
    def start_span(self, *, name: str, attributes: Any = None, parent_span: Any = None):
        span_id = f"span-{self._next_id}"
        self._next_id += 1
        parent_name = None
        parent_span_id = None
        if parent_span is not None:
            parent_name = getattr(parent_span, "name", None)
            parent_span_id = getattr(parent_span, "span_id", None)
        elif self._stack:
            parent_name = self._stack[-1]["name"]
            parent_span_id = self._stack[-1]["span_id"]
        span = {
            "name": name,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "trace_id": "trace-test",
            "attributes": dict(attributes or {}),
            "status": None,
            "parent": parent_name,
            "explicit_parent_span_id": getattr(parent_span, "span_id", None) if parent_span is not None else None,
            "ended": False,
        }
        self.spans.append(span)
        self._stack.append(span)

        class _Span:
            name = span["name"]
            span_id = span["span_id"]
            trace_id = span["trace_id"]
            parent_span_id = span["parent_span_id"]

            def set_attribute(self, k: str, v: Any) -> None:
                span["attributes"][k] = v

            @property
            def status(self):
                return span["status"]

            @status.setter
            def status(self, value: Any) -> None:
                span["status"] = value

        try:
            yield _Span()
        finally:
            span["ended"] = True
            self._stack.pop()


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed = False

    async def send_text(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def close(self, code: int = 1000) -> None:
        self.closed = True


class FakeChat:
    def __init__(self, chunks: list[Any] | None = None, *, fail: Exception | None = None):
        self._chunks = chunks or []
        self._fail = fail
        self.request_kind_provider = None
        self.turn_notes_provider = None
        self.recorded: list[str | None] = []

    async def send_message_stream(self, message: Any):
        async def _gen():
            if self._fail is not None:
                raise self._fail
            for c in self._chunks:
                yield c
        return _gen()

    def record_interruption(self, heard: str | None) -> None:
        self.recorded.append(heard)


def _settings() -> Settings:
    return Settings(
        APP_ENV="development",
        APP_SECRET_KEY="test-secret",
        PUBLIC_BASE_URL="http://localhost:8000",
        GEMINI_API_KEY="x",
        TWILIO_ACCOUNT_SID="AC123",
        TWILIO_AUTH_TOKEN="token",
        TWILIO_PHONE_NUMBER="+15551234567",
    )


def _session(chat: Any) -> CallSession:
    s = CallSession(call_sid="CA123", phone="+33123456789", direction="inbound")
    s.websocket = FakeWebSocket()  # type: ignore[assignment]
    s.gemini_chat = chat
    return s


def _session_with_timing(chat: Any) -> CallSession:
    s = _session(chat)
    return s


@pytest.fixture(autouse=True)
def _reset_sentry_state():
    observability.reset_sentry_for_tests()
    yield
    observability.reset_sentry_for_tests()


@pytest.mark.asyncio
async def test_agent_turn_creates_root_span_and_model_child(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    class RealishChat(chat_mod.ManagedGeminiChat):
        pass

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(text="Bonjour ", usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5, total_token_count=15), candidates=[], function_calls=None)
            yield SimpleNamespace(text="toi.", usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=6, total_token_count=16), candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    settings = _settings()

    sem = asyncio.Semaphore(1)
    await _run_turn_generation(session, "hello", None, settings, sem, lambda s, c: None)

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"]
    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"]
    assert len(agent) == 1
    assert len(model) == 1
    assert model[0]["parent"] == "invoke_agent marie"
    assert agent[0]["attributes"]["gen_ai.operation.name"] == "invoke_agent"
    assert agent[0]["attributes"]["sentry.op"] == observability.OP_INVOKE_AGENT
    assert agent[0]["attributes"]["marie.turn.index"] == 1
    assert agent[0]["attributes"]["marie.turn.has_text"] is True
    assert agent[0]["attributes"]["marie.turn.outcome"] == "completed"
    # opaque conversation id only
    conv = agent[0]["attributes"]["gen_ai.conversation.id"]
    assert conv != "CA123"
    assert len(conv) == 32
    # model span attrs
    assert model[0]["attributes"]["sentry.op"] == observability.OP_GENERATE_CONTENT
    assert model[0]["attributes"]["gen_ai.operation.name"] == "chat"
    assert model[0]["attributes"]["gen_ai.provider.name"] == "gcp.gemini"
    assert model[0]["attributes"]["gen_ai.request.model"] == "gemini-3.5-flash-lite"
    assert model[0]["attributes"]["marie.gemini.request_kind"] == "initial"
    # latest usage only, not summed
    assert model[0]["attributes"][observability.GEN_AI_USAGE_INPUT_TOKENS] == 10
    assert model[0]["attributes"][observability.GEN_AI_USAGE_OUTPUT_TOKENS] == 6
    assert model[0]["attributes"][observability.GEN_AI_USAGE_TOTAL_TOKENS] == 16
    # no sensitive content
    rendered = json.dumps(rec.spans)
    assert "CA123" not in rendered
    assert "+33123456789" not in rendered
    assert "hello" not in rendered
    assert "Bonjour" not in rendered


@pytest.mark.asyncio
async def test_model_span_omits_usage_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(text="Salut.", usage_metadata=None, candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    assert observability.GEN_AI_USAGE_INPUT_TOKENS not in model["attributes"]
    assert observability.GEN_AI_USAGE_OUTPUT_TOKENS not in model["attributes"]
    assert observability.GEN_AI_USAGE_TOTAL_TOKENS not in model["attributes"]


@pytest.mark.asyncio
async def test_agent_span_marks_failure_and_no_sensitive_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(text="", usage_metadata=None, candidates=[], function_calls=None)
            raise RuntimeError("boom-secret-prompt")
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    assert agent["attributes"]["marie.turn.outcome"] == "failed"
    assert model["status"] is not None or "sentry.op" in model["attributes"]  # span existed
    rendered = json.dumps(rec.spans)
    assert "boom-secret-prompt" not in rendered
    assert "hi" not in rendered


@pytest.mark.asyncio
async def test_agent_span_interrupted_is_not_error(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            await asyncio.sleep(10)
            yield SimpleNamespace(text="never", usage_metadata=None, candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    task = asyncio.create_task(_run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    assert agent["attributes"]["marie.turn.outcome"] == "interrupted"
    assert agent["status"] == observability.SpanStatus.OK
    assert agent["ended"] is True
    # Normal interruption is not a model failure.
    assert model["status"] == observability.SpanStatus.OK
    assert model["attributes"].get("marie.turn.outcome") != "timeout"
    assert model["ended"] is True


@pytest.mark.asyncio
async def test_model_timeout_sets_timeout_not_interruption(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            await asyncio.sleep(10)
            yield SimpleNamespace(text="never", usage_metadata=None, candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    # time_scale keeps real sleep small but exercises the real timeout path.
    await _run_turn_generation(
        session,
        "hi",
        None,
        _settings(),
        asyncio.Semaphore(1),
        lambda s, c: None,
        filler_delay=100.0,
        turn_timeout=0.01,
        time_scale=1.0,
    )

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    assert agent["attributes"]["marie.turn.outcome"] == "timeout"
    assert agent["status"] == observability.SpanStatus.ERROR
    # Timeout must not look like a successful model completion.
    assert model["attributes"].get("marie.turn.outcome") == "timeout"
    assert model["status"] == observability.SpanStatus.ERROR
    assert model["ended"] is True

@pytest.mark.asyncio
async def test_timeout_cleanup_exception_does_not_replace_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            try:
                await asyncio.sleep(10)
                yield SimpleNamespace(text="never", usage_metadata=None, candidates=[], function_calls=None)
            except asyncio.CancelledError:
                # Simulate a cleanup error raised while unwinding from timeout cancellation.
                raise RuntimeError("cleanup boom")
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    await _run_turn_generation(
        session,
        "hi",
        None,
        _settings(),
        asyncio.Semaphore(1),
        lambda s, c: None,
        filler_delay=100.0,
        turn_timeout=0.01,
        time_scale=1.0,
    )

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    assert agent["attributes"]["marie.turn.outcome"] == "timeout"
    assert agent["status"] == observability.SpanStatus.ERROR
    assert model["attributes"].get("marie.turn.outcome") == "timeout"
    assert model["status"] == observability.SpanStatus.ERROR
    assert model["ended"] is True


@pytest.mark.asyncio
async def test_external_cancel_cleanup_exception_preserves_interruption(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            try:
                await asyncio.sleep(10)
                yield SimpleNamespace(text="never", usage_metadata=None, candidates=[], function_calls=None)
            except asyncio.CancelledError:
                raise RuntimeError("cleanup boom")
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    task = asyncio.create_task(
        _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    assert agent["attributes"]["marie.turn.outcome"] == "interrupted"
    assert agent["status"] == observability.SpanStatus.OK
    assert agent["ended"] is True
    # Outer cancellation remains interruption; cleanup exception must not make it a timeout/failure.
    assert model["attributes"].get("marie.turn.outcome") != "timeout"
    assert model["status"] == observability.SpanStatus.OK
    assert model["ended"] is True



@pytest.mark.asyncio
async def test_disabled_sentry_keeps_generation_working(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None, parent_span: Any = None):
        calls.append(name)
        yield SimpleNamespace()

    # Sentry not initialized; start_span should return null span and not call sdk
    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(text="Ok.", usage_metadata=None, candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert session.turns_count == 1
    assert calls == []  # no real sdk span started when disabled

@pytest.mark.asyncio
async def test_has_tool_call_false_on_later_turn_when_tool_ctx_survives(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(text="Bonjour.", usage_metadata=None, candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    # Simulate leftover tool context from an earlier turn.
    session.tool_ctx = ToolExecutionContext(call_sid=session.call_sid, phone_number=session.phone)

    await _run_turn_generation(session, "hello", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    assert agent["attributes"]["marie.turn.has_tool_call"] is False
    assert agent["attributes"]["marie.turn.outcome"] == "completed"


@pytest.mark.asyncio
async def test_request_kind_sequence_initial_tool_result_then_continuation(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        return SimpleNamespace(model_dump=lambda: {"ok": True}, status="ok")

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)

    calls = {"n": 0}

    async def stream_fn(contents, instruction):
        calls["n"] += 1
        n = calls["n"]
        async def _gen():
            if n == 1:
                # initial request: model asks for a tool
                yield SimpleNamespace(
                    text="",
                    usage_metadata=SimpleNamespace(prompt_token_count=1, candidates_token_count=1, total_token_count=2),
                    candidates=[],
                    function_calls=[SimpleNamespace(name="save_french_note", args={"text": "x"}, id="fc1")],
                )
            elif n == 2:
                # continuation after tool_result
                yield SimpleNamespace(
                    text="Noté.",
                    usage_metadata=SimpleNamespace(prompt_token_count=2, candidates_token_count=2, total_token_count=4),
                    candidates=[],
                    function_calls=None,
                )
            else:
                # next user turn
                yield SimpleNamespace(
                    text="Ça va.",
                    usage_metadata=SimpleNamespace(prompt_token_count=3, candidates_token_count=3, total_token_count=6),
                    candidates=[],
                    function_calls=None,
                )
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    settings = _settings()
    sem = asyncio.Semaphore(1)

    await _run_turn_generation(session, "premier", None, settings, sem, lambda s, c: None)
    # simulate normal post-turn state for next turn
    session.history.append({"role": "user", "text": "premier"})
    session.history.append({"role": "assistant", "text": "Noté."})
    await _run_turn_generation(session, "deuxieme", None, settings, sem, lambda s, c: None)

    model_spans = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"]
    assert [s["attributes"].get("marie.gemini.request_kind") for s in model_spans] == [
        "initial",
        "tool_result",
        "continuation",
    ]
    agent_spans = [s for s in rec.spans if s["name"] == "invoke_agent marie"]
    assert agent_spans[0]["attributes"]["marie.turn.has_tool_call"] is True
    assert agent_spans[1]["attributes"]["marie.turn.has_tool_call"] is False


@pytest.mark.asyncio
async def test_cached_and_reasoning_usage_tokens_reach_model_span(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(
                text="Salut.",
                usage_metadata=SimpleNamespace(
                    prompt_token_count=100,
                    candidates_token_count=20,
                    total_token_count=130,
                    cached_content_token_count=80,
                    thoughts_token_count=10,
                    tool_use_prompt_token_count=5,
                ),
                candidates=[],
                function_calls=None,
            )
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    attrs = model["attributes"]
    assert attrs[observability.GEN_AI_USAGE_INPUT_TOKENS] == 105
    assert attrs[observability.GEN_AI_USAGE_OUTPUT_TOKENS] == 20
    assert attrs[observability.GEN_AI_USAGE_TOTAL_TOKENS] == 130
    assert attrs[observability.GEN_AI_USAGE_CACHED_INPUT_TOKENS] == 80
    assert attrs[observability.GEN_AI_USAGE_REASONING_OUTPUT_TOKENS] == 10


def _stream_with_tool_calls(function_calls: list[Any], final_text: str):
    calls = {"n": 0}

    async def stream_fn(contents, instruction):
        calls["n"] += 1
        is_first = calls["n"] == 1

        async def _gen():
            if is_first:
                yield SimpleNamespace(
                    text="",
                    usage_metadata=None,
                    candidates=[],
                    function_calls=function_calls,
                )
            else:
                yield SimpleNamespace(
                    text=final_text,
                    usage_metadata=None,
                    candidates=[],
                    function_calls=None,
                )

        return _gen()

    return stream_fn


@pytest.mark.asyncio
async def test_tool_spans_are_agent_siblings_with_privacy_safe_attrs(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    tool_names = ["save_french_note", "update_caller_fact", "log_advice", "end_call"]
    provider_ids = ["fc-save", "fc-fact", "fc-advice", "fc-end"]
    function_calls = [
        SimpleNamespace(name=name, args={"new_fact": "SECRET-ARG-VALUE"}, id=call_id)
        for name, call_id in zip(tool_names, provider_ids)
    ]
    executions: list[tuple[str, bool]] = []

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        executions.append((name, defer_persistence))
        return SimpleNamespace(ok=True, model_dump=lambda: {"ok": True})

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    chat = chat_mod.ManagedGeminiChat(
        _stream_with_tool_calls(function_calls, "C'est noté."),
        "system",
        model="gemini-3.5-flash-lite",
    )
    session = _session(chat)

    await _run_turn_generation(session, "secret prompt", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert executions == [(name, True) for name in tool_names]
    names = [s["name"] for s in rec.spans]
    assert names == [
        "invoke_agent marie",
        "gen_ai.generate_content",
        "gen_ai.execute_tool",
        "gen_ai.execute_tool",
        "gen_ai.execute_tool",
        "gen_ai.execute_tool",
        "gen_ai.generate_content",
    ]
    agent_name = "invoke_agent marie"
    assert [s["parent"] for s in rec.spans] == [None, agent_name] + [agent_name] * 5

    tool_spans = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"]
    assert not any(s["name"] == "marie.persistence.outcome" for s in rec.spans)
    assert [s["attributes"].get("gen_ai.tool.name") for s in tool_spans] == tool_names
    for span, provider_id in zip(tool_spans, provider_ids):
        expected_id = observability.opaque_tool_call_id_from_provider_id(
            provider_call_id=provider_id,
            secret="test-secret",
        )
        attrs = span["attributes"]
        assert attrs["sentry.op"] == observability.OP_EXECUTE_TOOL
        assert attrs[observability.GEN_AI_OPERATION_NAME] == "execute_tool"
        assert attrs["gen_ai.tool.type"] == "function"
        assert attrs["marie.span.kind"] == "tool"
        assert attrs["gen_ai.tool.call.id"] == expected_id
        assert attrs["marie.tool.status"] == observability.TOOL_STATUS_ACCEPTED
        assert span["status"] == observability.SpanStatus.OK
        assert span["ended"] is True
        assert not any(key.startswith("marie.persistence.") for key in attrs)

    rendered = json.dumps(rec.spans)
    for sensitive in ("SECRET-ARG-VALUE", "secret prompt", "fc-save", "test-secret", "CA123", "+33123456789"):
        assert sensitive not in rendered


@pytest.mark.asyncio
async def test_explicit_tool_failure_marks_span_error_without_leaking_details(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    function_calls = [
        SimpleNamespace(name="drop_database", args={"secret": "SECRET-ARG"}, id="fc-invalid"),
        SimpleNamespace(name="save_french_note", args={"secret": "SECRET-ARG"}, id="fc-failure"),
    ]
    executed: list[str] = []

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        executed.append(name)
        return SimpleNamespace(
            ok=False,
            model_dump=lambda: {"ok": False, "error": "SECRET-TOOL-ERROR"},
        )

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    chat = chat_mod.ManagedGeminiChat(
        _stream_with_tool_calls(function_calls, "Désolée."),
        "system",
        model="gemini-3.5-flash-lite",
    )
    session = _session(chat)

    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert executed == ["drop_database", "save_french_note"]
    tool_spans = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"]
    assert "gen_ai.tool.name" not in tool_spans[0]["attributes"]
    assert tool_spans[1]["attributes"]["gen_ai.tool.name"] == "save_french_note"
    for span in tool_spans:
        assert span["attributes"]["marie.tool.status"] == observability.TOOL_STATUS_FAILED
        assert span["status"] == observability.SpanStatus.ERROR
        assert span["ended"] is True

    rendered = json.dumps(rec.spans)
    for sensitive in ("drop_database", "SECRET-ARG", "SECRET-TOOL-ERROR", "fc-invalid"):
        assert sensitive not in rendered


@pytest.mark.asyncio
async def test_cancelled_tool_execution_is_not_classified_as_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    started = asyncio.Event()

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        started.set()
        await asyncio.sleep(10)
        return SimpleNamespace(ok=True, model_dump=lambda: {"ok": True})

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    chat = chat_mod.ManagedGeminiChat(
        _stream_with_tool_calls(
            [SimpleNamespace(name="save_french_note", args={"mistake": "SECRET-ARG"}, id="fc-cancel")],
            "unused",
        ),
        "system",
        model="gemini-3.5-flash-lite",
    )
    session = _session(chat)

    task = asyncio.create_task(
        _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    tool = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"][0]

    assert tool["attributes"]["marie.tool.status"] == observability.TOOL_STATUS_CANCELLED
    assert tool["status"] == observability.SpanStatus.OK
    assert tool["ended"] is True
    assert agent["attributes"]["marie.turn.outcome"] == "interrupted"
    assert agent["status"] == observability.SpanStatus.OK
    assert model["status"] == observability.SpanStatus.OK
    assert model["attributes"].get("marie.turn.outcome") != "timeout"

    rendered = json.dumps(rec.spans)
    assert "SECRET-ARG" not in rendered
    assert "fc-cancel" not in rendered


@pytest.mark.asyncio
async def test_timeout_during_tool_execution_marks_tool_timeout_not_success(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    started = asyncio.Event()

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        started.set()
        await asyncio.sleep(10)
        return SimpleNamespace(ok=True, model_dump=lambda: {"ok": True})

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    chat = chat_mod.ManagedGeminiChat(
        _stream_with_tool_calls(
            [SimpleNamespace(name="save_french_note", args={"mistake": "SECRET-ARG"}, id="fc-timeout")],
            "unused",
        ),
        "system",
        model="gemini-3.5-flash-lite",
    )
    session = _session(chat)

    await _run_turn_generation(
        session,
        "hi",
        None,
        _settings(),
        asyncio.Semaphore(1),
        lambda s, c: None,
        filler_delay=100.0,
        turn_timeout=0.01,
        time_scale=1.0,
    )

    agent = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    model = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"][0]
    tool = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"][0]

    assert started.is_set()
    assert tool["attributes"]["marie.tool.status"] == observability.TOOL_STATUS_TIMEOUT
    assert tool["status"] == observability.SpanStatus.ERROR
    assert tool["ended"] is True
    assert agent["attributes"]["marie.turn.outcome"] == "timeout"
    assert agent["status"] == observability.SpanStatus.ERROR
    # The model span completed before tool execution began; timeout happened during tool await.
    assert model["attributes"].get("marie.turn.outcome") != "timeout"
    assert model["status"] == observability.SpanStatus.OK
    assert model["ended"] is True

    rendered = json.dumps(rec.spans)
    assert "SECRET-ARG" not in rendered
    assert "fc-timeout" not in rendered


@pytest.mark.asyncio
async def test_unexpected_tool_exception_is_distinct_and_never_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        raise RuntimeError("SECRET-EXCEPTION-DETAIL")

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    chat = chat_mod.ManagedGeminiChat(
        _stream_with_tool_calls(
            [SimpleNamespace(name="log_advice", args={"quote": "SECRET-ARG"}, id="fc-exc")],
            "unused",
        ),
        "system",
        model="gemini-3.5-flash-lite",
    )
    session = _session(chat)

    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    tool = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"][0]
    assert tool["attributes"]["marie.tool.status"] == observability.TOOL_STATUS_EXCEPTION
    assert tool["status"] == observability.SpanStatus.ERROR
    assert tool["ended"] is True
    rendered = json.dumps(rec.spans)
    assert "SECRET-EXCEPTION-DETAIL" not in rendered
    assert "SECRET-ARG" not in rendered
    assert "fc-exc" not in rendered


@pytest.mark.asyncio
async def test_tool_call_id_omitted_when_provider_id_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        return SimpleNamespace(ok=True, model_dump=lambda: {"ok": True})

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    chat = chat_mod.ManagedGeminiChat(
        _stream_with_tool_calls(
            [SimpleNamespace(name="end_call", args={}, id=None)],
            "À bientôt.",
        ),
        "system",
        model="gemini-3.5-flash-lite",
    )
    session = _session(chat)

    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    tool = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"][0]
    assert "gen_ai.tool.call.id" not in tool["attributes"]
    assert tool["attributes"]["gen_ai.tool.name"] == "end_call"
    assert tool["status"] == observability.SpanStatus.OK


@pytest.mark.asyncio
async def test_tool_execution_works_with_sentry_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_start_span(*args: Any, **kwargs: Any):
        raise AssertionError("Sentry spans must not start when Sentry is disabled")

    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: False)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", unexpected_start_span)

    executed: list[str] = []

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        executed.append(name)
        return SimpleNamespace(ok=True, model_dump=lambda: {"ok": True})

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    chat = chat_mod.ManagedGeminiChat(
        _stream_with_tool_calls(
            [SimpleNamespace(name="save_french_note", args={}, id="fc-disabled")],
            "C'est noté.",
        ),
        "system",
        model="gemini-3.5-flash-lite",
    )
    session = _session(chat)

    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert executed == ["save_french_note"]
    assert session.turns_count == 1


def _tool_ctx() -> Any:
    return ToolExecutionContext(
        call_sid="CA123",
        phone_number="+33123456789",
        browser_session_id="sess-1",
    )


class _FakeDb:
    def __init__(self) -> None:
        self.inserted: list[dict[str, Any]] = []

    async def insert_one(self, table: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.inserted.append({"table": table, "payload": payload})
        return {"id": "row-1", "created_at": "2026-01-01T00:00:00Z", **payload}


@pytest.mark.asyncio
async def test_deferred_note_persistence_span_is_child_of_tool_span(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_save_french_note(db, call_sid, mistake, correction, explanation):
        return {"id": "n1", "mistake": mistake, "correction": correction, "explanation": explanation, "created_at": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr("app.father.tools.memory.save_french_note", fake_save_french_note)

    ctx = _tool_ctx()
    db = _FakeDb()
    with start_span("invoke_agent marie", op=observability.OP_INVOKE_AGENT, attributes={"marie.span.kind": "agent"}):
        with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL, attributes={"marie.span.kind": "tool"}) as tool_span:
            result = await execute_tool_call(
                "save_french_note",
                {"mistake": "je suis chaud", "correction": "j'ai chaud", "explanation": "Use avoir chaud."},
                ctx,
                db,
                defer_persistence=True,
                persistence_parent_span=tool_span,
            )
            tool_span_id = tool_span.span_id
        # tool span ended before awaiting persistence
        assert result.ok is True
        assert ctx.pending_tasks
        tool_ended_before_await = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"][0]["ended"]
        await asyncio.gather(*list(ctx.pending_tasks))

    tool = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"][0]
    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert tool_ended_before_await is True
    assert tool["ended"] is True
    assert persist["parent_span_id"] == tool_span_id
    assert persist["parent"] == "gen_ai.execute_tool"
    assert persist["parent"] != "invoke_agent marie"
    assert persist["trace_id"] == tool["trace_id"]
    assert persist["attributes"]["sentry.op"] == observability.OP_PERSISTENCE_OUTCOME
    assert persist["attributes"]["marie.span.kind"] == "persistence"
    assert persist["attributes"]["marie.persistence.kind"] == "french_note"
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_SUCCEEDED
    assert persist["attributes"]["marie.persistence.attempt"] == 1
    assert persist["attributes"]["gen_ai.tool.name"] == "save_french_note"
    assert persist["status"] == observability.SpanStatus.OK
    rendered = json.dumps(rec.spans)
    assert "je suis chaud" not in rendered
    assert "+33123456789" not in rendered
    assert "CA123" not in rendered


@pytest.mark.asyncio
async def test_deferred_fact_and_advice_persistence_spans_succeed(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_update_caller_fact(db, phone_number, **kwargs):
        return {"phone_number": phone_number, **kwargs}

    async def fake_record_caller_advice(db, **kwargs):
        return {"id": "advice-1", **kwargs}

    monkeypatch.setattr("app.father.tools.memory.update_caller_fact", fake_update_caller_fact)
    monkeypatch.setattr("app.father.tools.consequences.record_caller_advice", fake_record_caller_advice)

    ctx = _tool_ctx()
    db = _FakeDb()

    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL, attributes={"marie.span.kind": "tool"}) as tool_span:
        fact_res = await execute_tool_call(
            "update_caller_fact", {"name": "Caleb"}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span,
        )
        fact_parent = tool_span.span_id
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL, attributes={"marie.span.kind": "tool"}) as tool_span2:
        advice_res = await execute_tool_call(
            "log_advice",
            {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "try warm bulbs"},
            ctx,
            db,
            defer_persistence=True,
            persistence_parent_span=tool_span2,
        )
        advice_parent = tool_span2.span_id

    assert fact_res.ok is True
    assert advice_res.ok is True
    await asyncio.gather(*list(ctx.pending_tasks))

    spans = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"]
    assert [s["attributes"]["marie.persistence.kind"] for s in spans] == ["caller_fact", "advice"]
    assert [s["attributes"]["marie.persistence.status"] for s in spans] == ["succeeded", "succeeded"]
    assert [s["parent_span_id"] for s in spans] == [fact_parent, advice_parent]
    assert all(s["status"] == observability.SpanStatus.OK for s in spans)
    rendered = json.dumps(rec.spans)
    assert "Caleb" not in rendered
    assert "try warm bulbs" not in rendered


@pytest.mark.asyncio
async def test_primary_persistence_exception_marks_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def boom(*args, **kwargs):
        raise RuntimeError("DB-SECRET")

    monkeypatch.setattr("app.father.tools.memory.save_french_note", boom)
    monkeypatch.setattr("app.father.tools.memory.update_caller_fact", boom)
    monkeypatch.setattr("app.father.tools.consequences.record_caller_advice", boom)

    ctx = _tool_ctx(); db = _FakeDb()
    for name, args in [
        ("save_french_note", {"mistake": "a", "correction": "b", "explanation": "c"}),
        ("update_caller_fact", {"name": "Caleb"}),
        ("log_advice", {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "q"}),
    ]:
        with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
            res = await execute_tool_call(name, args, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
        assert res.ok is True
    await asyncio.gather(*list(ctx.pending_tasks))

    spans = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"]
    assert len(spans) == 3
    assert all(s["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_FAILED for s in spans)
    assert all(s["status"] == observability.SpanStatus.ERROR for s in spans)
    rendered = json.dumps(rec.spans)
    assert "DB-SECRET" not in rendered


@pytest.mark.asyncio
async def test_secondary_browser_event_failure_marks_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_save_french_note(db, call_sid, mistake, correction, explanation):
        return {"id": "n1", "mistake": mistake, "correction": correction, "explanation": explanation, "created_at": "2026-01-01T00:00:00Z"}

    async def fake_update_caller_fact(db, phone_number, **kwargs):
        return {"ok": True}

    async def fake_record_caller_advice(db, **kwargs):
        return {"id": "a1"}

    monkeypatch.setattr("app.father.tools.memory.save_french_note", fake_save_french_note)
    monkeypatch.setattr("app.father.tools.memory.update_caller_fact", fake_update_caller_fact)
    monkeypatch.setattr("app.father.tools.consequences.record_caller_advice", fake_record_caller_advice)

    class _FailingDb:
        async def insert_one(self, table: str, payload: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("BROWSER-SECRET")

    ctx = _tool_ctx(); db = _FailingDb()
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("save_french_note", {"mistake": "a", "correction": "b", "explanation": "c"}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("update_caller_fact", {"name": "Caleb"}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("log_advice", {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "q"}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
    await asyncio.gather(*list(ctx.pending_tasks))

    spans = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"]
    assert len(spans) == 3
    assert all(s["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_FAILED for s in spans)
    assert all(s["status"] == observability.SpanStatus.ERROR for s in spans)
    rendered = json.dumps(rec.spans)
    assert "BROWSER-SECRET" not in rendered


@pytest.mark.asyncio
async def test_log_advice_missing_table_none_is_failed_and_no_secondary_event(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_record_caller_advice(db, **kwargs):
        return None

    monkeypatch.setattr("app.father.tools.consequences.record_caller_advice", fake_record_caller_advice)

    ctx = _tool_ctx(); db = _FakeDb()
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        res = await execute_tool_call("log_advice", {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "q"}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
    assert res.ok is True
    await asyncio.gather(*list(ctx.pending_tasks))

    spans = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"]
    assert len(spans) == 1
    assert spans[0]["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_FAILED
    assert spans[0]["status"] == observability.SpanStatus.ERROR
    assert db.inserted == []


@pytest.mark.asyncio
async def test_no_persistence_span_for_noop_or_end_call(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    ctx = _tool_ctx(); db = _FakeDb()
    # end_call
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("end_call", {"reason": "bye"}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
    # duplicate note
    ctx.saved_note_keys.add(("m", "c"))
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("save_french_note", {"mistake": "m", "correction": "c", "explanation": "e"}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
    # over cap
    ctx2 = _tool_ctx(); ctx2.notes_saved_count = 8
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("save_french_note", {"mistake": "x", "correction": "y", "explanation": "z"}, ctx2, db, defer_persistence=True, persistence_parent_span=tool_span)
    # empty fact update
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("update_caller_fact", {"name": "   "}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
    # missing db/phone -> not scheduled
    ctx3 = _tool_ctx(); ctx3.phone_number = None
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("update_caller_fact", {"name": "Caleb"}, ctx3, None, defer_persistence=True, persistence_parent_span=tool_span)

    await asyncio.gather(*list(ctx.pending_tasks), *list(ctx2.pending_tasks), *list(ctx3.pending_tasks))
    assert not [s for s in rec.spans if s["name"] == "marie.persistence.outcome"]


@pytest.mark.asyncio
async def test_finalize_timeout_marks_persistence_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def slow_save(*args, **kwargs):
        await asyncio.sleep(10)
        return {"id": "n1", "mistake": "m", "correction": "c", "explanation": "e", "created_at": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr("app.father.tools.memory.save_french_note", slow_save)

    session = _session(FakeChat())
    session.tool_ctx = ToolExecutionContext(call_sid="CA123", phone_number="+33123456789", browser_session_id="sess-1")
    db = _FakeDb()
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("save_french_note", {"mistake": "a", "correction": "b", "explanation": "c"}, session.tool_ctx, db, defer_persistence=True, persistence_parent_span=tool_span)

    real_wait = asyncio.wait

    async def fast_wait(awaitables, timeout=None):
        return await real_wait(awaitables, timeout=0.01)

    monkeypatch.setattr(asyncio, "wait", fast_wait)
    await stream_mod._finalize_session(session, db, _settings(), asyncio.Semaphore(1))

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_TIMEOUT
    assert persist["status"] == observability.SpanStatus.ERROR


@pytest.mark.asyncio
async def test_finalize_external_cancel_propagates_and_marks_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def slow_save(*args, **kwargs):
        await asyncio.sleep(10)
        return {"id": "n1", "mistake": "m", "correction": "c", "explanation": "e", "created_at": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr("app.father.tools.memory.save_french_note", slow_save)

    session = _session(FakeChat())
    session.tool_ctx = ToolExecutionContext(call_sid="CA123", phone_number="+33123456789", browser_session_id="sess-1")
    db = _FakeDb()
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("save_french_note", {"mistake": "a", "correction": "b", "explanation": "c"}, session.tool_ctx, db, defer_persistence=True, persistence_parent_span=tool_span)

    bg_tasks = list(session.tool_ctx.pending_tasks)
    task = asyncio.create_task(stream_mod._finalize_session(session, db, _settings(), asyncio.Semaphore(1)))
    await asyncio.sleep(0.01)
    task.cancel("outer-finalize")
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.gather(*bg_tasks, return_exceptions=True)

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_CANCELLED
    assert persist["status"] == observability.SpanStatus.OK


@pytest.mark.asyncio
async def test_independent_bg_task_cancel_marks_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    started = asyncio.Event()

    async def slow_save(*args, **kwargs):
        started.set()
        await asyncio.sleep(10)
        return {"id": "n1", "mistake": "m", "correction": "c", "explanation": "e", "created_at": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr("app.father.tools.memory.save_french_note", slow_save)

    ctx = _tool_ctx(); db = _FakeDb()
    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as tool_span:
        await execute_tool_call("save_french_note", {"mistake": "a", "correction": "b", "explanation": "c"}, ctx, db, defer_persistence=True, persistence_parent_span=tool_span)
    task = next(iter(ctx.pending_tasks))
    await started.wait()
    task.cancel("independent")
    with pytest.raises(asyncio.CancelledError):
        await task

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_CANCELLED
    assert persist["status"] == observability.SpanStatus.OK


def _fast_initial_wait(monkeypatch: pytest.MonkeyPatch, *, timeout: float = 0.01) -> None:
    real_wait = asyncio.wait
    fast_timeout = timeout

    async def fast_wait(awaitables: Any, timeout: Any = None) -> Any:
        if timeout == 3.0:
            timeout = fast_timeout
        return await real_wait(awaitables, timeout=timeout)

    monkeypatch.setattr(asyncio, "wait", fast_wait)


async def _drain_bg_tasks(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        try:
            await asyncio.wait_for(task, timeout=1.0)
        except (BaseException, Exception):
            pass
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_tool_execution_exactly_once_when_tool_span_instrumentation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    def selective_start_span(**kwargs: Any) -> Any:
        if kwargs.get("name") == "gen_ai.execute_tool":
            raise RuntimeError("SPAN-SECRET")
        return rec.start_span(**kwargs)

    monkeypatch.setattr(observability.sentry_sdk, "start_span", selective_start_span)
    executed: list[str] = []

    async def fake_execute_tool_call(name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None):
        executed.append(name)
        return SimpleNamespace(ok=True, model_dump=lambda: {"ok": True})

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    chat = chat_mod.ManagedGeminiChat(
        _stream_with_tool_calls(
            [SimpleNamespace(name="save_french_note", args={}, id="fc-span-fail")],
            "C'est noté.",
        ),
        "system",
        model="gemini-3.5-flash-lite",
    )
    session = _session(chat)

    await _run_turn_generation(session, "hi", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert executed == ["save_french_note"]
    assert session.turns_count == 1
    assert any(s["name"] == "invoke_agent marie" for s in rec.spans)


@pytest.mark.asyncio
async def test_persistence_db_write_still_happens_when_span_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    def boom(**kwargs: Any) -> None:
        raise RuntimeError("SPAN-SECRET")

    monkeypatch.setattr(observability.sentry_sdk, "start_span", boom)

    async def fake_save_french_note(db, call_sid, mistake, correction, explanation):
        return {
            "id": "n1",
            "mistake": mistake,
            "correction": correction,
            "explanation": explanation,
            "created_at": "2026-01-01T00:00:00Z",
        }

    monkeypatch.setattr("app.father.tools.memory.save_french_note", fake_save_french_note)

    ctx = _tool_ctx()
    db = _FakeDb()
    result = await execute_tool_call(
        "save_french_note",
        {"mistake": "a", "correction": "b", "explanation": "c"},
        ctx,
        db,
        defer_persistence=True,
    )
    assert result.ok is True
    await _drain_bg_tasks(list(ctx.pending_tasks))

    assert [row["table"] for row in db.inserted] == ["browser_events"]


@pytest.mark.asyncio
async def test_non_deferred_advice_none_skips_secondary_browser_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_record_caller_advice(db, **kwargs):
        return None

    monkeypatch.setattr("app.father.tools.consequences.record_caller_advice", fake_record_caller_advice)

    ctx = _tool_ctx()
    db = _FakeDb()
    result = await execute_tool_call(
        "log_advice",
        {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "q"},
        ctx,
        db,
        defer_persistence=False,
    )

    assert result.ok is True
    assert db.inserted == []
    assert ("lighting", "compromise") in ctx.logged_advice_keys


@pytest.mark.asyncio
async def test_suppressed_cancellation_outliving_grace_is_never_succeeded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)
    monkeypatch.setattr(stream_mod, "PERSISTENCE_FINALIZE_CLEANUP_GRACE_SECONDS", 0.01)
    _fast_initial_wait(monkeypatch)

    started = asyncio.Event()

    async def suppress_then_return(*args, **kwargs):
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
        return {"id": "n1", "mistake": "m", "correction": "c", "explanation": "e", "created_at": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr("app.father.tools.memory.save_french_note", suppress_then_return)

    session = _session(FakeChat())
    session.tool_ctx = _tool_ctx()
    db = _FakeDb()
    await execute_tool_call(
        "save_french_note",
        {"mistake": "a", "correction": "b", "explanation": "c"},
        session.tool_ctx,
        db,
        defer_persistence=True,
    )
    bg_task = next(iter(session.tool_ctx.pending_tasks))
    await started.wait()

    await asyncio.wait_for(
        stream_mod._finalize_session(session, db, _settings(), asyncio.Semaphore(1)),
        timeout=0.5,
    )

    task_id = id(bg_task)
    assert task_id in session.tool_ctx.persistence_cancel_reasons
    assert session.tool_ctx.persistence_cancel_reasons[task_id] == PERSISTENCE_CANCEL_REASON_TIMEOUT
    assert task_id in session.tool_ctx.persistence_stragglers

    await _drain_bg_tasks([bg_task])

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_TIMEOUT
    assert persist["status"] == observability.SpanStatus.ERROR
    assert persist["attributes"]["marie.persistence.status"] != observability.PERSISTENCE_STATUS_SUCCEEDED
    assert task_id not in session.tool_ctx.persistence_cancel_reasons
    assert task_id not in session.tool_ctx.persistence_stragglers


@pytest.mark.asyncio
async def test_external_cancel_during_timeout_cleanup_propagates_and_preserves_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)
    monkeypatch.setattr(stream_mod, "PERSISTENCE_FINALIZE_CLEANUP_GRACE_SECONDS", 0.05)
    _fast_initial_wait(monkeypatch)

    started = asyncio.Event()

    async def suppress_then_return(*args, **kwargs):
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)
        return {"id": "n1", "mistake": "m", "correction": "c", "explanation": "e", "created_at": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr("app.father.tools.memory.save_french_note", suppress_then_return)

    session = _session(FakeChat())
    session.tool_ctx = _tool_ctx()
    db = _FakeDb()
    await execute_tool_call(
        "save_french_note",
        {"mistake": "a", "correction": "b", "explanation": "c"},
        session.tool_ctx,
        db,
        defer_persistence=True,
    )
    bg_task = next(iter(session.tool_ctx.pending_tasks))
    await started.wait()

    finalize_task = asyncio.create_task(
        stream_mod._finalize_session(session, db, _settings(), asyncio.Semaphore(1))
    )
    await asyncio.sleep(0.02)
    finalize_task.cancel("outer-during-cleanup")
    with pytest.raises(asyncio.CancelledError):
        await finalize_task

    task_id = id(bg_task)
    assert session.tool_ctx.persistence_cancel_reasons.get(task_id) == PERSISTENCE_CANCEL_REASON_TIMEOUT

    await _drain_bg_tasks([bg_task])

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_TIMEOUT
    assert persist["status"] == observability.SpanStatus.ERROR
    assert task_id not in session.tool_ctx.persistence_cancel_reasons


@pytest.mark.asyncio
async def test_completed_task_exception_is_retrieved_during_finalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[asyncio.Task[None]] = []
    original_retrieve = stream_mod._retrieve_task_exception

    def spy_retrieve(task: asyncio.Task[None]) -> None:
        observed.append(task)
        original_retrieve(task)

    monkeypatch.setattr(stream_mod, "_retrieve_task_exception", spy_retrieve)

    async def boom() -> None:
        raise RuntimeError("BG-SECRET")

    session = _session(FakeChat())
    session.tool_ctx = _tool_ctx()
    task = asyncio.create_task(boom())
    session.tool_ctx.pending_tasks.add(task)
    await asyncio.sleep(0)

    await stream_mod._finalize_session(session, _FakeDb(), _settings(), asyncio.Semaphore(1))

    assert task in observed


@pytest.mark.asyncio
async def test_completed_task_exception_is_retrieved_on_external_cancel_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[asyncio.Task[None]] = []
    original_retrieve = stream_mod._retrieve_task_exception

    def spy_retrieve(task: asyncio.Task[None]) -> None:
        observed.append(task)
        original_retrieve(task)

    monkeypatch.setattr(stream_mod, "_retrieve_task_exception", spy_retrieve)

    async def boom() -> None:
        raise RuntimeError("BG-SECRET")

    async def pending() -> None:
        await asyncio.sleep(10)

    session = _session(FakeChat())
    session.tool_ctx = _tool_ctx()
    failed_task = asyncio.create_task(boom())
    pending_task = asyncio.create_task(pending())
    session.tool_ctx.pending_tasks.update({failed_task, pending_task})
    await asyncio.sleep(0)

    finalize_task = asyncio.create_task(
        stream_mod._finalize_session(session, _FakeDb(), _settings(), asyncio.Semaphore(1))
    )
    await asyncio.sleep(0.01)
    finalize_task.cancel("outer-with-completed-task")
    with pytest.raises(asyncio.CancelledError):
        await finalize_task
    await _drain_bg_tasks([pending_task])

    assert failed_task in observed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "args", "kind"),
    [
        ("save_french_note", {"mistake": "a", "correction": "b", "explanation": "c"}, "french_note"),
        ("update_caller_fact", {"name": "Caleb"}, "caller_fact"),
        (
            "log_advice",
            {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "q"},
            "advice",
        ),
    ],
)
async def test_recorded_timeout_precedes_converted_database_failure(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    args: dict[str, Any],
    kind: str,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)
    started = asyncio.Event()

    async def converted_failure(*args: Any, **kwargs: Any) -> None:
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise RuntimeError("DB-SECRET")

    monkeypatch.setattr("app.father.tools.memory.save_french_note", converted_failure)
    monkeypatch.setattr("app.father.tools.memory.update_caller_fact", converted_failure)
    monkeypatch.setattr("app.father.tools.consequences.record_caller_advice", converted_failure)

    ctx = _tool_ctx()
    db = _FakeDb()
    await execute_tool_call(tool_name, args, ctx, db, defer_persistence=True)
    bg_task = next(iter(ctx.pending_tasks))
    await started.wait()

    ctx.persistence_cancel_reasons[id(bg_task)] = PERSISTENCE_CANCEL_REASON_TIMEOUT
    bg_task.cancel(PERSISTENCE_FINALIZE_TIMEOUT_MARKER)
    with pytest.raises(asyncio.CancelledError):
        await bg_task
    await asyncio.sleep(0)

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.kind"] == kind
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_TIMEOUT
    assert persist["status"] == observability.SpanStatus.ERROR
    assert "DB-SECRET" not in json.dumps(rec.spans)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "args", "kind", "monkeypatch_target"),
    [
        (
            "save_french_note",
            {"mistake": "a", "correction": "b", "explanation": "c"},
            "french_note",
            "app.father.tools.memory.save_french_note",
        ),
        (
            "update_caller_fact",
            {"name": "Caleb"},
            "caller_fact",
            "app.father.tools.memory.update_caller_fact",
        ),
        (
            "log_advice",
            {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "q"},
            "advice",
            "app.father.tools.consequences.record_caller_advice",
        ),
    ],
)
async def test_recorded_ordinary_cancel_precedes_converted_database_failure(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    args: dict[str, Any],
    kind: str,
    monkeypatch_target: str,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)
    started = asyncio.Event()

    async def converted_failure(*args: Any, **kwargs: Any) -> None:
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise RuntimeError("DB-SECRET")

    monkeypatch.setattr(monkeypatch_target, converted_failure)

    ctx = _tool_ctx()
    db = _FakeDb()
    await execute_tool_call(tool_name, args, ctx, db, defer_persistence=True)
    bg_task = next(iter(ctx.pending_tasks))
    await started.wait()

    ctx.persistence_cancel_reasons[id(bg_task)] = PERSISTENCE_CANCEL_REASON_CANCELLED
    bg_task.cancel("ordinary-cancel")
    with pytest.raises(asyncio.CancelledError):
        await bg_task
    await asyncio.sleep(0)

    assert id(bg_task) not in ctx.pending_tasks
    assert id(bg_task) not in ctx.persistence_cancel_reasons
    assert id(bg_task) not in ctx.persistence_stragglers

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.kind"] == kind
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_CANCELLED
    assert persist["status"] == observability.SpanStatus.OK
    assert persist["attributes"]["marie.persistence.status"] != observability.PERSISTENCE_STATUS_FAILED
    assert "DB-SECRET" not in json.dumps(rec.spans)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "args", "kind", "monkeypatch_target"),
    [
        (
            "save_french_note",
            {"mistake": "a", "correction": "b", "explanation": "c"},
            "french_note",
            "app.father.tools.memory.save_french_note",
        ),
        (
            "update_caller_fact",
            {"name": "Caleb"},
            "caller_fact",
            "app.father.tools.memory.update_caller_fact",
        ),
        (
            "log_advice",
            {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "q"},
            "advice",
            "app.father.tools.consequences.record_caller_advice",
        ),
    ],
)
async def test_suppressed_ordinary_cancellation_returning_success_is_never_succeeded(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    args: dict[str, Any],
    kind: str,
    monkeypatch_target: str,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)
    monkeypatch.setattr(stream_mod, "PERSISTENCE_FINALIZE_CLEANUP_GRACE_SECONDS", 0.01)
    _fast_initial_wait(monkeypatch, timeout=0.05)

    started = asyncio.Event()

    async def suppress_then_return(*args: Any, **kwargs: Any) -> Any:
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
        if kind == "advice":
            return {"id": "advice-1"}
        return {
            "id": "row-1",
            "mistake": "m",
            "correction": "c",
            "explanation": "e",
            "created_at": "2026-01-01T00:00:00Z",
        }

    monkeypatch.setattr(monkeypatch_target, suppress_then_return)

    session = _session(FakeChat())
    session.tool_ctx = _tool_ctx()
    db = _FakeDb()
    result = await execute_tool_call(tool_name, args, session.tool_ctx, db, defer_persistence=True)
    bg_task = next(iter(session.tool_ctx.pending_tasks))
    await started.wait()

    assert result.ok is True

    finalize_task = asyncio.create_task(
        stream_mod._finalize_session(session, db, _settings(), asyncio.Semaphore(1))
    )
    await asyncio.sleep(0.01)
    finalize_task.cancel("outer-ordinary-cancel")
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(finalize_task, timeout=0.5)

    task_id = id(bg_task)
    assert task_id in session.tool_ctx.persistence_cancel_reasons
    assert session.tool_ctx.persistence_cancel_reasons[task_id] == PERSISTENCE_CANCEL_REASON_CANCELLED
    assert task_id in session.tool_ctx.persistence_stragglers

    await _drain_bg_tasks([bg_task])

    assert task_id not in session.tool_ctx.pending_tasks
    assert task_id not in session.tool_ctx.persistence_cancel_reasons
    assert task_id not in session.tool_ctx.persistence_stragglers

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.kind"] == kind
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_CANCELLED
    assert persist["status"] == observability.SpanStatus.OK
    assert persist["attributes"]["marie.persistence.status"] != observability.PERSISTENCE_STATUS_SUCCEEDED


@pytest.mark.asyncio
async def test_ordinary_cancel_cleanup_then_external_cancel_propagates_and_preserves_ordinary_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)
    monkeypatch.setattr(stream_mod, "PERSISTENCE_FINALIZE_CLEANUP_GRACE_SECONDS", 0.05)
    _fast_initial_wait(monkeypatch, timeout=0.05)

    started = asyncio.Event()

    async def suppress_then_return(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.2)
        return {"id": "n1", "mistake": "m", "correction": "c", "explanation": "e", "created_at": "2026-01-01T00:00:00Z"}

    monkeypatch.setattr("app.father.tools.memory.save_french_note", suppress_then_return)

    session = _session(FakeChat())
    session.tool_ctx = _tool_ctx()
    db = _FakeDb()
    await execute_tool_call(
        "save_french_note",
        {"mistake": "a", "correction": "b", "explanation": "c"},
        session.tool_ctx,
        db,
        defer_persistence=True,
    )
    bg_task = next(iter(session.tool_ctx.pending_tasks))
    await started.wait()

    finalize_task = asyncio.create_task(
        stream_mod._finalize_session(session, db, _settings(), asyncio.Semaphore(1))
    )
    await asyncio.sleep(0.01)
    finalize_task.cancel("outer-initial")

    for _ in range(1000):
        if session.tool_ctx.persistence_cancel_reasons.get(id(bg_task)) is not None:
            break
        await asyncio.sleep(0)
    assert session.tool_ctx.persistence_cancel_reasons.get(id(bg_task)) == PERSISTENCE_CANCEL_REASON_CANCELLED

    finalize_task.cancel("outer-during-cleanup")

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(finalize_task, timeout=0.5)

    task_id = id(bg_task)
    assert not bg_task.done()
    assert session.tool_ctx.persistence_cancel_reasons.get(task_id) == PERSISTENCE_CANCEL_REASON_CANCELLED

    await _drain_bg_tasks([bg_task])

    assert task_id not in session.tool_ctx.pending_tasks
    assert task_id not in session.tool_ctx.persistence_cancel_reasons
    assert task_id not in session.tool_ctx.persistence_stragglers

    persist = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"][0]
    assert persist["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_CANCELLED
    assert persist["attributes"]["marie.persistence.status"] != observability.PERSISTENCE_STATUS_TIMEOUT
    assert persist["status"] == observability.SpanStatus.OK


@pytest.mark.asyncio
async def test_conversation_id_propagates_to_model_and_tool_spans_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    class _FakeDb:
        async def insert_one(self, table: str, payload: dict[str, Any]) -> dict[str, Any]:
            return {
                "id": "note-1",
                "mistake": payload.get("mistake", ""),
                "correction": payload.get("correction", ""),
                "explanation": payload.get("explanation", ""),
                "created_at": "2026-12-24T00:00:00+00:00",
            }

        async def select_one(self, table: str, filters: dict[str, Any] | None = None) -> dict[str, Any]:
            return {"phone_number": "+33123456789"}

    calls = {"n": 0}

    async def stream_fn(contents, instruction):
        calls["n"] += 1
        n = calls["n"]

        async def _gen():
            if n == 1:
                yield SimpleNamespace(
                    text="",
                    usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=5, total_token_count=15),
                    candidates=[],
                    function_calls=[
                        SimpleNamespace(
                            name="save_french_note",
                            args={
                                "mistake": "SECRET-MISTAKE",
                                "correction": "SECRET-CORRECTION",
                                "explanation": "SECRET-EXPLANATION",
                            },
                            id="fc-conv-1",
                        )
                    ],
                )
            elif n == 2:
                yield SimpleNamespace(
                    text="Noté.",
                    usage_metadata=SimpleNamespace(prompt_token_count=12, candidates_token_count=3, total_token_count=15),
                    candidates=[],
                    function_calls=None,
                )
            else:
                yield SimpleNamespace(
                    text="Très bien.",
                    usage_metadata=SimpleNamespace(prompt_token_count=14, candidates_token_count=4, total_token_count=18),
                    candidates=[],
                    function_calls=None,
                )

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    settings = _settings()
    expected_cid = observability.conversation_id_from_call_sid(
        call_sid="CA123",
        secret=settings.APP_SECRET_KEY,
    )
    sem = asyncio.Semaphore(1)
    db = _FakeDb()

    await _run_turn_generation(session, "secret-prompt-1", db, settings, sem, lambda s, c: None)
    await _drain_bg_tasks(list(session.tool_ctx.pending_tasks))
    assert chat.span_attributes_provider is None

    session.history.append({"role": "user", "text": "secret-prompt-1"})
    session.history.append({"role": "assistant", "text": "Noté."})
    await _run_turn_generation(session, "secret-prompt-2", db, settings, sem, lambda s, c: None)
    assert chat.span_attributes_provider is None

    model_spans = [s for s in rec.spans if s["name"] == "gen_ai.generate_content"]
    assert [s["attributes"].get("marie.gemini.request_kind") for s in model_spans] == [
        "initial",
        "tool_result",
        "continuation",
    ]
    tool_spans = [s for s in rec.spans if s["name"] == "gen_ai.execute_tool"]
    agent_spans = [s for s in rec.spans if s["name"] == "invoke_agent marie"]
    persist_spans = [s for s in rec.spans if s["name"] == "marie.persistence.outcome"]

    assert len(agent_spans) == 2
    assert len(tool_spans) == 1
    assert len(persist_spans) == 1

    for span in agent_spans + model_spans + tool_spans:
        assert span["attributes"].get(observability.GEN_AI_CONVERSATION_ID) == expected_cid

    # Persistence spans remain unchanged in Stage 3G.5.
    assert observability.GEN_AI_CONVERSATION_ID not in persist_spans[0]["attributes"]

    rendered = json.dumps(rec.spans)
    for sensitive in (
        "CA123",
        "+33123456789",
        "test-secret",
        "secret-prompt-1",
        "secret-prompt-2",
        "SECRET-MISTAKE",
        "SECRET-CORRECTION",
        "SECRET-EXPLANATION",
        "fc-conv-1",
        "Noté.",
        "Très bien.",
    ):
        assert sensitive not in rendered


@pytest.mark.asyncio
async def test_concurrent_calls_propagate_distinct_conversation_ids_without_leakage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import contextvars

    current_call: contextvars.ContextVar[str] = contextvars.ContextVar("current_call", default="")
    tagged_spans: list[tuple[str, dict[str, Any]]] = []
    rec = SpanRecorder()

    @contextmanager
    def tagging_start_span(*, name: str, attributes: Any = None, parent_span: Any = None):
        owner = current_call.get()
        with rec.start_span(name=name, attributes=attributes, parent_span=parent_span) as span:
            tagged_spans.append((owner, rec.spans[-1]))
            yield span

    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", tagging_start_span)

    async def fake_execute_tool_call(
        name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None
    ):
        return SimpleNamespace(model_dump=lambda: {"ok": True}, ok=True)

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)

    settings = _settings()
    both_entered = asyncio.Event()
    entered_count = {"n": 0}

    def make_chat(label: str) -> chat_mod.ManagedGeminiChat:
        turn = {"n": 0}

        async def stream_fn(contents, instruction):
            turn["n"] += 1
            n = turn["n"]
            if n == 1:
                entered_count["n"] += 1
                if entered_count["n"] == 2:
                    both_entered.set()
                await asyncio.wait_for(both_entered.wait(), timeout=2.0)

            async def _gen():
                if n == 1:
                    yield SimpleNamespace(
                        text="",
                        usage_metadata=SimpleNamespace(prompt_token_count=5, candidates_token_count=2, total_token_count=7),
                        candidates=[],
                        function_calls=[
                            SimpleNamespace(
                                name="save_french_note",
                                args={"mistake": f"SECRET-{label}"},
                                id=f"fc-{label}",
                            )
                        ],
                    )
                else:
                    yield SimpleNamespace(
                        text=f"Reply {label}.",
                        usage_metadata=SimpleNamespace(prompt_token_count=6, candidates_token_count=2, total_token_count=8),
                        candidates=[],
                        function_calls=None,
                    )

            return _gen()

        return chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")

    session_a = CallSession(call_sid="CA-CONCURRENT-A", phone="+33100000001", direction="inbound")
    session_a.websocket = FakeWebSocket()  # type: ignore[assignment]
    session_a.gemini_chat = make_chat("A")

    session_b = CallSession(call_sid="CA-CONCURRENT-B", phone="+33100000002", direction="inbound")
    session_b.websocket = FakeWebSocket()  # type: ignore[assignment]
    session_b.gemini_chat = make_chat("B")

    async def run_one(label: str, session: CallSession) -> None:
        token = current_call.set(label)
        try:
            await _run_turn_generation(
                session, f"prompt-{label}", None, settings, asyncio.Semaphore(1), lambda s, c: None
            )
        finally:
            current_call.reset(token)

    await asyncio.gather(run_one("A", session_a), run_one("B", session_b))

    cid_a = observability.conversation_id_from_call_sid(
        call_sid="CA-CONCURRENT-A", secret=settings.APP_SECRET_KEY
    )
    cid_b = observability.conversation_id_from_call_sid(
        call_sid="CA-CONCURRENT-B", secret=settings.APP_SECRET_KEY
    )
    assert cid_a != cid_b

    spans_a = [s for owner, s in tagged_spans if owner == "A"]
    spans_b = [s for owner, s in tagged_spans if owner == "B"]
    assert [s["name"] for s in spans_a] == [
        "invoke_agent marie",
        "gen_ai.generate_content",
        "gen_ai.execute_tool",
        "gen_ai.generate_content",
    ]
    assert [s["name"] for s in spans_b] == [
        "invoke_agent marie",
        "gen_ai.generate_content",
        "gen_ai.execute_tool",
        "gen_ai.generate_content",
    ]
    for span in spans_a:
        assert span["attributes"].get(observability.GEN_AI_CONVERSATION_ID) == cid_a
        assert span["attributes"].get(observability.GEN_AI_CONVERSATION_ID) != cid_b
    for span in spans_b:
        assert span["attributes"].get(observability.GEN_AI_CONVERSATION_ID) == cid_b
        assert span["attributes"].get(observability.GEN_AI_CONVERSATION_ID) != cid_a

    assert session_a.gemini_chat.span_attributes_provider is None
    assert session_b.gemini_chat.span_attributes_provider is None

    rendered = json.dumps(rec.spans)
    for sensitive in (
        "CA-CONCURRENT-A",
        "CA-CONCURRENT-B",
        "+33100000001",
        "+33100000002",
        "SECRET-A",
        "SECRET-B",
        "fc-A",
        "fc-B",
        "prompt-A",
        "prompt-B",
        "test-secret",
    ):
        assert sensitive not in rendered


@pytest.mark.asyncio
@pytest.mark.parametrize("secret_value", ["", "   "])
async def test_missing_secret_safely_omits_conversation_id_and_does_not_leak_prior_turn(
    monkeypatch: pytest.MonkeyPatch,
    secret_value: str,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_execute_tool_call(
        name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None
    ):
        return SimpleNamespace(model_dump=lambda: {"ok": True}, ok=True)

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)

    turn = {"n": 0}

    async def stream_fn(contents, instruction):
        turn["n"] += 1
        n = turn["n"]

        async def _gen():
            if n == 1:
                yield SimpleNamespace(
                    text="Salut.",
                    usage_metadata=SimpleNamespace(prompt_token_count=4, candidates_token_count=2, total_token_count=6),
                    candidates=[],
                    function_calls=None,
                )
            elif n == 2:
                yield SimpleNamespace(
                    text="",
                    usage_metadata=SimpleNamespace(prompt_token_count=5, candidates_token_count=2, total_token_count=7),
                    candidates=[],
                    function_calls=[SimpleNamespace(name="save_french_note", args={"mistake": "x"}, id="fc-nosec")],
                )
            else:
                yield SimpleNamespace(
                    text="OK.",
                    usage_metadata=SimpleNamespace(prompt_token_count=6, candidates_token_count=1, total_token_count=7),
                    candidates=[],
                    function_calls=None,
                )

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    valid_settings = _settings()
    missing_secret_settings = Settings(
        APP_ENV="development",
        APP_SECRET_KEY=secret_value,
        PUBLIC_BASE_URL="http://localhost:8000",
        GEMINI_API_KEY="x",
        TWILIO_ACCOUNT_SID="AC123",
        TWILIO_AUTH_TOKEN="token",
        TWILIO_PHONE_NUMBER="+15551234567",
    )

    # Turn 1 with valid secret, then provider must be restored to None.
    await _run_turn_generation(session, "first", None, valid_settings, asyncio.Semaphore(1), lambda s, c: None)
    assert chat.span_attributes_provider is None
    turn1_count = len(rec.spans)
    prior_cid = observability.conversation_id_from_call_sid(
        call_sid="CA123", secret=valid_settings.APP_SECRET_KEY
    )
    assert all(
        s["attributes"].get(observability.GEN_AI_CONVERSATION_ID) == prior_cid
        for s in rec.spans[:turn1_count]
    )

    # Turn 2 without secret must omit conversation ID on agent, model, and tool spans.
    session.history.append({"role": "user", "text": "first"})
    session.history.append({"role": "assistant", "text": "Salut."})
    await _run_turn_generation(
        session, "second", None, missing_secret_settings, asyncio.Semaphore(1), lambda s, c: None
    )
    assert chat.span_attributes_provider is None

    turn2_spans = rec.spans[turn1_count:]
    assert [s["name"] for s in turn2_spans] == [
        "invoke_agent marie",
        "gen_ai.generate_content",
        "gen_ai.execute_tool",
        "gen_ai.generate_content",
    ]
    for span in turn2_spans:
        assert observability.GEN_AI_CONVERSATION_ID not in span["attributes"]
    assert "CA123" not in json.dumps(turn2_spans)
    assert "fc-nosec" not in json.dumps(turn2_spans)


@pytest.mark.asyncio
async def test_hmac_failure_omits_conversation_id_without_raw_call_sid_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    def boom(*, call_sid: str, secret: str) -> str:
        raise RuntimeError("hmac-boom")

    monkeypatch.setattr(stream_mod, "conversation_id_from_call_sid", boom)

    async def fake_execute_tool_call(
        name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None
    ):
        return SimpleNamespace(model_dump=lambda: {"ok": True}, ok=True)

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)

    step = {"n": 0}

    async def stream_fn(contents, instruction):
        step["n"] += 1
        n = step["n"]

        async def _gen():
            if n == 1:
                yield SimpleNamespace(
                    text="",
                    usage_metadata=SimpleNamespace(prompt_token_count=3, candidates_token_count=2, total_token_count=5),
                    candidates=[],
                    function_calls=[SimpleNamespace(name="save_french_note", args={"mistake": "x"}, id="fc-err")],
                )
            else:
                yield SimpleNamespace(
                    text="Bien.",
                    usage_metadata=SimpleNamespace(prompt_token_count=4, candidates_token_count=1, total_token_count=5),
                    candidates=[],
                    function_calls=None,
                )

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)

    await _run_turn_generation(session, "bonjour", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert [s["name"] for s in rec.spans] == [
        "invoke_agent marie",
        "gen_ai.generate_content",
        "gen_ai.execute_tool",
        "gen_ai.generate_content",
    ]
    for span in rec.spans:
        assert observability.GEN_AI_CONVERSATION_ID not in span["attributes"]
        assert span["status"] == observability.SpanStatus.OK
    rendered = json.dumps(rec.spans)
    assert "CA123" not in rendered
    assert "hmac-boom" not in rendered
    assert "fc-err" not in rendered


@pytest.mark.asyncio
async def test_caller_turn_span_has_independent_timing_and_attrs(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(text="Salut.", usage_metadata=None, candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    timing = stream_mod.TurnTiming(turn_index=1, caller_prompt_received=100.0)
    session.turn_timings[1] = timing

    # deterministic monotonic clock for timing marks
    ticks = iter([100.2, 100.5, 100.8, 101.0, 101.2, 101.4, 101.6, 101.8, 102.0, 102.2, 102.4])
    monkeypatch.setattr(stream_mod.time, "monotonic", lambda: next(ticks, 102.4))

    await _run_turn_generation(
        session,
        "bonjour",
        None,
        _settings(),
        asyncio.Semaphore(1),
        lambda s, c: None,
        turn_timing=timing,
        turn_index=1,
    )

    turn_span = [s for s in rec.spans if s["name"] == "marie.caller_turn"][0]
    agent_span = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    assert turn_span["parent"] is None
    assert agent_span["parent"] == "marie.caller_turn"
    assert turn_span["attributes"]["gen_ai.conversation.id"] == agent_span["attributes"]["gen_ai.conversation.id"]
    assert turn_span["attributes"]["marie.turn.index"] == 1
    assert turn_span["attributes"]["marie.turn.outcome"] == "completed"
    # durations are present and non-negative; exact values depend on monotonic call order
    for key in [
        "marie.prompt_to_agent_start_ms",
        "marie.prompt_to_first_model_output_ms",
        "marie.first_model_output_to_first_response_frame_ms",
        "marie.prompt_to_first_response_frame_ms",
        "marie.turn_generation_duration_ms",
    ]:
        assert isinstance(turn_span["attributes"][key], int)
        assert turn_span["attributes"][key] >= 0
    assert turn_span["attributes"]["marie.prompt_to_first_response_frame_ms"] >= turn_span["attributes"]["marie.prompt_to_first_model_output_ms"]
    rendered = json.dumps(rec.spans)
    assert "bonjour" not in rendered
    assert "Salut." not in rendered
    assert "+33123456789" not in rendered


@pytest.mark.asyncio
async def test_caller_turn_span_missing_milestones_does_not_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            # no text delta => no first_model_token / no first_response_frame_sent
            if False:
                yield None
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    timing = stream_mod.TurnTiming(turn_index=2, caller_prompt_received=200.0)
    # Deterministic monotonic clock; never goes backwards.
    ticks = iter([200.5, 200.6, 200.7, 200.8, 200.9, 201.0])
    monkeypatch.setattr(stream_mod.time, "monotonic", lambda: next(ticks, 201.0))

    await _run_turn_generation(
        session,
        "hello",
        None,
        _settings(),
        asyncio.Semaphore(1),
        lambda s, c: None,
        turn_timing=timing,
        turn_index=2,
    )

    turn_span = [s for s in rec.spans if s["name"] == "marie.caller_turn"][0]
    # no model token => token-derived metrics must be absent (no misleading values)
    assert "marie.prompt_to_first_model_output_ms" not in turn_span["attributes"]
    assert "marie.first_model_output_to_first_response_frame_ms" not in turn_span["attributes"]
    # Fallback frame is not Gemini-generated response text, so no per-turn first-response milestone.
    assert "marie.prompt_to_first_response_frame_ms" not in turn_span["attributes"]
    assert timing.first_response_frame_sent is None
    # generation completed still recorded
    assert "marie.turn_generation_duration_ms" in turn_span["attributes"]
    assert turn_span["attributes"]["marie.turn.outcome"] == "failed"
    assert turn_span["status"] == observability.SpanStatus.ERROR


@pytest.mark.asyncio
async def test_fallback_frame_does_not_mark_per_turn_first_response(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            raise RuntimeError("boom")
            yield  # pragma: no cover
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    timing = stream_mod.TurnTiming(turn_index=1, caller_prompt_received=10.0)
    ticks = iter([10.1, 10.2, 10.3, 10.4, 10.5, 10.6])
    monkeypatch.setattr(stream_mod.time, "monotonic", lambda: next(ticks, 10.6))

    await _run_turn_generation(session, "hello", None, _settings(), asyncio.Semaphore(1), lambda s, c: None, turn_timing=timing, turn_index=1)

    turn_span = [s for s in rec.spans if s["name"] == "marie.caller_turn"][0]
    assert timing.first_model_token is None
    assert timing.first_response_frame_sent is None
    assert "marie.prompt_to_first_response_frame_ms" not in turn_span["attributes"]
    assert turn_span["attributes"]["marie.turn.outcome"] == "failed"
    # Call-level marker may be set by fallback send for legacy logging semantics.
    assert session.timings.get("first_audio") is not None



@pytest.mark.asyncio
async def test_multiple_caller_turns_get_independent_contexts_same_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(text="ok", usage_metadata=None, candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)

    t1 = stream_mod.TurnTiming(turn_index=1, caller_prompt_received=10.0)
    t2 = stream_mod.TurnTiming(turn_index=2, caller_prompt_received=20.0)
    session.turn_timings[1] = t1
    session.turn_timings[2] = t2

    seq = iter([10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 10.8, 20.1, 20.2, 20.3, 20.4, 20.5, 20.6, 20.7, 20.8])
    monkeypatch.setattr(stream_mod.time, "monotonic", lambda: next(seq, 20.8))

    await _run_turn_generation(session, "first", None, _settings(), asyncio.Semaphore(1), lambda s, c: None, turn_timing=t1, turn_index=1)
    # simulate normal post-turn state
    session.history.append({"role": "caller", "text": "first"})
    session.history.append({"role": "assistant", "text": "ok"})
    await _run_turn_generation(session, "second", None, _settings(), asyncio.Semaphore(1), lambda s, c: None, turn_timing=t2, turn_index=2)

    turn_spans = [s for s in rec.spans if s["name"] == "marie.caller_turn"]
    assert len(turn_spans) == 2
    assert turn_spans[0]["attributes"]["marie.turn.index"] == 1
    assert turn_spans[1]["attributes"]["marie.turn.index"] == 2
    assert turn_spans[0]["attributes"]["gen_ai.conversation.id"] == turn_spans[1]["attributes"]["gen_ai.conversation.id"]
    assert turn_spans[0]["attributes"]["gen_ai.conversation.id"] != "CA123"
    # independent contexts: no shared mutation / no reuse
    assert t1 is not t2
    assert t1.agent_turn_started != t2.agent_turn_started
    assert t1.first_model_token != t2.first_model_token
    assert t1.generation_completed != t2.generation_completed
    assert t1.caller_prompt_received == 10.0
    assert t2.caller_prompt_received == 20.0


@pytest.mark.asyncio
async def test_caller_turn_span_interrupted_preserves_cancel_and_no_prompt_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def stream_fn(contents, instruction):
        async def _gen():
            await asyncio.sleep(10)
            yield SimpleNamespace(text="never", usage_metadata=None, candidates=[], function_calls=None)
        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    timing = stream_mod.TurnTiming(turn_index=1, caller_prompt_received=50.0)
    session.turn_timings[1] = timing
    ticks = iter([50.1, 50.2, 50.3, 50.4, 50.5, 50.6])
    monkeypatch.setattr(stream_mod.time, "monotonic", lambda: next(ticks, 50.6))
    task = asyncio.create_task(
        _run_turn_generation(session, "secret prompt", None, _settings(), asyncio.Semaphore(1), lambda s, c: None, turn_timing=timing, turn_index=1)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    turn_span = [s for s in rec.spans if s["name"] == "marie.caller_turn"][0]
    agent_span = [s for s in rec.spans if s["name"] == "invoke_agent marie"][0]
    assert turn_span["attributes"]["marie.turn.outcome"] == "interrupted"
    assert turn_span["status"] == observability.SpanStatus.OK
    assert agent_span["attributes"]["marie.turn.outcome"] == "interrupted"
    assert "marie.turn_generation_duration_ms" in turn_span["attributes"]
    rendered = json.dumps(rec.spans)
    assert "secret prompt" not in rendered
    assert "+33123456789" not in rendered


@pytest.mark.asyncio
async def test_caller_turn_outgoing_sentry_envelope_contains_all_six_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_items: list[dict[str, Any]] = []

    class DummyTransport(observability.sentry_sdk.Transport):
        def capture_envelope(self, envelope: Any) -> None:
            for item in envelope.items:
                if item.type == "span":
                    captured_items.extend(item.payload.json.get("items", []))

        def flush(self, timeout: float | None = None, callback: Any = None) -> None:
            return None

    observability.sentry_sdk.init(
        dsn="https://public@example.invalid/1",
        traces_sample_rate=1.0,
        auto_enabling_integrations=False,
        default_integrations=False,
        integrations=[],
        transport=DummyTransport(),
        max_request_body_size="never",
    )
    monkeypatch.setattr(observability, "_INITIALIZED", True)
    monkeypatch.setattr(observability, "_INITIALIZATION_FAILED", False)

    async def stream_fn(contents, instruction):
        async def _gen():
            yield SimpleNamespace(text="Salut.", usage_metadata=None, candidates=[], function_calls=None)

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    timing = stream_mod.TurnTiming(turn_index=3, caller_prompt_received=100.0)
    session.turn_timings[3] = timing
    ticks = iter([100.1, 100.3, 100.5, 100.7, 100.9, 101.1, 101.3])
    monkeypatch.setattr(stream_mod.time, "monotonic", lambda: next(ticks, 101.3))

    await _run_turn_generation(
        session,
        "secret-bonjour",
        None,
        _settings(),
        asyncio.Semaphore(1),
        lambda s, c: None,
        turn_timing=timing,
        turn_index=3,
    )
    observability.sentry_sdk.flush()

    turn_items = [item for item in captured_items if item.get("name") == "marie.caller_turn"]
    assert len(turn_items) == 1
    attrs = turn_items[0]["attributes"]
    expected_keys = (
        "marie.turn.index",
        "marie.prompt_to_agent_start_ms",
        "marie.prompt_to_first_model_output_ms",
        "marie.first_model_output_to_first_response_frame_ms",
        "marie.prompt_to_first_response_frame_ms",
        "marie.turn_generation_duration_ms",
    )
    for key in expected_keys:
        assert key in attrs, f"Missing outgoing attribute: {key}"
        assert attrs[key]["type"] == "integer"
        assert isinstance(attrs[key]["value"], int)
        assert attrs[key]["value"] >= 0
    assert attrs["marie.turn.index"]["value"] == 3
    assert attrs["marie.turn.outcome"] == {"value": "completed", "type": "string"}
    rendered = json.dumps(captured_items)
    assert "secret-bonjour" not in rendered
    assert "Salut." not in rendered
    assert "CA123" not in rendered


@pytest.mark.asyncio
async def test_503_before_any_text_retries_once_and_preserves_history() -> None:
    attempts = 0
    seen_contents: list[Any] = []

    async def stream_fn(contents, instruction):
        nonlocal attempts
        attempts += 1
        seen_contents.append(contents)

        async def _gen():
            if attempts == 1:
                raise RuntimeError("503 UNAVAILABLE")
                yield  # pragma: no cover
            yield SimpleNamespace(text="Coucou!", usage_metadata=None, candidates=[], function_calls=None)

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)

    await _run_turn_generation(session, "Allô?", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert attempts == 2
    assert session.consecutive_failures == 0
    assert session.gemini_failures == 0
    sent_texts = [p.text for p in seen_contents[1][0].parts]
    assert sent_texts == ["Allô?"]
    assert "".join(m["token"] for m in session.websocket.sent if m.get("type") == "text") == "Coucou!"


@pytest.mark.asyncio
async def test_503_after_one_buffered_unsent_chunk_retries_and_discards_partial_text() -> None:
    attempts = 0
    seen_contents: list[Any] = []

    async def stream_fn(contents, instruction):
        nonlocal attempts
        attempts += 1
        seen_contents.append(contents)

        async def _gen():
            if attempts == 1:
                # First sentence is buffered in sender._pending; trailing fragment stays in chunker._buf.
                yield SimpleNamespace(text="Partial first. trailing", usage_metadata=None, candidates=[], function_calls=None)
                raise RuntimeError("503 UNAVAILABLE")
            yield SimpleNamespace(text="Fresh clean reply.", usage_metadata=None, candidates=[], function_calls=None)

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)

    await _run_turn_generation(session, "Ça va?", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert attempts == 2
    assert session.consecutive_failures == 0
    assert session.gemini_failures == 0
    assert [p.text for p in seen_contents[1][0].parts] == ["Ça va?"]
    spoken = "".join(m["token"] for m in session.websocket.sent if m.get("type") == "text")
    assert spoken == "Fresh clean reply."
    assert "Partial" not in spoken
    assert "trailing" not in spoken


@pytest.mark.asyncio
async def test_503_after_text_reached_twilio_does_not_retry() -> None:
    attempts = 0

    async def stream_fn(contents, instruction):
        nonlocal attempts
        attempts += 1

        async def _gen():
            # Two sentences: first chunk is sent to Twilio WS, second stays buffered.
            yield SimpleNamespace(text="First sentence. Second sentence.", usage_metadata=None, candidates=[], function_calls=None)
            raise RuntimeError("503 UNAVAILABLE")

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)

    await _run_turn_generation(session, "Dis-moi.", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert attempts == 1
    assert session.consecutive_failures == 1
    assert session.gemini_failures == 1
    texts = [m["token"] for m in session.websocket.sent if m.get("type") == "text"]
    assert texts[0].startswith("First sentence.")
    assert texts[-1] == stream_mod.FALLBACK_LINES[0]


@pytest.mark.asyncio
async def test_503_second_failure_exhausts_retry_and_sends_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)
    attempts = 0

    async def stream_fn(contents, instruction):
        nonlocal attempts
        attempts += 1

        async def _gen():
            yield SimpleNamespace(text="Buffered start.", usage_metadata=None, candidates=[], function_calls=None)
            raise RuntimeError("503 UNAVAILABLE")

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    timing = stream_mod.TurnTiming(turn_index=1, caller_prompt_received=1.0)

    await _run_turn_generation(
        session,
        "Hello?",
        None,
        _settings(),
        asyncio.Semaphore(1),
        lambda s, c: None,
        turn_timing=timing,
        turn_index=1,
    )

    assert attempts == 2
    assert session.consecutive_failures == 1
    assert session.gemini_failures == 1
    texts = [m["token"] for m in session.websocket.sent if m.get("type") == "text"]
    assert texts == [stream_mod.FALLBACK_LINES[0]]
    turn_span = [s for s in rec.spans if s["name"] == "marie.caller_turn"][0]
    assert turn_span["attributes"]["marie.turn.outcome"] == "failed"
    assert turn_span["status"] == observability.SpanStatus.ERROR


@pytest.mark.asyncio
async def test_503_on_tool_result_with_buffered_chunk_retries_without_losing_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_execute_tool_call(
        name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None
    ):
        return SimpleNamespace(model_dump=lambda: {"ok": True}, ok=True)

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)
    step = 0

    async def stream_fn(contents, instruction):
        nonlocal step
        step += 1
        current = step

        async def _gen():
            if current == 1:
                yield SimpleNamespace(
                    text="",
                    usage_metadata=None,
                    candidates=[],
                    function_calls=[SimpleNamespace(name="save_french_note", args={"mistake": "x"}, id="fc-retry")],
                )
            elif current == 2:
                yield SimpleNamespace(text="Old partial.", usage_metadata=None, candidates=[], function_calls=None)
                raise RuntimeError("503 UNAVAILABLE")
            else:
                yield SimpleNamespace(text="Noté proprement.", usage_metadata=None, candidates=[], function_calls=None)

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)

    await _run_turn_generation(session, "Comment?", None, _settings(), asyncio.Semaphore(1), lambda s, c: None)

    assert step == 3
    assert session.gemini_failures == 0
    spoken = "".join(m["token"] for m in session.websocket.sent if m.get("type") == "text")
    assert spoken == "Noté proprement."
    assert "Old partial" not in spoken


@pytest.mark.asyncio
async def test_turn_generation_duration_excludes_end_call_hangup_and_finalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rec = SpanRecorder()
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", rec.start_span)

    async def fake_execute_tool_call(
        name, args, ctx, db, *, defer_persistence=False, persistence_parent_span=None
    ):
        ctx.hangup_after_speech = True
        return SimpleNamespace(model_dump=lambda: {"ok": True}, ok=True)

    monkeypatch.setattr(stream_mod, "execute_tool_call", fake_execute_tool_call)

    clock = {"t": 100.0}

    def fake_monotonic() -> float:
        return clock["t"]

    monkeypatch.setattr(stream_mod.time, "monotonic", fake_monotonic)

    async def fake_end_call_cleanly(*args, **kwargs) -> None:
        clock["t"] += 8.6

    async def fake_finalize_session(*args, **kwargs) -> None:
        clock["t"] += 2.4

    monkeypatch.setattr(stream_mod, "_end_call_cleanly", fake_end_call_cleanly)
    monkeypatch.setattr(stream_mod, "_finalize_session", fake_finalize_session)

    step = 0

    async def stream_fn(contents, instruction):
        nonlocal step
        step += 1
        current = step

        async def _gen():
            if current == 1:
                clock["t"] += 0.5
                yield SimpleNamespace(
                    text="",
                    usage_metadata=None,
                    candidates=[],
                    function_calls=[SimpleNamespace(name="end_call", args={"reason": "bye"}, id="fc-bye")],
                )
            else:
                clock["t"] += 0.3
                yield SimpleNamespace(text="À bientôt!", usage_metadata=None, candidates=[], function_calls=None)

        return _gen()

    chat = chat_mod.ManagedGeminiChat(stream_fn, "system", model="gemini-3.5-flash-lite")
    session = _session(chat)
    timing = stream_mod.TurnTiming(turn_index=14, caller_prompt_received=clock["t"])
    session.turn_timings[14] = timing

    await _run_turn_generation(
        session,
        "Bye!",
        None,
        _settings(),
        asyncio.Semaphore(1),
        lambda s, c: None,
        turn_timing=timing,
        turn_index=14,
    )

    turn_span = [s for s in rec.spans if s["name"] == "marie.caller_turn"][0]
    assert turn_span["attributes"]["marie.turn.index"] == 14
    assert turn_span["attributes"]["marie.turn_generation_duration_ms"] == 800
    assert timing.generation_completed == pytest.approx(100.8)
    assert clock["t"] == pytest.approx(111.8)
    assert turn_span["attributes"]["marie.turn.outcome"] == "completed"
    assert turn_span["status"] == observability.SpanStatus.OK
