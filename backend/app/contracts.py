"""Shared Pydantic v2 contracts used across Father, Son, and Holy Ghost."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal, Union
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter, field_validator

E164_PATTERN = re.compile(r"^\+[1-9]\d{6,14}$")

TimeOfDay = Literal["morning", "afternoon", "blue_hour", "night"]
FrenchLevel = Literal["beginner", "intermediate", "advanced"]
CallDirection = Literal["inbound", "outbound"]
BrowserCallStatusValue = Literal[
    "initiated",
    "ringing",
    "answered",
    "active",
    "completed",
    "failed",
    "busy",
    "no-answer",
]


def validate_e164(phone_number: str) -> str:
    """Validate and return an E.164 phone number string."""
    cleaned = phone_number.strip()
    if not E164_PATTERN.fullmatch(cleaned):
        raise ValueError("Phone number must be in E.164 format (e.g. +2348012345678)")
    return cleaned


class ParisEnvironment(BaseModel):
    """Live Paris date, clock, time-of-day bucket, and optional weather."""

    paris_date: date
    weekday: str
    local_time: str
    time_of_day: TimeOfDay
    weather: str | None = None
    temperature: float | None = None


class ScheduleState(BaseModel):
    """Marie's current schedule-driven location, mood, and website presence."""

    key: str
    location: str
    mood: str
    pacing_hint: str
    presence_label: str
    presence_emoji: str


