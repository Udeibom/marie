"""The Father's living world: Paris clock, Open-Meteo weather, schedule, and daily pulse."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.contracts import DailyPulse, ParisEnvironment, ScheduleState, TimeOfDay
from app.db import Database, DatabaseError
from app.father.world import (
    book_progress_for,
    build_fallback_pulse_copy,
    events_for,
    validate_pulse_copy,
)

logger = logging.getLogger("app.father.pulse")

PARIS_TZ = ZoneInfo("Europe/Paris")
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
PARIS_LAT = 48.8566
PARIS_LON = 2.3522
WEATHER_CACHE_TTL_SECONDS = 1800.0
WEATHER_TIMEOUT_SECONDS = 1.5

WMO_WEATHER_MAP: dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "light rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "slight snow",
    73: "moderate snow",
    75: "heavy snow",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}

FALLBACK_PULSES: tuple[dict[str, str], ...] = (
    {
        "micro_event": "Benoît asked for custom brass framing on three prints, which set the gallery budget spreadsheet on fire before lunch.",
        "journal_post": "Spent half the morning negotiating lighting invoices with Benoît while hiding behind a lukewarm espresso. At least the courtyard plane trees finally look alive again.",
        "book_progress": "page 84 of La Vie devant soi",
    },
    {
        "micro_event": "Metro line 3 stalled between République and Parmentier for twelve minutes, so Marie walked the last stretch past the bakeries.",
        "journal_post": "Line 3 decided to test everyone's patience again today, so I gave up and walked from République. Picking up a warm ficelle on the way made me almost forgive the RATP.",
        "book_progress": "page 91 of La Vie devant soi",
    },
    {
        "micro_event": "Inès texted three photos of tiny yellow socks she bought in Vincennes and asked whether the crib screws looked upside down.",
        "journal_post": "Inès is already nesting at full speed and sent me cryptic crib instructions at noon. I promised her I would bring my terrible screwdriver energy this weekend.",
        "book_progress": "page 97 of La Vie devant soi",
    },
    {
        "micro_event": "Marie tried a second batch of blanquette de veau for dinner; the sauce thickened nicely until the carrots went slightly too soft.",
        "journal_post": "Second attempt at blanquette tonight—better than last week, even if Lucas would probably raise an eyebrow at the carrots. Listening to Clara Luciani while the kitchen cools down.",
        "book_progress": "page 104 of La Vie devant soi",
    },
    {
        "micro_event": "A crate of archival exhibition labels arrived with every French accent printed as a question mark.",
        "journal_post": "Our print shop somehow replaced every acute accent in the wall text with question marks. Benoît thought it looked avant-garde; I just want my vowels back.",
        "book_progress": "page 110 of La Vie devant soi",
    },
    {
        "micro_event": "Marie's downstairs neighbor started practicing cello scales just as she opened the studio windows to air out the kitchen.",
        "journal_post": "My neighbor is tackling the same three cello bars tonight while I lean out over Rue des Pyrénées. It makes the evening feel like an old film I didn't buy a ticket for.",
        "book_progress": "page 116 of La Vie devant soi",
    },
    {
        "micro_event": "Found an old film stub from Belleville inside her winter coat pocket while hunting for her mint vape.",
        "journal_post": "Reached into my coat for my mint vape and pulled out a faded ticket stub from last autumn instead. Funny how coats keep small archives we forget about.",
        "book_progress": "page 122 of La Vie devant soi",
    },
    {
        "micro_event": "Spent twenty minutes rearranging two gallery plinths because Benoît insisted the afternoon shadow hit the left wall crookedly.",
        "journal_post": "Moved two heavy plinths three centimeters to the left because Benoît was chasing a shadow on the plaster. My back disagrees with his artistic vision.",
        "book_progress": "page 128 of La Vie devant soi",
    },
    {
        "micro_event": "Stopped by the corner florist near Père Lachaise for eucalyptus branches after skipping a second coffee.",
        "journal_post": "Bought a small bunch of eucalyptus on the walk home so the studio smells like something other than damp wool. Decided to treat myself to an early quiet night.",
        "book_progress": "page 135 of La Vie devant soi",
    },
    {
        "micro_event": "The foundation's courtyard fountain sputtered back on for the afternoon and immediately soaked a stack of flyers.",
        "journal_post": "Someone tested the courtyard pipes today and baptized fifty exhibition flyers in ten seconds flat. At least the sun dried half of them on the bench.",
        "book_progress": "page 141 of La Vie devant soi",
    },
    {
        "micro_event": "Talked on the phone with her mother Claire for twenty minutes about books Claire keeps mailing from the 11e.",
        "journal_post": "Maman called to ask if I finished the Romain Gary novel yet, which mostly meant she already bought another paperback for me. I have zero shelf space left.",
        "book_progress": "page 148 of La Vie devant soi",
    },
    {
        "micro_event": "Picked up fresh thyme and mushrooms from the market stall because the fridge held only mustard and two eggs.",
        "journal_post": "Actually cooked something green tonight instead of staring sadly at a jar of Dijon. Feu! Chatterton on the speaker makes chopping mushrooms feel dramatic.",
        "book_progress": "page 154 of La Vie devant soi",
    },
    {
        "micro_event": "Benoît actually approved a lighting mockup on the first look, leaving the whole foundation team suspicious.",
        "journal_post": "Benoît looked at the revised lighting test and just nodded once without asking for extra spots. Everyone at the desk looked around waiting for the catch.",
        "book_progress": "page 161 of La Vie devant soi",
    },
    {
        "micro_event": "Took the stairs up to the studio slowly with two heavy bags of groceries and a small lemon tart.",
        "journal_post": "Sunday quiet is settling over the courtyard while my lemon tart sits dangerously close to the kettle. Good night for long stories and no alarms tomorrow morning.",
        "book_progress": "page 168 of La Vie devant soi",
    },
)

_weather_cache: tuple[float, str | None, float | None] | None = None


def clear_weather_cache() -> None:
    """Clear the in-memory 30-minute Open-Meteo weather cache."""
    global _weather_cache
    _weather_cache = None


def map_wmo_code(code: int | None) -> str | None:
    """Map an Open-Meteo WMO weather code to plain English text."""
    if code is None:
        return None
    return WMO_WEATHER_MAP.get(code, "cloudy")


def classify_time_of_day(paris_dt: datetime) -> TimeOfDay:
    """Bucket Europe/Paris local hour into morning, afternoon, blue_hour, or night."""
    local_dt = paris_dt.astimezone(PARIS_TZ) if paris_dt.tzinfo else paris_dt.replace(tzinfo=PARIS_TZ)
    hour = local_dt.hour
    if 6 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 20:
        return "blue_hour"
    return "night"


async def _fetch_open_meteo_weather() -> tuple[str | None, float | None]:
    global _weather_cache
    now_mono = time.monotonic()
    if _weather_cache is not None:
        cached_at, cached_weather, cached_temp = _weather_cache
        if now_mono - cached_at < WEATHER_CACHE_TTL_SECONDS:
            return cached_weather, cached_temp

    params = {
        "latitude": PARIS_LAT,
        "longitude": PARIS_LON,
        "current": "temperature_2m,weather_code,is_day",
    }
    try:
        async with httpx.AsyncClient(timeout=WEATHER_TIMEOUT_SECONDS) as client:
            resp = await client.get(OPEN_METEO_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
        current = data.get("current") or {}
        raw_temp = current.get("temperature_2m")
        raw_code = current.get("weather_code")
        temp = float(raw_temp) if raw_temp is not None else None
        weather_text = map_wmo_code(int(raw_code)) if raw_code is not None else None
        _weather_cache = (now_mono, weather_text, temp)
        return weather_text, temp
    except Exception as exc:
        logger.warning("Open-Meteo weather fetch failed, continuing without weather: %s", exc)
        _weather_cache = (now_mono - WEATHER_CACHE_TTL_SECONDS + 300.0, None, None)
        return None, None


async def get_paris_environment(
    now: datetime | None = None,
    *,
    force_refresh: bool = False,
) -> ParisEnvironment:
    """Return live Paris date, weekday, HH:MM clock, time_of_day, and cached weather."""
    if force_refresh:
        clear_weather_cache()

    base_dt = now if now is not None else datetime.now(PARIS_TZ)
    paris_dt = (
        base_dt.astimezone(PARIS_TZ)
        if base_dt.tzinfo is not None
        else base_dt.replace(tzinfo=PARIS_TZ)
    )
    weather, temperature = await _fetch_open_meteo_weather()

    return ParisEnvironment(
        paris_date=paris_dt.date(),
        weekday=paris_dt.strftime("%A"),
        local_time=paris_dt.strftime("%H:%M"),
        time_of_day=classify_time_of_day(paris_dt),
        weather=weather,
        temperature=temperature,
    )


def resolve_schedule_state(
    paris_dt: datetime,
    *,
    override: ScheduleState | None = None,
) -> ScheduleState:
    """Resolve Marie's current location, mood, pacing hint, and presence from Paris time."""
    if override is not None:
        return override
    local_dt = (
        paris_dt.astimezone(PARIS_TZ)
        if paris_dt.tzinfo is not None
        else paris_dt.replace(tzinfo=PARIS_TZ)
    )
    weekday = local_dt.weekday()  # 0=Mon .. 6=Sun
    minute_of_day = local_dt.hour * 60 + local_dt.minute

    if weekday < 5:
        if 480 <= minute_of_day < 570:  # 08:00-09:30
            return ScheduleState(
                key="workday_commute",
                location="Metro line 3",
                mood="brisk, grumbling",
                pacing_hint="Keep turns brisk and slightly rushed, commuting on Metro line 3.",
                presence_label="On Metro line 3, heading to Le Marais",
                presence_emoji="🚇",
            )
        if 570 <= minute_of_day < 1080:  # 09:30-18:00
            return ScheduleState(
                key="workday_foundation",
                location="Art foundation in Le Marais (stairwell or courtyard)",
                mood="hushed, short answers, dodging Benoît",
                pacing_hint="Keep answers hushed and slightly brief; stepped into the stairwell away from Benoît.",
                presence_label="On a quick break, in the gallery stairwell",
                presence_emoji="🎨",
            )
        if 1080 <= minute_of_day < 1200:  # 18:00-20:00
            return ScheduleState(
                key="workday_evening_walk",
                location="Walking home from Le Marais toward 20e",
                mood="venting, relaxed",
                pacing_hint="Relaxed and chatty while walking home and picking up dinner.",
                presence_label="Walking home through the 11e",
                presence_emoji="🌆",
            )
        if 1200 <= minute_of_day < 1410:  # 20:00-23:30
            return ScheduleState(
                key="home_evening",
                location="Sunlit studio near Père Lachaise (20e)",
                mood="at home, cooking, music, reading",
                pacing_hint="Warm, unhurried, cooking or reading with music on.",
                presence_label="At home near Père Lachaise",
                presence_emoji="🪴",
            )
    else:
        if weekday == 5 and 780 <= minute_of_day < 1080:  # Sat 13:00-18:00
            return ScheduleState(
                key="saturday_ines",
                location="Inès's apartment in Vincennes",
                mood="helpful, cheerful, a little noisy",
                pacing_hint="Warm and playful, helping Inès assemble baby furniture in Vincennes.",
                presence_label="At Inès's in Vincennes, helping with baby furniture",
                presence_emoji="🧸",
            )
        if weekday == 6 and 1080 <= minute_of_day < 1410:  # Sun 18:00-23:30
            return ScheduleState(
                key="sunday_sofa",
                location="On the sofa in her 20e studio",
                mood="reflective, eager to talk",
                pacing_hint="Reflective Sunday evening mood with tea or wine, eager for conversation.",
                presence_label="On the sofa with tea, Sunday evening",
                presence_emoji="🍵",
            )
        if 480 <= minute_of_day < 1410:  # Sat/Sun other waking hours (08:00-23:30)
            return ScheduleState(
                key="home_evening",
                location="Sunlit studio near Père Lachaise (20e)",
                mood="at home, cooking, music, reading",
                pacing_hint="Warm, unhurried, cooking or reading with music on.",
                presence_label="At home near Père Lachaise",
                presence_emoji="🪴",
            )

    return ScheduleState(
        key="quiet_studio",
        location="Quiet studio near Père Lachaise (20e)",
        mood="soft-spoken, sleepy or unable to sleep",
        pacing_hint="Speak softly because of thin studio walls; late night or early morning calm.",
        presence_label="Quiet studio, speaking softly",
        presence_emoji="🌙",
    )


