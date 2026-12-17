"""Step 17 tests: personal agency and call agenda (roadmap phase 4.1)."""

from __future__ import annotations

from datetime import date, datetime

from app.contracts import ScheduleState
from app.father.agenda import Agenda, choose_agenda
from app.father.pulse import PARIS_TZ, resolve_schedule_state
from app.father.world import THREADS, events_for


def test_choose_agenda_is_deterministic_for_same_inputs() -> None:
    d = date(2027, 1, 15)
    events = events_for(d)
    schedule = resolve_schedule_state(datetime(2027, 1, 15, 20, 30, tzinfo=PARIS_TZ))

    first = choose_agenda(schedule, events, None)
    second = choose_agenda(schedule, events, None)

    assert isinstance(first, Agenda)
    assert first == second
    assert first.want
    assert first.tension
    assert first.opinion_hooks


def test_choose_agenda_centers_on_lighting_dispute_and_conflicts_with_tutor_goal() -> None:
    d = date(2027, 1, 16)
    events = events_for(d)
    schedule = resolve_schedule_state(datetime(2027, 1, 16, 21, 0, tzinfo=PARIS_TZ))

    agenda = choose_agenda(schedule, events, None)
    assert agenda.thread == "lighting"
    assert "benoît" in agenda.want.lower() or "lighting" in agenda.want.lower()
    assert any(word in agenda.tension.lower() for word in ("practis", "lesson", "tutor", "french"))
    assert any(hook in agenda.opinion_hooks for hook in THREADS["lighting"].opinions)


def test_choose_agenda_respects_work_and_commute_time_constraints() -> None:
    d = date(2027, 1, 15)
    events = events_for(d)

    work_sched = resolve_schedule_state(datetime(2027, 1, 15, 14, 0, tzinfo=PARIS_TZ))
    commute_sched = resolve_schedule_state(datetime(2027, 1, 15, 8, 30, tzinfo=PARIS_TZ))
    quiet_sched = resolve_schedule_state(datetime(2027, 1, 15, 2, 0, tzinfo=PARIS_TZ))

    work_agenda = choose_agenda(work_sched, events, None)
    commute_agenda = choose_agenda(commute_sched, events, None)
    quiet_agenda = choose_agenda(quiet_sched, events, None)

    assert any(word in work_agenda.tension.lower() for word in ("short on time", "stairwell", "quick", "brief"))
    assert any(word in commute_agenda.tension.lower() for word in ("short on time", "metro", "rushed", "stop"))
    assert any(word in quiet_agenda.tension.lower() for word in ("soft", "late", "sleepy", "quiet"))


def test_choose_agenda_switches_focus_for_hospital_birth_day() -> None:
    feb6 = date(2027, 2, 6)
    events = events_for(feb6)
    hosp_sched = ScheduleState(
        key="ines_hospital_birth",
        location="Maternity hospital near Vincennes",
        mood="anxious, wired, overjoyed",
        pacing_hint="Speaking softly from the maternity hospital hallway.",
        presence_label="At the hospital for Inès",
        presence_emoji="🏥",
    )

    agenda = choose_agenda(hosp_sched, events, None)
    assert agenda.thread == "ines"
    assert "inès" in agenda.want.lower() or "hospital" in agenda.want.lower()
    assert "hospital" in agenda.tension.lower() or "hushed" in agenda.tension.lower()
