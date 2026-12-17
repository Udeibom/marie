"""Step 2 tests: contracts validation, DB helpers, schema checks, and live DB tests."""

from __future__ import annotations

import os
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError
from pydantic import ValidationError

from app.config import Settings
from app.contracts import (
    BrowserEvent,
    CallEndedEvent,
    CallerProfile,
    CallStartedEvent,
    CallStatusEvent,
    CallSummaryItem,
    DailyPulse,
    FrenchNote,
    FrenchNoteEvent,
    OutboundCallRequest,
    OutboundCallResponse,
    ParisEnvironment,
    ParisStatusResponse,
    ResetMemoryRequest,
    ScheduleState,
    ToolResult,
    parse_browser_event,
)
from app.db import Database, DatabaseError, REQUIRED_TABLES, SchemaError
from app.main import create_app


# ---------------------------------------------------------------------------
# Contracts unit tests
# ---------------------------------------------------------------------------


def test_paris_environment_and_status_models() -> None:
    env = ParisEnvironment(
        paris_date=date(2026, 12, 9),
        weekday="Wednesday",
        local_time="18:15",
        time_of_day="blue_hour",
        weather="light drizzle",
        temperature=8.5,
    )
    assert env.time_of_day == "blue_hour"

    schedule = ScheduleState(
        key="weekday_evening",
        location="Walking home from Le Marais",
        mood="venting, relaxed",
        pacing_hint="conversational",
        presence_label="Walking home, grabbing groceries",
        presence_emoji="🌆",
    )
    pulse = DailyPulse(
        paris_date=date(2026, 12, 9),
        micro_event="Benoit asked for three tungsten spots.",
        journal_post="Long day dodging lighting invoices.",
        book_progress="page 112 of La Vie devant soi",
    )
    status = ParisStatusResponse(
        date=env.paris_date,
        weekday=env.weekday,
        local_time=env.local_time,
        weather=env.weather,
        temperature=env.temperature,
        time_of_day=env.time_of_day,
        presence_label=schedule.presence_label,
        presence_emoji=schedule.presence_emoji,
        micro_event=pulse.micro_event,
        book_progress=pulse.book_progress,
    )
    assert status.presence_emoji == "🌆"
    assert status.micro_event == pulse.micro_event


def test_caller_profile_and_french_note_models() -> None:
    now = datetime.now(timezone.utc)
    profile = CallerProfile(
        name="Caleb",
        city="Lagos",
        french_level="intermediate",
        life_facts=["likes espresso", "learning French"],
        calls=[CallSummaryItem(date=now, summary="Talked about metro line 3.")],
        last_called_at=now,
    )
    assert profile.french_level == "intermediate"
    assert len(profile.calls) == 1

    uid = uuid4()
    note = FrenchNote(
        id=uid,  # type: ignore[arg-type]
        mistake="je suis chaud",
        correction="j'ai chaud",
        explanation="Use avoir chaud for feeling warm.",
        created_at=now,
    )
    assert note.id == str(uid)
    assert ToolResult(ok=True).ok is True


def test_browser_event_discriminated_union() -> None:
    now = datetime.now(timezone.utc).isoformat()

    started = parse_browser_event({"type": "call_started", "payload": {"call_id": "pub-1"}})
    assert isinstance(started, CallStartedEvent)
    assert started.payload.call_id == "pub-1"

    note = parse_browser_event(
        {
            "id": 42,
            "type": "french_note",
            "payload": {
                "id": "note-1",
                "mistake": "je suis excité",
                "correction": "j'ai hâte",
                "explanation": "Better way to say looking forward to it.",
                "created_at": now,
            },
        }
    )
    assert isinstance(note, FrenchNoteEvent)
    assert note.id == 42

    ended = parse_browser_event(
        {"type": "call_ended", "payload": {"call_id": "pub-1", "notes_count": 2}}
    )
    assert isinstance(ended, CallEndedEvent)
    assert ended.payload.notes_count == 2

    status = parse_browser_event(
        {"type": "call_status", "payload": {"call_id": "pub-1", "status": "no_answer"}}
    )
    assert isinstance(status, CallStatusEvent)
    assert status.payload.status == "no-answer"

    with pytest.raises(ValidationError):
        parse_browser_event({"type": "unknown_event", "payload": {}})


