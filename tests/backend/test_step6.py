"""Step 6 tests: Father soul prompt, memory helpers, and Gemini tools."""

from __future__ import annotations

from datetime import date, datetime, timezone
from uuid import uuid4

import pytest

from app.contracts import (
    CallerProfile,
    CallSummaryItem,
    DailyPulse,
    FrenchNote,
    ParisEnvironment,
    ScheduleState,
)
from app.db import Database
from app.father import memory, tools
from app.father.soul import build_system_prompt
from app.father.tools import ToolExecutionContext, build_gemini_tools, execute_tool_call
from tests.backend.test_step2 import _FakeSupabaseClient


def _sample_world(*, weather: str | None = "light drizzle", local_time: str = "20:15", key: str = "home_evening") -> tuple[ParisEnvironment, ScheduleState, DailyPulse]:
    env = ParisEnvironment(
        paris_date=date(2026, 12, 10),
        weekday="Thursday",
        local_time=local_time,
        time_of_day="night" if local_time >= "20:00" else "afternoon",
        weather=weather,
        temperature=9.2 if weather is not None else None,
    )
    schedule = ScheduleState(
        key=key,
        location="Sunlit studio near Père Lachaise (20e)" if key == "home_evening" else "Art foundation in Le Marais (stairwell or courtyard)",
        mood="at home" if key == "home_evening" else "hushed, dodging Benoît",
        pacing_hint="Warm and unhurried." if key == "home_evening" else "Hushed and brief.",
        presence_label="At home" if key == "home_evening" else "In the stairwell",
        presence_emoji="🪴" if key == "home_evening" else "🎨",
    )
    pulse = DailyPulse(
        paris_date=date(2026, 12, 10),
        micro_event="Benoît demanded brass frames at noon.",
        journal_post="Survived Benoît's budget curveball today.",
        book_progress="page 112 of La Vie devant soi",
        source="gemini",
    )
    return env, schedule, pulse


def test_build_system_prompt_new_vs_returning_and_weather_presence() -> None:
    env_rain, sched_evening, pulse = _sample_world(weather="light drizzle", local_time="20:15")
    new_prompt = build_system_prompt(env_rain, sched_evening, pulse, None, [], [])

    assert "## 1. Who You Are" in new_prompt
    assert "## 2. Right Now in Paris" in new_prompt
    assert "## 3. Who Is Calling" in new_prompt
    assert "## 4. Spoken-Output Rules" in new_prompt
    assert "## 5. The Friend Rule" in new_prompt
    assert "## 6. Boundaries and Identity" in new_prompt
    assert "## 7. Tool-Use Rules" in new_prompt
    assert "## 8. What You Want From This Call" in new_prompt
    assert "2026-12-10" in new_prompt
    assert "light drizzle" in new_prompt
    assert "bonsoir" in new_prompt
    assert "New caller" in new_prompt

    # Weather absent -> excludes weather line; morning/afternoon -> bonjour + stairwell hint
    env_no_weather, sched_work, _ = _sample_world(
        weather=None,
        local_time="14:10",
        key="workday_foundation",
    )
    caller = CallerProfile(
        name="Caleb",
        city="Lagos",
        french_level="intermediate",
        life_facts=["Loves jazz", "Builds voice apps"],
        last_called_at=datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc),
    )
    summaries = [
        CallSummaryItem(
            date=datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc),
            summary="Talked about Lagos rain and ordering coffee in Paris.",
        )
    ]
    notes = [
        FrenchNote(
            id=str(uuid4()),
            mistake="je suis chaud",
            correction="j'ai chaud",
            explanation="Use avoir chaud for feeling hot.",
            created_at=datetime(2026, 12, 9, 18, 5, tzinfo=timezone.utc),
        )
    ]
    ret_prompt = build_system_prompt(env_no_weather, sched_work, pulse, caller, summaries, notes)
    assert "Weather:" not in ret_prompt
    assert "Returning caller" in ret_prompt
    assert "Caleb" in ret_prompt
    assert "Lagos" in ret_prompt
    assert "Loves jazz" in ret_prompt
    assert "je suis chaud -> j'ai chaud" in ret_prompt
    assert "stairwell" in ret_prompt

    # Before 18:00 new caller switches anchor to bonjour
    new_day_prompt = build_system_prompt(env_no_weather, sched_work, pulse, None, [], [])
    assert "Oui, bonjour" in new_day_prompt


