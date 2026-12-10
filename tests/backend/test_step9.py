"""Step 9 tests: Holy Ghost sessions, outbound calls, ownership isolation, SSE, and REST."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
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
from app.holy_ghost.sessions import SESSION_COOKIE_NAME, hash_session_token
from app.main import create_app
from app.son import gateways
from app.son.lifecycle import clear_active_calls
from tests.backend.test_step2 import _FakeSupabaseClient


def _step9_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "APP_ENV": "development",
        "APP_SECRET_KEY": "step9-secret-key",
        "PUBLIC_BASE_URL": "https://paris-world-voice.onrender.com",
        "TWILIO_ACCOUNT_SID": "AC123",
        "TWILIO_AUTH_TOKEN": "step9-twilio-token",
        "TWILIO_PHONE_NUMBER": "+15551234567",
        "GEMINI_API_KEY": "",
        "SKIP_TWILIO_SIGNATURE": False,
        "REQUIRE_PAIRING_CODE": True,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_active_calls()
    clear_public_rate_limits()

    async def _fast_env(_now: Any = None) -> ParisEnvironment:
        return ParisEnvironment(
            paris_date=date(2026, 12, 10),
            weekday="Thursday",
            local_time="16:00",
            time_of_day="afternoon",
            weather="overcast",
            temperature=8.5,
        )

    async def _fast_pulse(paris_date: date, _db: Any, _settings: Any = None) -> DailyPulse:
        return DailyPulse(
            paris_date=paris_date,
            micro_event="Benoît brought croissants to the gallery.",
            journal_post="Quiet Thursday at the foundation.",
            book_progress="page 115 of La Vie devant soi",
            source="fallback",
        )

    monkeypatch.setattr(bridge_mod, "get_paris_environment", _fast_env)
    monkeypatch.setattr(bridge_mod, "get_or_create_daily_pulse", _fast_pulse)


def test_session_creation_hashing_and_expiry() -> None:
    settings = _step9_settings()
    fake_client = _FakeSupabaseClient()
    app = create_app(settings)
    app.state.db = Database(fake_client)
    app.state.db_ready = True
    client = TestClient(app)

    # Unauthenticated private route rejected
    assert client.get("/api/calls/current").status_code == 401

    # Create session -> HttpOnly cookie + SHA-256 hash stored
    resp = client.post("/api/session")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    raw_cookie = resp.cookies.get(SESSION_COOKIE_NAME)
    assert raw_cookie
    assert len(fake_client.tables["web_sessions"]) == 1
    stored_hash = fake_client.tables["web_sessions"][0]["token_hash"]
    assert stored_hash == hash_session_token(raw_cookie)
    assert stored_hash != raw_cookie

    # Subsequent call succeeds
    assert client.get("/api/calls/current").status_code == 200

    # Expired session rejected
    fake_client.tables["web_sessions"][0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(minutes=5)
    ).isoformat()
    assert client.get("/api/calls/current").status_code == 401


def test_outbound_pairing_and_ownership_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _step9_settings()
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    app = create_app(settings)
    app.state.db = db
    app.state.db_ready = True

    monkeypatch.setattr(
        gateways,
        "create_twilio_outbound_call",
        lambda _s, to_number: "CA_REAL_TWILIO_SID_99",
    )

    client_owner = TestClient(app)
    client_other = TestClient(app)

    # Without session -> 401
    assert (
        client_other.post(
            "/api/calls/outbound",
            json={"phone_number": "+2348162388084", "consent": True},
        ).status_code
        == 401
    )

    client_owner.post("/api/session")
    client_other.post("/api/session")

    # Bad phone or no consent -> 422
    assert (
        client_owner.post(
            "/api/calls/outbound",
            json={"phone_number": "08162388084", "consent": True},
        ).status_code
        == 422
    )
    assert (
        client_owner.post(
            "/api/calls/outbound",
            json={"phone_number": "+2348162388084", "consent": False},
        ).status_code
        == 422
    )

    # Valid outbound call returns public ID (never raw Call SID) + 4-digit pairing code
    out_resp = client_owner.post(
        "/api/calls/outbound",
        json={"phone_number": "+2348162388084", "consent": True},
    )
    assert out_resp.status_code == 200
    body = out_resp.json()
    assert body["status"] == "initiated"
    assert body["call_sid_public_id"] != "CA_REAL_TWILIO_SID_99"
    assert len(body["pairing_code"]) == 4
    assert fake_client.tables["call_sessions"][0]["call_sid"] == "CA_REAL_TWILIO_SID_99"

    # Before pairing, profile is 404 and notes are empty
    assert client_owner.get("/api/user/me/profile").status_code == 404
    assert client_owner.get("/api/user/me/notes").json() == {"notes": []}

    # Simulate Twilio outbound-connect with the pairing code
    params = {"CallSid": "CA_REAL_TWILIO_SID_99", "Digits": body["pairing_code"]}
    sig = RequestValidator(settings.TWILIO_AUTH_TOKEN).compute_signature(
        f"{settings.PUBLIC_BASE_URL}/api/twilio/outbound-connect?attempt=1",
        params,
    )
    pair_resp = client_owner.post(
        "/api/twilio/outbound-connect?attempt=1",
        data=params,
        headers={"X-Twilio-Signature": sig},
    )
    assert pair_resp.status_code == 200
    assert fake_client.tables["call_sessions"][0]["verified_for_session"] is True

    # Add caller memory + note for that verified call
    fake_client.tables["callers"][0]["name"] = "Caleb"
    fake_client.tables["callers"][0]["city"] = "Lagos"
    fake_client.tables["french_notes"].append(
        {
            "id": str(uuid4()),
            "phone_number": "+2348162388084",
            "call_sid": "CA_REAL_TWILIO_SID_99",
            "mistake": "je suis chaud",
            "correction": "j'ai chaud",
            "explanation": "Use avoir chaud.",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    # Owner sees profile and notes
    prof_resp = client_owner.get("/api/user/me/profile")
    assert prof_resp.status_code == 200
    assert prof_resp.json()["name"] == "Caleb"
    assert len(client_owner.get("/api/user/me/notes").json()["notes"]) == 1

    # Another browser session CANNOT read or reset owner's data
    assert client_other.get("/api/user/me/profile").status_code == 404
    assert client_other.get("/api/user/me/notes").json() == {"notes": []}
    assert (
        client_other.request(
            "DELETE", "/api/user/me/reset", json={"confirm": True}
        ).status_code
        == 404
    )

    # Owner reset requires confirm=true
    assert (
        client_owner.request(
            "DELETE", "/api/user/me/reset", json={"confirm": False}
        ).status_code
        == 422
    )
    reset_ok = client_owner.request(
        "DELETE", "/api/user/me/reset", json={"confirm": True}
    )
    assert reset_ok.status_code == 200
    assert client_owner.get("/api/user/me/notes").json() == {"notes": []}
    assert client_owner.get("/api/user/me/profile").json()["name"] is None


@pytest.mark.asyncio
async def test_sse_replay_order_keepalive_and_session_isolation() -> None:
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    s1 = str(uuid4())
    s2 = str(uuid4())

    fake_client.tables["browser_events"].extend(
        [
            {
                "id": 1,
                "session_id": s1,
                "type": "call_started",
                "payload": {"call_id": "c1"},
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
            {
                "id": 2,
                "session_id": s2,
                "type": "french_note",
                "payload": {
                    "id": str(uuid4()),
                    "mistake": "secret",
                    "correction": "secret",
                    "explanation": "belonging to s2",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
            {
                "id": 3,
                "session_id": s1,
                "type": "call_ended",
                "payload": {"call_id": "c1", "notes_count": 0},
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
        ]
    )

    # Replay from cursor=0 for session s1: must see 1 and 3 only (never s2's event 2)
    frames_from_0 = [
        frame
        async for frame in stream_session_events(
            db,
            s1,
            last_id=0,
            poll_interval=0.01,
            keepalive_interval=0.0,
            max_cycles=2,
        )
    ]
    joined = "".join(frames_from_0)
    assert "id: 1\nevent: call_started" in joined
    assert "id: 3\nevent: call_ended" in joined
    assert "belonging to s2" not in joined
    assert ": keepalive\n\n" in joined

    # Replay with Last-Event-ID=1: must emit only event 3 (no duplicate of 1)
    frames_after_1 = [
        frame
        async for frame in stream_session_events(
            db,
            s1,
            last_id=1,
            poll_interval=0.01,
            keepalive_interval=60.0,
            max_cycles=1,
        )
    ]
    assert len(frames_after_1) == 1
    assert frames_after_1[0].startswith("id: 3\nevent: call_ended")


def test_public_paris_status_journal_config_and_rate_limit() -> None:
    settings = _step9_settings()
    fake_client = _FakeSupabaseClient()
    for day in range(1, 10):
        fake_client.tables["daily_pulses"].append(
            {
                "paris_date": f"2026-12-0{day}",
                "micro_event": f"Day {day} micro event",
                "journal_post": f"Day {day} journal post",
                "book_progress": f"page {day * 10}",
                "source": "gemini",
            }
        )
    app = create_app(settings)
    app.state.db = Database(fake_client)
    app.state.db_ready = True
    client = TestClient(app)

    cfg = client.get("/api/config")
    assert cfg.status_code == 200
    assert cfg.json()["marie_phone_e164"] == "+15551234567"
    assert cfg.json()["marie_phone_display"] == "+1 (555) 123-4567"

    status = client.get("/api/paris/status")
    assert status.status_code == 200
    assert status.json()["time_of_day"] == "afternoon"
    assert status.json()["weather"] == "overcast"

    journal = client.get("/api/paris/journal")
    assert journal.status_code == 200
    dates = [entry["paris_date"] for entry in journal.json()["entries"]]
    assert len(dates) == 7
    assert dates == sorted(dates)  # oldest to newest

    # 60/min/IP limit triggers 429 on 61st GET
    for _ in range(57):
        assert client.get("/api/config").status_code == 200
    assert client.get("/api/config").status_code == 429