def test_outbound_and_reset_request_validation() -> None:
    req = OutboundCallRequest(phone_number=" +2348012345678 ", consent=True)
    assert req.phone_number == "+2348012345678"

    resp = OutboundCallResponse(
        call_sid_public_id="pub-123",
        status="initiated",
        pairing_code="4821",
        require_pairing_code=True,
    )
    assert resp.pairing_code == "4821"

    with pytest.raises(ValidationError):
        OutboundCallRequest(phone_number="08012345678", consent=True)

    with pytest.raises(ValidationError):
        OutboundCallRequest(phone_number="+2348012345678", consent=False)

    with pytest.raises(ValidationError):
        ResetMemoryRequest(confirm=False)

    assert ResetMemoryRequest(confirm=True).confirm is True


# ---------------------------------------------------------------------------
# In-memory fake Supabase client for offline DB helper unit tests
# ---------------------------------------------------------------------------


class _FakeQuery:
    def __init__(self, tables: dict[str, list[dict[str, Any]]], table_name: str) -> None:
        self._tables = tables
        self._table_name = table_name
        self._op = "select"
        self._filters: list[tuple[str, str, Any]] = []
        self._payload: Any = None
        self._on_conflict: str = ""
        self._ignore_duplicates: bool = False
        self._order_by: str | None = None
        self._desc: bool = False
        self._limit: int | None = None
        self._want_count: bool = False
        self._head: bool = False

    def select(self, *_cols: str, count: str | None = None, head: bool = False) -> "_FakeQuery":
        self._op = "select"
        self._want_count = count == "exact"
        self._head = bool(head)
        return self

    def insert(self, data: dict[str, Any] | list[dict[str, Any]]) -> "_FakeQuery":
        self._op = "insert"
        self._payload = data
        return self

    def update(self, values: dict[str, Any]) -> "_FakeQuery":
        self._op = "update"
        self._payload = values
        return self

    def upsert(
        self,
        data: dict[str, Any] | list[dict[str, Any]],
        *,
        on_conflict: str = "",
        ignore_duplicates: bool = False,
    ) -> "_FakeQuery":
        self._op = "upsert"
        self._payload = data
        self._on_conflict = on_conflict
        self._ignore_duplicates = ignore_duplicates
        return self

    def delete(self) -> "_FakeQuery":
        self._op = "delete"
        return self

    def eq(self, col: str, val: Any) -> "_FakeQuery":
        self._filters.append(("eq", col, val))
        return self

    def neq(self, col: str, val: Any) -> "_FakeQuery":
        self._filters.append(("neq", col, val))
        return self

    def gt(self, col: str, val: Any) -> "_FakeQuery":
        self._filters.append(("gt", col, val))
        return self

    def gte(self, col: str, val: Any) -> "_FakeQuery":
        self._filters.append(("gte", col, val))
        return self

    def lt(self, col: str, val: Any) -> "_FakeQuery":
        self._filters.append(("lt", col, val))
        return self

    def lte(self, col: str, val: Any) -> "_FakeQuery":
        self._filters.append(("lte", col, val))
        return self

    def is_(self, col: str, val: Any) -> "_FakeQuery":
        self._filters.append(("is", col, val))
        return self

    def in_(self, col: str, vals: list[Any]) -> "_FakeQuery":
        self._filters.append(("in", col, vals))
        return self

    def order(self, col: str, *, desc: bool = False) -> "_FakeQuery":
        self._order_by = col
        self._desc = desc
        return self

    def limit(self, size: int) -> "_FakeQuery":
        self._limit = size
        return self

    def _matches(self, row: dict[str, Any]) -> bool:
        for op, col, val in self._filters:
            rv = row.get(col)
            if op == "eq" and rv != val:
                return False
            if op == "neq" and rv == val:
                return False
            if op == "gt" and (rv is None or not (rv > val)):
                return False
            if op == "gte" and (rv is None or not (rv >= val)):
                return False
            if op == "lt" and (rv is None or not (rv < val)):
                return False
            if op == "lte" and (rv is None or not (rv <= val)):
                return False
            if op == "is":
                if val == "null" and rv is not None:
                    return False
                if val != "null" and rv != val:
                    return False
            if op == "in" and rv not in val:
                return False
        return True

    async def execute(self) -> SimpleNamespace:
        if self._table_name not in self._tables:
            raise APIError(
                {
                    "code": "PGRST205",
                    "message": f"Could not find the table 'public.{self._table_name}' in the schema cache",
                }
            )
        rows = self._tables[self._table_name]

        if self._op == "select":
            matched = [dict(r) for r in rows if self._matches(r)]
            if self._order_by:
                matched.sort(key=lambda r: r.get(self._order_by), reverse=self._desc)
            total = len(matched)
            if self._limit is not None:
                matched = matched[: self._limit]
            return SimpleNamespace(
                data=[] if self._head else matched,
                count=total if self._want_count else None,
            )

        if self._op == "insert":
            items = self._payload if isinstance(self._payload, list) else [self._payload]
            inserted = []
            for item in items:
                record = dict(item)
                now_iso = datetime.now(timezone.utc).isoformat()
                if self._table_name == "callers":
                    record.setdefault("french_level", "beginner")
                    record.setdefault("life_facts", [])
                    record.setdefault("created_at", now_iso)
                elif self._table_name == "call_sessions":
                    record.setdefault("status", "initiated")
                    record.setdefault("verified_for_session", False)
                    record.setdefault("created_at", now_iso)
                elif self._table_name == "french_notes":
                    record.setdefault("id", str(uuid4()))
                    record.setdefault("created_at", now_iso)
                elif self._table_name in {"browser_events", "outbound_attempts"}:
                    record.setdefault("id", len(rows) + 1)
                    record.setdefault("created_at", now_iso)
                elif self._table_name == "web_sessions":
                    record.setdefault("id", str(uuid4()))
                    record.setdefault("created_at", now_iso)
                rows.append(record)
                inserted.append(dict(record))
            return SimpleNamespace(data=inserted, count=None)

        if self._op == "upsert":
            items = self._payload if isinstance(self._payload, list) else [self._payload]
            key = self._on_conflict
            out = []
            for item in items:
                record = dict(item)
                now_iso = datetime.now(timezone.utc).isoformat()
                if self._table_name == "callers":
                    record.setdefault("french_level", "beginner")
                    record.setdefault("life_facts", [])
                    record.setdefault("created_at", now_iso)
                existing = next((r for r in rows if r.get(key) == record.get(key)), None)
                if existing is not None:
                    if not self._ignore_duplicates:
                        existing.update(record)
                        out.append(dict(existing))
                else:
                    rows.append(record)
                    out.append(dict(record))
            return SimpleNamespace(data=out, count=None)

        if self._op == "update":
            updated = []
            for r in rows:
                if self._matches(r):
                    r.update(self._payload)
                    updated.append(dict(r))
            return SimpleNamespace(data=updated, count=None)

        if self._op == "delete":
            kept = []
            deleted = []
            for r in rows:
                if self._matches(r):
                    deleted.append(dict(r))
                else:
                    kept.append(r)
            self._tables[self._table_name] = kept
            return SimpleNamespace(data=deleted, count=None)

        raise AssertionError(f"Unsupported op {self._op}")