class _PulseGenerationSchema(BaseModel):
    micro_event: str = Field(min_length=10, max_length=400)
    journal_post: str = Field(min_length=15, max_length=600)
    book_progress: str = Field(min_length=3, max_length=120)


def _select_fallback_pulse(
    paris_date: date,
    *,
    events: list[dict[str, Any]] | None = None,
) -> DailyPulse:
    resolved_events = list(events) if events is not None else events_for(paris_date)
    micro_event, journal_post, book_progress = build_fallback_pulse_copy(
        paris_date, resolved_events
    )
    return DailyPulse(
        paris_date=paris_date,
        micro_event=micro_event,
        journal_post=journal_post,
        book_progress=book_progress,
        source="fallback",
        events=resolved_events,
    )


def _row_to_daily_pulse(row: dict[str, Any]) -> DailyPulse:
    return DailyPulse.model_validate(row)


def _is_missing_events_column_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return "events" in message and (
        "pgrst204" in message
        or "column" in message
        or "schema cache" in message
        or "does not exist" in message
    )


async def get_recent_daily_pulses(
    paris_date: date,
    db: Database | None,
    *,
    limit: int = 3,
) -> list[DailyPulse]:
    """Load the most recent prior daily pulses (newest first) for prompt context."""
    if db is None:
        return []
    rows = await db.select(
        "daily_pulses",
        operators=(("paris_date", "lt", paris_date.isoformat()),),
        order_by="paris_date",
        desc=True,
        limit=limit,
    )
    return [_row_to_daily_pulse(row) for row in rows]


