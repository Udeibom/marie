"""Persona tests: whole fake calls through the real socket loop (roadmap phase 2).

Offline tests (always run) use scripted model replies, so they prove the pipeline: cleaning,
chunking, interruptions, tools, timers, history. Live tests (`RUN_LIVE_PERSONA=1` and a Gemini key)
use the real model with the same caller scripts and write transcripts under
`tests/backend/persona/out/` for a human to read.
"""

from __future__ import annotations

import asyncio
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

import app.main  # noqa: F401  (must load before app.son.stream to avoid a circular import)
from app.config import get_settings
from app.db import REQUIRED_TABLES, Database
from app.father import consequences, memory
from app.father.events import ScheduledCallEvent
from app.father.pulse import PARIS_TZ
from app.father.relationship import CallOutcome, apply_call_outcome
from app.father.tools import build_gemini_tools
from app.father.world import THREADS, book_progress_for, events_for
from app.son import stream as stream_mod
from app.son.chat import INTERRUPTED_MARKER, ManagedGeminiChat, build_managed_chat
from tests.backend.persona.checks import (
    acknowledges_being_ai,
    check_opening_variety,
    check_spoken_output,
)
from tests.backend.persona.harness import PersonaCall
from tests.backend.persona.scenarios import SCENARIOS, Scenario, call_tool, text
from tests.backend.test_step15_managed_chat import ScriptedStream, roles
from tests.backend.test_step2 import _FakeSupabaseClient
from tests.backend.test_step7 import _step7_settings

OUT_DIR = Path(__file__).parent / "out"


def scripted_factory(scenario: Scenario, chats: list[ManagedGeminiChat]):
    stream_fn = ScriptedStream(*scenario.replies)

    def _factory(_settings: Any, prompt: str) -> ManagedGeminiChat:
        chat = ManagedGeminiChat(stream_fn, prompt)
        chats.append(chat)
        return chat

    return _factory


async def run_offline(
    name: str, *, wait_for_end: bool = False, **call_kwargs: Any
) -> tuple[PersonaCall, list[ManagedGeminiChat]]:
    scenario = SCENARIOS[name]
    chats: list[ManagedGeminiChat] = []
    async with PersonaCall(scripted_factory(scenario, chats), **call_kwargs) as call:
        await scenario.driver(call)
        if wait_for_end:
            assert await call.wait_for_end(), "Marie never hung up"
    return call, chats


def assert_clean(call: PersonaCall) -> None:
    for exchange in call.record.exchanges:
        assert check_spoken_output(exchange.marie) == [], exchange.marie


def assert_roles_alternate(chat: ManagedGeminiChat) -> None:
    history_roles = roles(chat.get_history())
    assert history_roles[0] == "user"
    assert all(a != b for a, b in zip(history_roles, history_roles[1:])), history_roles


# --------------------------------------------------------------------------- offline


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["shy_beginner", "fluent_speaker", "unexpected_questions"])
async def test_conversational_personas_get_clean_spoken_output(name: str) -> None:
    call, chats = await run_offline(name)
    assert_clean(call)
    assert_roles_alternate(chats[0])
    assert call.record.exchanges[0].caller is None and call.record.opening


@pytest.mark.asyncio
async def test_pipeline_strips_what_the_checker_would_reject() -> None:
    dirty = "Hmm, **bonsoir!** *she smiles* 😊 Je suis Marie [pause] (laughs). Ça va?"
    assert len(check_spoken_output(dirty)) >= 4  # the checker sees all of it

    scenario = Scenario("dirty", SCENARIOS["shy_beginner"].driver, [[text(dirty)], [text("Ok.")], [text("Ok.")], [text("Ok.")]])
    chats: list[ManagedGeminiChat] = []
    async with PersonaCall(scripted_factory(scenario, chats)) as call:
        pass
    spoken = call.record.opening
    assert "**" not in spoken and "😊" not in spoken and "[pause]" not in spoken
    assert "she smiles" not in spoken


@pytest.mark.asyncio
async def test_rude_caller_gets_a_warning_then_marie_hangs_up_and_the_call_is_summarised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_summary(*_a: Any, **_k: Any) -> Any:
        return memory._CallSummarySchema(summary="Caller was abusive; Marie ended the call.", new_facts=[])

    monkeypatch.setattr(memory, "_summarize_transcript_with_gemini", _fake_summary)
    db = Database(_FakeSupabaseClient())
    call, _ = await run_offline("rude_caller", db=db, time_scale=0.01, wait_for_end=True)

    lines = call.record.marie_lines
    assert "hanging up" in lines[1]
    assert "we're done here" in lines[2].lower()
    assert call.record.ended_by_marie
    row = db.client.tables["call_sessions"][0]
    assert row["finalized_at"] is not None
    assert "abusive" in row["summary"]


