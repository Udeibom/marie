"""Step 21 tests: at most one unexpected event per call (roadmap phase 8.1)."""

from __future__ import annotations

from datetime import date, datetime

from app.father.events import (
    ScheduledCallEvent,
    can_deliver_call_event,
    pick_call_event,
)
from app.father.pulse import PARIS_TZ, resolve_schedule_state
from app.father.world import events_for


def test_pick_call_event_is_deterministic_for_same_call_sid() -> None:
    d = date(2027, 1, 16)  # Lucas is active (toordinal() % 4 == 1)
    today_events = events_for(d)
    schedule = resolve_schedule_state(datetime(2027, 1, 16, 20, 15, tzinfo=PARIS_TZ))

    ev1 = pick_call_event(schedule, today_events, None, "CA_SAME_SID_1")
    ev2 = pick_call_event(schedule, today_events, None, "CA_SAME_SID_1")
    assert isinstance(ev1, ScheduledCallEvent)
    assert ev1 == ev2
    assert ev1.instruction_note
    assert ev1.delay_seconds > 0


def test_lucas_text_only_picked_when_lucas_thread_is_active() -> None:
    inactive_day = date(2027, 1, 17)  # toordinal() % 4 == 2 -> Lucas inactive
    active_day = date(2027, 1, 16)  # toordinal() % 4 == 1 -> Lucas active
    schedule = resolve_schedule_state(datetime(2027, 1, 17, 20, 15, tzinfo=PARIS_TZ))

    for i in range(40):
        ev_inactive = pick_call_event(schedule, events_for(inactive_day), None, f"CA_INACT_{i}")
        if ev_inactive is not None:
            assert ev_inactive.kind != "lucas_text"

    saw_lucas = False
    for i in range(40):
        ev_active = pick_call_event(schedule, events_for(active_day), None, f"CA_ACT_{i}")
        if ev_active is not None and ev_active.kind == "lucas_text":
            saw_lucas = True
            assert "lucas" in ev_active.instruction_note.lower()
            break
    assert saw_lucas is True


def test_benoit_appears_only_during_workday_foundation_hours() -> None:
    d = date(2027, 1, 15)  # Friday, Lucas inactive
    today_events = events_for(d)
    work_sched = resolve_schedule_state(datetime(2027, 1, 15, 14, 0, tzinfo=PARIS_TZ))
    evening_sched = resolve_schedule_state(datetime(2027, 1, 15, 21, 0, tzinfo=PARIS_TZ))

    saw_benoit_work = any(
        (ev := pick_call_event(work_sched, today_events, None, f"CA_WORK_{i}")) is not None
        and ev.kind == "benoit_appears"
        for i in range(40)
    )
    saw_benoit_evening = any(
        (ev := pick_call_event(evening_sched, today_events, None, f"CA_EVE_{i}")) is not None
        and ev.kind == "benoit_appears"
        for i in range(40)
    )
    assert saw_benoit_work is True
    assert saw_benoit_evening is False


def test_delivery_guards_enforce_two_turns_final_90s_and_single_delivery() -> None:
    # Not before 2 caller turns
    assert (
        can_deliver_call_event(
            caller_turns_count=0,
            elapsed_seconds=120.0,
            max_duration_seconds=900.0,
            wrap_up_sent=False,
            already_delivered=False,
        )
        is False
    )
    assert (
        can_deliver_call_event(
            caller_turns_count=1,
            elapsed_seconds=120.0,
            max_duration_seconds=900.0,
            wrap_up_sent=False,
            already_delivered=False,
        )
        is False
    )
    # Allowed once >=2 caller turns and before final 90s
    assert (
        can_deliver_call_event(
            caller_turns_count=2,
            elapsed_seconds=120.0,
            max_duration_seconds=900.0,
            wrap_up_sent=False,
            already_delivered=False,
        )
        is True
    )
    # Blocked in the final 90 seconds (e.g. elapsed >= 810s out of 900s)
    assert (
        can_deliver_call_event(
            caller_turns_count=4,
            elapsed_seconds=815.0,
            max_duration_seconds=900.0,
            wrap_up_sent=False,
            already_delivered=False,
        )
        is False
    )
    assert (
        can_deliver_call_event(
            caller_turns_count=4,
            elapsed_seconds=200.0,
            max_duration_seconds=900.0,
            wrap_up_sent=True,
            already_delivered=False,
        )
        is False
    )
    # At most one event per call
    assert (
        can_deliver_call_event(
            caller_turns_count=4,
            elapsed_seconds=200.0,
            max_duration_seconds=900.0,
            wrap_up_sent=False,
            already_delivered=True,
        )
        is False
    )