class _FakeSupabaseClient:
    def __init__(self, table_names: tuple[str, ...] = REQUIRED_TABLES) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {name: [] for name in table_names}
        self._postgrest = SimpleNamespace(aclose=self._noop)

    async def _noop(self) -> None:
        return None

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self.tables, name)


# ---------------------------------------------------------------------------
# DB helper unit tests
# ---------------------------------------------------------------------------


async def test_schema_check_passes_when_tables_exist_and_fails_on_empty() -> None:
    db_ok = Database(_FakeSupabaseClient(REQUIRED_TABLES))
    await db_ok.verify_schema()
    assert await db_ok.ping() is True

    db_empty = Database(_FakeSupabaseClient(()))
    with pytest.raises(SchemaError, match="Missing required database tables"):
        await db_empty.verify_schema()

    db_partial = Database(_FakeSupabaseClient(("callers", "daily_pulses")))
    with pytest.raises(SchemaError, match="web_sessions"):
        await db_partial.verify_schema()


async def test_crud_helpers_and_filter_guards() -> None:
    db = Database(_FakeSupabaseClient())
    inserted = await db.insert_one(
        "daily_pulses",
        {
            "paris_date": "2026-12-09",
            "micro_event": "First event",
            "journal_post": "Day one",
            "source": "gemini",
        },
    )
    assert inserted["paris_date"] == "2026-12-09"

    # ignore_duplicates=True should behave like ON CONFLICT DO NOTHING
    ignored = await db.upsert(
        "daily_pulses",
        {
            "paris_date": "2026-12-09",
            "micro_event": "Different event",
            "journal_post": "Should not overwrite",
            "source": "fallback",
        },
        on_conflict="paris_date",
        ignore_duplicates=True,
    )
    assert ignored == []
    row = await db.select_one("daily_pulses", filters={"paris_date": "2026-12-09"})
    assert row is not None
    assert row["micro_event"] == "First event"

    # Update and delete require filters by default
    with pytest.raises(ValueError, match="filters"):
        await db.update("daily_pulses", {"micro_event": "oops"})
    with pytest.raises(ValueError, match="filters"):
        await db.delete("daily_pulses")

    updated = await db.update(
        "daily_pulses",
        {"micro_event": "Updated event"},
        filters={"paris_date": "2026-12-09"},
    )
    assert updated[0]["micro_event"] == "Updated event"

    deleted = await db.delete("daily_pulses", filters={"paris_date": "2026-12-09"})
    assert len(deleted) == 1
    assert await db.select_one("daily_pulses", filters={"paris_date": "2026-12-09"}) is None