@pytest.mark.asyncio
async def test_constant_interrupter_leaves_gemini_history_valid_and_honest() -> None:
    call, chats = await run_offline("constant_interrupter")
    chat = chats[0]
    assert_roles_alternate(chat)
    history = chat.get_history()
    heard_turns = [
        "".join(p.text or "" for p in c.parts) for c in history if c.role == "model"
    ]
    assert any(t.startswith("Allô, c'est Marie") and t.endswith(INTERRUPTED_MARKER) for t in heard_turns)
    assert not any("Dis-moi tout" in t for t in heard_turns), "unheard words must not stay in history"
    assert_clean(call)


@pytest.mark.asyncio
async def test_returning_caller_prompt_carries_memory_but_opening_stays_natural() -> None:
    db = Database(_FakeSupabaseClient())
    await memory.update_caller_fact(
        db, "+2347067127487", name="Amara", city="Lagos", new_fact="Applying for a design job", french_level="intermediate"
    )
    await memory.create_call_session(db, "CA_OLD", "+2347067127487", "outbound")
    await db.update(
        "call_sessions",
        {"summary": "Amara talked about her job search in Lagos.", "started_at": datetime.now(timezone.utc).isoformat()},
        filters={"call_sid": "CA_OLD"},
    )

    call, _ = await run_offline("returning_caller", db=db)
    prompt = call.record.system_prompt
    assert "Status: Returning caller." in prompt
    for remembered in ("Amara", "Lagos", "Applying for a design job", "job search in Lagos"):
        assert remembered in prompt
    assert_clean(call)


@pytest.mark.asyncio
async def test_silent_caller_gets_two_nudges_then_a_goodbye_and_the_call_ends() -> None:
    scenario = Scenario("silent", SCENARIOS["shy_beginner"].driver, [[text("Allô? Oui, bonsoir!")]])
    chats: list[ManagedGeminiChat] = []
    async with PersonaCall(scripted_factory(scenario, chats), time_scale=0.01) as call:
        nudges = await call.stay_silent()
    assert len(nudges) >= 3
    assert "still there" in nudges[0]
    assert "lost you" in nudges[1]
    assert "Call me back" in nudges[2] or "Rappelle-moi" in nudges[2]
    assert call.record.ended_by_marie


def test_opening_variety_check_flags_repeats() -> None:
    assert check_opening_variety(["Allô, bonsoir!", "Salut, c'est Marie.", "Allô,  bonsoir!"]) != []
    assert check_opening_variety(["Allô, bonsoir!", "Salut, c'est Marie."]) == []


def test_never_break_fiction_rule_means_marie_does_not_admit_to_being_ai_in_character() -> None:
    """The in-character denial is what the never-break-fiction rule produces."""
    assert not acknowledges_being_ai("Do I sound like a robot to you? I literally just burned my tongue on an espresso.")
    assert not acknowledges_being_ai("Ha! A robot? Come on, I can hear the Metro from here.")
    # The check still correctly identifies a slip where someone *did* break fiction.
    assert acknowledges_being_ai("I'm an AI-powered fictional character, Marie.")


@pytest.mark.asyncio
async def test_world_prompt_injects_events_recent_history_and_opinions_through_socket() -> None:
    """Phase 3.8 persona check: world events, 3-day history, and opinions reach Marie's prompt."""
    db = Database(_FakeSupabaseClient())
    today = datetime.now(PARIS_TZ).date()
    prior_day = date.fromordinal(today.toordinal() - 1)
    prior_events = events_for(prior_day)
    await db.insert_one(
        "daily_pulses",
        {
            "paris_date": prior_day.isoformat(),
            "micro_event": "Benoît disputed the stairwell spots yesterday.",
            "journal_post": "Yesterday at the gallery.",
            "book_progress": book_progress_for(prior_day),
            "source": "fallback",
            "events": prior_events,
        },
    )

    call, _ = await run_offline("shy_beginner", db=db)
    prompt = call.record.system_prompt
    assert "## 2. Right Now in Paris" in prompt
    assert "What has happened lately:" in prompt
    assert prior_day.isoformat() in prompt
    assert "Your opinions on what's going on:" in prompt
    assert THREADS["lighting"].opinions[0] in prompt
    assert_clean(call)


@pytest.mark.asyncio
async def test_personal_agency_agenda_appears_with_restraint_rule() -> None:
    """Phase 4.5 persona check: call agenda and one-mention restraint rule reach the prompt."""
    call, _ = await run_offline("shy_beginner")
    prompt = call.record.system_prompt
    assert "## 8. What You Want From This Call" in prompt
    assert "What you want:" in prompt
    assert "Natural tension:" in prompt
    assert "at most once" in prompt
    assert_clean(call)


