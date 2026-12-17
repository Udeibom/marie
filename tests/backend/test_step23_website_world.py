"""Step 23 tests: website world exposure, verified-only browser events, and phone-only isolation (phase 10)."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app  # noqa: F401
from app.config import Settings
from app.contracts import MemoryNoteEvent, WorldEventEvent, parse_browser_event
from app.db import Database
from app.father import memory
from app.father.pulse import PARIS_TZ
from app.father.tools import ToolExecutionContext, execute_tool_call
from app.holy_ghost import bridge as bridge_mod
from app.son.stream import handle_conversation_socket
from app.son.voice import sign_call_token
from tests.backend.test_step2 import _FakeSupabaseClient
from tests.backend.test_step7 import (  # noqa: F401
    _FakeWebSocket,
    _reset_stream_state,
    _step7_settings,
    _wait_until,
    _ws_headers,
)


def test_parse_world_event_and_memory_note_browser_events() -> None:
    we = parse_browser_event(
        {
            "id": 10,
            "type": "world_event",
            "payload": {"call_id": "CA1", "thread": "lighting", "headline": "Benoît moved two spots."},
        }
    )
    assert isinstance(we, WorldEventEvent)
    assert we.payload.thread == "lighting"

    mn = parse_browser_event(
        {
            "id": 11,
            "type": "memory_note",
            "payload": {"call_id": "CA1", "text": "Likes jazz in Lagos", "kind": "fact"},
        }
    )
    assert isinstance(mn, MemoryNoteEvent)
    assert mn.payload.text == "Likes jazz in Lagos"


@pytest.mark.asyncio
async def test_verified_web_call_emits_world_and_memory_events_while_phone_only_call_does_not() -> None:
    db = Database(_FakeSupabaseClient())
    phone = "+2348015550101"

    # 1. Direct phone-only call (no browser_session_id, verified_for_session=False)
    await memory.create_call_session(db, "CA_PHONE_ONLY", phone, "inbound")
    ctx_phone = ToolExecutionContext(call_sid="CA_PHONE_ONLY", phone_number=phone, browser_session_id=None)
    res_phone = await execute_tool_call("update_caller_fact", {"new_fact": "Plays cello"}, ctx_phone, db)
    assert res_phone.ok is True
    assert db.client.tables["browser_events"] == []

    # 2. Verified website-initiated call emits memory_note
    session_id = str(uuid4())
    await memory.create_call_session(
        db,
        "CA_WEB_1",
        phone,
        "outbound",
        browser_session_id=session_id,
        verified_for_session=True,
    )
    ctx_web = ToolExecutionContext(call_sid="CA_WEB_1", phone_number=phone, browser_session_id=session_id)
    res_web = await execute_tool_call("update_caller_fact", {"new_fact": "Lives near Ikeja"}, ctx_web, db)
    assert res_web.ok is True
    mem_events = [e for e in db.client.tables["browser_events"] if e["type"] == "memory_note"]
    assert len(mem_events) == 1
    assert mem_events[0]["payload"]["text"] == "Lives near Ikeja"


@pytest.mark.asyncio
async def test_socket_setup_emits_world_events_only_when_verified_web_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.contracts import DailyPulse
    from app.father.world import book_progress_for, events_for
    from app.son import stream as stream_mod

    settings = _step7_settings()
    db = Database(_FakeSupabaseClient())
    monkeypatch.setattr(stream_mod, "get_paris_environment", _fast_env_fn())

    async def _pulse_with_events(paris_date: Any, _db: Any, _settings: Any = None) -> DailyPulse:
        evs = events_for(paris_date)
        return DailyPulse(
            paris_date=paris_date,
            micro_event=str(evs[0]["headline"]),
            journal_post="Quiet evening near Père Lachaise.",
            book_progress=book_progress_for(paris_date),
            source="fallback",
            events=evs,
        )

    monkeypatch.setattr(stream_mod, "get_or_create_daily_pulse", _pulse_with_events)

    class _FakeChat:
        async def send_message_stream(self, _message: Any):
            async def _gen():
                yield SimpleNamespace(text="Allô? Bonsoir!", function_calls=[])

            return _gen()

    # Phone-only inbound call: no browser_session_id -> works without a browser session and emits 0 browser_events
    ws_phone = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": "CA_DIRECT_CALL",
                "from": "+2348015550200",
                "to": "+15551234567",
                "customParameters": {
                    "direction": "inbound",
                    "callToken": sign_call_token("CA_DIRECT_CALL", settings),
                },
            }
        ],
        _ws_headers(settings),
    )
    ws_phone.disconnect()
    await handle_conversation_socket(
        ws_phone,  # type: ignore[arg-type]
        settings,
        db,
        chat_factory=lambda _s, _p: _FakeChat(),
        rest_ender=lambda _s, _sid: None,
        reconnect_grace=0.02,
        time_scale=0.002,
    )
    assert db.client.tables["browser_events"] == []

    # Verified website call: emits call_started + world_event rows
    web_sid = str(uuid4())
    await memory.create_call_session(
        db,
        "CA_WEB_CALL",
        "+2348015550201",
        "outbound",
        browser_session_id=web_sid,
        verified_for_session=True,
    )
    ws_web = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": "CA_WEB_CALL",
                "from": "+15551234567",
                "to": "+2348015550201",
                "customParameters": {
                    "direction": "outbound",
                    "callToken": sign_call_token("CA_WEB_CALL", settings),
                },
            }
        ],
        _ws_headers(settings),
    )
    ws_web.disconnect()
    await handle_conversation_socket(
        ws_web,  # type: ignore[arg-type]
        settings,
        db,
        chat_factory=lambda _s, _p: _FakeChat(),
        rest_ender=lambda _s, _sid: None,
        reconnect_grace=0.02,
        time_scale=0.002,
    )
    world_events = [e for e in db.client.tables["browser_events"] if e["type"] == "world_event"]
    assert len(world_events) >= 1


def test_paris_status_includes_headline_events(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge_mod.clear_public_rate_limits()
    db = Database(_FakeSupabaseClient())
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="")
    monkeypatch.setattr(bridge_mod, "get_paris_environment", _fast_env_fn())

    app = create_app(settings)
    app.state.db = db
    app.state.db_ready = True
    client = TestClient(app)

    resp = client.get("/api/paris/status")
    assert resp.status_code == 200
    body = resp.json()
    assert "headline_events" in body
    assert len(body["headline_events"]) >= 2
    assert all("thread" in item and "headline" in item for item in body["headline_events"])


def _fast_env_fn():
    from app.contracts import ParisEnvironment

    async def _env(_now: Any = None) -> ParisEnvironment:
        now = datetime(2027, 1, 15, 20, 15, tzinfo=PARIS_TZ)
        return ParisEnvironment(
            paris_date=now.date(),
            weekday="Friday",
            local_time="20:15",
            time_of_day="night",
            weather="clear sky",
            temperature=9.0,
        )

    return _env
