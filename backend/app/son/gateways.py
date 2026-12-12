"""Twilio HTTP webhook gateways (`/api/twilio/*`) and signature verification."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query, Request, Response
from twilio.request_validator import RequestValidator
from twilio.rest import Client as TwilioRestClient
from twilio.twiml.voice_response import Gather, VoiceResponse

from app.config import Settings, get_settings, read_kill_switch_env
from app.contracts import (
    E164_PATTERN,
    OutboundCallRequest,
    OutboundCallResponse,
)
from app.db import Database
from app.holy_ghost.sessions import require_session
from app.main import AppError, mask_phone
from app.son.lifecycle import (
    active_call_count,
    register_active_call,
    transition_call_status,
)
from app.son.voice import build_conversation_relay_twiml, build_say_hangup_twiml

logger = logging.getLogger("app.son.gateways")

router = APIRouter(prefix="/api/twilio", tags=["twilio"])
outbound_router = APIRouter(prefix="/api/calls", tags=["calls"])

_ANONYMOUS_LABELS = frozenset({"anonymous", "restricted", "unknown", "unavailable", "private"})
_DEV_HASH_FALLBACK = "paris-world-dev-hash-secret"

BUSY_MESSAGE = "Sorry, I can't talk right now, call tomorrow."
CONCURRENCY_LIMIT_MESSAGE = (
    "Sorry, Marie is on another call right now. Please call back in a few minutes."
)


def _get_settings_from_request(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    return settings if isinstance(settings, Settings) else get_settings()


def _get_db_from_request(request: Request) -> Database | None:
    return getattr(request.app.state, "db", None)


def normalize_e164(raw_phone: str | None) -> str | None:
    """Normalize a caller ID to E.164 or return None for anonymous/unusable numbers."""
    if not raw_phone:
        return None
    cleaned = raw_phone.strip()
    if not cleaned or cleaned.lower() in _ANONYMOUS_LABELS:
        return None
    compact = re.sub(r"[\s().-]+", "", cleaned)
    if not E164_PATTERN.fullmatch(compact):
        return None
    return compact


def hash_secret_value(value: str, settings: Settings) -> str:
    """Hash a short-lived secret such as a pairing code or phone using `APP_SECRET_KEY`."""
    secret = settings.APP_SECRET_KEY.strip()
    if not secret:
        if settings.is_production:
            raise ValueError("APP_SECRET_KEY is required in production")
        secret = _DEV_HASH_FALLBACK
    return hashlib.sha256(f"{secret}{value}".encode("utf-8")).hexdigest()


def validate_twilio_signature(
    request: Request,
    params: dict[str, str],
    settings: Settings,
) -> None:
    """Validate `X-Twilio-Signature` against the public webhook URL or raise 403."""
    if settings.is_development and settings.SKIP_TWILIO_SIGNATURE:
        return

    auth_token = settings.TWILIO_AUTH_TOKEN.strip()
    base_url = settings.PUBLIC_BASE_URL.strip().rstrip("/")
    signature = request.headers.get("x-twilio-signature")
    if not auth_token or not base_url or not signature:
        raise AppError(403, "forbidden", "Invalid Twilio signature")

    target_url = f"{base_url}{request.url.path}"
    if request.url.query:
        target_url = f"{target_url}?{request.url.query}"

    validator = RequestValidator(auth_token)
    if not validator.validate(target_url, params, signature):
        raise AppError(403, "forbidden", "Invalid Twilio signature")


def _parse_iso_ts(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


async def is_kill_switch_active(settings: Settings, db: Database | None) -> bool:
    """Check both live env `KILL_SWITCH` and optional one-row database kill-switch flag."""
    if read_kill_switch_env() or bool(settings.KILL_SWITCH):
        return True
    if db is not None:
        try:
            row = await db.select_one("kill_switch", filters={"id": 1})
            if row is not None and bool(row.get("enabled")):
                return True
        except Exception:
            pass
    return False


async def is_global_budget_exceeded(settings: Settings, db: Database | None) -> bool:
    """Enforce `GLOBAL_DAILY_CALL_LIMIT` and `GLOBAL_DAILY_MINUTES_LIMIT`."""
    if db is None:
        return False
    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    rows = await db.select(
        "call_sessions",
        columns="started_at,ended_at,created_at",
        operators=[("created_at", "gte", day_start)],
    )
    if len(rows) >= settings.GLOBAL_DAILY_CALL_LIMIT:
        return True

    total_seconds = 0.0
    for row in rows:
        started = _parse_iso_ts(row.get("started_at"))
        if started is None:
            continue
        ended = _parse_iso_ts(row.get("ended_at")) or now
        if ended > started:
            total_seconds += (ended - started).total_seconds()
    return (total_seconds / 60.0) >= float(settings.GLOBAL_DAILY_MINUTES_LIMIT)


def is_country_allowed(phone_e164: str, settings: Settings) -> bool:
    """Check `OUTBOUND_ALLOWED_COUNTRY_CODES` allowlist (empty allows all)."""
    codes = settings.allowed_country_codes
    if not codes:
        return True
    normalized_prefixes = [f"+{code.lstrip('+')}" for code in codes]
    return any(phone_e164.startswith(prefix) for prefix in normalized_prefixes)


def create_twilio_outbound_call(
    settings: Settings,
    *,
    to_number: str,
) -> str:
    """Create a Twilio outbound call and return its Call SID."""
    sid = settings.TWILIO_ACCOUNT_SID.strip()
    token = settings.TWILIO_AUTH_TOKEN.strip()
    from_number = settings.TWILIO_PHONE_NUMBER.strip()
    base_url = settings.PUBLIC_BASE_URL.strip().rstrip("/")
    if not sid or not token or not from_number or not base_url:
        raise AppError(503, "twilio_not_configured", "Twilio outbound calling is not configured")

    client = TwilioRestClient(sid, token)
    call = client.calls.create(
        to=to_number,
        from_=from_number,
        url=f"{base_url}/api/twilio/outbound-connect",
        method="POST",
        status_callback=f"{base_url}/api/twilio/status",
        status_callback_method="POST",
        status_callback_event=["initiated", "ringing", "answered", "completed"],
        time_limit=settings.MAX_CALL_DURATION_SECONDS + 60,
        machine_detection="Disable",
    )
    return str(call.sid)


async def finalize_call_hook(call_sid: str, db: Database | None) -> None:
    """Finalize a terminated call using any live transcript buffered in memory."""
    if db is None:
        return
    from app.father import memory
    from app.son.stream import get_active_sessions

    active = get_active_sessions().get(call_sid)
    transcript = list(active.transcript) if active is not None else []
    await memory.finalize_call(db, call_sid, transcript)


async def _resolve_caller_returning(
    db: Database | None,
    phone_number: str | None,
    *,
    create_if_missing: bool,
) -> bool:
    if db is None or phone_number is None:
        return False

    caller = await db.select_one("callers", filters={"phone_number": phone_number})
    if caller is None:
        if create_if_missing:
            await db.insert_one("callers", {"phone_number": phone_number})
        return False

    if caller.get("last_called_at") is not None:
        return True

    prior_call = await db.select_one("call_sessions", filters={"phone_number": phone_number})
    return prior_call is not None


@router.post("/inbound")
async def twilio_inbound(request: Request) -> Response:
    """Handle inbound PSTN calls: validate, check limits, log session, return TwiML."""
    settings = _get_settings_from_request(request)
    form = await request.form()
    params = {str(k): str(v) for k, v in form.items()}
    validate_twilio_signature(request, params, settings)

    db = _get_db_from_request(request)
    if await is_kill_switch_active(settings, db) or await is_global_budget_exceeded(settings, db):
        return Response(content=build_say_hangup_twiml(BUSY_MESSAGE), media_type="application/xml")

    if active_call_count() >= settings.MAX_CONCURRENT_CALLS:
        return Response(
            content=build_say_hangup_twiml(CONCURRENCY_LIMIT_MESSAGE),
            media_type="application/xml",
        )

    call_sid = params.get("CallSid", "").strip()
    if not call_sid:
        raise AppError(400, "missing_call_sid", "CallSid is required")

    caller_phone = normalize_e164(params.get("From"))
    logger.info(
        "Inbound Twilio call (call_sid=%s, from=%s)",
        call_sid,
        mask_phone(caller_phone or "anonymous"),
    )

    returning = await _resolve_caller_returning(
        db,
        caller_phone,
        create_if_missing=True,
    )

    if db is not None and caller_phone is not None:
        existing_session = await db.select_one("call_sessions", filters={"call_sid": call_sid})
        if existing_session is None:
            await db.insert_one(
                "call_sessions",
                {
                    "call_sid": call_sid,
                    "phone_number": caller_phone,
                    "direction": "inbound",
                    "status": "initiated",
                },
            )

    register_active_call(call_sid)
    twiml = build_conversation_relay_twiml(
        call_sid,
        "inbound",
        returning,
        settings=settings,
        include_disclosure=True,
    )
    return Response(content=twiml, media_type="application/xml")


@router.post("/outbound-connect")
async def twilio_outbound_connect(
    request: Request,
    attempt: int = Query(default=0, ge=0, le=5),
) -> Response:
    """Handle outbound call answer: disclosure, optional 4-digit pairing, then TwiML."""
    settings = _get_settings_from_request(request)
    form = await request.form()
    params = {str(k): str(v) for k, v in form.items()}
    validate_twilio_signature(request, params, settings)

    db = _get_db_from_request(request)
    if await is_kill_switch_active(settings, db) or await is_global_budget_exceeded(settings, db):
        return Response(content=build_say_hangup_twiml(BUSY_MESSAGE), media_type="application/xml")

    call_sid = params.get("CallSid", "").strip()
    if not call_sid:
        raise AppError(400, "missing_call_sid", "CallSid is required")

    session_row = (
        await db.select_one("call_sessions", filters={"call_sid": call_sid})
        if db is not None
        else None
    )
    caller_phone = session_row.get("phone_number") if session_row else None
    returning = await _resolve_caller_returning(db, caller_phone, create_if_missing=False)

    if not settings.REQUIRE_PAIRING_CODE:
        register_active_call(call_sid)
        twiml = build_conversation_relay_twiml(
            call_sid,
            "outbound",
            returning,
            settings=settings,
            include_disclosure=True,
        )
        return Response(content=twiml, media_type="application/xml")

    digits = params.get("Digits")
    if digits is None:
        resp = VoiceResponse()
        disclosure = (
            settings.DISCLOSURE_RETURNING if returning else settings.DISCLOSURE_FIRST
        )
        if disclosure.strip():
            resp.say(disclosure)
        gather = Gather(
            input="dtmf",
            num_digits=4,
            timeout=8,
            action="/api/twilio/outbound-connect?attempt=1",
            method="POST",
        )
        gather.say(
            "Enter the four-digit code shown on the website to start, or hang up to cancel."
        )
        resp.append(gather)
        resp.say("No code received. Goodbye.")
        resp.hangup()
        return Response(content=str(resp), media_type="application/xml")

    expected_hash = (session_row or {}).get("pairing_code_hash") or ""
    submitted_hash = hash_secret_value(digits.strip(), settings)
    is_match = bool(expected_hash) and hmac.compare_digest(submitted_hash, expected_hash)

    if is_match:
        if db is not None:
            await db.update(
                "call_sessions",
                {"verified_for_session": True},
                filters={"call_sid": call_sid},
            )
        register_active_call(call_sid)
        twiml = build_conversation_relay_twiml(
            call_sid,
            "outbound",
            returning,
            settings=settings,
            include_disclosure=False,
        )
        return Response(content=twiml, media_type="application/xml")

    if attempt < 2:
        resp = VoiceResponse()
        resp.say("That code didn't match. Please try again.")
        gather = Gather(
            input="dtmf",
            num_digits=4,
            timeout=8,
            action="/api/twilio/outbound-connect?attempt=2",
            method="POST",
        )
        gather.say("Enter the four-digit code shown on the website to start.")
        resp.append(gather)
        resp.say("No code received. Goodbye.")
        resp.hangup()
        return Response(content=str(resp), media_type="application/xml")

    return Response(
        content=build_say_hangup_twiml("Incorrect pairing code. Goodbye."),
        media_type="application/xml",
    )


@router.post("/status")
async def twilio_status(request: Request) -> Response:
    """Receive idempotent Twilio call status callbacks and trigger finalization on end."""
    settings = _get_settings_from_request(request)
    form = await request.form()
    params = {str(k): str(v) for k, v in form.items()}
    validate_twilio_signature(request, params, settings)

    call_sid = params.get("CallSid", "").strip()
    raw_status = params.get("CallStatus", "").strip()
    if not call_sid or not raw_status:
        raise AppError(400, "missing_status_fields", "CallSid and CallStatus are required")

    db = _get_db_from_request(request)
    try:
        await transition_call_status(
            db,
            call_sid,
            raw_status,
            finalize_hook=finalize_call_hook,
        )
    except ValueError as exc:
        raise AppError(400, "invalid_call_status", str(exc)) from exc

    return Response(status_code=204)


@outbound_router.post("/outbound", response_model=OutboundCallResponse)
async def initiate_outbound_call(
    body: OutboundCallRequest,
    request: Request,
    session_id: str = Depends(require_session),
) -> OutboundCallResponse:
    """Initiate an outbound call from Marie with consent, limits, and pairing code."""
    settings = _get_settings_from_request(request)
    db = _get_db_from_request(request)
    if db is None:
        raise AppError(503, "db_unavailable", "Database is not available")

    if await is_kill_switch_active(settings, db):
        raise AppError(503, "service_paused", "Calling is temporarily paused.")

    if not is_country_allowed(body.phone_number, settings):
        raise AppError(
            400,
            "country_not_allowed",
            "Outbound calls to this country code are not enabled.",
        )

    if await is_global_budget_exceeded(settings, db):
        raise AppError(
            429,
            "daily_limit_reached",
            "Marie has reached her daily calling limit. Please try again tomorrow.",
        )

    if active_call_count() >= settings.MAX_CONCURRENT_CALLS:
        raise AppError(
            429,
            "busy",
            "Marie is on another call right now. Please try again in a few minutes.",
        )

    client_ip = request.client.host if request.client else "unknown"
    phone_hash = hash_secret_value(body.phone_number, settings)
    ip_hash = hash_secret_value(client_ip, settings)

    attempt = await db.check_and_record_outbound_attempt(
        phone_hash=phone_hash,
        session_id=session_id,
        ip_hash=ip_hash,
        phone_hourly_limit=settings.OUTBOUND_CALL_LIMIT_PER_HOUR,
        phone_daily_limit=6,
        session_daily_limit=5,
        ip_daily_limit=10,
    )
    if not attempt.allowed:
        raise AppError(
            429,
            "rate_limited",
            "Rate limit reached for this number or session. Please try again later.",
        )

    from app.father import memory

    pairing_code = f"{secrets.randbelow(10000):04d}" if settings.REQUIRE_PAIRING_CODE else None
    pairing_hash = (
        hash_secret_value(pairing_code, settings) if pairing_code is not None else None
    )

    call_sid = create_twilio_outbound_call(settings, to_number=body.phone_number)
    await memory.create_call_session(
        db,
        call_sid,
        body.phone_number,
        "outbound",
        browser_session_id=session_id,
        pairing_code_hash=pairing_hash,
        verified_for_session=not settings.REQUIRE_PAIRING_CODE,
    )
    register_active_call(call_sid)
    logger.info(
        "Initiated outbound call (call_sid=%s, to=%s)",
        call_sid,
        mask_phone(body.phone_number),
    )

    return OutboundCallResponse(
        call_sid_public_id=hash_secret_value(call_sid, settings)[:16],
        status="initiated",
        pairing_code=pairing_code,
        require_pairing_code=settings.REQUIRE_PAIRING_CODE,
    )