async def _generate_pulse_with_gemini(
    paris_date: date,
    recent_pulses: list[dict[str, Any]],
    settings: Settings,
    *,
    events: list[dict[str, Any]],
    gemini_client: Any = None,
) -> DailyPulse:
    api_key = settings.GEMINI_API_KEY.strip()
    if not api_key and gemini_client is None:
        raise RuntimeError("GEMINI_API_KEY is not configured")

    history_lines = [
        f"- {row['paris_date']}: {row['micro_event']} (book: {row.get('book_progress') or 'La Vie devant soi'})"
        for row in recent_pulses
    ]
    history_block = "\n".join(history_lines) if history_lines else "- None yet; start gently."
    weekday = paris_date.strftime("%A")
    expected_progress = book_progress_for(paris_date)
    events_json = json.dumps(events, ensure_ascii=False)

    prompt = (
        f"Generate today's fictional daily slice for Marie Moreau in Paris.\n"
        f"Date: {paris_date.isoformat()} ({weekday}).\n"
        "Character facts: 28, coordinator at a Le Marais contemporary art foundation, "
        "working on an exhibition with demanding photographer Benoît, best friend Inès in "
        "Vincennes, ex Lucas in Lyon (Marie still practices his blanquette de veau), "
        "reading Romain Gary's 'La Vie devant soi', lives near Père Lachaise.\n"
        f"Authoritative today events (JSON source of truth):\n{events_json}\n"
        f"Authoritative book_progress: {expected_progress}\n"
        f"Previous pulses (newest first):\n{history_block}\n\n"
        "Strict rules:\n"
        "1. Fictional personal everyday moments ONLY. No real people, no real news, no named real incidents.\n"
        "2. Word ONLY the events present in today's authoritative events JSON. Do NOT invent new events, false alarms, births, or texts that are not in the JSON.\n"
        "3. Respect the exact birth_state in the `ines` event (`not_born` means the baby is NOT born yet).\n"
        "4. micro_event: 1-2 sentences in third person summarizing today's events.\n"
        "5. journal_post: 2 sentences in first person, casual warm voice.\n"
        f"6. book_progress: MUST be '{expected_progress}'.\n"
        "Return JSON matching the schema."
    )

    client = gemini_client or genai.Client(api_key=api_key)
    response = await client.aio.models.generate_content(
        model=settings.GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=_PulseGenerationSchema,
            temperature=0.7,
            max_output_tokens=300,
        ),
    )
    raw_text = (getattr(response, "text", None) or "").strip()
    parsed = _PulseGenerationSchema.model_validate(json.loads(raw_text))
    micro_event = parsed.micro_event.strip()
    journal_post = parsed.journal_post.strip()
    book_progress = parsed.book_progress.strip()

    if not validate_pulse_copy(micro_event, journal_post, book_progress, paris_date, events):
        raise ValueError("Generated pulse failed deterministic world validation")

    return DailyPulse(
        paris_date=paris_date,
        micro_event=micro_event,
        journal_post=journal_post,
        book_progress=book_progress,
        source="gemini",
        events=list(events),
    )