class DailyPulse(BaseModel):
    """Persistent daily micro-event, journal post, reading progress, and world events."""

    paris_date: date
    micro_event: str
    journal_post: str
    book_progress: str | None = None
    source: Literal["gemini", "fallback"] = "gemini"
    events: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime | None = None

    @field_validator("events", mode="before")
    @classmethod
    def _coerce_events(cls, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        if isinstance(value, list):
            return [dict(item) for item in value if isinstance(item, dict)]
        return []


class CallSummaryItem(BaseModel):
    """Single historical call summary entry returned in a caller profile."""

    date: datetime
    summary: str


class CallerProfile(BaseModel):
    """Sanitized caller memory profile (never includes raw phone numbers in API output)."""

    name: str | None = None
    city: str | None = None
    french_level: FrenchLevel = "beginner"
    life_facts: list[str] = Field(default_factory=list)
    open_loops: list[str] = Field(default_factory=list)
    calls: list[CallSummaryItem] = Field(default_factory=list)
    last_called_at: datetime | None = None


class FrenchNote(BaseModel):
    """French correction note created during a call."""

    id: str
    mistake: str
    correction: str
    explanation: str
    created_at: datetime

    @field_validator("id", mode="before")
    @classmethod
    def _coerce_id(cls, value: Any) -> str:
        if isinstance(value, UUID):
            return str(value)
        return str(value)


class ToolResult(BaseModel):
    """Uniform result returned by Father tool execution to Gemini."""

    ok: bool
    error: str | None = None


class CallStartedPayload(BaseModel):
    """Payload for a `call_started` browser event."""

    call_id: str


class FrenchNotePayload(BaseModel):
    """Payload for a `french_note` browser event."""

    id: str
    mistake: str
    correction: str
    explanation: str
    created_at: datetime

    @field_validator("id", mode="before")
    @classmethod
    def _coerce_id(cls, value: Any) -> str:
        if isinstance(value, UUID):
            return str(value)
        return str(value)


class CallEndedPayload(BaseModel):
    """Payload for a `call_ended` browser event."""

    call_id: str
    notes_count: int = Field(ge=0)


class CallStatusPayload(BaseModel):
    """Payload for a `call_status` browser event."""

    call_id: str
    status: BrowserCallStatusValue

    @field_validator("status", mode="before")
    @classmethod
    def _normalize_status(cls, value: Any) -> Any:
        if value == "no_answer":
            return "no-answer"
        return value


class WorldEventPayload(BaseModel):
    """Payload for a `world_event` browser event."""

    call_id: str
    thread: str
    headline: str


class MemoryNotePayload(BaseModel):
    """Payload for a `memory_note` browser event."""

    call_id: str
    text: str
    kind: str = "fact"


class CallStartedEvent(BaseModel):
    """SSE/DB event emitted when a paired call enters active conversation."""

    id: int | None = None
    type: Literal["call_started"] = "call_started"
    payload: CallStartedPayload
    created_at: datetime | None = None


class FrenchNoteEvent(BaseModel):
    """SSE/DB event emitted when Marie saves a French correction note."""

    id: int | None = None
    type: Literal["french_note"] = "french_note"
    payload: FrenchNotePayload
    created_at: datetime | None = None


class CallEndedEvent(BaseModel):
    """SSE/DB event emitted once when a paired call finalizes."""

    id: int | None = None
    type: Literal["call_ended"] = "call_ended"
    payload: CallEndedPayload
    created_at: datetime | None = None


class CallStatusEvent(BaseModel):
    """SSE/DB event emitted for call lifecycle status updates."""

    id: int | None = None
    type: Literal["call_status"] = "call_status"
    payload: CallStatusPayload
    created_at: datetime | None = None


class WorldEventEvent(BaseModel):
    """SSE/DB event emitted for a live Paris world thread update during a verified web call."""

    id: int | None = None
    type: Literal["world_event"] = "world_event"
    payload: WorldEventPayload
    created_at: datetime | None = None


class MemoryNoteEvent(BaseModel):
    """SSE/DB event emitted when Marie notes a fact or advice during a verified web call."""

    id: int | None = None
    type: Literal["memory_note"] = "memory_note"
    payload: MemoryNotePayload
    created_at: datetime | None = None


BrowserEvent = Annotated[
    Union[
        CallStartedEvent,
        FrenchNoteEvent,
        CallEndedEvent,
        CallStatusEvent,
        WorldEventEvent,
        MemoryNoteEvent,
    ],
    Field(discriminator="type"),
]

_BROWSER_EVENT_ADAPTER: TypeAdapter[BrowserEvent] = TypeAdapter(BrowserEvent)


def parse_browser_event(data: dict[str, Any]) -> BrowserEvent:
    """Validate and parse a raw dict into the discriminated BrowserEvent union."""
    return _BROWSER_EVENT_ADAPTER.validate_python(data)


class OutboundCallRequest(BaseModel):
    """Browser request to initiate an outbound call from Marie."""

    phone_number: str
    consent: bool

    @field_validator("phone_number")
    @classmethod
    def _check_e164(cls, value: str) -> str:
        return validate_e164(value)

    @field_validator("consent")
    @classmethod
    def _check_consent(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Explicit consent is required before placing a call")
        return value


class OutboundCallResponse(BaseModel):
    """Response returned after initiating an outbound call."""

    call_sid_public_id: str
    status: str
    pairing_code: str | None = None
    require_pairing_code: bool = True


class ParisHeadlineEvent(BaseModel):
    """Concise thread + headline item returned on `/api/paris/status`."""

    thread: str
    headline: str


class ParisStatusResponse(BaseModel):
    """Response for `GET /api/paris/status`."""

    date: date
    weekday: str
    local_time: str
    weather: str | None = None
    temperature: float | None = None
    time_of_day: TimeOfDay
    presence_label: str
    presence_emoji: str
    micro_event: str
    book_progress: str | None = None
    headline_events: list[ParisHeadlineEvent] = Field(default_factory=list)


class ErrorDetail(BaseModel):
    """Inner error structure."""

    code: str
    message: str


class ErrorResponse(BaseModel):
    """Uniform API error envelope."""

    error: ErrorDetail


class HealthResponse(BaseModel):
    """Response for `GET /health`."""

    status: Literal["ok"] = "ok"
    db: bool


class SessionResponse(BaseModel):
    """Response for `POST /api/session`."""

    ok: bool = True


class PublicConfigResponse(BaseModel):
    """Response for `GET /api/config`."""

    marie_phone_display: str
    marie_phone_e164: str
    require_pairing_code: bool


class ParisJournalResponse(BaseModel):
    """Response for `GET /api/paris/journal`."""

    entries: list[DailyPulse]


class CurrentCallResponse(BaseModel):
    """Response for `GET /api/calls/current`."""

    status: str | None = None
    started_at: datetime | None = None
    call_id: str | None = None


class UserNotesResponse(BaseModel):
    """Response for `GET /api/user/me/notes`."""

    notes: list[FrenchNote]


class ResetMemoryRequest(BaseModel):
    """Request body for `DELETE /api/user/me/reset`."""

    confirm: bool

    @field_validator("confirm")
    @classmethod
    def _check_confirm(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Confirmation (confirm=true) is required to reset memory")
        return value


class ResetMemoryResponse(BaseModel):
    """Response for `DELETE /api/user/me/reset`."""

    ok: bool = True
