"""Step 4 tests: Twilio gateways, TwiML, disclosure, lifecycle, and clean_for_tts."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.son import gateways
from app.son.lifecycle import (
    active_call_count,
    can_transition,
    clear_active_calls,
    normalize_call_status,
    register_active_call,
    transition_call_status,
)
from app.son.voice import (
    build_conversation_relay_twiml,
    clean_for_tts,
    sign_call_token,
    verify_call_token,
)
from tests.backend.test_step2 import _FakeSupabaseClient


def _step4_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "APP_ENV": "development",
        "APP_SECRET_KEY": "step4-test-secret",
        "PUBLIC_BASE_URL": "https://paris-world-voice.onrender.com",
        "TWILIO_ACCOUNT_SID": "AC1234567890",
        "TWILIO_AUTH_TOKEN": "step4-twilio-token",
        "TWILIO_PHONE_NUMBER": "+15551234567",
        "SKIP_TWILIO_SIGNATURE": False,
        "VOICE_MODE": "multi",
        "MAX_CONCURRENT_CALLS": 3,
        "REQUIRE_PAIRING_CODE": True,
        "DISCLOSURE_FIRST": (
            "Welcome to Paris-World, an interactive fiction. "
            "Marie is a fictional character, voiced by AI. Connecting you now."
        ),
        "DISCLOSURE_RETURNING": "Paris-World, an AI-voiced fiction. Connecting you to Marie.",
    }
    base.update(overrides)
    return Settings(**base)


def _signed_headers(
    settings: Settings,
    path: str,
    params: dict[str, str],
) -> dict[str, str]:
    validator = RequestValidator(settings.TWILIO_AUTH_TOKEN)
    sig = validator.compute_signature(f"{settings.PUBLIC_BASE_URL}{path}", params)
    return {"X-Twilio-Signature": sig}


@pytest.fixture(autouse=True)
def _reset_active_calls() -> None:
    clear_active_calls()


def test_clean_for_tts_preserves_accents_and_strips_stage_directions() -> None:
    raw = "Marie: *sighs softly* Bonjour! [laughs] Ça va **très** bien 😄 # "
    assert clean_for_tts(raw) == "Bonjour! Ça va très bien"

    chunk = clean_for_tts(" **Bonjour** à tous ", preserve_edges=True)
    assert chunk == " Bonjour à tous "

    assert clean_for_tts("Marie: [cough] *pause*") == ""


def test_call_token_signing_and_verification() -> None:
    settings = _step4_settings()
    token = sign_call_token("CA123", settings, ttl_seconds=60, now=1000)
    assert verify_call_token(token, "CA123", settings, now=1030) is True
    assert verify_call_token(token, "CA999", settings, now=1030) is False
    assert verify_call_token(token, "CA123", settings, now=1061) is False
    assert verify_call_token(token + "tamper", "CA123", settings, now=1030) is False


def test_build_twiml_multi_and_dual_disclosure_and_params() -> None:
    settings = _step4_settings(VOICE_MODE="multi")
    xml_first = build_conversation_relay_twiml("CA100", "inbound", returning=False, settings=settings)
    root = ET.fromstring(xml_first)
    children = list(root)
    assert children[0].tag == "Say"
    assert children[0].text == settings.DISCLOSURE_FIRST
    assert children[1].tag == "Connect"

    relay = children[1].find("./ConversationRelay")
    assert relay is not None
    assert relay.attrib["url"] == "wss://paris-world-voice.onrender.com/ws/conversation"
    assert relay.attrib["ttsProvider"] == "ElevenLabs"
    assert relay.attrib["language"] == "multi"
    assert relay.attrib["ttsLanguage"] == "multi"
    assert relay.attrib["echoPromptFiltering"] == "true"
    assert "+1" not in relay.attrib["url"]
    assert "step4" not in relay.attrib["url"]

    langs = relay.findall("./Language")
    assert len(langs) == 1
    assert langs[0].attrib["code"] == "multi"

    params = {p.attrib["name"]: p.attrib["value"] for p in relay.findall("./Parameter")}
    assert params["direction"] == "inbound"
    assert verify_call_token(params["callToken"], "CA100", settings) is True

    dual_settings = _step4_settings(VOICE_MODE="dual")
    xml_ret = build_conversation_relay_twiml("CA101", "outbound", returning=True, settings=dual_settings)
    dual_root = ET.fromstring(xml_ret)
    assert dual_root.find("./Say").text == dual_settings.DISCLOSURE_RETURNING
    dual_langs = dual_root.findall("./Connect/ConversationRelay/Language")
    assert [el.attrib["code"] for el in dual_langs] == ["en-US", "fr-FR"]
    assert dual_langs[0].find("./Failover") is not None

    # Empty disclosure skips <Say> and connects straight to <ConversationRelay>
    no_disc_settings = _step4_settings(DISCLOSURE_FIRST="", DISCLOSURE_RETURNING="")
    xml_direct = build_conversation_relay_twiml("CA102", "inbound", returning=False, settings=no_disc_settings)
    direct_root = ET.fromstring(xml_direct)
    direct_children = list(direct_root)
    assert len(direct_children) == 1
    assert direct_children[0].tag == "Connect"


def test_inbound_signature_accepted_rejected_and_first_vs_returning() -> None:
    settings = _step4_settings()
    fake_client = _FakeSupabaseClient()
    app = create_app(settings)
    app.state.db = Database(fake_client)
    app.state.db_ready = True
    client = TestClient(app)

    # 1. Missing/invalid signature -> 403 uniform error
    bad = client.post("/api/twilio/inbound", data={"CallSid": "CA001", "From": "+2348162388084"})
    assert bad.status_code == 403
    assert bad.json()["error"]["code"] == "forbidden"

    # 2. First call -> DISCLOSURE_FIRST + caller/session stored
    p1 = {"CallSid": "CA001", "From": "+2348162388084"}
    r1 = client.post(
        "/api/twilio/inbound",
        data=p1,
        headers=_signed_headers(settings, "/api/twilio/inbound", p1),
    )
    assert r1.status_code == 200
    root1 = ET.fromstring(r1.text)
    assert root1.find("./Say").text == settings.DISCLOSURE_FIRST
    assert len(fake_client.tables["callers"]) == 1
    assert len(fake_client.tables["call_sessions"]) == 1

    # 3. Returning call from same number -> DISCLOSURE_RETURNING
    p2 = {"CallSid": "CA002", "From": "+2348162388084"}
    r2 = client.post(
        "/api/twilio/inbound",
        data=p2,
        headers=_signed_headers(settings, "/api/twilio/inbound", p2),
    )
    assert r2.status_code == 200
    root2 = ET.fromstring(r2.text)
    assert root2.find("./Say").text == settings.DISCLOSURE_RETURNING

    # 4. Anonymous caller -> no storage
    p_anon = {"CallSid": "CA003", "From": "Anonymous"}
    r3 = client.post(
        "/api/twilio/inbound",
        data=p_anon,
        headers=_signed_headers(settings, "/api/twilio/inbound", p_anon),
    )
    assert r3.status_code == 200
    assert len(fake_client.tables["callers"]) == 1
    assert len(fake_client.tables["call_sessions"]) == 2


def test_inbound_concurrency_limit_and_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _step4_settings(MAX_CONCURRENT_CALLS=1)
    app = create_app(settings)
    client = TestClient(app)

    register_active_call("CA_BUSY_1")
    params = {"CallSid": "CA_OVER", "From": "+2348162388084"}
    resp = client.post(
        "/api/twilio/inbound",
        data=params,
        headers=_signed_headers(settings, "/api/twilio/inbound", params),
    )
    assert resp.status_code == 200
    root = ET.fromstring(resp.text)
    assert root.find("./Hangup") is not None
    assert "another call" in (root.find("./Say").text or "")

    clear_active_calls()
    monkeypatch.setenv("KILL_SWITCH", "true")
    resp_ks = client.post(
        "/api/twilio/inbound",
        data=params,
        headers=_signed_headers(settings, "/api/twilio/inbound", params),
    )
    assert resp_ks.status_code == 200
    root_ks = ET.fromstring(resp_ks.text)
    assert root_ks.find("./Hangup") is not None
    assert "tomorrow" in (root_ks.find("./Say").text or "")


def test_outbound_connect_pairing_code_flow() -> None:
    settings = _step4_settings(REQUIRE_PAIRING_CODE=True)
    fake_client = _FakeSupabaseClient()
    fake_client.tables["callers"].append({"phone_number": "+2348162388084"})
    fake_client.tables["call_sessions"].append(
        {
            "call_sid": "CA_OUT_1",
            "phone_number": "+2348162388084",
            "direction": "outbound",
            "pairing_code_hash": gateways.hash_secret_value("4829", settings),
            "verified_for_session": False,
            "status": "initiated",
        }
    )

    app = create_app(settings)
    app.state.db = Database(fake_client)
    app.state.db_ready = True
    client = TestClient(app)

    # Initial answer: disclosure + Gather
    p0 = {"CallSid": "CA_OUT_1"}
    r0 = client.post(
        "/api/twilio/outbound-connect",
        data=p0,
        headers=_signed_headers(settings, "/api/twilio/outbound-connect", p0),
    )
    assert r0.status_code == 200
    root0 = ET.fromstring(r0.text)
    assert root0.find("./Say").text == settings.DISCLOSURE_RETURNING
    assert root0.find("./Gather").attrib["numDigits"] == "4"

    # Attempt 1 wrong code -> retry Gather
    p1 = {"CallSid": "CA_OUT_1", "Digits": "0000"}
    r1 = client.post(
        "/api/twilio/outbound-connect?attempt=1",
        data=p1,
        headers=_signed_headers(settings, "/api/twilio/outbound-connect?attempt=1", p1),
    )
    assert r1.status_code == 200
    assert ET.fromstring(r1.text).find("./Gather") is not None

    # Attempt 2 wrong code -> Hangup
    r2_fail = client.post(
        "/api/twilio/outbound-connect?attempt=2",
        data=p1,
        headers=_signed_headers(settings, "/api/twilio/outbound-connect?attempt=2", p1),
    )
    assert r2_fail.status_code == 200
    assert ET.fromstring(r2_fail.text).find("./Hangup") is not None
    assert fake_client.tables["call_sessions"][0]["verified_for_session"] is False

    # Valid code -> verified_for_session=True + ConversationRelay
    p_ok = {"CallSid": "CA_OUT_1", "Digits": "4829"}
    r_ok = client.post(
        "/api/twilio/outbound-connect?attempt=1",
        data=p_ok,
        headers=_signed_headers(settings, "/api/twilio/outbound-connect?attempt=1", p_ok),
    )
    assert r_ok.status_code == 200
    assert ET.fromstring(r_ok.text).find("./Connect/ConversationRelay") is not None
    assert fake_client.tables["call_sessions"][0]["verified_for_session"] is True


@pytest.mark.asyncio
async def test_lifecycle_ordering_and_duplicate_callbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert normalize_call_status("in-progress") == "answered"
    assert normalize_call_status("no-answer") == "no_answer"
    assert can_transition("initiated", "ringing") is True
    assert can_transition("answered", "ringing") is False
    assert can_transition("completed", "failed") is False

    fake_client = _FakeSupabaseClient()
    fake_client.tables["call_sessions"].append(
        {"call_sid": "CA_LC_1", "phone_number": "+15550001111", "direction": "inbound", "status": "initiated"}
    )
    db = Database(fake_client)

    finalized_calls: list[str] = []

    async def fake_finalize(call_sid: str, _db: Database | None) -> None:
        finalized_calls.append(call_sid)

    monkeypatch.setattr(gateways, "finalize_call_hook", fake_finalize)

    assert await transition_call_status(db, "CA_LC_1", "ringing", finalize_hook=fake_finalize) == (True, "ringing")
    assert await transition_call_status(db, "CA_LC_1", "in-progress", finalize_hook=fake_finalize) == (True, "answered")
    assert active_call_count() == 1

    # Duplicate/backward callback ignored
    assert await transition_call_status(db, "CA_LC_1", "ringing", finalize_hook=fake_finalize) == (False, "answered")

    # Terminal callback via HTTP gateway triggers finalize once
    settings = _step4_settings()
    app = create_app(settings)
    app.state.db = db
    app.state.db_ready = True
    client = TestClient(app)

    p_done = {"CallSid": "CA_LC_1", "CallStatus": "completed"}
    resp1 = client.post(
        "/api/twilio/status",
        data=p_done,
        headers=_signed_headers(settings, "/api/twilio/status", p_done),
    )
    assert resp1.status_code == 204
    assert active_call_count() == 0

    # Repeated terminal callback must not re-finalize
    resp2 = client.post(
        "/api/twilio/status",
        data=p_done,
        headers=_signed_headers(settings, "/api/twilio/status", p_done),
    )
    assert resp2.status_code == 204
    assert finalized_calls == ["CA_LC_1"]