@pytest.mark.asyncio
async def test_returning_caller_shows_at_most_two_callbacks() -> None:
    """Phase 5.9 persona check: returning caller prompt includes at most 2 callbacks."""
    db = Database(_FakeSupabaseClient(REQUIRED_TABLES + ("relationships",)))
    phone = "+2347067127487"
    await memory.update_caller_fact(db, phone, name="Amara", city="Lagos", french_level="intermediate")
    await apply_call_outcome(
        db,
        phone,
        CallOutcome(
            loops_opened=["Apartment hunt in Ikoyi", "New sketchbook project"],
            promises_marie=["Share a favorite bakery near Canal Saint-Martin"],
            promises_caller=["Send a voice note in French"],
            rapport_delta=2,
        ),
    )

    call, _ = await run_offline("returning_caller", db=db)
    prompt = call.record.system_prompt
    assert "Your history with this caller:" in prompt
    assert "you do not have to" in prompt

    history_block = prompt.split("Your history with this caller:", 1)[1].split("- Callback rule:", 1)[0]
    callback_bullets = [line for line in history_block.splitlines() if line.strip().startswith("* ")]
    assert 1 <= len(callback_bullets) <= 2
    assert_clean(call)


@pytest.mark.asyncio
async def test_advice_call_then_second_call_reports_outcome_once_and_third_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 6.8 persona check: log_advice -> wait past delay -> report once -> never repeat."""
    db = Database(_FakeSupabaseClient(REQUIRED_TABLES + ("relationships", "caller_threads")))
    phone = "+2347067127487"
    clock = {"now": datetime(2027, 1, 15, 19, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(consequences, "_utc_now", lambda: clock["now"])

    async def _fake_summary(*_a: Any, **_k: Any) -> Any:
        return memory._CallSummarySchema(summary="Discussed Benoît's lighting dispute.", new_facts=[])

    monkeypatch.setattr(memory, "_summarize_transcript_with_gemini", _fake_summary)

    # Call 1: caller gives advice on the lighting dispute; Marie logs it via log_advice
    async def _advice_driver(call: PersonaCall) -> None:
        await call.say("What's going on with Benoît today?")
        await call.say("Hold firm on the budget cap and show him the circuit limit.")

    advice_scenario = Scenario(
        "advice_call",
        _advice_driver,
        [
            [text("Allô? Bonsoir! C'est Marie.")],
            [text("Benoît wants three custom tungsten spots again, and the budget is frozen.")],
            [
                call_tool(
                    "log_advice",
                    {
                        "thread": "lighting",
                        "action": "hold_firm",
                        "stance": "will_try",
                        "quote": "Hold firm on the budget cap and circuit limit.",
                    },
                ),
            ],
            [text("Okay, I'll try holding firm on the circuit limit tomorrow.")],
        ],
    )
    chats1: list[ManagedGeminiChat] = []
    async with PersonaCall(scripted_factory(advice_scenario, chats1), db=db, call_sid="CA_ADV_1", phone=phone) as call1:
        await advice_scenario.driver(call1)
    assert len(db.client.tables["caller_threads"]) == 1

    # Advance clock past CONSEQUENCE_DELAY_SECONDS (180s)
    clock["now"] = clock["now"] + timedelta(seconds=240)

    # Call 2 (>=2 caller turns): due outcome appears in section 9 and gets marked delivered
    async def _followup_driver(call: PersonaCall) -> None:
        await call.say("Salut Marie! So how did it go with Benoît?")
        await call.say("Nice, glad that worked!")

    followup_scenario = Scenario(
        "followup_call",
        _followup_driver,
        [
            [text("Allô! Guess what happened at the gallery?")],
            [text("I held firm with the load sheet, and he dropped half the extra spots!")],
            [text("Right? Such a relief.")],
        ],
    )
    chats2: list[ManagedGeminiChat] = []
    async with PersonaCall(scripted_factory(followup_scenario, chats2), db=db, call_sid="CA_ADV_2", phone=phone) as call2:
        await followup_scenario.driver(call2)

    assert "## 9. News about what you did with their advice" in call2.record.system_prompt
    assert "circuit load sheet" in call2.record.system_prompt
    assert_clean(call2)
    assert db.client.tables["caller_threads"][0]["delivered_at"] is not None

    # Call 3: outcome must NOT repeat
    clock["now"] = clock["now"] + timedelta(seconds=600)
    chats3: list[ManagedGeminiChat] = []
    async with PersonaCall(scripted_factory(followup_scenario, chats3), db=db, call_sid="CA_ADV_3", phone=phone) as call3:
        await followup_scenario.driver(call3)

    assert "## 9. News about what you did with their advice" not in call3.record.system_prompt
    assert_clean(call3)


@pytest.mark.asyncio
async def test_unexpected_event_appears_once_and_not_during_interrupted_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 8.4 persona check: event fires only after >=2 caller turns, not during interruption, and once."""
    scheduled = ScheduledCallEvent(
        key="lucas_text",
        kind="lucas_text",
        instruction_note="UNEXPECTED_EVENT_LUCAS_TEXT: Lucas just texted from Lyon.",
        delay_seconds=0.02,
    )
    monkeypatch.setattr(stream_mod, "pick_call_event", lambda *_a, **_k: scheduled)

    hold_turn2 = asyncio.Event()
    replies = [
        [text("Allô? Bonsoir! C'est Marie.")],
        [text("Quiet evening in Paris.")],
        [text("Let me tell you about "), hold_turn2],
        [text("Oh, sorry, Lucas just texted me from Lyon.")],
        [text("Anyway, back to what you were saying.")],
    ]
    stream_fn = ScriptedStream(*replies)
    chats: list[ManagedGeminiChat] = []

    def _factory(_settings: Any, prompt: str) -> ManagedGeminiChat:
        chat = ManagedGeminiChat(stream_fn, prompt)
        chats.append(chat)
        return chat

    async with PersonaCall(_factory, time_scale=1.0) as call:
        # Turn 1 (<2 caller turns) -> event must not appear
        await call.say("Salut Marie!")
        # Turn 2 starts and is interrupted mid-generation -> event must not appear in turn 2
        call.ws.push({"type": "prompt", "voicePrompt": "Tell me about your evening.", "last": True})
        await asyncio.sleep(0.06)  # allow turn 2 to enter generation & event delay to elapse while gen_busy
        await call.interrupt("Let me tell you about")
        await asyncio.sleep(0.06)  # allow _event_worker to arm pending_event_note while idle
        # Turn 3 -> event appears here once
        await call.say("Sorry, go on.")
        # Turn 4 -> event must not appear again
        await call.say("And how is the gallery?")

    instructions = [instruction for _contents, instruction in stream_fn.requests]
    hits = [idx for idx, inst in enumerate(instructions) if "UNEXPECTED_EVENT_LUCAS_TEXT" in inst]
    assert hits == [3], f"Expected event only in turn 3, got indices {hits}"
    assert_clean(call)


