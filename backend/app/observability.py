"""Minimal, privacy-safe Sentry foundation for MARIE.

This module is intentionally small. It only provides:
- environment-gated one-time Sentry initialization
- a safe no-op span helper
- stable opaque conversation IDs
- Gemini usage extraction helpers
- constants for later persistence outcome states

It does not instrument MARIE runtime paths.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Mapping

import sentry_sdk
from sentry_sdk.integrations.google_genai import GoogleGenAIIntegration
from sentry_sdk.traces import SpanStatus

logger = logging.getLogger("app.observability")

_INITIALIZED = False

# OTel/Sentry GenAI semantic conventions (stable names used by Sentry 3.x SDK).
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"
GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_USAGE_TOTAL_TOKENS = "gen_ai.usage.total_tokens"
GEN_AI_USAGE_CACHED_INPUT_TOKENS = "gen_ai.usage.cached_input_tokens"
GEN_AI_USAGE_REASONING_OUTPUT_TOKENS = "gen_ai.usage.reasoning_output_tokens"

OP_INVOKE_AGENT = "gen_ai.invoke_agent"
OP_GENERATE_CONTENT = "gen_ai.generate_content"
OP_EXECUTE_TOOL = "gen_ai.execute_tool"
OP_PERSISTENCE_OUTCOME = "marie.persistence.outcome"
OP_CALLER_TURN = "marie.caller_turn"
PERSISTENCE_FINALIZE_TIMEOUT_MARKER = "marie_persistence_finalize_timeout"

TOOL_STATUS_ACCEPTED = "accepted"
TOOL_STATUS_PERSISTED = "persisted"
TOOL_STATUS_DUPLICATE = "duplicate"
TOOL_STATUS_FAILED = "failed"
TOOL_STATUS_EXCEPTION = "exception"
TOOL_STATUS_CANCELLED = "cancelled"
TOOL_STATUS_TIMEOUT = "timeout"
TOOL_STATUS_NOT_APPLICABLE = "not_applicable"

PERSISTENCE_STATUS_SUCCEEDED = "succeeded"
PERSISTENCE_STATUS_FAILED = "failed"
PERSISTENCE_STATUS_TIMEOUT = "timeout"
PERSISTENCE_STATUS_CANCELLED = "cancelled"

# Sources (existing MARIE config/code, no runtime imports at module load):
# - Model IDs: backend/app/config.py Settings.GEMINI_MODEL (default
#   "gemini-3.5-flash-lite", env-overridable). Runtime uses in
#   backend/app/son/stream.py and backend/app/father/memory.py.
# - Tool names: backend/app/father/tools.py MARIE_FUNCTION_DECLARATIONS.
# - Provider: Sentry Google GenAI integration constant "gcp.gemini"
#   (.venv sentry_sdk/integrations/google_genai/consts.py GEN_AI_SYSTEM;
#   used by integrations/google_genai/utils.py as GEN_AI_PROVIDER_NAME value).
_DEFAULT_MODEL_ID = "gemini-3.5-flash-lite"
_ALLOWED_TOOL_NAMES = frozenset(
    {"save_french_note", "update_caller_fact", "end_call", "log_advice"}
)
_ALLOWED_PROVIDER_NAMES = frozenset({"gcp.gemini"})
_ALLOWED_TOOL_TYPES = frozenset({"function"})
_ALLOWED_TOOL_STATUSES = frozenset(
    {
        TOOL_STATUS_ACCEPTED,
        TOOL_STATUS_PERSISTED,
        TOOL_STATUS_DUPLICATE,
        TOOL_STATUS_FAILED,
        TOOL_STATUS_EXCEPTION,
        TOOL_STATUS_CANCELLED,
        TOOL_STATUS_TIMEOUT,
        TOOL_STATUS_NOT_APPLICABLE,
    }
)
_ALLOWED_PERSISTENCE_STATUSES = frozenset(
    {
        PERSISTENCE_STATUS_SUCCEEDED,
        PERSISTENCE_STATUS_FAILED,
        PERSISTENCE_STATUS_TIMEOUT,
        PERSISTENCE_STATUS_CANCELLED,
    }
)
# Actual MARIE deferred persistence operations in backend/app/father/tools.py.
_ALLOWED_PERSISTENCE_KINDS = frozenset(
    {"french_note", "caller_fact", "advice"}
)
_ALLOWED_SPAN_KINDS = frozenset({"agent", "model", "tool", "persistence", "noop", "turn"})
_ALLOWED_REQUEST_KINDS = frozenset({"initial", "tool_result", "continuation"})
_ALLOWED_TURN_OUTCOMES = frozenset({"completed", "interrupted", "timeout", "failed"})

_ALLOWED_SPAN_NAMES = frozenset(
    {
        "invoke_agent marie",
        "gen_ai.generate_content",
        "gen_ai.execute_tool",
        "marie.persistence.outcome",
        "marie.caller_turn",
        "noop",
    }
)
# sentry.op values (Sentry span operation). Keep as currently defined.
_ALLOWED_OPS = frozenset(
    {
        OP_INVOKE_AGENT,
        OP_GENERATE_CONTENT,
        OP_EXECUTE_TOOL,
        OP_PERSISTENCE_OUTCOME,
        OP_CALLER_TURN,
    }
)
# gen_ai.operation.name values are a separate GenAI semantic attribute.
# Verified against installed Sentry SDK 3.1.0:
# - consts.py SPANDATA.GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
# - google_genai integration uses "chat" (generate_content*) and "embeddings"
# - openai/langchain/openai_agents/pydantic_ai/langgraph use "chat",
#   "invoke_agent", "execute_tool" (and others not used by MARIE).
_ALLOWED_OPERATION_NAMES = frozenset({"chat", "invoke_agent", "execute_tool"})
_ALLOWED_ATTRIBUTE_KEYS = frozenset(
    {
        "sentry.op",
        GEN_AI_OPERATION_NAME,
        GEN_AI_PROVIDER_NAME,
        GEN_AI_CONVERSATION_ID,
        GEN_AI_REQUEST_MODEL,
        GEN_AI_RESPONSE_MODEL,
        GEN_AI_USAGE_INPUT_TOKENS,
        GEN_AI_USAGE_OUTPUT_TOKENS,
        GEN_AI_USAGE_TOTAL_TOKENS,
        GEN_AI_USAGE_CACHED_INPUT_TOKENS,
        GEN_AI_USAGE_REASONING_OUTPUT_TOKENS,
        "gen_ai.tool.name",
        "gen_ai.tool.call.id",
        "gen_ai.tool.type",
        "marie.span.kind",
        "marie.gemini.request_kind",
        "marie.tool.status",
        "marie.persistence.kind",
        "marie.persistence.status",
        "marie.persistence.attempt",
        "marie.turn.index",
        "marie.turn.has_tool_call",
        "marie.turn.has_text",
        "marie.turn.outcome",
        "marie.prompt_to_agent_start_ms",
        "marie.prompt_to_first_model_output_ms",
        "marie.first_model_output_to_first_response_frame_ms",
        "marie.prompt_to_first_response_frame_ms",
        "marie.turn_generation_duration_ms",
    }
)

_HEX_32_RE = re.compile(r"^[0-9a-f]{32}$")
# Opaque generated tool-call ID format (not caller-controlled text):
# fixed prefix "marie_tc_" + 16-64 lowercase hex chars. The prefix prevents
# ordinary names/words/phone-like strings from being accepted by shape alone.
_OPAQUE_TOOL_CALL_ID_RE = re.compile(r"^marie_tc_[0-9a-f]{16,64}$")


class _NullSpan:
    """Safe no-op span used when input is rejected or Sentry is unavailable."""

    status = None

    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def set_data(self, key: str, value: Any) -> None:
        return None

    def end(self, *args: Any, **kwargs: Any) -> None:
        return None


_NULL_SPAN = _NullSpan()


def _env_or_default(environment: str | None, app_env: str) -> str:
    value = (environment or "").strip()
    return value or app_env


def _sample_rate(rate: float | None) -> float:
    if rate is None:
        return 0.0
    return max(0.0, min(1.0, float(rate)))


def _is_allowed_span_name(name: str) -> bool:
    return isinstance(name, str) and name in _ALLOWED_SPAN_NAMES


def _is_non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_allowed_model_id(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    allowed = {_DEFAULT_MODEL_ID}
    try:
        from app.config import get_settings

        configured = (get_settings().GEMINI_MODEL or "").strip()
        if configured:
            allowed.add(configured)
    except Exception:
        # Config unavailable; fall back to known default only.
        pass
    return value in allowed


def _is_opaque_tool_call_id(value: Any) -> bool:
    return isinstance(value, str) and bool(_OPAQUE_TOOL_CALL_ID_RE.fullmatch(value))


def _sanitize_attribute(key: str, value: Any) -> tuple[str, Any] | None:
    if not isinstance(key, str) or key not in _ALLOWED_ATTRIBUTE_KEYS:
        return None

    if key == "sentry.op":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_OPS else None
    if key == GEN_AI_OPERATION_NAME:
        return (key, value) if isinstance(value, str) and value in _ALLOWED_OPERATION_NAMES else None
    if key == GEN_AI_PROVIDER_NAME:
        return (key, value) if isinstance(value, str) and value in _ALLOWED_PROVIDER_NAMES else None
    if key == GEN_AI_CONVERSATION_ID:
        return (key, value) if isinstance(value, str) and bool(_HEX_32_RE.fullmatch(value)) else None
    if key in {GEN_AI_REQUEST_MODEL, GEN_AI_RESPONSE_MODEL}:
        return (key, value) if _is_allowed_model_id(value) else None
    if key == "gen_ai.tool.name":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_TOOL_NAMES else None
    if key == "gen_ai.tool.call.id":
        return (key, value) if _is_opaque_tool_call_id(value) else None
    if key == "gen_ai.tool.type":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_TOOL_TYPES else None
    if key == "marie.span.kind":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_SPAN_KINDS else None
    if key == "marie.gemini.request_kind":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_REQUEST_KINDS else None
    if key == "marie.turn.outcome":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_TURN_OUTCOMES else None
    if key == "marie.tool.status":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_TOOL_STATUSES else None
    if key == "marie.persistence.kind":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_PERSISTENCE_KINDS else None
    if key == "marie.persistence.status":
        return (key, value) if isinstance(value, str) and value in _ALLOWED_PERSISTENCE_STATUSES else None
    if key in {"marie.persistence.attempt", "marie.turn.index"}:
        return (key, value) if _is_non_negative_int(value) else None
    if key in {"marie.turn.has_tool_call", "marie.turn.has_text"}:
        return (key, value) if _is_bool(value) else None
    if key in {
        GEN_AI_USAGE_INPUT_TOKENS,
        GEN_AI_USAGE_OUTPUT_TOKENS,
        GEN_AI_USAGE_TOTAL_TOKENS,
        GEN_AI_USAGE_CACHED_INPUT_TOKENS,
        GEN_AI_USAGE_REASONING_OUTPUT_TOKENS,
        "marie.prompt_to_agent_start_ms",
        "marie.prompt_to_first_model_output_ms",
        "marie.first_model_output_to_first_response_frame_ms",
        "marie.prompt_to_first_response_frame_ms",
        "marie.turn_generation_duration_ms",
    }:
        return (key, value) if _is_non_negative_int(value) else None
    return None


def init_sentry(
    *,
    dsn: str | None,
    environment: str,
    release: str | None = None,
    traces_sample_rate: float | None = 0.0,
    app_env: str = "development",
) -> bool:
    """Initialize Sentry once. Returns True when Sentry is active.

    Sentry is disabled when DSN is missing/blank. Auto Google GenAI
    instrumentation is explicitly disabled.
    """

    global _INITIALIZED, _INITIALIZATION_FAILED
    if _INITIALIZED:
        return sentry_sdk.is_initialized()

    normalized_dsn = (dsn or "").strip()
    if not normalized_dsn:
        return False

    try:
        sentry_sdk.init(
            dsn=normalized_dsn,
            environment=_env_or_default(environment, app_env),
            release=(release or "").strip() or None,
            traces_sample_rate=_sample_rate(traces_sample_rate),
            # We use manual spans; do not auto-patch google-genai.
            auto_enabling_integrations=False,
            disabled_integrations=[GoogleGenAIIntegration],
            default_integrations=False,
            integrations=[],
            # Privacy: never collect request bodies. PII is governed by the
            # explicit data_collection policy below (Sentry 3.x removed the
            # legacy send_default_pii option).
            max_request_body_size="never",
            data_collection={
                "user_info": False,
                "cookies": {"mode": "off"},
                "http_headers": {
                    "request": {"mode": "off"},
                },
                "http_bodies": [],
                "url_query_params": {"mode": "off"},
                "graphql": {"document": False, "variables": False},
                "gen_ai": {"inputs": False, "outputs": False},
                "mcp": {"inputs": False, "outputs": False},
                "database_query_data": False,
                "queues": False,
                "stack_frame_variables": False,
                "frame_context_lines": 0,
            },
        )
    except Exception:
        _INITIALIZED = False
        _INITIALIZATION_FAILED = True
        try:
            sentry_sdk.get_global_scope().set_client(None)
        except Exception:
            try:
                logger.debug("Sentry client cleanup failed after initialization failure")
            except Exception:
                pass
        try:
            logger.warning("Sentry initialization failed; continuing without observability")
        except Exception:
            pass
        return False

    if not sentry_sdk.is_initialized():
        _INITIALIZED = False
        _INITIALIZATION_FAILED = True
        try:
            sentry_sdk.get_global_scope().set_client(None)
        except Exception:
            try:
                logger.debug("Sentry client cleanup failed after initialization failure")
            except Exception:
                pass
        try:
            logger.warning("Sentry did not become active; continuing without observability")
        except Exception:
            pass
        return False

    _INITIALIZED = True
    _INITIALIZATION_FAILED = False
    logger.info("Sentry initialized (environment=%s)", _env_or_default(environment, app_env))
    return True


def reset_sentry_for_tests() -> None:
    """Reset SDK and local init guard for tests only."""

    global _INITIALIZED, _INITIALIZATION_FAILED
    try:
        sentry_sdk.get_global_scope().set_client(None)
    except Exception:
        pass
    _INITIALIZED = False
    _INITIALIZATION_FAILED = False


def is_sentry_enabled() -> bool:
    return not _INITIALIZATION_FAILED and sentry_sdk.is_initialized()


def conversation_id_from_call_sid(*, call_sid: str, secret: str) -> str:
    """Return a stable opaque conversation ID. Never return/raw-log call SID."""

    if not call_sid:
        raise ValueError("call_sid is required")
    if not secret:
        raise ValueError("secret is required")
    digest = hmac.new(secret.encode("utf-8"), call_sid.encode("utf-8"), hashlib.sha256)
    return digest.hexdigest()[:32]


def opaque_tool_call_id_from_provider_id(*, provider_call_id: Any, secret: str) -> str | None:
    if not isinstance(provider_call_id, str) or not provider_call_id.strip():
        return None
    if not isinstance(secret, str) or not secret:
        return None
    digest = hmac.new(secret.encode("utf-8"), provider_call_id.encode("utf-8"), hashlib.sha256)
    return f"marie_tc_{digest.hexdigest()[:32]}"


@contextmanager
def start_span(
    name: str,
    *,
    op: str | None = None,
    attributes: Mapping[str, Any] | None = None,
    parent_span: Any = None,
) -> Iterator[Any]:
    """Start a fail-open manual Sentry span.

    Instrumentation failures never prevent, replace, or suppress the wrapped
    application body. Application BaseException control-flow events are always
    re-raised unchanged, even if the SDK context manager also fails or asks to
    suppress them. A coroutine that suppresses cancellation is outside SDK
    control; this helper only guarantees that Sentry does not alter it.
    """

    sdk_cm: Any = None
    span: Any = _NULL_SPAN
    active = False
    try:
        active = (
            _is_allowed_span_name(name)
            and isinstance(op, str)
            and op in _ALLOWED_OPS
            and not _INITIALIZATION_FAILED
            and bool(sentry_sdk.is_initialized())
        )
    except Exception as exc:
        logger.debug("Sentry span start failed: %s", type(exc).__name__)
        active = False
    if not active:
        yield _NULL_SPAN
        return

    try:
        span_attributes: dict[str, Any] = {"sentry.op": op}
        if attributes:
            for key, value in attributes.items():
                if key == "sentry.op":
                    continue
                sanitized = _sanitize_attribute(key, value)
                if sanitized is None:
                    continue
                span_attributes[sanitized[0]] = sanitized[1]

        span_kwargs: dict[str, Any] = {"name": name, "attributes": span_attributes or None}
        if parent_span is not None and parent_span is not _NULL_SPAN:
            span_kwargs["parent_span"] = parent_span

        sdk_cm = sentry_sdk.start_span(**span_kwargs)
        started = sdk_cm.__enter__()
        span = started if started is not None else _NULL_SPAN
    except Exception as exc:
        logger.debug("Sentry span start failed: %s", type(exc).__name__)
        sdk_cm = None
        span = _NULL_SPAN

    try:
        yield span
    except BaseException as exc:
        if sdk_cm is not None:
            try:
                sdk_cm.__exit__(type(exc), exc, exc.__traceback__)
            except BaseException as exit_exc:
                logger.debug("Sentry span exit failed: %s", type(exit_exc).__name__)
        raise
    else:
        if sdk_cm is not None:
            try:
                sdk_cm.__exit__(None, None, None)
            except BaseException as exit_exc:
                logger.debug("Sentry span exit failed: %s", type(exit_exc).__name__)


def set_span_attribute(span: Any, key: str, value: Any) -> None:
    """Set an allowlisted attribute or silently drop it; never alter the body."""

    try:
        if span is None:
            return
        sanitized = _sanitize_attribute(key, value)
        if sanitized is None:
            return
        setter = getattr(span, "set_attribute", None)
        if callable(setter):
            setter(sanitized[0], sanitized[1])
    except Exception as exc:
        logger.debug("Failed to set span attribute: %s", type(exc).__name__)


def set_span_status(span: Any, *, ok: bool, description: str | None = None) -> None:
    """Set span status on a best-effort basis; never alter the body."""

    try:
        if span is None:
            return
        status = SpanStatus.OK if ok else SpanStatus.ERROR
        span.status = status
        if description and not ok:
            logger.debug("Span marked error")
    except Exception as exc:
        logger.debug("Failed to set span status: %s", type(exc).__name__)


@dataclass(frozen=True)
class GeminiUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_output_tokens: int | None = None

    def as_attributes(self) -> dict[str, int]:
        attrs: dict[str, int] = {}
        if self.input_tokens is not None:
            attrs[GEN_AI_USAGE_INPUT_TOKENS] = self.input_tokens
        if self.output_tokens is not None:
            attrs[GEN_AI_USAGE_OUTPUT_TOKENS] = self.output_tokens
        if self.total_tokens is not None:
            attrs[GEN_AI_USAGE_TOTAL_TOKENS] = self.total_tokens
        if self.cached_input_tokens is not None:
            attrs[GEN_AI_USAGE_CACHED_INPUT_TOKENS] = self.cached_input_tokens
        if self.reasoning_output_tokens is not None:
            attrs[GEN_AI_USAGE_REASONING_OUTPUT_TOKENS] = self.reasoning_output_tokens
        return attrs


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def extract_gemini_usage(response: Any) -> GeminiUsage | None:
    """Extract provider-reported Gemini usage.

    Returns None when usage is unavailable. Never invents zero values.
    """

    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return None

    if isinstance(usage, Mapping):
        getter = usage.get
    else:
        getter = lambda key: getattr(usage, key, None)  # noqa: E731

    prompt = _coerce_int(getter("prompt_token_count"))
    tool_use_prompt = _coerce_int(getter("tool_use_prompt_token_count"))
    candidates = _coerce_int(getter("candidates_token_count"))
    total = _coerce_int(getter("total_token_count"))
    cached = _coerce_int(getter("cached_content_token_count"))
    thoughts = _coerce_int(getter("thoughts_token_count"))

    input_tokens: int | None = None
    if prompt is not None or tool_use_prompt is not None:
        input_tokens = (prompt or 0) + (tool_use_prompt or 0)

    if all(v is None for v in (input_tokens, candidates, total, cached, thoughts)):
        return None

    return GeminiUsage(
        input_tokens=input_tokens,
        output_tokens=candidates,
        total_tokens=total,
        cached_input_tokens=cached,
        reasoning_output_tokens=thoughts,
    )
