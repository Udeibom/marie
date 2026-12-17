"""Step 20 tests: deterministic opening hooks and setup latency optimizations (roadmap phase 7)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from app.contracts import CallerProfile, CallSummaryItem, DailyPulse, ParisEnvironment
from app.father.opening import build_opening_hook
from app.father.pulse import PARIS_TZ, resolve_schedule_state
from app.father.soul import build_system_prompt
from app.father.world import book_progress_for, events_for, presence_override
from app.son import chat as chat_mod


def _make_world(target_date: date, hour: int, minute: int, *, weather: str | None = "light drizzle") -> tuple[ParisEnvironment, Any, DailyPulse]:
    paris_dt = datetime(target_date.year, target_date.month, target_date.day, hour, minute, tzinfo=PARIS_TZ)
    events = events_for(target_date)
    schedule = resolve_schedule_state(paris_dt, override=presence_override(events))
    env = ParisEnvironment(
        paris_date=target_date,
        weekday=paris_dt.strftime("%A"),
        local_time=paris_dt.strftime("%H:%M"),
        time_of_day="morning" if hour < 12 else ("afternoon" if hour < 17 else ("blue_hour" if hour < 20 else "night")),
        weather=weather,
        temperature=8.5 if weather else None,
    )
    pulse = DailyPulse(
        paris_date=target_date,
        micro_event=str(events[0]["headline"]),
        journal_post="Journal entry.",
        book_progress=book_progress_for(target_date),
        source="fallback",
        events=events,
    )
    return env, schedule, pulse


def test_build_opening_hook_is_deterministic_and_differs_new_vs_returning() -> None:
    env, schedule, pulse = _make_world(date(2027, 1, 15), 20, 15)
    hook_new_1 = build_opening_hook(env, schedule, pulse)
    hook_new_2 = build_opening_hook(env, schedule, pulse)
    assert hook_new_1 == hook_new_2
    assert "bonsoir" in hook_new_1.lower()
    assert "where are you calling me from" in hook_new_1.lower()

    caller = CallerProfile(
        name="Amara",
        city="Lagos",
        french_level="intermediate",
        last_called_at=datetime(2027, 1, 14, 19, 0, tzinfo=timezone.utc),
    )
    summaries = [
        CallSummaryItem(
            date=datetime(2027, 1, 14, 19, 0, tzinfo=timezone.utc),
            summary="Talked about jazz records in Lagos.",
        )
    ]
    hook_ret = build_opening_hook(env, schedule, pulse, caller=caller, summaries=summaries)
    assert hook_ret != hook_new_1
    assert "amara" in hook_ret.lower()
    assert "lagos" in hook_ret.lower()
    assert "where are you calling me from" not in hook_ret.lower()


def test_build_opening_hook_uses_todays_events_and_hospital_override() -> None:
    # Regular weekday: references today's lighting event or stairwell
    env_reg, sched_reg, pulse_reg = _make_world(date(2027, 1, 15), 14, 10, weather=None)
    hook_reg = build_opening_hook(env_reg, sched_reg, pulse_reg)
    assert "bonjour" in hook_reg.lower()
    assert "benoît" in hook_reg.lower() or "stairwell" in hook_reg.lower()

    # Feb 6 hospital day: uses Inès hospital birth event
    env_hosp, sched_hosp, pulse_hosp = _make_world(date(2027, 2, 6), 15, 30)
    caller = CallerProfile(name="Caleb", city="Lagos", french_level="intermediate")
    hook_hosp = build_opening_hook(env_hosp, sched_hosp, pulse_hosp, caller=caller)
    assert "hospital" in hook_hosp.lower() or "inès" in hook_hosp.lower()


def test_returning_caller_with_due_outcome_uses_outcome_in_opening_hook() -> None:
    env, schedule, pulse = _make_world(date(2027, 1, 17), 20, 30)
    caller = CallerProfile(
        name="Caleb",
        city="Lagos",
        french_level="intermediate",
        last_called_at=datetime(2027, 1, 16, 19, 0, tzinfo=timezone.utc),
    )
    due_outcomes = [
        {
            "id": "out-1",
            "thread": "lighting",
            "quote": "Hold firm on the budget cap.",
            "outcome": {
                "summary": "Marie held firm on the budget cap and Benoît dropped three extra spots.",
                "detail": "Marie stood her ground and Benoît crossed half the extra spots off.",
            },
        }
    ]
    hook = build_opening_hook(env, schedule, pulse, caller=caller, due_outcomes=due_outcomes)
    assert "caleb" in hook.lower()
    assert "held firm" in hook.lower() or "benoît" in hook.lower()

    prompt = build_system_prompt(env, schedule, pulse, caller, [], [], due_outcomes=due_outcomes)
    assert hook in prompt


def test_shared_gemini_client_is_reused_across_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    chat_mod.clear_gemini_client_cache()
    created: list[str] = []

    def _fake_client(*, api_key: str) -> SimpleNamespace:
        created.append(api_key)
        return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace()))

    monkeypatch.setattr(chat_mod.genai, "Client", _fake_client)
    c1 = chat_mod.warm_gemini_client("key-alpha")
    c2 = chat_mod.warm_gemini_client("key-alpha")
    assert c1 is c2
    assert created == ["key-alpha"]

    chat_mod.build_managed_chat(
        api_key="key-alpha",
        model="gemini-3.5-flash-lite",
        system_prompt="SYS",
        tools=[],
        max_output_tokens=100,
        temperature=0.8,
    )
    assert created == ["key-alpha"]
    chat_mod.clear_gemini_client_cache()