async def get_or_create_daily_pulse(
    paris_date: date,
    db: Database | None,
    settings: Settings | None = None,
    *,
    gemini_client: Any = None,
) -> DailyPulse:
    """Read `daily_pulses` for `paris_date`, or generate/fallback and persist idempotently."""
    resolved = settings or get_settings()
    date_iso = paris_date.isoformat()

    if db is not None:
        existing = await db.select_one("daily_pulses", filters={"paris_date": date_iso})
        if existing is not None:
            return _row_to_daily_pulse(existing)

        recent = await db.select(
            "daily_pulses",
            operators=(("paris_date", "lt", date_iso),),
            order_by="paris_date",
            desc=True,
            limit=3,
        )
    else:
        recent = []

    today_events = events_for(paris_date)
    try:
        candidate = await _generate_pulse_with_gemini(
            paris_date,
            recent,
            resolved,
            events=today_events,
            gemini_client=gemini_client,
        )
    except Exception as exc:
        logger.warning("Gemini daily pulse generation failed/rejected, using fallback: %s", exc)
        candidate = _select_fallback_pulse(paris_date, events=today_events)

    if db is None:
        return candidate

    row_payload: dict[str, Any] = {
        "paris_date": date_iso,
        "micro_event": candidate.micro_event,
        "journal_post": candidate.journal_post,
        "book_progress": candidate.book_progress,
        "source": candidate.source,
        "events": candidate.events,
    }
    try:
        await db.upsert(
            "daily_pulses",
            row_payload,
            on_conflict="paris_date",
            ignore_duplicates=True,
        )
    except DatabaseError as exc:
        if not _is_missing_events_column_error(exc):
            raise
        logger.warning("daily_pulses.events column missing; saving legacy row without events")
        legacy_payload = {k: v for k, v in row_payload.items() if k != "events"}
        await db.upsert(
            "daily_pulses",
            legacy_payload,
            on_conflict="paris_date",
            ignore_duplicates=True,
        )
    persisted = await db.select_one("daily_pulses", filters={"paris_date": date_iso})
    if persisted is not None:
        return _row_to_daily_pulse(persisted)
    return candidate


