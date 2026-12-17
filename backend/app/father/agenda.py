"""Personal agency engine: Marie's per-call want, tension, and opinion hooks (Phase 4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from app.contracts import ScheduleState
from app.father.world import THREADS


@dataclass(frozen=True)
class Agenda:
    """What Marie wants out of this specific call and what naturally creates tension."""

    thread: str
    want: str
    tension: str
    opinion_hooks: tuple[str, ...]


def _find_event(events: Sequence[Mapping[str, Any]], thread: str) -> Mapping[str, Any] | None:
    for event in events:
        if event.get("thread") == thread:
            return event
    return None


def _relationship_rapport(relationship: Any) -> int:
    if relationship is None:
        return 0
    if isinstance(relationship, Mapping):
        raw = relationship.get("rapport", 0)
    else:
        raw = getattr(relationship, "rapport", 0)
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def choose_agenda(
    schedule: ScheduleState,
    today_events: Sequence[Mapping[str, Any]],
    relationship: Any = None,
) -> Agenda:
    """Deterministically pick one concrete want, one tension, and opinion hooks for this call."""
    lighting_ev = _find_event(today_events, "lighting")
    ines_ev = _find_event(today_events, "ines")

    ines_stage = str(ines_ev.get("stage") or "") if ines_ev is not None else ""
    ines_mode = (
        str((ines_ev.get("facts") or {}).get("presence_mode") or "")
        if ines_ev is not None
        else ""
    )

    if schedule.key == "ines_hospital_birth" or ines_mode == "hospital_birth":
        chosen_thread = "ines"
        want = (
            "Share a real, quiet moment from the hospital wait for Inès without spiraling "
            "into worry."
        )
    elif schedule.key == "ines_hospital_visit" or ines_stage in {"false_alarm", "post_birth"} and ines_mode == "hospital_visit":
        chosen_thread = "ines"
        headline = str(ines_ev["headline"]) if ines_ev is not None else "visiting Inès and Camille"
        want = f"Talk briefly about visiting Inès and newborn Camille ({headline})."
    else:
        chosen_thread = "lighting"
        lighting_headline = (
            str(lighting_ev["headline"])
            if lighting_ev is not None
            else "Benoît is pushing for expensive custom tungsten spots again."
        )
        if _relationship_rapport(relationship) >= 3:
            want = (
                f"Be candid and get an honest outside opinion on today's Benoît lighting standoff "
                f"({lighting_headline})."
            )
        else:
            want = (
                f"Vent a little and see what an outsider makes of today's Benoît lighting standoff "
                f"({lighting_headline})."
            )

    if schedule.key == "ines_hospital_birth":
        tension = (
            "You are speaking softly in a maternity hospital hallway and checking your phone, "
            "whereas the caller may expect a relaxed, unhurried French practice session."
        )
    elif schedule.key == "workday_foundation":
        tension = (
            "You are short on time on a quick break in the gallery stairwell dodging Benoît "
            "and want to vent fast, whereas the caller may want to linger and practise French."
        )
    elif schedule.key == "workday_commute":
        tension = (
            "You are short on time and slightly rushed between Metro line 3 stops, whereas "
            "the caller may want slow, careful French conversation."
        )
    elif schedule.key == "quiet_studio":
        tension = (
            "It is late and you are sleepy and soft-spoken because of thin studio walls, "
            "whereas the caller may want lively, high-energy French practice."
        )
    else:
        tension = (
            "You want a real give-and-take conversation about what happened in Paris today "
            "rather than slipping into teacher mode, whereas the caller may mainly want to practise French."
        )

    thread_def = THREADS[chosen_thread]
    hooks = tuple(thread_def.opinions) + tuple(thread_def.constraints[:1])
    return Agenda(
        thread=chosen_thread,
        want=want,
        tension=tension,
        opinion_hooks=hooks,
    )
