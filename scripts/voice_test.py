"""Day-0 Twilio ConversationRelay voice spike tool (Spec 8.2, Step 3).

Kept as an explicit verification tool under `scripts/`, separate from
production `backend/app/`.

Usage:
  1. Print generated TwiML locally:
     python scripts/voice_test.py twiml

  2. Run the spike HTTP + WebSocket server (locally behind a tunnel or on Render):
     python scripts/voice_test.py serve --port 10000

  3. Place an outbound test call to your phone:
     python scripts/voice_test.py call --to +2348162388084
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from twilio.request_validator import RequestValidator
from twilio.rest import Client
from twilio.twiml.voice_response import Connect, ConversationRelay, Language, VoiceResponse

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings, get_settings  # noqa: E402
from app.main import mask_phone  # noqa: E402

logger = logging.getLogger("scripts.voice_test")

DEFAULT_TTS_VOICE = "EXAVITQu4vr4xnSDxMaL-v4"
DEFAULT_STT_MODEL = "nova-3-general"

TEST_SENTENCES: tuple[tuple[str, str], ...] = (
    ("Hey, ça va? I just got back from work.", "en-US"),
    (
        "Franchement, I don't think Benoît understands how much this exhibition is costing us.",
        "en-US",
    ),
    ("Je suis complètement crevée aujourd'hui.", "fr-FR"),
    ("I was going to meet Inès, mais elle vient de m'appeler.", "en-US"),
)

VOICE_HINTS = (
    "Allô, bonsoir, bonjour, du coup, enfin, bref, attends, "
    "Père Lachaise, Le Marais, Inès, Benoît, Lucas, blanquette de veau, "
    "j'ai chaud, je suis chaud, s'il vous plaît, merci"
)

_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def _resolved_voice(settings: Settings, override: str | None = None) -> str:
    candidate = (override if override is not None else settings.TTS_VOICE).strip()
    return candidate or DEFAULT_TTS_VOICE


def _resolved_stt_model(settings: Settings, override: str | None = None) -> str:
    candidate = (override if override is not None else settings.STT_MODEL).strip()
    return candidate or DEFAULT_STT_MODEL


def _resolved_mode(settings: Settings, override: str | None = None) -> str:
    mode = (override if override is not None else settings.VOICE_MODE).strip().lower()
    if mode not in {"multi", "dual"}:
        raise ValueError(f"Unsupported VOICE_MODE: {mode!r} (expected 'multi' or 'dual')")
    return mode


def build_spike_twiml(
    settings: Settings,
    *,
    voice_mode: str | None = None,
    tts_voice: str | None = None,
    stt_model: str | None = None,
) -> str:
    """Build `<Response><Connect><ConversationRelay>` TwiML for the Day-0 voice test."""
    host = settings.PUBLIC_HOST.strip()
    if not host:
        raise ValueError("PUBLIC_HOST (or PUBLIC_BASE_URL) must be set to build wss:// TwiML")

    mode = _resolved_mode(settings, voice_mode)
    voice = _resolved_voice(settings, tts_voice)
    speech_model = _resolved_stt_model(settings, stt_model)

    response = VoiceResponse()
    connect = Connect()
    relay = ConversationRelay(
        url=f"wss://{host}/ws/voice-test",
        hints=VOICE_HINTS,
        interruptible="speech",
        interrupt_sensitivity=settings.INTERRUPT_SENSITIVITY,
        ignore_backchannel="true",
        application_reconnect="true",
    )

    if mode == "multi":
        relay.append(
            Language(
                code="multi",
                tts_provider="ElevenLabs",
                voice=voice,
                transcription_provider="Deepgram",
                speech_model=speech_model,
            )
        )
    else:
        for lang_code in ("en-US", "fr-FR"):
            relay.append(
                Language(
                    code=lang_code,
                    tts_provider="ElevenLabs",
                    voice=voice,
                    transcription_provider="Deepgram",
                    speech_model=speech_model,
                )
            )

    connect.append(relay)
    response.append(connect)
    return str(response)


def _should_skip_signature(settings: Settings) -> bool:
    return settings.is_development and settings.SKIP_TWILIO_SIGNATURE


def validate_twilio_http_signature(
    settings: Settings,
    path: str,
    params: dict[str, str],
    signature: str | None,
) -> bool:
    """Validate Twilio `X-Twilio-Signature` for an HTTP webhook path."""
    if _should_skip_signature(settings):
        return True
    token = settings.TWILIO_AUTH_TOKEN.strip()
    base = settings.PUBLIC_BASE_URL.strip().rstrip("/")
    if not token or not base or not signature:
        return False
    validator = RequestValidator(token)
    return bool(validator.validate(f"{base}{path}", params, signature))


def validate_twilio_ws_signature(
    settings: Settings,
    path: str,
    query_string: str,
    signature: str | None,
) -> bool:
    """Validate Twilio `X-Twilio-Signature` on the `wss://` WebSocket handshake."""
    if _should_skip_signature(settings):
        return True
    token = settings.TWILIO_AUTH_TOKEN.strip()
    host = settings.PUBLIC_HOST.strip()
    if not token or not host or not signature:
        return False
    url = f"wss://{host}{path}"
    if query_string:
        url = f"{url}?{query_string}"
    validator = RequestValidator(token)
    return bool(validator.validate(url, {}, signature))


def _text_payload(token: str, *, mode: str, lang_hint: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "text",
        "token": token,
        "last": True,
    }
    if mode == "dual":
        payload["lang"] = lang_hint
    return payload


def create_voice_test_app(settings: Settings | None = None) -> FastAPI:
    """Create the minimal FastAPI app for Step 3 ConversationRelay testing."""
    resolved = settings or get_settings()
    spike_app = FastAPI(title="Paris-World Voice Test Spike", version="0.1.0")
    spike_app.state.settings = resolved

    @spike_app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "mode": "voice_test"}

    @spike_app.post("/voice-test/twiml")
    async def voice_test_twiml(request: Request) -> Response:
        active_settings: Settings = request.app.state.settings
        form = await request.form()
        params = {str(k): str(v) for k, v in form.items()}
        signature = request.headers.get("x-twilio-signature")
        if not validate_twilio_http_signature(
            active_settings, "/voice-test/twiml", params, signature
        ):
            return Response(status_code=403, content="Invalid Twilio signature")

        mode_override = request.query_params.get("voice_mode")
        twiml = build_spike_twiml(active_settings, voice_mode=mode_override)
        return Response(content=twiml, media_type="application/xml")

    @spike_app.websocket("/ws/voice-test")
    async def voice_test_ws(websocket: WebSocket) -> None:
        active_settings: Settings = websocket.app.state.settings
        signature = websocket.headers.get("x-twilio-signature")
        query_bytes = websocket.scope.get("query_string", b"")
        query_string = query_bytes.decode("utf-8") if isinstance(query_bytes, bytes) else ""
        if not validate_twilio_ws_signature(
            active_settings, "/ws/voice-test", query_string, signature
        ):
            logger.warning("Rejected WebSocket handshake: invalid X-Twilio-Signature")
            await websocket.close(code=1008)
            return

        await websocket.accept()
        mode = _resolved_mode(active_settings)
        sentence_idx = 0
        logger.info("Voice test WebSocket connected (mode=%s)", mode)

        try:
            while True:
                raw = await websocket.receive_text()
                msg = json.loads(raw)
                msg_type = msg.get("type")

                if msg_type == "setup":
                    call_sid = msg.get("callSid", "")
                    conn_type = msg.get("connectionType", "initial")
                    caller_masked = mask_phone(msg.get("from"))
                    print(
                        f"[SETUP] callSid={call_sid} connectionType={conn_type} from={caller_masked}",
                        flush=True,
                    )
                    if sentence_idx < len(TEST_SENTENCES):
                        text, lang_hint = TEST_SENTENCES[sentence_idx]
                        print(f"[TTS {sentence_idx + 1}/4] {text}", flush=True)
                        await websocket.send_text(
                            json.dumps(_text_payload(text, mode=mode, lang_hint=lang_hint))
                        )

                elif msg_type == "prompt":
                    if not msg.get("last"):
                        continue
                    voice_prompt = str(msg.get("voicePrompt") or "").strip()
                    if not voice_prompt:
                        continue
                    detected_lang = str(msg.get("lang") or "unknown")
                    print(
                        f"[STT {sentence_idx + 1}/4 lang={detected_lang}] {voice_prompt}",
                        flush=True,
                    )
                    sentence_idx += 1
                    if sentence_idx < len(TEST_SENTENCES):
                        text, lang_hint = TEST_SENTENCES[sentence_idx]
                        print(f"[TTS {sentence_idx + 1}/4] {text}", flush=True)
                        await websocket.send_text(
                            json.dumps(_text_payload(text, mode=mode, lang_hint=lang_hint))
                        )
                    else:
                        closing = "Merci! Voice test complete. Goodbye."
                        print(f"[TTS DONE] {closing}", flush=True)
                        await websocket.send_text(
                            json.dumps(_text_payload(closing, mode=mode, lang_hint="en-US"))
                        )
                        await websocket.send_text(json.dumps({"type": "end"}))

                elif msg_type == "interrupt":
                    heard = str(msg.get("utteranceUntilInterrupt") or "")
                    print(f"[INTERRUPT] utteranceUntilInterrupt={heard!r}", flush=True)

                elif msg_type == "error":
                    desc = str(msg.get("description") or "")
                    print(f"[ERROR] description={desc!r}", flush=True)

        except WebSocketDisconnect:
            logger.info("Voice test WebSocket disconnected")

    return spike_app


app = create_voice_test_app()


def place_test_call(
    to_number: str,
    settings: Settings,
    *,
    voice_mode: str | None = None,
) -> str:
    """Place an outbound test call using Twilio REST API and return the Call SID."""
    cleaned_to = to_number.strip()
    if not _E164_RE.match(cleaned_to):
        raise ValueError(
            f"Destination number {cleaned_to!r} must be E.164 format (e.g. +2348162388084)"
        )

    sid = settings.TWILIO_ACCOUNT_SID.strip()
    token = settings.TWILIO_AUTH_TOKEN.strip()
    from_number = settings.TWILIO_PHONE_NUMBER.strip()
    base_url = settings.PUBLIC_BASE_URL.strip().rstrip("/")

    missing: list[str] = []
    if not sid:
        missing.append("TWILIO_ACCOUNT_SID")
    if not token:
        missing.append("TWILIO_AUTH_TOKEN")
    if not from_number or "X" in from_number:
        missing.append("TWILIO_PHONE_NUMBER (real purchased Twilio number)")
    if not base_url or not base_url.startswith("https://") or "your-host" in base_url:
        missing.append("PUBLIC_BASE_URL (must be public https:// URL)")
    if missing:
        raise ValueError("Missing configuration for live call: " + ", ".join(missing))

    twiml_url = f"{base_url}/voice-test/twiml"
    if voice_mode:
        twiml_url = f"{twiml_url}?voice_mode={voice_mode}"

    client = Client(sid, token)
    call = client.calls.create(to=cleaned_to, from_=from_number, url=twiml_url, method="POST")
    return str(call.sid)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Day-0 Twilio ConversationRelay voice spike tool."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    twiml_parser = sub.add_parser("twiml", help="Print generated TwiML XML locally.")
    twiml_parser.add_argument("--voice-mode", choices=("multi", "dual"), default=None)
    twiml_parser.add_argument("--tts-voice", default=None)
    twiml_parser.add_argument("--stt-model", default=None)

    serve_parser = sub.add_parser("serve", help="Run the minimal ConversationRelay spike server.")
    serve_parser.add_argument("--host", default="0.0.0.0")
    serve_parser.add_argument("--port", type=int, default=None)

    call_parser = sub.add_parser("call", help="Place a live ConversationRelay test call.")
    call_parser.add_argument("--to", required=True, help="Destination phone number in E.164 format.")
    call_parser.add_argument("--voice-mode", choices=("multi", "dual"), default=None)

    args = parser.parse_args(argv)
    settings = get_settings()

    if args.command == "twiml":
        print(
            build_spike_twiml(
                settings,
                voice_mode=args.voice_mode,
                tts_voice=args.tts_voice,
                stt_model=args.stt_model,
            )
        )
        return 0

    if args.command == "serve":
        import uvicorn

        port = args.port or settings.PORT
        uvicorn.run(app, host=args.host, port=port, workers=1)
        return 0

    if args.command == "call":
        try:
            call_sid = place_test_call(args.to, settings, voice_mode=args.voice_mode)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(f"Placed test call: Call SID={call_sid} -> {mask_phone(args.to)}")
        print("Answer the call, repeat each of the 4 sentences, and watch server logs for [STT] lines.")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
