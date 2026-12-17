"""Unexpected mid-call events (at most one per call, roadmap phase 8.2)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from app.contracts import ScheduleState


@dataclass(frozen=True)
class ScheduledCallEvent:
    """Single deterministic unexpected event scheduled for one live call."""

    key: str
    kind: str
    instruction_note: str
    delay_seconds: float
    headline: str = ""


def _find_event(today_events: Sequence[Mapping[str, Any]], thread: str) -> Mapping[str, Any] | None:
    for ev in today_events:
        if ev.get("thread") == thread:
            return ev
    return None


def _build_candidates(
    schedule: ScheduleState,
    today_events: Sequence[Mapping[str, Any]],
) -> list[ScheduledCallEvent]:
    candidates: list[ScheduledCallEvent] = []

    lucas_ev = _find_event(today_events, "lucas")
    if lucas_ev is not None and bool((lucas_ev.get("facts") or {}).get("active")):
        headline = str(lucas_ev.get("headline") or "").strip()
        candidates.append(
            ScheduledCallEvent(
                key="lucas_text",
                kind="lucas_text",
                instruction_note=(
                    f"Just now your phone buzzed silently with a text from Lucas in Lyon "
                    f"({headline}). Glance at it naturally in your own words without sounding scripted, "
                    f"and keep talking with the caller."
                ),
                delay_seconds=75.0,
                headline=headline or "Lucas texted from Lyon.",
            )
        )

    if schedule.key == "workday_foundation":
        candidates.append(
            ScheduledCallEvent(
                key="benoit_appears",
                kind="benoit_appears",
                instruction_note=(
                    "Just now Benoît poked his head into the gallery stairwell holding a lighting gel "
                    "looking for you. Whisper briefly to him or duck aside for two seconds in your own "
                    "words, then return to the caller."
                ),
                delay_seconds=65.0,
                headline="Benoît poked his head into the gallery stairwell.",
            )
        )

    ines_ev = _find_event(today_events, "ines")
    if ines_ev is not None:
        birth_state = str((ines_ev.get("facts") or {}).get("birth_state") or "not_born")
        if birth_state == "born_today":
            ines_note = (
                "Just now a nurse or Inès's husband tapped/texted briefly with a quick update from "
                "the maternity room. React softly in your own words and stay present with the caller."
            )
            ines_headline = "Quick update from Inès's maternity room."
        elif birth_state == "born":
            ines_note = (
                "Just now Inès sent a sleepy photo of newborn Camille on your phone. Smile about it "
                "briefly in your own words without derailing the call."
            )
            ines_headline = "Inès sent a sleepy photo of newborn Camille."
        else:
            ines_note = (
                "Just now your phone lit up quietly with a quick message from Inès in Vincennes. "
                "Mention it casually in your own words if it fits the flow."
            )
            ines_headline = "Quick message from Inès in Vincennes."
        candidates.append(
            ScheduledCallEvent(
                key="ines_message",
                kind="ines_message",
                instruction_note=ines_note,
                delay_seconds=90.0,
                headline=ines_headline,
            )
        )

    return candidates


def pick_call_event(
    schedule: ScheduleState,
    today_events: Sequence[Mapping[str, Any]],
    relationship: Any,
    call_sid: str,
) -> ScheduledCallEvent | None:
    """Deterministically pick at most one believable mid-call event for `call_sid`."""
    _ = relationship  # reserved for future rapport-weighted selection
    candidates = _build_candidates(schedule, today_events)
    if not candidates:
        return None

    digest = hashlib.sha256((call_sid or "default").encode("utf-8")).digest()
    chosen = candidates[digest[0] % len(candidates)]
    jitter_s = float(digest[1] % 46)  # +0..45s deterministic offset
    return ScheduledCallEvent(
        key=chosen.key,
        kind=chosen.kind,
        instruction_note=chosen.instruction_note,
        delay_seconds=chosen.delay_seconds + jitter_s,
        headline=chosen.headline,
    )


def can_deliver_call_event(
    *,
    caller_turns_count: int,
    elapsed_seconds: float,
    max_duration_seconds: float,
    wrap_up_sent: bool,
    already_delivered: bool,
    final_guard_seconds: float = 90.0,
) -> bool:
    """Enforce Phase 8 guards: >=2 caller turns, not in final 90s, at most once per call."""
    if already_delivered or wrap_up_sent:
        return False
    if caller_turns_count < 2:
        return False
    cutoff = max(0.0, float(max_duration_seconds) - float(final_guard_seconds))
    if elapsed_seconds >= cutoff:
        return False
    return True
