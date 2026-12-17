"""Cleanup guarantees for the ConversationRelay socket (roadmap step 0.10)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import app.main  # noqa: F401  (must load before app.son.stream to avoid a circular import)
from app.db import Database
from app.father import memory
from app.son import stream as stream_mod
from app.son.stream import get_active_sessions, handle_conversation_socket
from app.son.voice import sign_call_token
from tests.backend.test_step2 import _FakeSupabaseClient
from tests.backend.test_step7 import (  # noqa: F401  (_reset_stream_state is an autouse fixture)
    _FakeWebSocket,
    _reset_stream_state,
    _step7_settings,
    _wait_until,
    _ws_headers,
)


def _setup_msg(call_sid: str, token: str) -> dict[str, Any]:
    return {
        "type": "setup",
        "callSid": call_sid,
        "from": "+14633301894",
        "to": "+2347067127487",
        "customParameters": {"direction": "outbound", "callToken": token},
    }


@pytest.mark.asyncio
async def test_setup_failure_after_permit_acquired_releases_permit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database error during setup must not hold a concurrency permit forever."""
    settings = _step7_settings(MAX_CONCURRENT_CALLS=1)
    db = Database(_FakeSupabaseClient())
    call_sid = "CA_SETUP_FAIL"

    async def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("database exploded")

    monkeypatch.setattr(memory, "get_call_session", _boom)

    ws = _FakeWebSocket([_setup_msg(call_sid, sign_call_token(call_sid, settings))], _ws_headers(settings))
    with pytest.raises(RuntimeError, match="database exploded"):
        await handle_conversation_socket(
            ws,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: object(),
            rest_ender=lambda _s, _sid: None,
        )

    semaphore = stream_mod._get_concurrency_semaphore(1)
    assert not semaphore.locked(), "permit leaked after a failed setup"
    assert call_sid not in get_active_sessions()


@pytest.mark.asyncio
async def test_unexpected_error_after_session_exists_finalizes_and_releases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A crash in the receive loop after setup must finalize the call and free the permit."""
    settings = _step7_settings(MAX_CONCURRENT_CALLS=1)
    db = Database(_FakeSupabaseClient())
    call_sid = "CA_LOOP_FAIL"
    await memory.create_call_session(db, call_sid, "+2347067127487", "outbound")

    class _QuietChat:
        async def send_message_stream(self, _message: Any):
            async def _gen():
                if False:
                    yield None

            return _gen()

    ws = _FakeWebSocket([_setup_msg(call_sid, sign_call_token(call_sid, settings))], _ws_headers(settings))
    task = asyncio.create_task(
        handle_conversation_socket(
            ws,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _QuietChat(),
            rest_ender=lambda _s, _sid: None,
            time_scale=0.002,
        )
    )
    await _wait_until(lambda: call_sid in get_active_sessions())

    # A frame that is not valid JSON makes the receive loop raise a non-disconnect error.
    ws._incoming.put_nowait("{not json")
    with pytest.raises(Exception):
        await asyncio.wait_for(task, timeout=2.0)

    semaphore = stream_mod._get_concurrency_semaphore(1)
    assert not semaphore.locked(), "permit leaked after a loop crash"
    assert call_sid not in get_active_sessions()


def test_latency_report_orders_milestones_and_skips_missing() -> None:
    session = stream_mod.CallSession(call_sid="CA_T", phone=None, direction="inbound")
    session.timings.update({"setup": 10.0, "context_ready": 10.5, "first_token": 11.0, "first_audio": 11.25})
    assert session.latency_report() == {
        "context_ready_ms": 500,
        "first_token_ms": 500,
        "first_audio_ms": 250,
        "first_audio_latency_ms": 1250,
    }
    partial = stream_mod.CallSession(call_sid="CA_P", phone=None, direction="inbound")
    partial.timings.update({"setup": 1.0, "context_ready": 1.2})
    assert partial.latency_report() == {"context_ready_ms": 200}


@pytest.mark.asyncio
async def test_first_turn_logs_first_audio_latency(caplog: pytest.LogCaptureFixture) -> None:
    import logging
    from types import SimpleNamespace

    settings = _step7_settings()
    db = Database(_FakeSupabaseClient())
    call_sid = "CA_LATENCY"
    await memory.create_call_session(db, call_sid, "+2347067127487", "outbound")

    class _Chat:
        async def send_message_stream(self, _message: Any):
            async def _gen():
                yield SimpleNamespace(text="Allô, c'est Marie! ", function_calls=[])

            return _gen()

    ws = _FakeWebSocket([_setup_msg(call_sid, sign_call_token(call_sid, settings))], _ws_headers(settings))
    with caplog.at_level(logging.INFO, logger="app.son.stream"):
        task = asyncio.create_task(
            handle_conversation_socket(
                ws,  # type: ignore[arg-type]
                settings,
                db,
                chat_factory=lambda _s, _p: _Chat(),
                rest_ender=lambda _s, _sid: None,
                time_scale=0.002,
            )
        )
        await _wait_until(lambda: any("Marie" in m.get("token", "") for m in ws.sent))
        await _wait_until(lambda: any("First turn latency" in r.getMessage() for r in caplog.records))
        ws.disconnect()
        await asyncio.wait_for(task, timeout=2.0)

    line = next(r.getMessage() for r in caplog.records if "First turn latency" in r.getMessage())
    assert call_sid in line
    assert "first_audio_latency_ms=" in line
