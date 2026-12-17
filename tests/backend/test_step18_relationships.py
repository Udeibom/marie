"""Step 18 tests: relationship memory, loops, callbacks, reset, and graceful degradation (phase 5)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.config import Settings
from app.db import REQUIRED_TABLES, Database
from app.father import memory
from app.father.relationship import (
    CallOutcome,
    LoopItem,
    RelationshipState,
    apply_call_outcome,
    get_relationship,
    pick_callbacks,
)
from tests.backend.test_step2 import _FakeSupabaseClient

REPO_ROOT = Path(__file__).resolve().parents[2]
REL_TABLES = REQUIRED_TABLES + ("relationships",)


def test_relationships_migration_has_fk_cascade_and_rls() -> None:
    sql = (REPO_ROOT / "database" / "migrations" / "0004_relationships.sql").read_text(encoding="utf-8").lower()
    assert "create table if not exists relationships" in sql
    assert "references callers(phone_number) on delete cascade" in sql
    assert "enable row level security" in sql


@pytest.mark.asyncio
async def test_loops_open_resolve_and_expire() -> None:
    db = Database(_FakeSupabaseClient(REL_TABLES))
    phone = "+2348012345001"
    await memory.get_or_create_caller(db, phone)

    t0 = datetime(2027, 1, 10, 18, 0, tzinfo=timezone.utc)
    state1 = await apply_call_outcome(
        db,
        phone,
        CallOutcome(
            loops_opened=["Waiting to hear back from the gallery interview", "Checking out a jazz club in Lagos"],
            promises_marie=["Look up the French idiom for 'break a leg'"],
            promises_caller=["Tell Marie how the interview goes"],
            moments=["Laughed together about Metro line 3 breaking down"],
            rapport_delta=2,
            mood="warm",
        ),
        now=t0,
    )
    assert state1 is not None
    assert state1.call_count == 1
    assert state1.rapport == 2
    assert state1.stage == "warming"
    assert len(state1.open_loops) == 4

    # Resolve one loop on a subsequent call
    t1 = t0 + timedelta(days=2)
    state2 = await apply_call_outcome(
        db,
        phone,
        CallOutcome(
            loops_resolved=["gallery interview"],
            rapport_delta=2,
            mood="upbeat",
        ),
        now=t1,
    )
    assert state2 is not None
    assert state2.call_count == 2
    assert state2.rapport == 4
    resolved = [item for item in state2.loops if item.status == "resolved"]
    assert len(resolved) >= 1
    assert any("interview" in item.text.lower() for item in resolved)

    # Advance past expiration window (e.g. 30 days later) -> remaining old open loops expire
    t_late = t0 + timedelta(days=30)
    state3 = await apply_call_outcome(
        db,
        phone,
        CallOutcome(rapport_delta=1),
        now=t_late,
    )
    assert state3 is not None
    assert len(state3.open_loops) == 0
    assert any(item.status == "expired" for item in state3.loops)


def test_pick_callbacks_returns_at_most_two_and_respects_cooldown() -> None:
    now = datetime(2027, 1, 15, 20, 0, tzinfo=timezone.utc)
    future_exp = (now + timedelta(days=7)).isoformat()
    past_exp = (now - timedelta(days=1)).isoformat()

    rel = RelationshipState(
        phone_number="+2348012345002",
        rapport=5,
        stage="familiar",
        call_count=4,
        loops=[
            LoopItem(id="1", kind="promise_marie", text="Send the exhibition title", status="open", opened_at=now.isoformat(), expires_at=future_exp),
            LoopItem(id="2", kind="promise_caller", text="Try ordering coffee in French", status="open", opened_at=now.isoformat(), expires_at=future_exp),
            LoopItem(id="3", kind="loop", text="Moving to a new apartment", status="open", opened_at=now.isoformat(), expires_at=future_exp),
            LoopItem(id="4", kind="loop", text="Old expired loop", status="open", opened_at=now.isoformat(), expires_at=past_exp),
        ],
        moments=["Shared a joke about watery blanquette"],
        last_callback_at=None,
    )

    picked = pick_callbacks(rel, now)
    assert len(picked) == 2
    assert all("Old expired loop" not in item for item in picked)

    # Inside cooldown window -> returns []
    rel_recent = rel.model_copy(update={"last_callback_at": now - timedelta(hours=3)})
    assert pick_callbacks(rel_recent, now) == []

    # Past cooldown window -> returns callbacks again
    rel_old = rel.model_copy(update={"last_callback_at": now - timedelta(hours=13)})
    assert len(pick_callbacks(rel_old, now)) == 2


@pytest.mark.asyncio
async def test_sensitive_text_is_filtered_from_relationship_and_profile() -> None:
    db = Database(_FakeSupabaseClient(REL_TABLES))
    phone = "+2348012345003"
    await memory.get_or_create_caller(db, phone)

    state = await apply_call_outcome(
        db,
        phone,
        CallOutcome(
            loops_opened=[
                "My credit card is 4111222233334444",
                "Call me at +2348012345003 later",
                "Email me at secret@example.com",
                "Planning a trip to Lyon next month",
            ],
            moments=["Password is hunter2", "Discussed the Marais gallery show"],
            rapport_delta=9,  # must clamp to +2
        ),
    )
    assert state is not None
    assert state.rapport == 2
    assert [item.text for item in state.open_loops] == ["Planning a trip to Lyon next month"]
    assert state.moments == ["Discussed the Marais gallery show"]

    profile = await memory.get_caller_profile(db, phone)
    assert profile is not None
    assert profile.open_loops == ["Planning a trip to Lyon next month"]


@pytest.mark.asyncio
async def test_missing_relationships_table_degrades_gracefully() -> None:
    # _FakeSupabaseClient(REQUIRED_TABLES) intentionally lacks `relationships`
    db = Database(_FakeSupabaseClient(REQUIRED_TABLES))
    phone = "+2348012345004"
    await memory.get_or_create_caller(db, phone)

    assert await get_relationship(db, phone) is None
    res = await apply_call_outcome(db, phone, CallOutcome(loops_opened=["A harmless loop"], rapport_delta=1))
    assert res is None

    profile = await memory.get_caller_profile(db, phone)
    assert profile is not None
    assert profile.open_loops == []

    # Reset must also not crash when relationships table is missing
    await memory.reset_caller_memory(db, phone)


@pytest.mark.asyncio
async def test_finalize_call_applies_relationship_once_and_leaves_unchanged_on_gemini_failure() -> None:
    db = Database(_FakeSupabaseClient(REL_TABLES))
    phone = "+2348012345005"
    await memory.create_call_session(db, "CA_REL_1", phone, "inbound")
    transcript = [
        {"role": "caller", "text": "Hey Marie, I have a big interview tomorrow."},
        {"role": "marie", "text": "Bonne chance! Tell me how it goes next time."},
        {"role": "caller", "text": "I promise I will!"},
    ]
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="fake-key")

    class _GoodModels:
        async def generate_content(self, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "summary": "Talked about the caller's upcoming interview.",
                        "new_facts": ["Has a job interview soon"],
                        "french_level": "intermediate",
                        "loops_opened": ["Job interview tomorrow"],
                        "loops_resolved": [],
                        "promises_marie": [],
                        "promises_caller": ["Report back after the interview"],
                        "moments": ["Marie wished them bonne chance"],
                        "rapport_delta": 2,
                        "mood": "encouraging",
                    }
                )
            )

    good_gemini = SimpleNamespace(aio=SimpleNamespace(models=_GoodModels()))
    assert await memory.finalize_call(db, "CA_REL_1", transcript, settings=settings, gemini_client=good_gemini) is True
    # Duplicate finalization claim must not apply outcome a second time
    assert await memory.finalize_call(db, "CA_REL_1", transcript, settings=settings, gemini_client=good_gemini) is False

    rel = await get_relationship(db, phone)
    assert rel is not None
    assert rel.call_count == 1
    assert rel.rapport == 2
    assert len(rel.open_loops) == 2

    # Second call where Gemini summary fails -> fallback summary, relationship unchanged!
    await memory.create_call_session(db, "CA_REL_2", phone, "inbound")

    class _BrokenModels:
        async def generate_content(self, **_kwargs: Any) -> Any:
            raise RuntimeError("Gemini timeout")

    broken_gemini = SimpleNamespace(aio=SimpleNamespace(models=_BrokenModels()))
    assert await memory.finalize_call(db, "CA_REL_2", transcript, settings=settings, gemini_client=broken_gemini) is True

    rel_after_fail = await get_relationship(db, phone)
    assert rel_after_fail is not None
    assert rel_after_fail.call_count == 1
    assert rel_after_fail.rapport == 2


@pytest.mark.asyncio
async def test_reset_caller_memory_clears_relationships_without_touching_other_callers() -> None:
    db = Database(_FakeSupabaseClient(REL_TABLES))
    phone_a = "+2348011111000"
    phone_b = "+2348022222000"

    await memory.create_call_session(db, "CA_RA", phone_a, "inbound")
    await memory.create_call_session(db, "CA_RB", phone_b, "inbound")
    await memory.save_french_note(db, "CA_RA", "a", "b", "c")
    await memory.save_french_note(db, "CA_RB", "d", "e", "f")
    await apply_call_outcome(db, phone_a, CallOutcome(loops_opened=["Loop A"], rapport_delta=2))
    await apply_call_outcome(db, phone_b, CallOutcome(loops_opened=["Loop B"], rapport_delta=2))

    await memory.reset_caller_memory(db, phone_a)

    assert await get_relationship(db, phone_a) is None
    assert await memory.get_recent_notes(db, phone_a) == []
    profile_a = await memory.get_caller_profile(db, phone_a)
    assert profile_a is not None and profile_a.open_loops == []

    rel_b = await get_relationship(db, phone_b)
    assert rel_b is not None
    assert len(rel_b.open_loops) == 1
    assert len(await memory.get_recent_notes(db, phone_b)) == 1
