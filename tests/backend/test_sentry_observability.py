"""Sentry observability foundation tests (privacy-safe, offline)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
import sentry_sdk

from app import observability
from app.config import Settings, get_settings
from app.observability import (
    PERSISTENCE_STATUS_CANCELLED,
    PERSISTENCE_STATUS_FAILED,
    PERSISTENCE_STATUS_SUCCEEDED,
    PERSISTENCE_STATUS_TIMEOUT,
    TOOL_STATUS_ACCEPTED,
    TOOL_STATUS_DUPLICATE,
    TOOL_STATUS_EXCEPTION,
    TOOL_STATUS_CANCELLED,
    TOOL_STATUS_FAILED,
    TOOL_STATUS_TIMEOUT,
    TOOL_STATUS_NOT_APPLICABLE,
    TOOL_STATUS_PERSISTED,
    conversation_id_from_call_sid,
    extract_gemini_usage,
    opaque_tool_call_id_from_provider_id,
    init_sentry,
    is_sentry_enabled,
    set_span_attribute,
    set_span_status,
    start_span,
)


@pytest.fixture(autouse=True)
def _reset_sentry():
    observability.reset_sentry_for_tests()
    yield
    observability.reset_sentry_for_tests()


def test_sentry_disabled_when_dsn_is_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_init(**kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(observability.sentry_sdk, "init", fake_init)

    assert init_sentry(
        dsn="",
        environment="production",
        release="marie-test",
        traces_sample_rate=1.0,
        app_env="production",
    ) is False
    assert calls == []
    assert is_sentry_enabled() is False


def test_sentry_initialization_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def fake_init(**kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(observability.sentry_sdk, "init", fake_init)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    assert init_sentry(dsn="https://public@example.invalid/1", environment="test") is True
    assert init_sentry(dsn="https://public@example.invalid/1", environment="test") is True
    assert len(calls) == 1
    assert calls[0]["auto_enabling_integrations"] is False
    assert calls[0]["default_integrations"] is False
    assert calls[0]["integrations"] == []
    assert observability.GoogleGenAIIntegration in calls[0]["disabled_integrations"]
    assert calls[0]["data_collection"]["gen_ai"] == {"inputs": False, "outputs": False}
    assert calls[0]["data_collection"]["http_bodies"] == []
    assert calls[0]["max_request_body_size"] == "never"


def test_conversation_ids_are_stable_and_opaque() -> None:
    first = conversation_id_from_call_sid(call_sid="CA9f8e7d6c5b4a3210", secret="test-secret")
    second = conversation_id_from_call_sid(call_sid="CA9f8e7d6c5b4a3210", secret="test-secret")
    different = conversation_id_from_call_sid(call_sid="CA0000000000000001", secret="test-secret")

    assert first == second
    assert first != different
    assert len(first) == 32
    assert "CA9f8e7d6c5b4a3210" not in first
    assert all(ch in "0123456789abcdef" for ch in first)


def test_span_helper_does_not_attach_raw_prompt_or_call_id(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        captured["name"] = name
        captured["attributes"] = dict(attributes or {})
        yield SimpleNamespace(set_attribute=lambda key, value: captured["attributes"].update({key: value}))

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    raw_call_sid = "CA9f8e7d6c5b4a3210"
    raw_prompt = "raw caller transcript: my name is Camille and my number is +33123456789"
    raw_tool_args = {"phone_number": "+33123456789", "note": "private medical detail"}

    with start_span(
        "invoke_agent marie",
        op=observability.OP_INVOKE_AGENT,
        attributes={
            observability.GEN_AI_CONVERSATION_ID: conversation_id_from_call_sid(
                call_sid=raw_call_sid, secret="test-secret"
            ),
            "marie.span.kind": "agent",
        },
    ) as span:
        set_span_attribute(span, "marie.gemini.request_kind", "initial")

    rendered = str(captured["attributes"])
    assert captured["name"] == "invoke_agent marie"
    assert captured["attributes"]["sentry.op"] == observability.OP_INVOKE_AGENT
    assert raw_call_sid not in rendered
    assert raw_prompt not in rendered
    assert "+33123456789" not in rendered
    assert "private medical detail" not in rendered
    assert "phone_number" not in rendered
    assert "note" not in rendered


def test_usage_extraction_handles_populated_metadata() -> None:
    response = SimpleNamespace(
        usage_metadata=SimpleNamespace(
            prompt_token_count=100,
            tool_use_prompt_token_count=5,
            candidates_token_count=40,
            total_token_count=152,
            cached_content_token_count=10,
            thoughts_token_count=7,
        )
    )

    usage = extract_gemini_usage(response)
    assert usage is not None
    assert usage.as_attributes() == {
        observability.GEN_AI_USAGE_INPUT_TOKENS: 105,
        observability.GEN_AI_USAGE_OUTPUT_TOKENS: 40,
        observability.GEN_AI_USAGE_TOTAL_TOKENS: 152,
        observability.GEN_AI_USAGE_CACHED_INPUT_TOKENS: 10,
        observability.GEN_AI_USAGE_REASONING_OUTPUT_TOKENS: 7,
    }


def test_usage_extraction_handles_missing_metadata_without_inventing_zeros() -> None:
    missing = extract_gemini_usage(SimpleNamespace(usage_metadata=None))
    assert missing is None

    empty = extract_gemini_usage(SimpleNamespace(usage_metadata=SimpleNamespace()))
    assert empty is None


def test_noop_span_does_not_break_when_sentry_is_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_sentry_enabled() is False
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        calls.append({"name": name, "attributes": dict(attributes or {})})
        yield SimpleNamespace()

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)

    with start_span(
        "noop",
        op=observability.OP_GENERATE_CONTENT,
        attributes={"marie.span.kind": "noop"},
    ) as span:
        set_span_attribute(span, "marie.gemini.request_kind", "initial")
        set_span_status(span, ok=True)
        assert span is observability._NULL_SPAN
        assert callable(getattr(span, "set_attribute", None))

    assert calls == []


def test_span_helper_rejects_unapproved_attributes_and_unsafe_span_name(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        calls.append({"name": name, "attributes": dict(attributes or {})})
        yield SimpleNamespace(set_attribute=lambda key, value: calls[-1]["attributes"].update({key: value}))

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    with start_span(
        "invoke_agent marie",
        op=observability.OP_INVOKE_AGENT,
        attributes={
            observability.GEN_AI_CONVERSATION_ID: "0123456789abcdef0123456789abcdef",
            "marie.span.kind": "agent",
            "raw_prompt": "my name is Camille",
            "tool_args": {"phone_number": "+33123456789"},
        },
    ) as span:
        set_span_attribute(span, "raw_prompt", "still sensitive")
        set_span_attribute(span, "marie.turn.index", "not-an-int")
        set_span_attribute(span, "marie.turn.index", 1)

    with start_span(
        "raw transcript: my number is +33123456789",
        op=observability.OP_INVOKE_AGENT,
        attributes={"marie.span.kind": "agent"},
    ) as span:
        assert span is not None
        span.set_attribute("marie.turn.index", 2)
        set_span_status(span, ok=False)

    assert len(calls) == 1
    assert calls[0]["name"] == "invoke_agent marie"
    assert calls[0]["attributes"] == {
        "sentry.op": observability.OP_INVOKE_AGENT,
        observability.GEN_AI_CONVERSATION_ID: "0123456789abcdef0123456789abcdef",
        "marie.span.kind": "agent",
        "marie.turn.index": 1,
    }
    rendered = str(calls[0]["attributes"])
    assert "raw_prompt" not in rendered
    assert "tool_args" not in rendered
    assert "Camille" not in rendered
    assert "+33123456789" not in rendered


def test_span_helper_validates_attribute_values_and_prevents_op_override(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        calls.append({"name": name, "attributes": dict(attributes or {})})
        yield SimpleNamespace(set_attribute=lambda key, value: calls[-1]["attributes"].update({key: value}))

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    with start_span(
        "gen_ai.execute_tool",
        op=observability.OP_EXECUTE_TOOL,
        attributes={
            "sentry.op": "gen_ai.invoke_agent",  # must not override op arg
            observability.GEN_AI_OPERATION_NAME: "execute_tool",
            observability.GEN_AI_PROVIDER_NAME: "gcp.gemini",
            observability.GEN_AI_CONVERSATION_ID: "0123456789abcdef0123456789abcdef",
            observability.GEN_AI_REQUEST_MODEL: "gemini-3.5-flash-lite",
            observability.GEN_AI_RESPONSE_MODEL: "gemini-3.5-flash-lite",
            "gen_ai.tool.name": "save_french_note",
            "gen_ai.tool.call.id": "marie_tc_0123456789abcdef",
            "gen_ai.tool.type": "function",
            "marie.span.kind": "tool",
            "marie.gemini.request_kind": "tool_result",
            "marie.tool.status": observability.TOOL_STATUS_ACCEPTED,
            "marie.persistence.kind": "french_note",
            "marie.persistence.status": observability.PERSISTENCE_STATUS_SUCCEEDED,
            "marie.persistence.attempt": 0,
            "marie.turn.index": 1,
            "marie.turn.has_tool_call": True,
            "marie.turn.has_text": False,
            observability.GEN_AI_USAGE_INPUT_TOKENS: 5,
        },
    ) as span:
        # invalid values
        set_span_attribute(span, observability.GEN_AI_CONVERSATION_ID, "not-hex")
        set_span_attribute(span, "gen_ai.tool.name", "delete_database")
        set_span_attribute(span, observability.GEN_AI_REQUEST_MODEL, "gpt-4")
        set_span_attribute(span, "marie.persistence.status", "maybe")
        set_span_attribute(span, "marie.persistence.attempt", True)  # bool must not pass as int
        set_span_attribute(span, "marie.turn.index", -1)
        set_span_attribute(span, "marie.turn.has_tool_call", "true")  # string not bool
        set_span_attribute(span, "gen_ai.tool.call.id", "caller said +33123456789")
        set_span_attribute(span, "gen_ai.tool.call.id", "Camille")
        set_span_attribute(span, observability.GEN_AI_USAGE_INPUT_TOKENS, False)
        # valid update
        set_span_attribute(span, "marie.turn.index", 2)

    assert calls[0]["attributes"]["sentry.op"] == observability.OP_EXECUTE_TOOL
    assert calls[0]["attributes"][observability.GEN_AI_OPERATION_NAME] == "execute_tool"
    assert calls[0]["attributes"][observability.GEN_AI_CONVERSATION_ID] == "0123456789abcdef0123456789abcdef"
    assert calls[0]["attributes"]["gen_ai.tool.name"] == "save_french_note"
    assert calls[0]["attributes"][observability.GEN_AI_REQUEST_MODEL] == "gemini-3.5-flash-lite"
    assert calls[0]["attributes"]["marie.persistence.status"] == observability.PERSISTENCE_STATUS_SUCCEEDED
    assert calls[0]["attributes"]["marie.turn.index"] == 2
    assert calls[0]["attributes"]["marie.turn.has_tool_call"] is True
    assert calls[0]["attributes"]["marie.turn.has_text"] is False
    rendered = str(calls[0]["attributes"])
    assert "delete_database" not in rendered
    assert "gpt-4" not in rendered
    assert "maybe" not in rendered
    assert "+33123456789" not in rendered


def test_operation_name_is_validated_separately_from_sentry_op(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        calls.append({"name": name, "attributes": dict(attributes or {})})
        yield SimpleNamespace(set_attribute=lambda key, value: calls[-1]["attributes"].update({key: value}))

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    # sentry.op is an op value; gen_ai.operation.name must be a GenAI operation name.
    with start_span("gen_ai.generate_content", op=observability.OP_GENERATE_CONTENT) as span:
        set_span_attribute(span, observability.GEN_AI_OPERATION_NAME, "chat")  # valid
        set_span_attribute(span, observability.GEN_AI_OPERATION_NAME, observability.OP_GENERATE_CONTENT)  # invalid
        set_span_attribute(span, observability.GEN_AI_OPERATION_NAME, "invoke_agent")  # valid

    # invalid op rejected (and does not create span)
    with start_span("gen_ai.generate_content", op="chat") as span:
        assert span is not None

    assert len(calls) == 1
    assert calls[0]["attributes"]["sentry.op"] == observability.OP_GENERATE_CONTENT
    assert calls[0]["attributes"][observability.GEN_AI_OPERATION_NAME] == "invoke_agent"


def test_model_id_validation_accepts_configured_model(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        calls.append({"name": name, "attributes": dict(attributes or {})})
        yield SimpleNamespace(set_attribute=lambda key, value: calls[-1]["attributes"].update({key: value}))

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-model")
    get_settings.cache_clear()
    try:
        with start_span("gen_ai.generate_content", op=observability.OP_GENERATE_CONTENT) as span:
            set_span_attribute(span, observability.GEN_AI_REQUEST_MODEL, "gemini-test-model")
            set_span_attribute(span, observability.GEN_AI_RESPONSE_MODEL, "gemini-3.5-flash-lite")
            set_span_attribute(span, "marie.span.kind", "model")
        with start_span("gen_ai.generate_content", op=observability.OP_GENERATE_CONTENT) as span:
            set_span_attribute(span, observability.GEN_AI_REQUEST_MODEL, "gpt-4")
    finally:
        get_settings.cache_clear()

    assert calls[0]["attributes"][observability.GEN_AI_REQUEST_MODEL] == "gemini-test-model"
    assert calls[0]["attributes"][observability.GEN_AI_RESPONSE_MODEL] == "gemini-3.5-flash-lite"
    assert observability.GEN_AI_REQUEST_MODEL not in calls[1]["attributes"]


def test_tool_call_id_requires_generated_opaque_format(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        calls.append({"name": name, "attributes": dict(attributes or {})})
        yield SimpleNamespace(set_attribute=lambda key, value: calls[-1]["attributes"].update({key: value}))

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as span:
        # valid generated opaque IDs
        set_span_attribute(span, "gen_ai.tool.call.id", "marie_tc_0123456789abcdef")
        set_span_attribute(span, "gen_ai.tool.call.id", "marie_tc_" + ("a" * 32))
        # rejected ordinary/caller-controlled strings
        set_span_attribute(span, "gen_ai.tool.call.id", "Camille")
        set_span_attribute(span, "gen_ai.tool.call.id", "+33123456789")
        set_span_attribute(span, "gen_ai.tool.call.id", "0123456789abcdef")
        set_span_attribute(span, "gen_ai.tool.call.id", "save_french_note")

    # only the last valid generated ID remains
    assert calls[0]["attributes"]["gen_ai.tool.call.id"] == "marie_tc_" + ("a" * 32)

def test_turn_outcome_attribute_is_strictly_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        calls.append({"name": name, "attributes": dict(attributes or {})})
        yield SimpleNamespace(set_attribute=lambda key, value: calls[-1]["attributes"].update({key: value}))

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    with start_span("invoke_agent marie", op=observability.OP_INVOKE_AGENT) as span:
        set_span_attribute(span, "marie.turn.outcome", "completed")
        set_span_attribute(span, "marie.turn.outcome", "timeout")
        set_span_attribute(span, "marie.turn.outcome", "interrupted")
        set_span_attribute(span, "marie.turn.outcome", "oops")

    assert calls[0]["attributes"]["marie.turn.outcome"] == "interrupted"



def test_span_helper_rejects_invalid_op_or_non_span_name(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    @contextmanager
    def fake_start_span(*, name: str, attributes: Any = None):
        calls.append({"name": name, "attributes": dict(attributes or {})})
        yield SimpleNamespace()

    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)

    with start_span("invoke_agent marie", op="totally.invalid", attributes={"marie.span.kind": "agent"}) as span:
        assert span is not None
        span.set_attribute("marie.turn.index", 1)
        set_span_status(span, ok=True)

    assert calls == []


def test_status_constants_are_defined_for_later_stages() -> None:
    assert TOOL_STATUS_ACCEPTED == "accepted"
    assert TOOL_STATUS_PERSISTED == "persisted"
    assert TOOL_STATUS_DUPLICATE == "duplicate"
    assert TOOL_STATUS_FAILED == "failed"
    assert TOOL_STATUS_EXCEPTION == "exception"
    assert TOOL_STATUS_CANCELLED == "cancelled"
    assert TOOL_STATUS_TIMEOUT == "timeout"
    assert TOOL_STATUS_NOT_APPLICABLE == "not_applicable"
    assert PERSISTENCE_STATUS_SUCCEEDED == "succeeded"
    assert PERSISTENCE_STATUS_FAILED == "failed"
    assert PERSISTENCE_STATUS_TIMEOUT == "timeout"
    assert PERSISTENCE_STATUS_CANCELLED == "cancelled"


def test_opaque_tool_call_id_helper_never_returns_provider_id() -> None:
    first = opaque_tool_call_id_from_provider_id(provider_call_id="fc_123", secret="test-secret")
    second = opaque_tool_call_id_from_provider_id(provider_call_id="fc_123", secret="test-secret")

    assert first == second
    assert first is not None
    assert first.startswith("marie_tc_")
    assert first != "fc_123"
    assert opaque_tool_call_id_from_provider_id(provider_call_id=None, secret="test-secret") is None
    assert opaque_tool_call_id_from_provider_id(provider_call_id="fc_123", secret="") is None


class _HostileSpan:
    def __init__(self) -> None:
        self.status_value: Any = None

    def set_attribute(self, key: str, value: Any) -> None:
        raise RuntimeError("SANITIZE-SECRET")

    @property
    def status(self) -> Any:
        return self.status_value

    @status.setter
    def status(self, value: Any) -> None:
        raise RuntimeError("STATUS-SECRET")


class _HostileContextManager:
    def __init__(
        self,
        *,
        span: Any = None,
        enter_exc: BaseException | None = None,
        exit_exc: BaseException | None = None,
        suppress: bool = False,
    ) -> None:
        self.span = span if span is not None else SimpleNamespace(set_attribute=lambda key, value: None)
        self.enter_exc = enter_exc
        self.exit_exc = exit_exc
        self.suppress = suppress
        self.exit_args: tuple[Any, ...] | None = None

    def __enter__(self) -> Any:
        if self.enter_exc is not None:
            raise self.enter_exc
        return self.span

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.exit_args = (exc_type, exc, tb)
        if self.exit_exc is not None:
            raise self.exit_exc
        return self.suppress


def test_start_span_fails_open_when_sdk_start_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    def boom(**kwargs: Any) -> None:
        raise RuntimeError("SDK-SECRET")

    monkeypatch.setattr(observability.sentry_sdk, "start_span", boom)
    body_calls: list[int] = []

    with start_span(
        "gen_ai.execute_tool",
        op=observability.OP_EXECUTE_TOOL,
        attributes={"marie.span.kind": "tool"},
    ) as span:
        body_calls.append(1)
        set_span_attribute(span, "marie.tool.status", observability.TOOL_STATUS_ACCEPTED)
        set_span_status(span, ok=True)

    assert body_calls == [1]
    assert span is observability._NULL_SPAN


def test_start_span_fails_open_when_context_entry_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    cm = _HostileContextManager(enter_exc=RuntimeError("ENTER-SECRET"))
    monkeypatch.setattr(observability.sentry_sdk, "start_span", lambda **kwargs: cm)
    body_calls: list[int] = []

    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL) as span:
        body_calls.append(1)
        set_span_attribute(span, "marie.tool.status", observability.TOOL_STATUS_ACCEPTED)

    assert body_calls == [1]
    assert span is observability._NULL_SPAN


def test_start_span_exit_failure_does_not_alter_success_or_body_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    success_cm = _HostileContextManager(exit_exc=RuntimeError("EXIT-SECRET"))
    monkeypatch.setattr(observability.sentry_sdk, "start_span", lambda **kwargs: success_cm)

    with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL):
        result = "body-result"

    assert result == "body-result"
    assert success_cm.exit_args is not None
    assert success_cm.exit_args[0] is None

    error_cm = _HostileContextManager(exit_exc=RuntimeError("EXIT-SECRET"))
    monkeypatch.setattr(observability.sentry_sdk, "start_span", lambda **kwargs: error_cm)

    with pytest.raises(ValueError, match="body-error"):
        with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL):
            raise ValueError("body-error")

    assert error_cm.exit_args is not None
    assert error_cm.exit_args[0] is ValueError


@pytest.mark.asyncio
async def test_start_span_does_not_allow_sdk_to_suppress_application_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    cm = _HostileContextManager(suppress=True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", lambda **kwargs: cm)

    with pytest.raises(asyncio.CancelledError):
        with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL):
            raise asyncio.CancelledError("outer-cancel")

    assert cm.exit_args is not None
    assert cm.exit_args[0] is asyncio.CancelledError


def test_start_span_does_not_allow_sdk_to_suppress_application_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)

    class _CountingContextManager(_HostileContextManager):
        def __init__(self) -> None:
            super().__init__(suppress=True)
            self.exit_count = 0

        def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            self.exit_count += 1
            return super().__exit__(exc_type, exc, tb)

    cm = _CountingContextManager()
    monkeypatch.setattr(observability.sentry_sdk, "start_span", lambda **kwargs: cm)

    with pytest.raises(ValueError, match="body-boom"):
        with start_span("gen_ai.execute_tool", op=observability.OP_EXECUTE_TOOL):
            raise ValueError("body-boom")

    assert cm.exit_count == 1
    assert cm.exit_args is not None
    assert cm.exit_args[0] is ValueError
    assert isinstance(cm.exit_args[1], ValueError)
    assert str(cm.exit_args[1]) == "body-boom"


def test_span_setters_fail_open_for_sanitizer_and_sdk_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    span = _HostileSpan()

    set_span_attribute(span, "marie.span.kind", "tool")
    set_span_status(span, ok=False, description="db-failed")

    def boom_sanitize(key: str, value: Any) -> None:
        raise RuntimeError("SANITIZER-SECRET")

    monkeypatch.setattr(observability, "_sanitize_attribute", boom_sanitize)
    set_span_attribute(span, "marie.span.kind", "tool")
    set_span_status(span, ok=False)


def test_real_sentry_sdk_preserves_parent_and_trace_offline() -> None:
    envelopes: list[Any] = []
    sentry_sdk.init(
        dsn="https://public@example.invalid/1",
        environment="test",
        release="marie-test",
        traces_sample_rate=1.0,
        default_integrations=False,
        auto_enabling_integrations=False,
        integrations=[],
        transport=lambda envelope: envelopes.append(envelope),
    )
    assert observability.is_sentry_enabled() is True

    with start_span(
        "invoke_agent marie",
        op=observability.OP_INVOKE_AGENT,
        attributes={"marie.span.kind": "agent"},
    ) as agent:
        with start_span(
            "gen_ai.execute_tool",
            op=observability.OP_EXECUTE_TOOL,
            attributes={"marie.span.kind": "tool"},
        ) as tool:
            with start_span(
                "marie.persistence.outcome",
                op=observability.OP_PERSISTENCE_OUTCOME,
                parent_span=tool,
                attributes={"marie.span.kind": "persistence"},
            ) as persistence:
                agent_json = agent._to_json()
                tool_json = tool._to_json()
                persistence_json = persistence._to_json()

    sentry_sdk.get_client().flush(timeout=1)

    assert tool_json["parent_span_id"] == agent.span_id
    assert persistence_json["parent_span_id"] == tool.span_id
    assert persistence_json["trace_id"] == tool_json["trace_id"] == agent_json["trace_id"]


def test_blank_dsn_skips_initialization_and_keeps_span_helper_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_calls: list[dict[str, Any]] = []
    span_calls: list[dict[str, Any]] = []

    def fake_init(**kwargs: Any) -> None:
        init_calls.append(kwargs)

    @contextmanager
    def fake_start_span(**kwargs: Any):
        span_calls.append(kwargs)
        yield SimpleNamespace(set_attribute=lambda key, value: None)

    monkeypatch.setattr(observability.sentry_sdk, "init", fake_init)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)

    assert init_sentry(
        dsn="   ",
        environment="test",
        release="marie-test",
        traces_sample_rate=1.0,
    ) is False
    assert init_calls == []
    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is False
    assert is_sentry_enabled() is False

    with start_span(
        "invoke_agent marie",
        op=observability.OP_INVOKE_AGENT,
        attributes={"marie.span.kind": "agent"},
    ) as span:
        set_span_attribute(span, "marie.turn.index", 1)
        set_span_status(span, ok=True)

    assert span is observability._NULL_SPAN
    assert span_calls == []


def test_successful_initialization_enables_existing_span_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_calls: list[dict[str, Any]] = []
    span_calls: list[dict[str, Any]] = []

    def fake_init(**kwargs: Any) -> None:
        init_calls.append(kwargs)

    @contextmanager
    def fake_start_span(**kwargs: Any):
        span_calls.append(kwargs)
        yield SimpleNamespace(set_attribute=lambda key, value: None)

    monkeypatch.setattr(observability.sentry_sdk, "init", fake_init)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)

    assert init_sentry(
        dsn="https://public@example.invalid/1",
        environment="test",
        release="marie-test",
        traces_sample_rate=1.0,
    ) is True
    assert len(init_calls) == 1
    assert observability._INITIALIZED is True
    assert observability._INITIALIZATION_FAILED is False
    assert is_sentry_enabled() is True

    with start_span(
        "gen_ai.generate_content",
        op=observability.OP_GENERATE_CONTENT,
        attributes={"marie.span.kind": "model"},
    ) as span:
        set_span_attribute(span, "marie.turn.index", 1)
        set_span_status(span, ok=True)

    assert span is not observability._NULL_SPAN
    assert len(span_calls) == 1
    assert span_calls[0]["name"] == "gen_ai.generate_content"
    assert span_calls[0]["attributes"]["sentry.op"] == observability.OP_GENERATE_CONTENT


def test_sentry_init_exception_does_not_prevent_application_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app

    def fail_init(**kwargs: Any) -> None:
        raise RuntimeError("SDK-INIT-SECRET")

    monkeypatch.setattr(observability.sentry_sdk, "init", fail_init)
    settings = Settings(
        APP_ENV="test",
        SENTRY_DSN="https://public@example.invalid/1",
        SENTRY_TRACES_SAMPLE_RATE=1.0,
    )

    app = create_app(settings=settings)

    assert app is not None
    assert is_sentry_enabled() is False
    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is True


def test_init_failure_disables_instrumentation_when_sdk_reports_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    span_calls: list[dict[str, Any]] = []

    def fail_init(**kwargs: Any) -> None:
        raise RuntimeError("SDK-INIT-SECRET")

    @contextmanager
    def fake_start_span(**kwargs: Any):
        span_calls.append(kwargs)
        yield SimpleNamespace(set_attribute=lambda key, value: None)

    monkeypatch.setattr(observability.sentry_sdk, "init", fail_init)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: True)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)

    assert init_sentry(
        dsn="https://public@example.invalid/1",
        environment="test",
        traces_sample_rate=1.0,
    ) is False
    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is True
    assert is_sentry_enabled() is False

    with start_span(
        "invoke_agent marie",
        op=observability.OP_INVOKE_AGENT,
        attributes={"marie.span.kind": "agent"},
    ) as span:
        set_span_attribute(span, "marie.turn.index", 1)
        set_span_status(span, ok=True)

    assert span is observability._NULL_SPAN
    assert span_calls == []


def test_failed_initialization_does_not_mark_sentry_initialized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_init(**kwargs: Any) -> None:
        raise RuntimeError("SDK-INIT-SECRET")

    monkeypatch.setattr(observability.sentry_sdk, "init", fail_init)

    assert init_sentry(
        dsn="https://public@example.invalid/1",
        environment="test",
        traces_sample_rate=1.0,
    ) is False
    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is True
    assert is_sentry_enabled() is False


def test_transient_init_failure_can_be_retried_successfully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_calls: list[dict[str, Any]] = []
    span_calls: list[dict[str, Any]] = []
    sdk_state = {"initialized": False}

    def flaky_init(**kwargs: Any) -> None:
        init_calls.append(kwargs)
        if len(init_calls) == 1:
            raise RuntimeError("SDK-INIT-SECRET")

    @contextmanager
    def fake_start_span(**kwargs: Any):
        span_calls.append(kwargs)
        yield SimpleNamespace(set_attribute=lambda key, value: None)

    monkeypatch.setattr(observability.sentry_sdk, "init", flaky_init)
    monkeypatch.setattr(
        observability.sentry_sdk,
        "is_initialized",
        lambda: sdk_state["initialized"],
    )
    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)

    assert init_sentry(
        dsn="https://public@example.invalid/1",
        environment="test",
        traces_sample_rate=1.0,
    ) is False
    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is True

    sdk_state["initialized"] = True
    assert init_sentry(
        dsn="https://public@example.invalid/1",
        environment="test",
        traces_sample_rate=1.0,
    ) is True
    assert observability._INITIALIZED is True
    assert observability._INITIALIZATION_FAILED is False
    assert len(init_calls) == 2

    with start_span(
        "gen_ai.generate_content",
        op=observability.OP_GENERATE_CONTENT,
        attributes={"marie.span.kind": "model"},
    ) as span:
        set_span_attribute(span, "marie.turn.index", 1)

    assert span is not observability._NULL_SPAN
    assert len(span_calls) == 1


def test_init_failure_logs_without_secret_configuration(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret_marker = "dsn-private-marker-9f3c"

    def fail_init(**kwargs: Any) -> None:
        raise RuntimeError(secret_marker)

    monkeypatch.setattr(observability.sentry_sdk, "init", fail_init)

    with caplog.at_level(logging.DEBUG, logger="app.observability"):
        assert init_sentry(
            dsn=f"https://public:{secret_marker}@example.invalid/1",
            environment="test",
            release=secret_marker,
            traces_sample_rate=1.0,
        ) is False

    assert observability._INITIALIZATION_FAILED is True
    assert secret_marker not in caplog.text
    assert "continuing without observability" in caplog.text


def test_init_failure_warning_logging_is_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    span_calls: list[dict[str, Any]] = []
    cleared: list[bool] = []

    def fail_init(**kwargs: Any) -> None:
        raise RuntimeError("SDK-INIT-SECRET")

    def fail_warning(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("LOGGER-FAIL")

    @contextmanager
    def fake_start_span(**kwargs: Any):
        span_calls.append(kwargs)
        yield SimpleNamespace(set_attribute=lambda key, value: None)

    monkeypatch.setattr(observability.sentry_sdk, "init", fail_init)
    monkeypatch.setattr(
        observability.sentry_sdk,
        "get_global_scope",
        lambda: SimpleNamespace(set_client=lambda client: cleared.append(client is None)),
    )
    monkeypatch.setattr(observability.logger, "warning", fail_warning)
    monkeypatch.setattr(observability.sentry_sdk, "start_span", fake_start_span)

    assert init_sentry(
        dsn="https://public@example.invalid/1",
        environment="test",
        traces_sample_rate=1.0,
    ) is False
    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is True
    assert cleared == [True]
    assert is_sentry_enabled() is False

    with start_span("invoke_agent marie", op=observability.OP_INVOKE_AGENT) as span:
        assert span is observability._NULL_SPAN

    assert span_calls == []


def test_init_failure_cleanup_and_debug_logging_are_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_init(**kwargs: Any) -> None:
        raise RuntimeError("SDK-INIT-SECRET")

    def fail_cleanup(client: Any) -> None:
        raise RuntimeError("CLEANUP-FAIL")

    def fail_debug(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("DEBUG-FAIL")

    monkeypatch.setattr(observability.sentry_sdk, "init", fail_init)
    monkeypatch.setattr(
        observability.sentry_sdk,
        "get_global_scope",
        lambda: SimpleNamespace(set_client=fail_cleanup),
    )
    monkeypatch.setattr(observability.logger, "debug", fail_debug)
    monkeypatch.setattr(observability.logger, "warning", lambda *a, **k: None)

    assert init_sentry(
        dsn="https://public@example.invalid/1",
        environment="test",
        traces_sample_rate=1.0,
    ) is False
    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is True
    assert is_sentry_enabled() is False


def test_inactive_after_init_cleanup_failure_is_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleared: list[bool] = []

    def fake_init(**kwargs: Any) -> None:
        return None

    def fail_cleanup(client: Any) -> None:
        cleared.append(client is None)
        raise RuntimeError("CLEANUP-FAIL")

    monkeypatch.setattr(observability.sentry_sdk, "init", fake_init)
    monkeypatch.setattr(observability.sentry_sdk, "is_initialized", lambda: False)
    monkeypatch.setattr(
        observability.sentry_sdk,
        "get_global_scope",
        lambda: SimpleNamespace(set_client=fail_cleanup),
    )
    monkeypatch.setattr(observability.logger, "debug", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("DEBUG-FAIL")))
    monkeypatch.setattr(observability.logger, "warning", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("WARN-FAIL")))

    assert init_sentry(
        dsn="https://public@example.invalid/1",
        environment="test",
        traces_sample_rate=1.0,
    ) is False
    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is True
    assert cleared == [True]
    assert is_sentry_enabled() is False


def test_initialization_does_not_suppress_base_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupt_init(**kwargs: Any) -> None:
        raise KeyboardInterrupt("process-level-interrupt")

    monkeypatch.setattr(observability.sentry_sdk, "init", interrupt_init)

    with pytest.raises(KeyboardInterrupt, match="process-level-interrupt"):
        init_sentry(
            dsn="https://public@example.invalid/1",
            environment="test",
            traces_sample_rate=1.0,
        )

    assert observability._INITIALIZED is False
    assert observability._INITIALIZATION_FAILED is False


def test_sentry_release_falls_back_to_render_git_commit() -> None:
    from app.config import Settings

    fallback = Settings(
        _env_file=None,
        APP_ENV="development",
        SENTRY_RELEASE="   ",
        RENDER_GIT_COMMIT="  e20c332d32a0001458d9e01b26827092334468a5  ",
    )
    assert fallback.SENTRY_RELEASE == "e20c332d32a0001458d9e01b26827092334468a5"

    explicit = Settings(
        _env_file=None,
        APP_ENV="development",
        SENTRY_RELEASE="  custom-release-1  ",
        RENDER_GIT_COMMIT="e20c332d32a0001458d9e01b26827092334468a5",
    )
    assert explicit.SENTRY_RELEASE == "custom-release-1"

    empty = Settings(
        _env_file=None,
        APP_ENV="development",
        SENTRY_RELEASE="",
        RENDER_GIT_COMMIT="",
    )
    assert empty.SENTRY_RELEASE == ""


def test_disabled_start_span_propagates_body_exception_unchanged() -> None:
    observability.reset_sentry_for_tests()
    with pytest.raises(RuntimeError, match="503 UNAVAILABLE"):
        with start_span("gen_ai.generate_content", op=observability.OP_GENERATE_CONTENT):
            raise RuntimeError("503 UNAVAILABLE")