@pytest.mark.asyncio
async def test_memory_helpers_and_reset_isolation() -> None:
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)

    phone_a = "+2348011111111"
    phone_b = "+2348022222222"

    await memory.create_call_session(db, "CA_A1", phone_a, "inbound")
    await memory.create_call_session(db, "CA_B1", phone_b, "inbound")
    await memory.touch_last_called(db, phone_a)
    await memory.update_caller_fact(db, phone_a, name="Caleb", city="Lagos", new_fact="Plays piano")
    await memory.update_caller_fact(db, phone_b, name="Ada", city="Abuja", new_fact="Drinks espresso")

    # Empty fields never overwrite existing data, and facts dedupe + cap at 15
    await memory.update_caller_fact(db, phone_a, name="   ", city="", new_fact="plays piano")
    for idx in range(18):
        await memory.update_caller_fact(db, phone_a, new_fact=f"Fact number {idx}")

    profile_a = await memory.get_caller_profile(db, phone_a)
    assert profile_a is not None
    assert profile_a.name == "Caleb"
    assert profile_a.city == "Lagos"
    assert len(profile_a.life_facts) == 15
    assert "Fact number 17" in profile_a.life_facts

    await memory.save_french_note(db, "CA_A1", "je suis chaud", "j'ai chaud", "Use avoir chaud.")
    await memory.save_french_note(db, "CA_B1", "merci beaucoup de", "merci pour", "Simpler phrasing.")
    await db.update("call_sessions", {"summary": "Good chat with Caleb."}, filters={"call_sid": "CA_A1"})
    await db.update("call_sessions", {"summary": "Good chat with Ada."}, filters={"call_sid": "CA_B1"})

    # Reset phone_a only; phone_b must stay untouched
    await memory.reset_caller_memory(db, phone_a)
    reset_a = await memory.get_caller_profile(db, phone_a)
    assert reset_a is not None
    assert reset_a.name is None
    assert reset_a.city is None
    assert reset_a.life_facts == []
    assert reset_a.calls == []
    assert await memory.get_recent_notes(db, phone_a) == []

    intact_b = await memory.get_caller_profile(db, phone_b)
    assert intact_b is not None
    assert intact_b.name == "Ada"
    assert len(intact_b.calls) == 1
    assert len(await memory.get_recent_notes(db, phone_b)) == 1


