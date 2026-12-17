"""Step 3 tests: Day-0 voice spike TwiML, signature checks, and WebSocket loop."""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from app.config import Settings  # noqa: E402
from voice_test import (  # noqa: E402
    DEFAULT_STT_MODEL,
    DEFAULT_TTS_VOICE,
    TEST_SENTENCES,
    build_spike_twiml,
    create_voice_test_app,
    place_test_call,
)


def _spike_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "APP_ENV": "development",
        "PUBLIC_BASE_URL": "https://marie-test.onrender.com",
        "TWILIO_ACCOUNT_SID": "AC1234567890",
        "TWILIO_AUTH_TOKEN": "test-twilio-auth-token",
        "TWILIO_PHONE_NUMBER": "+15551234567",
        "SKIP_TWILIO_SIGNATURE": False,
        "VOICE_MODE": "multi",
        # Keep the test hermetic: do not inherit voice/STT overrides from backend/.env.
        "TTS_VOICE": "",
        "STT_MODEL": "",
        "INTERRUPT_SENSITIVITY": "low",
    }
    base.update(overrides)
    return Settings(**base)


def test_build_spike_twiml_multi_and_dual() -> None:
    settings = _spike_settings()
    multi_xml = build_spike_twiml(settings)
    root = ET.fromstring(multi_xml)
    relay = root.find("./Connect/ConversationRelay")
    assert relay is not None
    assert relay.attrib["url"] == "wss://marie-test.onrender.com/ws/voice-test"
    assert relay.attrib["interruptible"] == "speech"
    assert relay.attrib["interruptSensitivity"] == "low"
    assert relay.attrib["ignoreBackchannel"] == "true"
    assert relay.attrib["applicationReconnect"] == "true"

    langs = relay.findall("./Language")
    assert len(langs) == 1
    assert langs[0].attrib["code"] == "multi"
    assert langs[0].attrib["ttsProvider"] == "ElevenLabs"
    assert langs[0].attrib["voice"] == DEFAULT_TTS_VOICE
    assert langs[0].attrib["transcriptionProvider"] == "Deepgram"
    assert langs[0].attrib["speechModel"] == DEFAULT_STT_MODEL

    dual_xml = build_spike_twiml(settings, voice_mode="dual")
    dual_root = ET.fromstring(dual_xml)
    dual_langs = dual_root.findall("./Connect/ConversationRelay/Language")
    assert [el.attrib["code"] for el in dual_langs] == ["en-US", "fr-FR"]


def test_voice_test_twiml_endpoint_signature_validation() -> None:
    settings = _spike_settings()
    app = create_voice_test_app(settings)
    client = TestClient(app)

    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json() == {"status": "ok", "mode": "voice_test"}

    bad_resp = client.post("/voice-test/twiml", data={"CallSid": "CA123"})
    assert bad_resp.status_code == 403

    validator = RequestValidator(settings.TWILIO_AUTH_TOKEN)
    params = {"CallSid": "CA123", "From": "+2348162388084"}
    sig = validator.compute_signature(
        "https://marie-test.onrender.com/voice-test/twiml", params
    )
    ok_resp = client.post(
        "/voice-test/twiml",
        data=params,
        headers={"X-Twilio-Signature": sig},
    )
    assert ok_resp.status_code == 200
    assert "application/xml" in ok_resp.headers["content-type"]
    assert "wss://marie-test.onrender.com/ws/voice-test" in ok_resp.text


def test_voice_test_ws_rejects_invalid_signature() -> None:
    settings = _spike_settings()
    app = create_voice_test_app(settings)
    client = TestClient(app)

    with pytest.raises(WebSocketDisconnect) as exc_info:
        with client.websocket_connect("/ws/voice-test"):
            pass
    assert exc_info.value.code == 1008


def test_voice_test_ws_speaks_four_sentences_and_prints_stt(
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = _spike_settings()
    app = create_voice_test_app(settings)
    client = TestClient(app)

    validator = RequestValidator(settings.TWILIO_AUTH_TOKEN)
    ws_sig = validator.compute_signature(
        "wss://marie-test.onrender.com/ws/voice-test", {}
    )

    with client.websocket_connect(
        "/ws/voice-test", headers={"X-Twilio-Signature": ws_sig}
    ) as ws:
        ws.send_text(
            json.dumps(
                {
                    "type": "setup",
                    "callSid": "CA999",
                    "from": "+2348162388084",
                    "to": "+15551234567",
                }
            )
        )
        msg1 = json.loads(ws.receive_text())
        assert msg1 == {
            "type": "text",
            "token": TEST_SENTENCES[0][0],
            "last": True,
        }

        # Partial prompt must be ignored
        ws.send_text(
            json.dumps(
                {"type": "prompt", "voicePrompt": "Hey ca", "lang": "en", "last": False}
            )
        )

        # Complete all 4 prompt repeats
        for idx, expected_heard in enumerate(
            [
                "Hey ça va I just got back from work",
                "Franchement I don't think Benoit understands",
                "Je suis completement crevee aujourd'hui",
                "I was going to meet Ines mais elle vient de m'appeler",
            ]
        ):
            ws.send_text(
                json.dumps(
                    {
                        "type": "prompt",
                        "voicePrompt": expected_heard,
                        "lang": "fr" if idx == 2 else "en",
                        "last": True,
                    }
                )
            )
            reply = json.loads(ws.receive_text())
            if idx < 3:
                assert reply["token"] == TEST_SENTENCES[idx + 1][0]
                assert reply["last"] is True
            else:
                assert "Voice test complete" in reply["token"]
                assert reply["last"] is True
                end_msg = json.loads(ws.receive_text())
                assert end_msg == {"type": "end"}

    captured = capsys.readouterr().out
    assert "[STT 1/4 lang=en]" in captured
    assert "[STT 4/4 lang=en]" in captured
    assert "****8084" in captured
    assert "+2348162388084" not in captured


def test_place_test_call_validates_e164_and_config() -> None:
    settings = _spike_settings()
    with pytest.raises(ValueError, match="E.164"):
        place_test_call("08162388084", settings)

    incomplete = _spike_settings(TWILIO_PHONE_NUMBER="+1XXXXXXXXXX")
    with pytest.raises(ValueError, match="TWILIO_PHONE_NUMBER"):
        place_test_call("+2348162388084", incomplete)
