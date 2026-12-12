"""TwiML generation, TTS text sanitization, and signed callToken helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time

from twilio.twiml.voice_response import (
    Connect,
    ConversationRelay,
    Failover,
    Language,
    Parameter,
    VoiceResponse,
)

from app.config import Settings, get_settings
from app.contracts import CallDirection

DEFAULT_TTS_VOICE = "EXAVITQu4vr4xnSDxMaL-v4"
DEFAULT_STT_MODEL = "nova-3-general"

VOICE_HINTS = (
    "Allô, bonsoir, bonjour, du coup, enfin, bref, attends, "
    "Père Lachaise, Le Marais, Inès, Benoît, Lucas, blanquette de veau, "
    "j'ai chaud, je suis chaud, s'il vous plaît, merci"
)

_STAGE_BRACKET_RE = re.compile(r"\[[^\]]*\]")
_DOUBLE_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_STAGE_ASTERISK_RE = re.compile(r"(?<!\*)\*[^*\n]{1,80}\*(?!\*)")
_SPEAKER_PREFIX_RE = re.compile(r"^\s*marie\s*:\s*", re.IGNORECASE | re.MULTILINE)
_MARKDOWN_CHARS_RE = re.compile(r"[*_`~#>]+")
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\u200d\ufe0f"
    "]+",
    flags=re.UNICODE,
)
_WHITESPACE_RE = re.compile(r"\s+")

_DEV_FALLBACK_SECRET = "paris-world-dev-call-token-secret"


def clean_for_tts(text: str, *, preserve_edges: bool = False) -> str:
    """Clean LLM text for spoken TTS while keeping accents and punctuation."""
    if not text:
        return ""

    had_leading_space = text[0].isspace()
    had_trailing_space = text[-1].isspace()

    cleaned = _SPEAKER_PREFIX_RE.sub("", text)
    cleaned = _STAGE_BRACKET_RE.sub(" ", cleaned)
    cleaned = _DOUBLE_BOLD_RE.sub(r"\1", cleaned)
    cleaned = _STAGE_ASTERISK_RE.sub(" ", cleaned)
    cleaned = _EMOJI_RE.sub("", cleaned)
    cleaned = _MARKDOWN_CHARS_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()

    if not cleaned:
        return ""
    if preserve_edges:
        prefix = " " if had_leading_space else ""
        suffix = " " if had_trailing_space else ""
        return f"{prefix}{cleaned}{suffix}"
    return cleaned


def _signing_secret(settings: Settings) -> bytes:
    secret = settings.APP_SECRET_KEY.strip()
    if not secret:
        if settings.is_production:
            raise ValueError("APP_SECRET_KEY is required in production")
        secret = _DEV_FALLBACK_SECRET
    return secret.encode("utf-8")


def sign_call_token(
    call_sid: str,
    settings: Settings,
    *,
    ttl_seconds: int = 1800,
    now: int | None = None,
) -> str:
    """Create a short-lived HMAC-SHA256 token binding a TwiML session to `call_sid`."""
    issued_at = int(time.time()) if now is None else now
    payload = json.dumps(
        {"sid": call_sid, "exp": issued_at + ttl_seconds},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    sig = hmac.new(_signing_secret(settings), payload_b64.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{payload_b64}.{sig_b64}"


def verify_call_token(
    token: str,
    expected_call_sid: str,
    settings: Settings,
    *,
    now: int | None = None,
) -> bool:
    """Verify a signed `callToken` against `expected_call_sid` and expiration."""
    if not token or "." not in token:
        return False
    payload_b64, sig_b64 = token.split(".", 1)
    if not payload_b64 or not sig_b64:
        return False

    expected_sig = hmac.new(
        _signing_secret(settings),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    expected_sig_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    if not hmac.compare_digest(sig_b64, expected_sig_b64):
        return False

    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except Exception:
        return False

    if not isinstance(data, dict):
        return False
    if data.get("sid") != expected_call_sid:
        return False

    exp = data.get("exp")
    current_time = int(time.time()) if now is None else now
    if not isinstance(exp, int) or exp < current_time:
        return False
    return True


def build_conversation_relay_twiml(
    call_sid_hint: str,
    direction: CallDirection,
    returning: bool,
    *,
    settings: Settings | None = None,
    include_disclosure: bool = True,
) -> str:
    """Build Twilio TwiML with disclosure `<Say>` followed by `<Connect><ConversationRelay>`."""
    resolved = settings or get_settings()
    host = resolved.PUBLIC_HOST.strip()
    if not host:
        raise ValueError("PUBLIC_HOST (or PUBLIC_BASE_URL) must be set to build ConversationRelay TwiML")

    response = VoiceResponse()
    if include_disclosure:
        disclosure = (
            resolved.DISCLOSURE_RETURNING if returning else resolved.DISCLOSURE_FIRST
        )
        if disclosure.strip():
            response.say(disclosure)

    voice = resolved.TTS_VOICE.strip() or DEFAULT_TTS_VOICE
    speech_model = resolved.STT_MODEL.strip() or DEFAULT_STT_MODEL

    connect = Connect()
    relay_kwargs: dict[str, str] = {
        "url": f"wss://{host}/ws/conversation",
        "tts_provider": resolved.TTS_PROVIDER,
        "voice": voice,
        "hints": VOICE_HINTS,
        "interruptible": "speech",
        "interrupt_sensitivity": resolved.INTERRUPT_SENSITIVITY,
        "ignore_backchannel": "true",
        "echo_prompt_filtering": "true",
        "speech_timeout": "auto",
        "application_reconnect": "true",
    }
    if resolved.VOICE_MODE == "multi":
        relay_kwargs.update(
            {
                "language": "multi",
                "tts_language": "multi",
                "transcription_language": "multi",
                "transcription_provider": resolved.STT_PROVIDER,
                "speech_model": speech_model,
            }
        )

    relay = ConversationRelay(**relay_kwargs)

    if resolved.VOICE_MODE == "multi":
        relay.append(
            Language(
                code="multi",
                tts_provider=resolved.TTS_PROVIDER,
                voice=voice,
                transcription_provider=resolved.STT_PROVIDER,
                speech_model=speech_model,
            )
        )
    else:
        dual_languages = (
            ("en-US", "en-US-Neural2-F"),
            ("fr-FR", "fr-FR-Neural2-A"),
        )
        for lang_code, google_voice in dual_languages:
            lang_el = Language(
                code=lang_code,
                tts_provider=resolved.TTS_PROVIDER,
                voice=voice,
                transcription_provider=resolved.STT_PROVIDER,
                speech_model=speech_model,
            )
            lang_el.append(
                Failover(
                    tts_provider="Google",
                    voice=google_voice,
                    transcription_provider="Google",
                )
            )
            relay.append(lang_el)

    relay.append(Parameter(name="direction", value=direction))
    relay.append(Parameter(name="callToken", value=sign_call_token(call_sid_hint, resolved)))

    connect.append(relay)
    response.append(connect)
    return str(response)


def build_say_hangup_twiml(message: str) -> str:
    """Build a short `<Say>` + `<Hangup>` TwiML response."""
    response = VoiceResponse()
    response.say(message)
    response.hangup()
    return str(response)