async def test_outbound_attempt_helper_enforces_limits_and_rolls_back() -> None:
    fake = _FakeSupabaseClient()
    db = Database(fake)
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)

    for idx in range(3):
        res = await db.check_and_record_outbound_attempt(
            phone_hash="ph-1",
            session_id="sess-1",
            ip_hash="ip-1",
            phone_hourly_limit=3,
            now=now,
        )
        assert res.allowed is True
        assert res.phone_hourly_count == idx + 1

    # 4th attempt in same hour exceeds phone_hourly_limit=3 and rolls back
    blocked = await db.check_and_record_outbound_attempt(
        phone_hash="ph-1",
        session_id="sess-1",
        ip_hash="ip-1",
        phone_hourly_limit=3,
        now=now,
    )
    assert blocked.allowed is False
    assert blocked.reason == "phone_hourly_limit"
    assert len(fake.tables["outbound_attempts"]) == 3


async def test_lifespan_startup_fails_fast_when_schema_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty_db = Database(_FakeSupabaseClient(()))

    async def fake_connect(_settings: Settings) -> Database:
        return empty_db

    monkeypatch.setattr("app.main.Database.connect", fake_connect)

    app = create_app(
        Settings(
            APP_ENV="development",
            SUPABASE_URL="https://example.supabase.co",
            SUPABASE_SERVICE_ROLE_KEY="fake-service-role-key",
        )
    )
    with pytest.raises(SchemaError, match="Missing required database tables"):
        with TestClient(app):
            pass


async def test_lifespan_startup_sets_db_ready_when_schema_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ready_db = Database(_FakeSupabaseClient(REQUIRED_TABLES))

    async def fake_connect(_settings: Settings) -> Database:
        return ready_db

    monkeypatch.setattr("app.main.Database.connect", fake_connect)

    app = create_app(
        Settings(
            APP_ENV="development",
            SUPABASE_URL="https://example.supabase.co",
            SUPABASE_SERVICE_ROLE_KEY="fake-service-role-key",
        )
    )
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["db"] is True


# ---------------------------------------------------------------------------
# Live Supabase integration tests (skipped cleanly when unreachable / anon key)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_supabase_schema_and_crud() -> None:
    settings = Settings()
    url = settings.SUPABASE_URL.strip()
    key = settings.SUPABASE_SERVICE_ROLE_KEY.strip()
    if not url or not key:
        pytest.skip("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are not configured")

    if key.startswith("sb_publishable_"):
        pytest.skip(
            "Configured key is a publishable/anon key (sb_publishable_*); "
            "service-role/secret key is required to bypass RLS for DB CRUD tests"
        )

    db = await Database.connect(settings)
    try:
        try:
            await db.verify_schema()
        except DatabaseError as exc:
            pytest.skip(f"Live Supabase database is not reachable: {exc}")

        test_phone = f"+1555{uuid4().int % 10_000_000:07d}"
        try:
            await db.insert_one("callers", {"phone_number": test_phone, "name": "Step2Test"})
            fetched = await db.select_one("callers", filters={"phone_number": test_phone})
            assert fetched is not None
            assert fetched["name"] == "Step2Test"
        finally:
            await db.delete("callers", filters={"phone_number": test_phone})
    finally:
        await db.close()
