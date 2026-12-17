"""Step 19 tests: private caller consequences and log_advice tool (roadmap phase 6.3)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.db import REQUIRED_TABLES, Database
from app.father import memory
from app.father.consequences import (
    get_due_caller_outcomes,
    mark_outcomes_delivered,
)
from app.father.pulse import get_or_create_daily_pulse
from app.father.tools import ToolExecutionContext, build_gemini_tools, execute_tool_call
from app.father.world import ADVICE_STANCES, THREADS, resolve_outcome
from tests.backend.test_step2 import _FakeSupabaseClient

REPO_ROOT = Path(__file__).resolve().parents[2]
CONSEQUENCE_TABLES = REQUIRED_TABLES + ("relationships", "caller_threads")


def test_caller_threads_migration_has_fk_cascade_and_rls() -> None:
    sql = (REPO_ROOT / "database" / "migrations" / "0005_caller_threads.sql").read_text(encoding="utf-8").lower()
    assert "create table if not exists caller_threads" in sql
    assert "references callers(phone_number) on delete cascade" in sql
    assert "enable row level security" in sql


def test_config_default_consequence_delay_is_180() -> None:
    settings = Settings(APP_ENV="development")
    assert settings.CONSEQUENCE_DELAY_SECONDS == 180


def test_resolver_table_covers_every_action_and_stance_deterministically() -> None:
    lighting = THREADS["lighting"]
    assert len(lighting.advice_actions) >= 6

    for action in lighting.advice_actions:
        for stance in ADVICE_STANCES:
            res1 = resolve_outcome(lighting, action, stance, rapport=2, stage="dispute_active")
            res2 = resolve_outcome(lighting, action, stance, rapport=2, stage="dispute_active")
            assert res1 == res2
            assert res1["thread"] == "lighting"
            assert res1["action"] == action
            assert res1["stance"] == stance
            assert res1["summary"]
            assert res1["detail"]

    # Exceeding Marie's authority resolves to "tried, was overruled"
    overruled = resolve_outcome(lighting, "ask_director", "will_try", rapport=1, stage="dispute_active")
    assert "overruled" in overruled["summary"].lower() or "overruled" in overruled["detail"].lower()

    # Unknown action or stance raises ValueError
    with pytest.raises(ValueError):
        resolve_outcome(lighting, "buy_the_gallery", "will_try", rapport=0, stage="dispute_active")
    with pytest.raises(ValueError):
        resolve_outcome(lighting, "hold_firm", "maybe_later", rapport=0, stage="dispute_active")


@pytest.mark.asyncio
async def test_log_advice_validation_rejects_unknown_or_sensitive_without_storing() -> None:
    tool_defs = build_gemini_tools()
    names = [fd.name for fd in tool_defs[0].function_declarations]
    assert "log_advice" in names

    db = Database(_FakeSupabaseClient(CONSEQUENCE_TABLES))
    phone = "+2348019990001"
    await memory.create_call_session(db, "CA_ADV_BAD", phone, "inbound")
    ctx = ToolExecutionContext(call_sid="CA_ADV_BAD", phone_number=phone)

    bad_thread = await execute_tool_call(
        "log_advice",
        {"thread": "unknown_thread", "action": "hold_firm", "stance": "will_try", "quote": "Stand firm."},
        ctx,
        db,
    )
    bad_action = await execute_tool_call(
        "log_advice",
        {"thread": "lighting", "action": "fire_benoit", "stance": "will_try", "quote": "Fire him."},
        ctx,
        db,
    )
    bad_stance = await execute_tool_call(
        "log_advice",
        {"thread": "lighting", "action": "hold_firm", "stance": "never_ever", "quote": "Stand firm."},
        ctx,
        db,
    )
    bad_quote = await execute_tool_call(
        "log_advice",
        {"thread": "lighting", "action": "hold_firm", "stance": "will_try", "quote": "Email director@example.com"},
        ctx,
        db,
    )

    assert bad_thread.ok is False
    assert bad_action.ok is False
    assert bad_stance.ok is False
    assert bad_quote.ok is False
    assert db.client.tables["caller_threads"] == []


@pytest.mark.asyncio
async def test_consequence_delay_same_call_exclusion_single_delivery_and_world_isolation() -> None:
    db = Database(_FakeSupabaseClient(CONSEQUENCE_TABLES))
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="", CONSEQUENCE_DELAY_SECONDS=180)
    phone = "+2348019990002"
    await memory.create_call_session(db, "CA_1", phone, "inbound")

    # Seed world pulse to confirm caller consequences never modify daily_pulses
    pulse_before = await get_or_create_daily_pulse(date(2027, 1, 15), db, settings)

    t0 = datetime(2027, 1, 15, 19, 0, tzinfo=timezone.utc)
    ctx1 = ToolExecutionContext(
        call_sid="CA_1",
        phone_number=phone,
        rapport=3,
        world_stage="dispute_active",
        consequence_delay_seconds=180,
        now_provider=lambda: t0,
    )
    res = await execute_tool_call(
        "log_advice",
        {
            "thread": "lighting",
            "action": "hold_firm",
            "stance": "will_try",
            "quote": "Tell Benoît the electrical limit and budget cap cannot budge.",
        },
        ctx1,
        db,
    )
    assert res.ok is True
    assert len(db.client.tables["caller_threads"]) == 1

    # World table is completely untouched
    pulse_after = await get_or_create_daily_pulse(date(2027, 1, 15), db, settings)
    assert pulse_after == pulse_before

    # Same call never delivers its own advice even after the delay
    assert (
        await get_due_caller_outcomes(
            db, phone, current_call_sid="CA_1", now=t0 + timedelta(seconds=600)
        )
        == []
    )

    # Different call BEFORE delay (179s) -> not eligible yet
    assert (
        await get_due_caller_outcomes(
            db, phone, current_call_sid="CA_2", now=t0 + timedelta(seconds=179)
        )
        == []
    )

    # Different call AFTER delay (181s) -> eligible
    due = await get_due_caller_outcomes(
        db, phone, current_call_sid="CA_2", now=t0 + timedelta(seconds=181)
    )
    assert len(due) == 1
    assert due[0]["thread"] == "lighting"
    assert due[0]["outcome"]["action"] == "hold_firm"

    # Short call (< 2 caller turns) must NOT mark outcome delivered
    await memory.create_call_session(db, "CA_2_SHORT", phone, "inbound")
    await memory.finalize_call(
        db,
        "CA_2_SHORT",
        [{"role": "caller", "text": "Hello?"}],
        delivered_outcome_ids=[due[0]["id"]],
    )
    still_due = await get_due_caller_outcomes(
        db, phone, current_call_sid="CA_2", now=t0 + timedelta(seconds=200)
    )
    assert len(still_due) == 1

    # Qualifying call (>= 2 caller turns) marks outcome delivered once
    await memory.create_call_session(db, "CA_2", phone, "inbound")
    await memory.finalize_call(
        db,
        "CA_2",
        [
            {"role": "caller", "text": "Hey Marie, how did it go?"},
            {"role": "marie", "text": "I stood my ground with Benoît!"},
            {"role": "caller", "text": "Nice!"},
        ],
        settings=settings,
        delivered_outcome_ids=[due[0]["id"]],
    )

    # Third call does not repeat it
    assert (
        await get_due_caller_outcomes(
            db, phone, current_call_sid="CA_3", now=t0 + timedelta(seconds=300)
        )
        == []
    )


@pytest.mark.asyncio
async def test_reset_caller_memory_removes_caller_threads_and_missing_table_degrades() -> None:
    db = Database(_FakeSupabaseClient(CONSEQUENCE_TABLES))
    phone_a = "+2348019990010"
    phone_b = "+2348019990020"
    await memory.create_call_session(db, "CA_A", phone_a, "inbound")
    await memory.create_call_session(db, "CA_B", phone_b, "inbound")

    t0 = datetime(2027, 1, 15, 19, 0, tzinfo=timezone.utc)
    for sid, phone in (("CA_A", phone_a), ("CA_B", phone_b)):
        ctx = ToolExecutionContext(call_sid=sid, phone_number=phone, now_provider=lambda: t0)
        r = await execute_tool_call(
            "log_advice",
            {"thread": "lighting", "action": "compromise", "stance": "will_try", "quote": "Split the lighting."},
            ctx,
            db,
        )
        assert r.ok is True

    await memory.reset_caller_memory(db, phone_a)
    assert [r for r in db.client.tables["caller_threads"] if r["phone_number"] == phone_a] == []
    assert len([r for r in db.client.tables["caller_threads"] if r["phone_number"] == phone_b]) == 1

    # Missing caller_threads table degrades cleanly
    db_missing = Database(_FakeSupabaseClient(REQUIRED_TABLES))
    assert await get_due_caller_outcomes(db_missing, phone_a, current_call_sid="CA_X", now=t0) == []
    await mark_outcomes_delivered(db_missing, ["nonexistent-id"], current_call_sid="CA_X", now=t0)
