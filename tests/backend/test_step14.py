"""Step 14 cross-cutting integration tests (Spec 15)."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.config import Settings
from app.contracts import DailyPulse, ParisEnvironment
from app.db import Database
from app.father import memory
from app.holy_ghost import bridge as bridge_mod
from app.holy_ghost.bridge import clear_public_rate_limits, stream_session_events
from app.main import create_app
from app.son import stream as stream_mod
from app.son.lifecycle import clear_active_calls
from app.son.stream import get_active_sessions, handle_conversation_socket
from app.son.voice import sign_call_token
from tests.backend.test_step2 import _FakeSupabaseClient
from tests.backend.test_step7 import _FakeWebSocket, _wait_until, _ws_headers


def _step14_settings() -> Settings:
    return Settings(
        APP_ENV="development",
        APP_SECRET_KEY="step14-secret-key",
        PUBLIC_BASE_URL="https://paris-world-voice.onrender.com",
        TWILIO_ACCOUNT_SID="AC123",
        TWILIO_AUTH_TOKEN="step14-twilio-token",
        TWILIO_PHONE_NUMBER="+15551234567",
        GEMINI_API_KEY="",
        SKIP_TWILIO_SIGNATURE=False,
        MAX_CONCURRENT_CALLS=4,
    )


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    get_active_sessions().clear()
    clear_active_calls()
    clear_public_rate_limits()

    async def _fast_env(_now: Any = None) -> ParisEnvironment:
        return ParisEnvironment(
            paris_date=date(2026, 12, 10),
            weekday="Thursday",
            local_time="20:30",
            time_of_day="night",
            weather=None,
            temperature=None,
        )

    async def _fast_pulse(paris_date: date, _db: Any, _settings: Any = None) -> DailyPulse:
        return DailyPulse(
            paris_date=paris_date,
            micro_event="Benoît delayed the print proof.",
            journal_post="Quiet night near Père Lachaise.",
            book_progress="page 120 of La Vie devant soi",
            source="fallback",
        )

    monkeypatch.setattr(stream_mod, "get_paris_environment", _fast_env)
    monkeypatch.setattr(stream_mod, "get_or_create_daily_pulse", _fast_pulse)
    monkeypatch.setattr(bridge_mod, "get_paris_environment", _fast_env)
    monkeypatch.setattr(bridge_mod, "get_or_create_daily_pulse", _fast_pulse)


def test_supabase_unavailable_and_weather_unavailable_degrade_gracefully() -> None:
    settings = _step14_settings()
    app = create_app(settings)
    app.state.db = None
    app.state.db_ready = False
    client = TestClient(app)

    # Weather unavailable + DB unavailable -> /api/paris/status still returns 200
    resp = client.get("/api/paris/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["weather"] is None
    assert body["micro_event"]

    # DB unavailable on session route -> uniform 503 error
    sess = client.post("/api/session")
    assert sess.status_code == 503
    assert sess.json()["error"]["code"] == "db_unavailable"


@pytest.mark.asyncio
async def test_concurrent_callers_isolated_and_browser_disconnect_catches_up() -> None:
    settings = _step14_settings()
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)

    sess_a = str(uuid4())
    sess_b = str(uuid4())
    await memory.create_call_session(
        db, "CA_CONC_A", "+2348011111111", "outbound", browser_session_id=sess_a, verified_for_session=True
    )
    await memory.create_call_session(
        db, "CA_CONC_B", "+2348022222222", "outbound", browser_session_id=sess_b, verified_for_session=True
    )

    class _NamedChat:
        def __init__(self, label: str) -> None:
            self.label = label
            self.turn = 0

        async def send_message_stream(self, message: Any):
            self.turn += 1
            if self.turn == 1:
                yield SimpleNamespace(text=f"Bonjour {self.label}!", function_calls=[])
                return
            if isinstance(message, list):
                yield SimpleNamespace(text=f"C'est noté {self.label}.", function_calls=[])
                return
            fc = SimpleNamespace(
                name="save_french_note",
                args={
                    "mistake": f"mistake-{self.label}",
                    "correction": f"correction-{self.label}",
                    "explanation": f"explanation-{self.label}",
                },
                id=f"fc-{self.label}",
            )
            yield SimpleNamespace(text=f"Note saved for {self.label}.", function_calls=[fc])

    ws_a = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": "CA_CONC_A",
                "from": "+1555",
                "to": "+2348011111111",
                "direction": "outbound",
                "customParameters": {"direction": "outbound", "callToken": sign_call_token("CA_CONC_A", settings)},
            }
        ],
        _ws_headers(settings),
    )
    ws_b = _FakeWebSocket(
        [
            {
                "type": "setup",
                "callSid": "CA_CONC_B",
                "from": "+1555",
                "to": "+2348022222222",
                "direction": "outbound",
                "customParameters": {"direction": "outbound", "callToken": sign_call_token("CA_CONC_B", settings)},
            }
        ],
        _ws_headers(settings),
    )

    t_a = asyncio.create_task(
        handle_conversation_socket(
            ws_a,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _NamedChat("Alpha"),
            rest_ender=lambda _s, _sid: None,
            reconnect_grace=0.1,
            time_scale=0.05,
        )
    )
    t_b = asyncio.create_task(
        handle_conversation_socket(
            ws_b,  # type: ignore[arg-type]
            settings,
            db,
            chat_factory=lambda _s, _p: _NamedChat("Beta"),
            rest_ender=lambda _s, _sid: None,
            reconnect_grace=0.1,
            time_scale=0.05,
        )
    )

    await _wait_until(
        lambda: any("Alpha" in m.get("token", "") for m in ws_a.sent)
        and any("Beta" in m.get("token", "") for m in ws_b.sent)
    )

    # Browser for session A disconnected before note arrived, while call continues
    ws_a.push({"type": "prompt", "voicePrompt": "help Alpha", "last": True})
    ws_b.push({"type": "prompt", "voicePrompt": "help Beta", "last": True})
    await _wait_until(lambda: len(fake_client.tables["french_notes"]) == 2)

    # Mid-call WebSocket disconnect finalizes cleanly after grace period
    ws_a.disconnect()
    ws_b.disconnect()
    await asyncio.gather(t_a, t_b)
    await _wait_until(lambda: not get_active_sessions())

    # Browser A reconnects via SSE cursor and catches up on all missed events for A only
    frames_a = [
        f
        async for f in stream_session_events(
            db, sess_a, last_id=0, poll_interval=0.01, keepalive_interval=60.0, max_cycles=1
        )
    ]
    joined_a = "".join(frames_a)
    assert "mistake-Alpha" in joined_a
    assert "call_ended" in joined_a
    assert "mistake-Beta" not in joined_a


def test_repeated_twilio_status_callback_is_idempotent() -> None:
    settings = _step14_settings()
    fake_client = _FakeSupabaseClient()
    fake_client.tables["callers"].append({"phone_number": "+2348011111111"})
    fake_client.tables["call_sessions"].append(
        {
            "call_sid": "CA_DUP_CB",
            "phone_number": "+2348011111111",
            "direction": "outbound",
            "browser_session_id": str(uuid4()),
            "verified_for_session": True,
            "status": "initiated",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    app = create_app(settings)
    app.state.db = Database(fake_client)
    app.state.db_ready = True
    client = TestClient(app)

    params = {"CallSid": "CA_DUP_CB", "CallStatus": "completed"}
    sig = RequestValidator(settings.TWILIO_AUTH_TOKEN).compute_signature(
        f"{settings.PUBLIC_BASE_URL}/api/twilio/status", params
    )
    for _ in range(3):
        r = client.post("/api/twilio/status", data=params, headers={"X-Twilio-Signature": sig})
        assert r.status_code == 204

    ended = [e for e in fake_client.tables["browser_events"] if e["type"] == "call_ended"]
    assert len(ended) == 1
