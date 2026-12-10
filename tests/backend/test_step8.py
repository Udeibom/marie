"""Step 8 tests: Call finalization, summaries, sensitive filtering, and browser events."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.config import Settings
from app.db import Database
from app.father import memory
from app.son.lifecycle import clear_active_calls, transition_call_status
from tests.backend.test_step2 import _FakeSupabaseClient


@pytest.fixture(autouse=True)
def _reset_calls() -> None:
    clear_active_calls()


@pytest.mark.asyncio
async def test_finalize_call_runs_once_when_paths_race_and_emits_single_event() -> None:
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="fake-key")
    browser_sid = str(uuid4())
    call_sid = "CA_RACE_1"
    phone = "+2348162388084"

    await memory.create_call_session(
        db,
        call_sid,
        phone,
        "outbound",
        browser_session_id=browser_sid,
        verified_for_session=True,
    )
    await memory.save_french_note(db, call_sid, "je suis chaud", "j'ai chaud", "Heat uses avoir.")

    gemini_calls = 0

    class _FakeModels:
        async def generate_content(self, **kwargs: Any) -> SimpleNamespace:
            nonlocal gemini_calls
            gemini_calls += 1
            await asyncio.sleep(0.02)
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "summary": "Practised French heat idioms and talked about Lagos rain.",
                        "new_facts": [
                            "Lives in Lagos",
                            "My password is secret123",
                            "Call me at +2348162388084",
                        ],
                        "french_level": "intermediate",
                    }
                )
            )

    fake_gemini = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))
    transcript = [
        {"role": "caller", "text": "Hey Marie, it's really hot in Lagos today."},
        {"role": "marie", "text": "Ah! How do you say that in French?"},
        {"role": "caller", "text": "Je suis chaud!"},
        {"role": "marie", "text": "Haha, on dit j'ai chaud!"},
    ]

    r1, r2 = await asyncio.gather(
        memory.finalize_call(db, call_sid, transcript, settings=settings, gemini_client=fake_gemini),
        memory.finalize_call(db, call_sid, transcript, settings=settings, gemini_client=fake_gemini),
    )
    assert sorted([r1, r2]) == [False, True]
    assert gemini_calls == 1

    # Sensitive facts filtered out; safe fact stored
    profile = await memory.get_caller_profile(db, phone)
    assert profile is not None
    assert profile.life_facts == ["Lives in Lagos"]
    assert profile.french_level == "intermediate"
    assert len(profile.calls) == 1
    assert "Lagos rain" in profile.calls[0].summary

    # Only one call_ended event emitted with notes_count=1, and transcript is never stored
    ended_events = [e for e in fake_client.tables["browser_events"] if e["type"] == "call_ended"]
    assert len(ended_events) == 1
    assert ended_events[0]["payload"] == {"call_id": call_sid, "notes_count": 1}
    assert "transcript" not in fake_client.tables["call_sessions"][0]


@pytest.mark.asyncio
async def test_finalize_skips_summary_under_two_turns_and_uses_fallback_on_error() -> None:
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="fake-key")
    phone = "+2348055555555"

    await memory.create_call_session(db, "CA_SHORT", phone, "inbound")
    won = await memory.finalize_call(
        db,
        "CA_SHORT",
        [{"role": "caller", "text": "Allô?"}],
        settings=settings,
    )
    assert won is True
    assert fake_client.tables["call_sessions"][0].get("summary") is None
    assert fake_client.tables["call_sessions"][0].get("finalized_at") is not None

    # Gemini failure uses fallback summary
    await memory.create_call_session(db, "CA_ERR", phone, "inbound")

    class _BrokenModels:
        async def generate_content(self, **kwargs: Any) -> Any:
            raise RuntimeError("Gemini outage")

    broken = SimpleNamespace(aio=SimpleNamespace(models=_BrokenModels()))
    won2 = await memory.finalize_call(
        db,
        "CA_ERR",
        [
            {"role": "caller", "text": "Bonjour Marie"},
            {"role": "caller", "text": "Comment ça va?"},
        ],
        settings=settings,
        gemini_client=broken,
    )
    assert won2 is True
    err_row = await memory.get_call_session(db, "CA_ERR")
    assert err_row is not None
    assert err_row["summary"] == "Spoke briefly with Marie on Paris-World."
    assert err_row["finalized_at"] is not None


@pytest.mark.asyncio
async def test_call_status_events_emitted_for_lifecycle_updates() -> None:
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    browser_sid = str(uuid4())
    await memory.create_call_session(
        db,
        "CA_STAT_1",
        "+2348066666666",
        "outbound",
        browser_session_id=browser_sid,
    )

    await transition_call_status(db, "CA_STAT_1", "ringing")
    await transition_call_status(db, "CA_STAT_1", "in-progress")
    await transition_call_status(db, "CA_STAT_1", "no-answer")

    statuses = [
        ev["payload"]["status"]
        for ev in fake_client.tables["browser_events"]
        if ev["type"] == "call_status"
    ]
    assert statuses == ["ringing", "answered", "no-answer"]