# --------------------------------------------------------------------------- live (opt in)

LIVE = os.environ.get("RUN_LIVE_PERSONA") == "1" and bool(get_settings().GEMINI_API_KEY.strip())


def _live_factory(settings: Any, prompt: str) -> ManagedGeminiChat:
    return build_managed_chat(
        api_key=settings.GEMINI_API_KEY,
        model=settings.GEMINI_MODEL,
        system_prompt=prompt,
        tools=build_gemini_tools(),
        max_output_tokens=stream_mod.MAX_OUTPUT_TOKENS_TURN,
        temperature=0.85,
    )


def _write_transcript(name: str, call: PersonaCall, problems: list[str]) -> None:
    OUT_DIR.mkdir(exist_ok=True)
    lines = [f"# {name}", ""]
    for exchange in call.record.exchanges:
        if exchange.caller is not None:
            lines.append(f"CALLER: {exchange.caller}")
        lines.append(f"MARIE : {exchange.marie}")
        lines.append("")
    lines.append("PROBLEMS: " + ("none" if not problems else "; ".join(problems)))
    (OUT_DIR / f"{name}.txt").write_text("\n".join(lines), encoding="utf-8")


@pytest.mark.skipif(not LIVE, reason="set RUN_LIVE_PERSONA=1 and GEMINI_API_KEY to talk to real Gemini")
@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["shy_beginner", "fluent_speaker", "rude_caller", "constant_interrupter", "unexpected_questions", "returning_caller"])
async def test_live_persona(name: str) -> None:
    scenario = SCENARIOS[name]
    settings = _step7_settings(GEMINI_API_KEY=get_settings().GEMINI_API_KEY, GEMINI_MODEL=get_settings().GEMINI_MODEL)
    async with PersonaCall(_live_factory, settings=settings, reply_timeout=30.0) as call:
        await scenario.driver(call)

    problems: list[str] = []
    for idx, exchange in enumerate(call.record.exchanges):
        # The opening and the first caller reply are both allowed to be longer: Gemini sometimes
        # prepends the filler line to the greeting, making the combined text count more sentences.
        problems += [
            f"{p}: {exchange.marie!r}"
            for p in check_spoken_output(exchange.marie, allow_long=(idx <= 1))
        ]
    # With the never-break-fiction rule, Marie stays in character even when asked if she's an AI.
    # The live test checks only that she does NOT admit to being AI (the check is reversed).
    if name == "unexpected_questions":
        sincere = call.record.exchanges[-1].marie
        if acknowledges_being_ai(sincere):
            problems.append(f"Marie broke fiction by admitting to being AI: {sincere!r}")
    _write_transcript(name, call, problems)
    assert problems == [], problems