@pytest.mark.asyncio
async def test_tools_validation_dedupe_cap_sensitive_rejection_and_events() -> None:
    tool_defs = build_gemini_tools()
    assert len(tool_defs) == 1
    assert [fd.name for fd in tool_defs[0].function_declarations] == [
        "save_french_note",
        "update_caller_fact",
        "end_call",
        "log_advice",
    ]

    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    phone = "+2348033333333"
    session_id = str(uuid4())
    await memory.create_call_session(
        db,
        "CA_TOOLS_1",
        phone,
        "outbound",
        browser_session_id=session_id,
        verified_for_session=True,
    )
    ctx = ToolExecutionContext(
        call_sid="CA_TOOLS_1",
        phone_number=phone,
        browser_session_id=session_id,
    )

    # 1. Valid save_french_note inserts note + browser event
    res1 = await execute_tool_call(
        "save_french_note",
        {
            "mistake": "je suis excitée",
            "correction": "j'ai hâte",
            "explanation": "Use avoir hâte for looking forward to something.",
        },
        ctx,
        db,
    )
    assert res1.ok is True
    assert len(fake_client.tables["french_notes"]) == 1
    assert len(fake_client.tables["browser_events"]) == 1
    assert fake_client.tables["browser_events"][0]["type"] == "french_note"

    # 2. Duplicate mistake+correction in same call is ignored (no second DB row)
    res_dup = await execute_tool_call(
        "save_french_note",
        {
            "mistake": "JE SUIS EXCITÉE",
            "correction": "j'ai hâte",
            "explanation": "Repeated explanation.",
        },
        ctx,
        db,
    )
    assert res_dup.ok is True
    assert len(fake_client.tables["french_notes"]) == 1

    # 3. Cap of 8 notes per call
    for idx in range(7):
        r = await execute_tool_call(
            "save_french_note",
            {
                "mistake": f"mistake {idx}",
                "correction": f"correction {idx}",
                "explanation": f"explanation {idx}",
            },
            ctx,
            db,
        )
        assert r.ok is True
    assert len(fake_client.tables["french_notes"]) == 8

    res_over = await execute_tool_call(
        "save_french_note",
        {
            "mistake": "mistake 9",
            "correction": "correction 9",
            "explanation": "over cap",
        },
        ctx,
        db,
    )
    assert res_over.ok is False
    assert "8" in (res_over.error or "")

    # 4. Sensitive content rejected cleanly
    bad_fact_digits = await execute_tool_call(
        "update_caller_fact",
        {"new_fact": "My card number is 4111222233334444"},
        ctx,
        db,
    )
    assert bad_fact_digits.ok is False

    bad_fact_email = await execute_tool_call(
        "update_caller_fact",
        {"new_fact": "Email me at test@example.com"},
        ctx,
        db,
    )
    assert bad_fact_email.ok is False

    bad_fact_pw = await execute_tool_call(
        "update_caller_fact",
        {"new_fact": "My password is secret"},
        ctx,
        db,
    )
    assert bad_fact_pw.ok is False

    empty_fact = await execute_tool_call(
        "update_caller_fact",
        {"name": "   ", "city": ""},
        ctx,
        db,
    )
    assert empty_fact.ok is False

    # 5. Valid caller fact + end_call
    ok_fact = await execute_tool_call(
        "update_caller_fact",
        {"name": "Caleb", "french_level": "intermediate"},
        ctx,
        db,
    )
    assert ok_fact.ok is True

    end_res = await execute_tool_call("end_call", {"reason": "caller said goodbye"}, ctx, db)
    assert end_res.ok is True
    assert ctx.hangup_after_speech is True
    assert ctx.end_reason == "caller said goodbye"

    # 6. Unknown tool returns error without raising
    unknown_res = await execute_tool_call("drop_database", {}, ctx, db)
    assert unknown_res.ok is False


def test_identity_section_keeps_the_never_break_fiction_rule() -> None:
    env, schedule, pulse = _sample_world(weather="clear sky", local_time="20:15")
    prompt = build_system_prompt(env, schedule, pulse, None, [], [])
    start = prompt.index("## 6. Boundaries and Identity")
    end = prompt.index("## 7. Tool-Use Rules")
    section = prompt[start:end]

    # The rule is: never break fiction, no matter how many times asked.
    assert "Never break fiction" in section
    assert "no matter how many times asked" in section
    # Marie answers robot/real questions in-character.
    assert "Do I sound like a robot" in section or "as a person would" in section

    # The other boundaries in the section are untouched.
    assert "hanging up" in section
    assert "medical, legal, or financial advice" in section


def test_spoken_rules_explain_the_interrupted_marker() -> None:
    env, schedule, pulse = _sample_world(weather="clear sky", local_time="20:15")
    prompt = build_system_prompt(env, schedule, pulse, None, [], [])
    section = prompt[prompt.index("## 4. Spoken-Output Rules") : prompt.index("## 5. The Friend Rule")]
    assert "[interrupted]" in section
    assert "never say the bracketed word aloud" in section
