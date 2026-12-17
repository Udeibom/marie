"""Concrete deterministic opening hooks for each call (roadmap phase 7.2)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from app.contracts import (
    CallerProfile,
    CallSummaryItem,
    DailyPulse,
    ParisEnvironment,
    ScheduleState,
)


def _paris_hour(env: ParisEnvironment) -> int:
    try:
        return int(env.local_time.split(":", 1)[0])
    except Exception:
        return 20


def _is_returning(
    caller: CallerProfile | None,
    summaries: Sequence[CallSummaryItem],
) -> bool:
    if caller is None:
        return False
    return bool(
        caller.name
        or caller.city
        or caller.life_facts
        or caller.last_called_at is not None
        or summaries
    )


def _pick_moment_detail(
    schedule: ScheduleState,
    pulse: DailyPulse,
    env: ParisEnvironment,
) -> str:
    events = list(pulse.events or [])
    for ev in events:
        if ev.get("thread") == "ines":
            mode = str((ev.get("facts") or {}).get("presence_mode") or "")
            if mode == "hospital_birth":
                return "I'm at the maternity hospital near Vincennes waiting on Inès"
            if mode == "hospital_visit":
                return "I'm visiting Inès and newborn Camille"

    if schedule.key == "workday_foundation":
        for ev in events:
            if ev.get("thread") == "lighting" and ev.get("headline"):
                return (
                    f"I just slipped into the stairwell away from Benoît "
                    f"({str(ev['headline']).strip().rstrip('.')})"
                )
        return "I just stepped into the gallery stairwell away from Benoît"

    if schedule.key == "workday_commute":
        return "I'm squeezed onto Metro line 3 heading toward Le Marais"
    if schedule.key == "workday_evening_walk":
        return "I'm walking back toward Père Lachaise through the 11e"
    if schedule.key == "saturday_ines":
        return "I'm over at Inès's place in Vincennes helping with baby furniture"
    if schedule.key == "sunday_sofa":
        if env.weather:
            return f"I'm on the sofa with tea while it's {env.weather} outside"
        return "I'm curled up on the sofa with a mug of tea"
    if schedule.key == "quiet_studio":
        return "it's quiet here in the studio near Père Lachaise"

    for ev in events:
        if ev.get("thread") == "lighting" and ev.get("headline"):
            headline = str(ev["headline"]).strip().rstrip(".")
            if headline.startswith("Marie "):
                return f"it's been a day at the gallery ({headline})"
            return headline
    if pulse.micro_event:
        return pulse.micro_event.strip().rstrip(".")
    if env.weather:
        return f"watching the {env.weather} outside my window near Père Lachaise"
    return "winding down in my studio near Père Lachaise"


def build_opening_hook(
    env: ParisEnvironment,
    schedule: ScheduleState,
    pulse: DailyPulse,
    *,
    caller: CallerProfile | None = None,
    summaries: Sequence[CallSummaryItem] = (),
    due_outcomes: Sequence[Mapping[str, Any]] = (),
) -> str:
    """Return one deterministic concrete opening hook for the prompt anchor."""
    hour = _paris_hour(env)
    greeting_word = "bonjour" if hour < 18 else "bonsoir"
    moment = _pick_moment_detail(schedule, pulse, env)

    if not _is_returning(caller, summaries):
        return (
            f'"Allô? Oui, {greeting_word}, oh, hey! You\'re calling through the Paris-World Exchange, right? '
            f'I\'m Marie—{moment}. Where are you calling me from?"'
        )

    assert caller is not None
    name_part = f" {caller.name}" if caller.name else ""

    if due_outcomes:
        first = due_outcomes[0]
        outcome = first.get("outcome") if isinstance(first.get("outcome"), Mapping) else {}
        summary = str(outcome.get("summary") or outcome.get("detail") or "").strip()
        if summary:
            return (
                f'Greet{name_part} warmly ("Allô{name_part}, {greeting_word}!"), mention right away '
                f"what happened with their advice ({summary}), and keep it brief and natural."
            )

    if caller.city and summaries:
        return (
            f'Greet{name_part} warmly ("Allô{name_part}, {greeting_word}!"), drop a light nod to '
            f"{caller.city} or your last call ({summaries[0].summary}), and weave in one concrete detail "
            f"from right now ({moment}). Never sound like a database lookup."
        )
    if caller.city:
        return (
            f'Greet{name_part} warmly ("Allô{name_part}, {greeting_word}!"), mention {caller.city} '
            f"naturally, and share one quick detail from right now ({moment}). Never sound like a database lookup."
        )
    if summaries:
        return (
            f'Greet{name_part} warmly ("Allô{name_part}, {greeting_word}!"), pick up casually from '
            f"your last call ({summaries[0].summary}), and weave in right now ({moment})."
        )
    return (
        f'Greet{name_part} warmly ("Allô{name_part}, {greeting_word}!"), and open with one concrete '
        f"detail from right now in Paris ({moment})."
    )
