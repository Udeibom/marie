"""Step 16 tests: deterministic Paris world engine (roadmap phase 3.1)."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.contracts import DailyPulse, ParisEnvironment
from app.db import Database, DatabaseError
from app.father.pulse import PARIS_TZ, get_or_create_daily_pulse, resolve_schedule_state
from app.father.soul import build_system_prompt
from app.father.world import (
    BOOK_ANCHOR_DATE,
    BOOK_ANCHOR_PAGE,
    BOOK_TOTAL_PAGES,
    INES_BIRTH_DATE,
    INES_FALSE_ALARM_DATE,
    THREADS,
    book_page_for,
    book_progress_for,
    events_for,
    paris_date_for,
    presence_override,
    validate_pulse_copy,
)
from app.main import create_app
from app.holy_ghost import bridge as bridge_mod
from tests.backend.test_step2 import _FakeSupabaseClient


def _daterange(start: date, end: date) -> list[date]:
    days = (end - start).days
    return [start + timedelta(days=offset) for offset in range(days + 1)]


def _by_thread(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {event["thread"]: event for event in events}


def test_events_for_is_deterministic_and_json_serializable() -> None:
    sample_dates = [
        date(2026, 12, 14),
        date(2026, 12, 19),
        date(2027, 1, 29),
        date(2027, 2, 6),
        date(2027, 2, 8),
        date(2027, 2, 17),
    ]
    for target in sample_dates:
        first = events_for(target)
        second = events_for(target)
        assert first == second
        assert json.loads(json.dumps(first)) == first
        for event in first:
            assert {"thread", "beat_id", "headline", "detail", "stage", "facts"} <= set(event)
            assert event["headline"]
            assert event["detail"]


def test_ines_timeline_birth_beat_only_on_feb_6_and_never_before() -> None:
    all_dates = _daterange(date(2026, 12, 14), date(2027, 2, 17))
    false_alarm_dates: list[date] = []

    for d in all_dates:
        mapped = _by_thread(events_for(d))
        assert "ines" in mapped
        ines_event = mapped["ines"]
        facts = ines_event["facts"]

        if d < INES_BIRTH_DATE:
            assert facts["birth_state"] == "not_born", f"Unexpected birth state on {d}"
            assert ines_event["beat_id"] != "ines_birth_day"
            assert "gave birth" not in ines_event["headline"].lower()
            assert "born" not in ines_event["headline"].lower()

            if d <= date(2027, 1, 9) and d.weekday() == 5:
                assert "nursery" in ines_event["stage"] or "assembly" in ines_event["beat_id"]
            if d == INES_FALSE_ALARM_DATE:
                false_alarm_dates.append(d)
                assert "false_alarm" in ines_event["beat_id"]
        elif d == INES_BIRTH_DATE:
            assert facts["birth_state"] == "born_today"
            assert ines_event["beat_id"] == "ines_birth_day"
            combined = f"{ines_event['headline']} {ines_event['detail']}".lower()
            assert "labour" in combined or "labor" in combined
            assert "hospital" in combined
        else:
            assert facts["birth_state"] == "born"
            assert ines_event["beat_id"] != "ines_birth_day"

    assert false_alarm_dates == [INES_FALSE_ALARM_DATE]

    # Verify aftermath beats between Feb 7 and Feb 17 cover visit, name, sleeplessness, reaction.
    aftermath_text = " ".join(
        f"{_by_thread(events_for(d))['ines']['headline']} {_by_thread(events_for(d))['ines']['detail']}"
        for d in _daterange(date(2027, 2, 7), date(2027, 2, 17))
    ).lower()
    assert "visit" in aftermath_text
    assert "camille" in aftermath_text
    assert "sleep" in aftermath_text


def test_presence_override_consistency_on_feb_6_and_visiting_days() -> None:
    feb6_events = events_for(date(2027, 2, 6))
    feb6_presence = presence_override(feb6_events)
    assert feb6_presence is not None
    assert "hospital" in feb6_presence.location.lower()
    assert "hospital" in feb6_presence.presence_label.lower()
    assert "ines's apartment" not in feb6_presence.location.lower()

    for visit_day in (date(2027, 2, 7), date(2027, 2, 8), date(2027, 2, 9)):
        visit_presence = presence_override(events_for(visit_day))
        assert visit_presence is not None
        assert "visit" in visit_presence.presence_label.lower() or "visit" in visit_presence.location.lower()

    for normal_day in (date(2026, 12, 19), date(2027, 1, 29), date(2027, 2, 5), date(2027, 2, 10)):
        assert presence_override(events_for(normal_day)) is None


def test_book_page_arithmetic_and_reading_event() -> None:
    assert book_page_for(BOOK_ANCHOR_DATE) == BOOK_ANCHOR_PAGE
    assert book_progress_for(BOOK_ANCHOR_DATE) == f"page {BOOK_ANCHOR_PAGE} of La Vie devant soi"

    prev_page = 0
    for d in _daterange(date(2026, 12, 14), date(2027, 2, 17)):
        page = book_page_for(d)
        assert 1 <= page <= BOOK_TOTAL_PAGES
        assert page >= prev_page
        prev_page = page

        expected_offset = (d - BOOK_ANCHOR_DATE).days * 2
        assert page == min(BOOK_TOTAL_PAGES, BOOK_ANCHOR_PAGE + expected_offset)

        reading_event = _by_thread(events_for(d))["reading"]
        assert reading_event["facts"]["book_page"] == page
        assert reading_event["facts"]["book_progress"] == book_progress_for(d)

    # Bounds hold outside the primary hackathon window as well.
    assert book_page_for(date(2025, 1, 1)) == 1
    assert book_page_for(date(2028, 1, 1)) == BOOK_TOTAL_PAGES


def test_paris_date_edge_2330_utc_on_feb_5_is_feb_6_in_paris() -> None:
    utc_late_feb5 = datetime(2027, 2, 5, 23, 30, tzinfo=timezone.utc)
    paris_day = paris_date_for(utc_late_feb5)
    assert paris_day == date(2027, 2, 6)

    events = events_for(paris_day)
    assert _by_thread(events)["ines"]["beat_id"] == "ines_birth_day"
    override = presence_override(events)
    assert override is not None
    assert "hospital" in override.location.lower()

    utc_earlier_feb5 = datetime(2027, 2, 5, 22, 30, tzinfo=timezone.utc)
    paris_prev_day = paris_date_for(utc_earlier_feb5)
    assert paris_prev_day == date(2027, 2, 5)
    assert _by_thread(events_for(paris_prev_day))["ines"]["facts"]["birth_state"] == "not_born"
    assert presence_override(events_for(paris_prev_day)) is None


def test_lighting_and_lucas_threads_follow_rules() -> None:
    assert "lighting" in THREADS
    assert THREADS["lighting"].opinions
    assert "ines" in THREADS
    assert "lucas" in THREADS
    assert "reading" in THREADS

    lucas_active_days: list[date] = []
    for d in _daterange(date(2026, 12, 14), date(2027, 2, 17)):
        mapped = _by_thread(events_for(d))
        assert "lighting" in mapped
        if "lucas" in mapped:
            assert mapped["lucas"]["facts"]["active"] is True
            lucas_active_days.append(d)

    assert len(lucas_active_days) > 0
    assert len(lucas_active_days) < 25  # occasional, not every day
    assert INES_BIRTH_DATE not in lucas_active_days


@pytest.mark.asyncio
async def test_concurrent_get_or_create_daily_pulse_produces_one_row() -> None:
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="fake-key")

    class _FakeModels:
        async def generate_content(self, **_kwargs: Any) -> SimpleNamespace:
            await asyncio.sleep(0.02)
            return SimpleNamespace(
                text=json.dumps(
                    {
                        "micro_event": "Inès went into labour this morning and Marie waited at the hospital.",
                        "journal_post": "Long day in the maternity ward waiting room with terrible coffee. Baby Camille finally arrived tonight.",
                        "book_progress": "page 192 of La Vie devant soi",
                    }
                )
            )

    fake_gemini = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))
    target_date = date(2027, 2, 6)

    p1, p2 = await asyncio.gather(
        get_or_create_daily_pulse(target_date, db, settings, gemini_client=fake_gemini),
        get_or_create_daily_pulse(target_date, db, settings, gemini_client=fake_gemini),
    )
    assert len(fake_client.tables["daily_pulses"]) == 1
    assert p1.paris_date == target_date
    assert p1.micro_event == p2.micro_event
    assert p1.events == events_for(target_date)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target_date", "bad_payload"),
    [
        # Wrong book page
        (
            date(2027, 1, 15),
            {
                "micro_event": "Benoît asked for warm tungsten spots in the main room.",
                "journal_post": "Benoît is pushing the lighting budget again today at the foundation.",
                "book_progress": "page 999 of La Vie devant soi",
            },
        ),
        # Birth claimed before Feb 6
        (
            date(2027, 1, 20),
            {
                "micro_event": "Inès gave birth tonight and Marie met baby Camille at the hospital.",
                "journal_post": "What a night at the maternity hospital meeting newborn Camille.",
                "book_progress": book_progress_for(date(2027, 1, 20)),
            },
        ),
        # Unscheduled Lucas text on a quiet day
        (
            date(2027, 1, 17),  # toordinal() % 4 == 2 -> Lucas inactive
            {
                "micro_event": "Lucas texted Marie from Lyon about the exhibition.",
                "journal_post": "Got a sudden text from Lucas while sorting Benoît's lighting quotes.",
                "book_progress": book_progress_for(date(2027, 1, 17)),
            },
        ),
    ],
)
async def test_validator_rejects_contradictory_gemini_pulse_and_falls_back(
    target_date: date,
    bad_payload: dict[str, str],
) -> None:
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="fake-key")

    class _BadModels:
        async def generate_content(self, **_kwargs: Any) -> SimpleNamespace:
            return SimpleNamespace(text=json.dumps(bad_payload))

    fake_gemini = SimpleNamespace(aio=SimpleNamespace(models=_BadModels()))
    pulse = await get_or_create_daily_pulse(target_date, db, settings, gemini_client=fake_gemini)

    assert pulse.source == "fallback"
    assert pulse.events == events_for(target_date)
    assert pulse.book_progress == book_progress_for(target_date)
    assert validate_pulse_copy(
        pulse.micro_event,
        pulse.journal_post,
        pulse.book_progress,
        target_date,
        pulse.events,
    )


@pytest.mark.asyncio
async def test_legacy_pulse_and_missing_events_column_degrade_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_client = _FakeSupabaseClient()
    legacy_date = date(2026, 12, 12)
    fake_client.tables["daily_pulses"].append(
        {
            "paris_date": legacy_date.isoformat(),
            "micro_event": "Legacy micro event.",
            "journal_post": "Legacy journal entry.",
            "book_progress": "page 80 of La Vie devant soi",
            "source": "gemini",
        }
    )
    db = Database(fake_client)
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="")

    legacy = await get_or_create_daily_pulse(legacy_date, db, settings)
    assert legacy.events == []
    assert legacy.micro_event == "Legacy micro event."

    # Missing `events` column in DB during upsert falls back to legacy payload cleanly.
    orig_upsert = db.upsert
    saw_retry = False

    async def _upsert_missing_col(
        table: str,
        data: dict[str, Any] | list[dict[str, Any]],
        *,
        on_conflict: str,
        ignore_duplicates: bool = False,
    ) -> list[dict[str, Any]]:
        nonlocal saw_retry
        if isinstance(data, dict) and "events" in data:
            saw_retry = True
            raise DatabaseError("PGRST204: Could not find the 'events' column of 'daily_pulses'")
        return await orig_upsert(
            table, data, on_conflict=on_conflict, ignore_duplicates=ignore_duplicates
        )

    monkeypatch.setattr(db, "upsert", _upsert_missing_col)
    new_pulse = await get_or_create_daily_pulse(date(2026, 12, 18), db, settings)
    assert saw_retry is True
    assert new_pulse.source == "fallback"
    assert len(fake_client.tables["daily_pulses"]) == 2


def test_resolve_schedule_state_and_bridge_status_use_feb_6_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feb6_sat_afternoon = datetime(2027, 2, 6, 15, 0, tzinfo=PARIS_TZ)
    # Without override, Saturday 15:00 would be Inès's flat.
    assert resolve_schedule_state(feb6_sat_afternoon).key == "saturday_ines"

    feb6_override = presence_override(events_for(date(2027, 2, 6)))
    assert feb6_override is not None
    assert resolve_schedule_state(feb6_sat_afternoon, override=feb6_override).key == "ines_hospital_birth"

    # End-to-end /api/paris/status applies the override on Feb 6.
    bridge_mod.clear_public_rate_limits()
    fake_client = _FakeSupabaseClient()
    db = Database(fake_client)
    settings = Settings(APP_ENV="development", GEMINI_API_KEY="")

    async def _fake_env(_now: Any = None) -> ParisEnvironment:
        return ParisEnvironment(
            paris_date=date(2027, 2, 6),
            weekday="Saturday",
            local_time="15:00",
            time_of_day="afternoon",
            weather="overcast",
            temperature=6.0,
        )

    class _Feb6Datetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return feb6_sat_afternoon if tz is not None else feb6_sat_afternoon.replace(tzinfo=None)

    monkeypatch.setattr(bridge_mod, "datetime", _Feb6Datetime)
    monkeypatch.setattr(bridge_mod, "get_paris_environment", _fake_env)

    app = create_app(settings)
    app.state.db = db
    app.state.db_ready = True
    client = TestClient(app)

    status_resp = client.get("/api/paris/status")
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body["presence_emoji"] == "🏥"
    assert "hospital" in body["presence_label"].lower()

    journal_resp = client.get("/api/paris/journal")
    assert journal_resp.status_code == 200
    assert len(journal_resp.json()["entries"]) == 1


def test_soul_section_2_includes_todays_events_recent_history_and_opinions() -> None:
    d_today = date(2027, 1, 15)
    d_prev = date(2027, 1, 14)
    env = ParisEnvironment(
        paris_date=d_today,
        weekday="Friday",
        local_time="19:10",
        time_of_day="blue_hour",
        weather="light rain",
        temperature=7.5,
    )
    today_events = events_for(d_today)
    prev_events = events_for(d_prev)
    schedule = resolve_schedule_state(datetime(2027, 1, 15, 19, 10, tzinfo=PARIS_TZ))
    today_pulse = DailyPulse(
        paris_date=d_today,
        micro_event="Benoît pushed for tungsten spots again.",
        journal_post="Long day at the gallery.",
        book_progress=book_progress_for(d_today),
        source="fallback",
        events=today_events,
    )
    prev_pulse = DailyPulse(
        paris_date=d_prev,
        micro_event="Earlier gallery dispute.",
        journal_post="Earlier journal.",
        book_progress=book_progress_for(d_prev),
        source="fallback",
        events=prev_events,
    )

    prompt = build_system_prompt(
        env,
        schedule,
        today_pulse,
        None,
        [],
        [],
        recent_pulses=[prev_pulse],
    )
    sec2 = prompt[prompt.index("## 2. Right Now in Paris") : prompt.index("## 3. Who Is Calling")]
    assert "Today's events:" in sec2
    assert "What has happened lately:" in sec2
    assert d_prev.isoformat() in sec2
    assert "Your opinions on what's going on:" in sec2
    assert THREADS["lighting"].opinions[0] in sec2