async def run_daily_maintenance_once(
    db: Database,
    settings: Settings,
    *,
    now: datetime | None = None,
) -> None:
    """Pre-generate today's/tomorrow's pulse, ping DB for keep-alive, and prune old events."""
    await db.ping()

    paris_now = (
        now.astimezone(PARIS_TZ)
        if now is not None and now.tzinfo is not None
        else (now.replace(tzinfo=PARIS_TZ) if now is not None else datetime.now(PARIS_TZ))
    )
    today_paris = paris_now.date()
    await get_or_create_daily_pulse(today_paris, db, settings)

    # Pre-generate tomorrow's pulse shortly after Paris midnight/late evening
    if paris_now.hour == 0:
        await get_or_create_daily_pulse(today_paris, db, settings)
    else:
        await get_or_create_daily_pulse(today_paris + timedelta(days=1), db, settings)

    cutoff_iso = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    await db.delete("browser_events", operators=(("created_at", "lt", cutoff_iso),))


async def maintenance_loop(db: Database, settings: Settings) -> None:
    """Background loop for Supabase keep-alive, daily pulse pre-gen, and event cleanup."""
    last_run_date: date | None = None
    while True:
        try:
            paris_now = datetime.now(PARIS_TZ)
            if last_run_date != paris_now.date():
                await run_daily_maintenance_once(db, settings, now=paris_now)
                last_run_date = paris_now.date()
            else:
                await db.ping()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Daily maintenance cycle failed: %s", exc)

        # Wake every 6 hours (keeps Supabase active and runs soon after Paris midnight)
        await asyncio.sleep(6 * 3600)
