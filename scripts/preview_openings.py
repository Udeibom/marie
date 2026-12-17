"""Preview ~20 opening hooks across Paris times of day, dates, and caller states (step 7.3)."""

from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.contracts import CallerProfile, CallSummaryItem, DailyPulse, ParisEnvironment  # noqa: E402
from app.father.opening import build_opening_hook  # noqa: E402
from app.father.pulse import PARIS_TZ, resolve_schedule_state  # noqa: E402
from app.father.world import book_progress_for, events_for, presence_override  # noqa: E402


def _make_sample(
    label: str,
    paris_dt: datetime,
    *,
    weather: str | None = "light drizzle",
    caller: CallerProfile | None = None,
    summaries: list[CallSummaryItem] = [],
    due_outcomes: list[dict] = [],
) -> str:
    d = paris_dt.date()
    events = events_for(d)
    schedule = resolve_schedule_state(paris_dt, override=presence_override(events))
    hour = paris_dt.hour
    tod = "morning" if hour < 12 else ("afternoon" if hour < 17 else ("blue_hour" if hour < 20 else "night"))
    env = ParisEnvironment(
        paris_date=d,
        weekday=paris_dt.strftime("%A"),
        local_time=paris_dt.strftime("%H:%M"),
        time_of_day=tod,
        weather=weather,
        temperature=9.0 if weather else None,
    )
    pulse = DailyPulse(
        paris_date=d,
        micro_event=str(events[0]["headline"]),
        journal_post="Daily slice.",
        book_progress=book_progress_for(d),
        source="fallback",
        events=events,
    )
    hook = build_opening_hook(
        env,
        schedule,
        pulse,
        caller=caller,
        summaries=summaries,
        due_outcomes=due_outcomes,
    )
    return f"[{label}] ({schedule.key} @ {env.local_time}, {d.isoformat()}):\n  {hook}"


def main() -> int:
    ret_named = CallerProfile(name="Amara", city="Lagos", french_level="intermediate")
    ret_anon = CallerProfile(french_level="beginner", last_called_at=datetime(2027, 1, 10, tzinfo=timezone.utc))
    summary = [CallSummaryItem(date=datetime(2027, 1, 14, tzinfo=timezone.utc), summary="Practised café ordering and talked about Lagos rain.")]
    due = [
        {
            "id": "due-1",
            "thread": "lighting",
            "quote": "Hold firm on the budget cap.",
            "outcome": {
                "summary": "Marie held firm on the budget cap and Benoît dropped three extra spots."
            },
        }
    ]

    cases = [
        ("New / Mon commute", datetime(2027, 1, 11, 8, 45, tzinfo=PARIS_TZ), "overcast", None, [], []),
        ("New / Mon stairwell", datetime(2027, 1, 11, 14, 15, tzinfo=PARIS_TZ), "clear sky", None, [], []),
        ("New / Tue walk home", datetime(2027, 1, 12, 18, 30, tzinfo=PARIS_TZ), "light rain", None, [], []),
        ("New / Wed studio", datetime(2027, 1, 13, 21, 0, tzinfo=PARIS_TZ), "clear sky", None, [], []),
        ("New / Thu late night", datetime(2027, 1, 14, 1, 20, tzinfo=PARIS_TZ), None, None, [], []),
        ("New / Sat Inès flat", datetime(2027, 1, 2, 15, 0, tzinfo=PARIS_TZ), "partly cloudy", None, [], []),
        ("New / Sun sofa", datetime(2027, 1, 17, 19, 30, tzinfo=PARIS_TZ), "light drizzle", None, [], []),
        ("New / Feb 6 hospital", datetime(2027, 2, 6, 16, 0, tzinfo=PARIS_TZ), "overcast", None, [], []),
        ("New / Feb 7 visiting", datetime(2027, 2, 7, 15, 0, tzinfo=PARIS_TZ), "clear sky", None, [], []),
        ("Ret city / commute", datetime(2027, 1, 18, 8, 50, tzinfo=PARIS_TZ), "light rain", ret_named, [], []),
        ("Ret city+sum / stairwell", datetime(2027, 1, 19, 11, 10, tzinfo=PARIS_TZ), "overcast", ret_named, summary, []),
        ("Ret city+sum / walk", datetime(2027, 1, 20, 18, 45, tzinfo=PARIS_TZ), "clear sky", ret_named, summary, []),
        ("Ret city+sum / evening", datetime(2027, 1, 21, 20, 45, tzinfo=PARIS_TZ), "light drizzle", ret_named, summary, []),
        ("Ret unnamed / studio", datetime(2027, 1, 22, 22, 15, tzinfo=PARIS_TZ), None, ret_anon, summary, []),
        ("Ret unnamed / no sum", datetime(2027, 1, 23, 10, 30, tzinfo=PARIS_TZ), "clear sky", ret_anon, [], []),
        ("Ret / Sun sofa", datetime(2027, 1, 24, 20, 0, tzinfo=PARIS_TZ), "light rain", ret_named, summary, []),
        ("Ret / false alarm day", datetime(2027, 1, 29, 19, 15, tzinfo=PARIS_TZ), "overcast", ret_named, summary, []),
        ("Ret / Feb 6 hospital", datetime(2027, 2, 6, 18, 10, tzinfo=PARIS_TZ), "overcast", ret_named, summary, []),
        ("Ret / due outcome day", datetime(2027, 1, 25, 20, 30, tzinfo=PARIS_TZ), "clear sky", ret_named, summary, due),
        ("Ret / due outcome work", datetime(2027, 1, 26, 14, 0, tzinfo=PARIS_TZ), None, ret_named, summary, due),
    ]

    for label, dt, weather, caller, sums, due_list in cases:
        print(_make_sample(label, dt, weather=weather, caller=caller, summaries=sums, due_outcomes=due_list))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
