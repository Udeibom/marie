"""Step 10 tests: Cost controls, global budgets, country filter, kill switch, and security."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.config import Settings
from app.db import Database
from app.main import create_app, mask_phone
from app.son import gateways
from app.son.lifecycle import clear_active_calls
from tests.backend.test_step2 import _FakeSupabaseClient


def _step10_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "APP_ENV": "development",
        "APP_SECRET_KEY": "step10-secret-key",
        "PUBLIC_BASE_URL": "https://paris-world-voice.onrender.com",
        "TWILIO_ACCOUNT_SID": "AC123",
        "TWILIO_AUTH_TOKEN": "step10-twilio-token",
        "TWILIO_PHONE_NUMBER": "+15551234567",
        "GEMINI_API_KEY": "fake-gemini",
        "SUPABASE_URL": "https://proj.supabase.co",
        "SUPABASE_SERVICE_ROLE_KEY": "fake-service-role",
        "SKIP_TWILIO_SIGNATURE": False,
        "OUTBOUND_CALL_LIMIT_PER_HOUR": 3,
        "GLOBAL_DAILY_CALL_LIMIT": 60,
        "GLOBAL_DAILY_MINUTES_LIMIT": 240,
        "MAX_CONCURRENT_CALLS": 10,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(autouse=True)
def _reset_calls() -> None:
    clear_active_calls()


def test_outbound_rate_limits_and_hashed_phone_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _step10_settings(OUTBOUND_CALL_LIMIT_PER_HOUR=2, MAX_CONCURRENT_CALLS=20)
    fake_client = _FakeSupabaseClient()
    app = create_app(settings)
    app.state.db = Database(fake_client)
    app.state.db_ready = True

    counter = 0

    def fake_call(_s: Settings, to_number: str) -> str:
        nonlocal counter
        counter += 1
        return f"CA_RATE_{counter}"

    monkeypatch.setattr(gateways, "create_twilio_outbound_call", fake_call)

    client = TestClient(app)
    client.post("/api/session")

    phone = "+2348162388084"
    for _ in range(2):
        clear_active_calls()
        r = client.post("/api/calls/outbound", json={"phone_number": phone, "consent": True})
        assert r.status_code == 200

    # 3rd call within the hour triggers 429 and does NOT store raw phone in outbound_attempts
    clear_active_calls()
    r3 = client.post("/api/calls/outbound", json={"phone_number": phone, "consent": True})
    assert r3.status_code == 429
    assert len(fake_client.tables["outbound_attempts"]) == 2
    for row in fake_client.tables["outbound_attempts"]:
        assert phone not in row["phone_hash"]

    # After moving timestamps > 1h ago, hourly resets, up to daily limit (6) or session limit (5)
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    for row in fake_client.tables["outbound_attempts"]:
        row["created_at"] = old_ts

    clear_active_calls()
    r_after = client.post("/api/calls/outbound", json={"phone_number": phone, "consent": True})
    assert r_after.status_code == 200

    # Session daily cap (5) blocks on 6th call even with different phone numbers
    for idx in range(2):
        clear_active_calls()
        assert (
            client.post(
                "/api/calls/outbound",
                json={"phone_number": f"+23480000000{idx}1", "consent": True},
            ).status_code
            == 200
        )
    clear_active_calls()
    r_sess_cap = client.post(
        "/api/calls/outbound",
        json={"phone_number": "+2348000000099", "consent": True},
    )
    assert r_sess_cap.status_code == 429


def test_global_daily_call_and_minutes_limits_and_country_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _step10_settings(
        GLOBAL_DAILY_CALL_LIMIT=2,
        GLOBAL_DAILY_MINUTES_LIMIT=10,
        OUTBOUND_ALLOWED_COUNTRY_CODES="+234,+1",
    )
    fake_client = _FakeSupabaseClient()
    app = create_app(settings)
    app.state.db = Database(fake_client)
    app.state.db_ready = True

    monkeypatch.setattr(
        gateways, "create_twilio_outbound_call", lambda _s, to_number: "CA_OK"
    )
    client = TestClient(app)
    client.post("/api/session")

    # Country filter rejects +33, allows +234
    r_fr = client.post(
        "/api/calls/outbound",
        json={"phone_number": "+33612345678", "consent": True},
    )
    assert r_fr.status_code == 400
    assert r_fr.json()["error"]["code"] == "country_not_allowed"

    # Seed 2 call sessions today -> hits GLOBAL_DAILY_CALL_LIMIT=2
    now_iso = datetime.now(timezone.utc).isoformat()
    fake_client.tables["call_sessions"].extend(
        [
            {"call_sid": "CA_1", "phone_number": "+15550001", "direction": "inbound", "created_at": now_iso},
            {"call_sid": "CA_2", "phone_number": "+15550002", "direction": "inbound", "created_at": now_iso},
        ]
    )
    r_cap = client.post(
        "/api/calls/outbound",
        json={"phone_number": "+2348162388084", "consent": True},
    )
    assert r_cap.status_code == 429

    # Inbound also plays busy message when global cap is exceeded
    p_in = {"CallSid": "CA_IN_CAP", "From": "+2348162388084"}
    sig = RequestValidator(settings.TWILIO_AUTH_TOKEN).compute_signature(
        f"{settings.PUBLIC_BASE_URL}/api/twilio/inbound", p_in
    )
    r_in = client.post(
        "/api/twilio/inbound", data=p_in, headers={"X-Twilio-Signature": sig}
    )
    assert r_in.status_code == 200
    root = ET.fromstring(r_in.text)
    assert root.find("./Hangup") is not None
    assert "tomorrow" in (root.find("./Say").text or "")

    # Minutes limit check: 1 call of 12 minutes >= GLOBAL_DAILY_MINUTES_LIMIT=10
    fake_client.tables["call_sessions"].clear()
    fake_client.tables["call_sessions"].append(
        {
            "call_sid": "CA_LONG",
            "phone_number": "+15550003",
            "direction": "inbound",
            "started_at": (datetime.now(timezone.utc) - timedelta(minutes=12)).isoformat(),
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "created_at": now_iso,
        }
    )
    r_min = client.post(
        "/api/calls/outbound",
        json={"phone_number": "+2348162388084", "consent": True},
    )
    assert r_min.status_code == 429


def test_kill_switch_db_flag_and_production_cookie_security(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _step10_settings(APP_ENV="production")
    fake_client = _FakeSupabaseClient(
        table_names=(
            "callers",
            "web_sessions",
            "call_sessions",
            "french_notes",
            "daily_pulses",
            "browser_events",
            "outbound_attempts",
            "kill_switch",
        )
    )
    fake_client.tables["kill_switch"].append({"id": 1, "enabled": True})

    app = create_app(settings)
    app.state.db = Database(fake_client)
    app.state.db_ready = True
    client = TestClient(app, base_url="https://paris-world-voice.onrender.com")

    # CORS disabled in production
    cors_resp = client.options(
        "/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in cors_resp.headers

    # Session cookie has Secure in production
    sess_resp = client.post("/api/session")
    assert sess_resp.status_code == 200
    set_cookie = sess_resp.headers.get("set-cookie", "")
    assert "Secure" in set_cookie
    assert "HttpOnly" in set_cookie

    # DB kill_switch blocks outbound with 503 and inbound plays busy message
    out_resp = client.post(
        "/api/calls/outbound",
        json={"phone_number": "+2348162388084", "consent": True},
    )
    assert out_resp.status_code == 503

    p_in = {"CallSid": "CA_KS_DB", "From": "+2348162388084"}
    sig = RequestValidator(settings.TWILIO_AUTH_TOKEN).compute_signature(
        f"{settings.PUBLIC_BASE_URL}/api/twilio/inbound", p_in
    )
    with caplog.at_level(logging.INFO):
        r_in = client.post(
            "/api/twilio/inbound", data=p_in, headers={"X-Twilio-Signature": sig}
        )
    assert r_in.status_code == 200
    assert ET.fromstring(r_in.text).find("./Hangup") is not None
    assert "+2348162388084" not in caplog.text
    assert mask_phone("+2348162388084") == "+23481****8084"
