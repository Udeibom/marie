"""Step 5 tests: Father living world (Paris clock, DST, weather, schedule, daily pulse)."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.config import Settings
from app.db import Database
from app.father import pulse as pulse_mod
from app.father.pulse import (
    FALLBACK_PULSES,
    PARIS_TZ,
    classify_time_of_day,
    clear_weather_cache,
    get_or_create_daily_pulse,
    get_paris_environment,
    map_wmo_code,
    resolve_schedule_state,
    run_daily_maintenance_once,
)
from tests.backend.test_step2 import _FakeSupabaseClient


@pytest.fixture(autouse=True)
def _clean_weather_cache() -> None:
    clear_weather_cache()


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [
        (5, 59, "night"),
        (6, 0, "morning"),
        (11, 59, "morning"),
        (12, 0, "afternoon"),
        (16, 59, "afternoon"),
        (17, 0, "blue_hour"),
        (19, 59, "blue_hour"),
        (20, 0, "night"),
    ],
)
def test_time_of_day_boundaries(hour: int, minute: int, expected: str) -> None:
    dt = datetime(2026, 6, 15, hour, minute, tzinfo=PARIS_TZ)
    assert classify_time_of_day(dt) == expected


def test_time_of_day_across_dst_transitions() -> None:
    # Spring forward: 2026-03-29 01:00 UTC -> 03:00 CEST (02:00 skipped)
    spring_utc = datetime(2026, 3, 29, 10, 30, tzinfo=timezone.utc)
    assert spring_utc.astimezone(PARIS_TZ).hour == 12
    assert classify_time_of_day(spring_utc) == "afternoon"

    # Fall back: 2026-10-25 16:30 UTC -> 17:30 CET
    fall_utc = datetime(2026, 10, 25, 16, 30, tzinfo=timezone.utc)
    assert fall_utc.astimezone(PARIS_TZ).hour == 17
    assert classify_time_of_day(fall_utc) == "blue_hour"


@pytest.mark.parametrize(
    ("dt", "expected_key"),
    [
        (datetime(2026, 12, 7, 8, 30, tzinfo=PARIS_TZ), "workday_commute"),  # Mon 08:30
        (datetime(2026, 12, 8, 14, 0, tzinfo=PARIS_TZ), "workday_foundation"),  # Tue 14:00
        (datetime(2026, 12, 9, 18, 45, tzinfo=PARIS_TZ), "workday_evening_walk"),  # Wed 18:45
        (datetime(2026, 12, 10, 21, 15, tzinfo=PARIS_TZ), "home_evening"),  # Thu 21:15
        (datetime(2026, 12, 12, 15, 0, tzinfo=PARIS_TZ), "saturday_ines"),  # Sat 15:00
        (datetime(2026, 12, 12, 10, 0, tzinfo=PARIS_TZ), "home_evening"),  # Sat 10:00
        (datetime(2026, 12, 13, 19, 30, tzinfo=PARIS_TZ), "sunday_sofa"),  # Sun 19:30
        (datetime(2026, 12, 11, 2, 15, tzinfo=PARIS_TZ), "quiet_studio"),  # Fri 02:15
    ],
)
def test_resolve_schedule_state_all_rows(dt: datetime, expected_key: str) -> None:
    state = resolve_schedule_state(dt)
    assert state.key == expected_key
    assert state.location
    assert state.mood
    assert state.pacing_hint
    assert state.presence_label
    assert state.presence_emoji


@pytest.mark.asyncio
async def test_weather_mapping_cache_and_failure_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert map_wmo_code(51) == "light drizzle"
    assert map_wmo_code(0) == "clear sky"
    assert map_wmo_code(None) is None

    calls = 0

    class _FakeHttpClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeHttpClient":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, params: dict[str, Any] | None = None) -> SimpleNamespace:
            nonlocal calls
            calls += 1
            return SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: {
                    "current": {
                        "temperature_2m": 11.4,
                        "weather_code": 51,
                        "is_day": 1,
                    }
                },
            )

    monkeypatch.setattr(pulse_mod.httpx, "AsyncClient", _FakeHttpClient)
    env1 = await get_paris_environment(datetime(2026, 12, 10, 14, 0, tzinfo=ZoneInfo("Europe/Paris")))
    env2 = await get_paris_environment(datetime(2026, 12, 10, 14, 5, tzinfo=ZoneInfo("Europe/Paris")))
    assert calls == 1  # cached for 30 minutes
    assert env1.weather == "light drizzle"
    assert env1.temperature == 11.4
    assert env2.weather == "light drizzle"

    clear_weather_cache()

    class _FailingHttpClient(_FakeHttpClient):
        async def get(self, url: str, params: dict[str, Any] | None = None) -> Any:
            raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(pulse_mod.httpx, "AsyncClient", _FailingHttpClient)
    env_fail = await get_paris_environment(datetime(2026, 12, 10, 14, 10, tzinfo=PARIS_TZ))
    assert env_fail.weather is None
    assert env_fail.temperature is None
    assert env_fail.local_time == "14:10"


@pytest.mark.asyncio
async def test_daily_pulse_reuse_parallel_dedupe_and_fallback() -> None:
    assert len(FALLBACK_PULSES) >= 14

    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="fake-key")

    gen_calls = 0

    class _FakeModels:
        async def generate_content(self, **kwargs: Any) -> SimpleNamespace:
            nonlocal gen_calls
            gen_calls += 1
            await asyncio.sleep(0.02)
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "micro_event": "Benoît finally sent the frame measurements without changing them.",
                        "journal_post": "Benoît actually stuck to one set of measurements today. Celebrating quietly with tea near the window.",
                        "book_progress": "page 118 of La Vie devant soi",
                    }
                )
            )

    fake_gemini = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))
    target_date = date(2026, 12, 10)

    # Parallel creation produces only one row in DB
    p1, p2 = await asyncio.gather(
        get_or_create_daily_pulse(target_date, db, settings, gemini_client=fake_gemini),
        get_or_create_daily_pulse(target_date, db, settings, gemini_client=fake_gemini),
    )
    assert len(fake_client.tables["daily_pulses"]) == 1
    assert p1.micro_event == p2.micro_event
    assert p1.source == "gemini"

    # Subsequent call reuses DB without invoking Gemini again
    calls_before = gen_calls
    p3 = await get_or_create_daily_pulse(target_date, db, settings, gemini_client=fake_gemini)
    assert gen_calls == calls_before
    assert p3.micro_event == p1.micro_event

    # Gemini failure falls back deterministically and persists fallback row
    class _BrokenModels:
        async def generate_content(self, **kwargs: Any) -> Any:
            raise RuntimeError("Gemini outage")

    broken_gemini = SimpleNamespace(aio=SimpleNamespace(models=_BrokenModels()))
    fallback_date = date(2026, 12, 11)
    pf = await get_or_create_daily_pulse(fallback_date, db, settings, gemini_client=broken_gemini)
    assert pf.source == "fallback"
    assert len(fake_client.tables["daily_pulses"]) == 2
    reused_fb = await get_or_create_daily_pulse(fallback_date, db, settings, gemini_client=broken_gemini)
    assert reused_fb.micro_event == pf.micro_event


@pytest.mark.asyncio
async def test_daily_maintenance_cleans_old_browser_events() -> None:
    fake_client = _FakeSupabaseClient()
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    fresh_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    fake_client.tables["browser_events"].extend(
        [
            {"id": 1, "session_id": "s1", "type": "call_started", "payload": {}, "created_at": old_ts},
            {"id": 2, "session_id": "s1", "type": "call_ended", "payload": {}, "created_at": fresh_ts},
        ]
    )
    db = Database(fake_client)
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="")

    await run_daily_maintenance_once(
        db,
        settings,
        now=datetime(2026, 12, 10, 0, 5, tzinfo=PARIS_TZ),
    )
    assert [row["id"] for row in fake_client.tables["browser_events"]] == [2]
    assert len(fake_client.tables["daily_pulses"]) == 1
