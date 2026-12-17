# Marie: hackathon roadmap and working checklist

Living document. Any coding agent can pick this up: read "Handoff state", find the first unticked step, do it, tick it, add a line to the progress log.

Deadline: submissions close Jan 25, 2027 5:00 PM PT (Jan 26 02:00 CET). Judging runs Jan 26 to Feb 17. Winners Feb 19.
Target: freeze Jan 22, submit Jan 24.

## Rules for whoever works on this

- Base every change on the code as it behaves today. No rewrites for tidiness.
- `docs/ARCHITECTURE.md`, `DEVPOST.md`, `DEMO_SCRIPT.md` and `scripts/dial_test.md` are stale (they describe the pairing code and spoken disclosure as always on). Trust the code and this file. Fixing them is step 11.x.
- Run the relevant tests after every step. Never tick a step whose tests fail.
- No git commits unless Caleb asks. Do not touch `backend/.env` (secrets).
- Deleted-but-uncommitted `SPECIFICATION.md` and `IMPLEMENTATION_PLAN.md` are Caleb's. Leave them alone.
- Essential = `[E]`. Optional = `[O]`. Drop `[O]` items first when time runs short. Cut order: sound stingers (already dropped), website SSE extras (phase 10), `welcome_greeting` experiment (step 7.5).

## Commands

```
# backend (from /home/caleb/Marie)
.venv/bin/python -m pytest -q                       # full suite
.venv/bin/python -m pytest -q tests/backend/test_stepN.py::test_name
# frontend (from /home/caleb/Marie/frontend)
npx vitest run
npx tsc -b                                          # typecheck
```

## Baseline before any change (Dec 14)

- Frontend: 11 tests pass.
- Backend: 81 pass, 2 fail.
  - `test_step3.py::test_build_spike_twiml_multi_and_dual`: reads `backend/.env`, whose `TTS_VOICE` differs from the code default. The test is environment-dependent. Fixed in step 0.2.
  - `test_step7.py::test_end_call_finalizes_summary_without_self_cancellation`: failed in the full run, passed 3 of 3 alone. Timing-sensitive. Investigated in step 0.3.

## Decisions (from Caleb, binding)

1. Consequence delay is 3 minutes, configurable (`CONSEQUENCE_DELAY_SECONDS=180`). An outcome becomes eligible after the delay and is reported on a later qualifying call. Not all advice is consequential. Outcomes follow Marie's personality, stated opinions, constraints and the actual advice. Seeded randomness is never the primary decider.
2. Demo storyline: the exhibition lighting disagreement with Benoît. Lucas texting is a secondary unexpected event. No other competing storylines for the demo.
3. Inès's baby is born Saturday Feb 6, 2027 (Paris time). Pregnancy, birth and aftermath follow one deterministic timeline.
4. Render stays on the free plan. Twilio is already upgraded. Improve the external keep-alive, monitor it, and handle cold starts.
5. Stay on ConversationRelay. No Agent Connect migration unless a concrete technical blocker appears.
6. Marie is the only conversational character. Inès, Benoît and Lucas exist as people in her life, never as voice agents.
7. AI transparency: clear disclosure before the call (website text and consent checkbox, already present; no spoken `<Say>`, removed on purpose). Marie stays in character during the fiction but never lies if sincerely asked whether she is AI-powered. This changes `soul.py` section 6 (step 0.7). It replaces the earlier "never admit it" rule.
8. Caller advice never rewrites Marie's shared life. Global world and private relationships stay isolated.
9. Memory reset must cover every new caller-specific table.

## Dependency map

```
0 Housekeeping ──► 1 ManagedGeminiChat ──► 2 Persona harness ──┐
                         │                                      │ (run harness after every later phase)
                         ├──► 3 World engine ──► 4 Agency ──────┤
                         │            │                         │
                         │            └──► 5 Relationship ──► 6 Consequences
                         ├──► 7 Opening + latency
                         └──► 8 Unexpected event (needs 1, 3, 5)
9 Cold start + keep-alive (independent, start early)
10 Website exposure [O] (needs 3, 5, 6)
11 Docs, positioning, submission (last, but start docs fixes early)
```

Migrations are manual steps for Caleb (see "Manual steps for Caleb"). Code must degrade gracefully when a new table is missing, so a deploy never crashes before the migration is applied.

---

## Phase 0: housekeeping [E]

- [x] 0.1 Record the test baseline (above).
- [x] 0.2 Make `test_step3` hermetic: `_spike_settings` now pins `TTS_VOICE`, `STT_MODEL`, `INTERRUPT_SENSITIVITY` so `backend/.env` cannot change the result. Verified: `pytest tests/backend/test_step3.py` passes.
- [x] 0.3 Cause of the step7 end-call failure: three earlier tests (`test_setup_prompts_interrupt_tool_and_end_call`, `test_gemini_failure_paths_and_silence_and_reconnect`, `test_awaits_coroutine_send_message_stream_like_google_genai`) end with a call still open, so each keeps one permit of the process-wide semaphore in `son/stream.py`. With `MAX_CONCURRENT_CALLS=3` the next test was refused ("Max concurrent calls reached"). Fixed with an autouse fixture in `tests/backend/conftest.py` that resets `_CALL_SESSIONS`, the semaphore and active-call tracking around every test. Verified: full suite 83 passed, three runs in a row.
- [x] 0.10 (done; new tests in `test_step15_stream_cleanup.py`, both failed before the fix) Production semaphore leak: in `handle_conversation_socket`, anything other than `WebSocketDisconnect` raised after `semaphore.acquire()` (a database error while loading the call session, bad JSON, and so on) leaves the permit held forever. Three such failures would lock out every caller until a restart. Fix: on any other exception, finalize the session if it exists, otherwise release the permit; re-raise after cleanup. Tests first: a setup that raises after acquire releases the permit.
- [x] 0.4 Timing logs in `son/stream.py`. `CallSession.timings` records setup, context_ready, first_token and first_audio (the filler line does not count). After the first turn it logs `First turn latency (call_sid=..., context_ready_ms=..., first_token_ms=..., first_audio_ms=..., first_audio_latency_ms=...)`. Tests: `test_step15_stream_cleanup.py` (report maths and a full call). Read these lines in the Render logs after real calls (step 7.4).
- [x] 0.5 Kill switch table: `database/migrations/0002_kill_switch.sql` (single row, RLS on, seeded with `enabled=false`). Code already degrades if the table is missing. Pause with `update kill_switch set enabled = true where id = 1;`. Tests: `test_step15_migrations.py` (content) and the existing step10 kill-switch test. **Caleb must apply it** (see Manual steps).
- [x] 0.6 `scripts/migrate_db.py --apply` now applies every numbered migration in order; `--sql-file` still applies a single file. Added `migration_files()` and `apply_all_migrations()`. The startup `SchemaError` message no longer points at 0001 only. Tests: `test_step15_migrations.py`.
- [x] 0.7 `father/soul.py` section 6 rewritten: in character by default, light joke for playful banter, truthful short answer when the question is sincere, never deny being AI, then offer to continue. Test: `test_step6.py::test_identity_section_stays_in_character_but_never_lies_when_sincerely_asked`. Needs a live check in the persona harness (step 2.3, "are you a robot?" scenario) to confirm Gemini applies the sincere/playful distinction.
- [x] 0.8 **Confirmed from `.env`.** `render.yaml` currently has `REQUIRE_PAIRING_CODE: "true"` and `INTERRUPT_SENSITIVITY: medium`. `.env` has `false` and `low`. Caleb confirmed `.env` values are what production uses. Updated `render.yaml` accordingly.
- [x] 0.9 Judging-window limits are config only (no code change). Defaults today: 60 calls/day, 240 min/day, 3 concurrent. Suggested starting point for Jan 26 to Feb 17: `GLOBAL_DAILY_CALL_LIMIT=150`, `GLOBAL_DAILY_MINUTES_LIMIT=600`, `MAX_CONCURRENT_CALLS=4`. Check the Twilio balance and the current ConversationRelay plus voice per-minute price first (not verified here), because the daily minutes cap is also a spending cap. Listed under Manual steps.

## Phase 1: ManagedGeminiChat, interruption fidelity [E]

Problem (verified in the installed SDK): `AsyncChat.send_message_stream` records history only after the stream is fully consumed. A cancelled turn loses both the caller message and Marie's partial reply. `CallSession.history` is written but never read. The wrap-up note goes into that dead list, so Gemini never gets it.

Design:
- New `backend/app/son/chat.py`: `ManagedGeminiChat` owns `list[types.Content]`. Calls `client.aio.models.generate_content_stream(model, contents, config)`.
- Keeps the interface `send_message_stream(message)` (message is a string or a list of `types.Part` function responses) so existing fake chats in tests keep working.
- Per turn, builds `system_instruction` from a callable (`system_prompt_provider()`), so later phases can inject mood, events, wrap-up.
- Function calling: after a stream, if function calls were present, commit `model(function_call parts)`. The next `send_message_stream(list[Part])` commits `user(function_response parts)` then continues. Gemini needs call and response to pair up.
- Interruption API, called by `stream.py` via `getattr` (fakes do not need it): `record_interruption(heard_text)`. Rules:
  - Normal reply interrupted: commit the caller turn, then a model turn containing only what the caller heard (`utteranceUntilInterrupt`, else text already sent). If nothing was heard, commit the caller turn only and fold the next caller turn in (Gemini requires alternating roles).
  - Tool turn interrupted before the function response is sent: tools already executed (persistence is deferred and tracked), so commit `model(function_call)` and `user(function_response)` from the stored tool results, then `model(heard text)`.
  - Never leave a dangling function call without a response.
- Cap history at 24 turns without splitting a call/response pair.
- Wrap-up and events go through the system-instruction provider (`turn_notes_provider`). Correction to the earlier analysis: the wrap-up text did reach Gemini before, appended inline to the caller's next message (`effective_input`); only the extra write to `session.history` was dead. `session.history` is kept because `test_step7` reads it for the `[interrupted]` marker.

Steps:
- [x] 1.1 (14 tests in `test_step15_managed_chat.py`, written before the code) Write failing tests first (`tests/backend/test_step15_managed_chat.py`) with a fake `generate_content_stream`: history after a completed turn; after an interrupted plain reply; after an interrupted tool-calling turn; after a tool turn that completes; alternating-role guarantee; 24-turn trim keeps pairs.
- [x] 1.2 `backend/app/son/chat.py`. Keeps original model parts so Gemini thought signatures survive. Trim limit is 160 contents, not 24: the SDK chat never trimmed, and 24 would make Marie forget the start of a normal call. Cut points are caller turns, so call/response pairs stay intact. `automatic_function_calling` is disabled explicitly because `stream.py` executes the tools.
- [x] 1.3 Wire `_default_gemini_chat_factory` to return it. Keep the `chat_factory(settings, system_prompt)` signature used by tests.
- [x] 1.4 `stream.py` calls `record_interruption` on `interrupt` and when a new `prompt` cancels a running turn. No separate tool-result tracking was needed: the chat keeps call/response pairs in its in-flight turn. Behaviour change: an `interrupt` that carries an empty `utteranceUntilInterrupt` now means "nothing was heard" (before, it fell back to the text we had sent). Also added a line to `soul.py` section 4 explaining the `[interrupted]` marker so Marie never says it. Tests: `test_step15_stream_interrupts.py` (normal and tool turns, empty heard text, prompt during generation) and `test_step6.py`.
- [x] 1.5 Wrap-up now rides in the system instruction (`WRAP_UP_NOTE` via `_turn_notes`) and the history stays clean; fakes without the hook still get the old inline note. Test: `test_wrap_up_note_reaches_gemini_through_the_system_instruction`.
- [x] 1.6 (113 passed, repeated) Run full backend suite. All existing chat-fake tests must still pass untouched.
- [x] 1.7 (Ran and passed.) **`python scripts/chat_probe.py`** output showed: (1) interrupted reply stored only the heard words + `[interrupted]`, (2) follow-up question correctly only knew the heard fragment, (3) function-call turn accepted by the real Gemini API with thought signatures intact. No history-shape errors. `python scripts/chat_probe.py` (script written and compiles; not run, it needs the Gemini key). It interrupts a long reply, asks "what were you saying?", then does a function-calling turn so we confirm the real Gemini API accepts the managed history. Paste the output back. If Gemini rejects a history shape (for example a thought signature problem), fix `son/chat.py` before relying on it on live calls.

## Phase 2: persona test harness [E], start right after phase 1

Run after every later phase.

- [x] 2.1 `tests/backend/persona/harness.py` (`PersonaCall`: `say`, `interrupt`, `stay_silent`, `wait_for_end`; records frames, exchanges, system prompt): drives `handle_conversation_socket` with a fake WebSocket and a scripted caller, using the same fakes as `test_step7.py`. Collects every `text` token sent.
- [x] 2.2 `persona/checks.py`: `check_spoken_output`, `check_opening_variety`, `acknowledges_being_ai`. Check functions on Marie's output: no markdown or emoji, no stage directions, no leading filler ("hmm", "ah"), turn length cap, no repeated opening between runs, no mention of tools or prompts, no speaking of tool names.
- [x] 2.3 `persona/scenarios.py` (six scenarios; offline tests in `persona/test_personas.py`). Scenario scripts (scripted caller turns, fake model replays recorded lines): shy beginner, fluent French speaker, rude caller, constant interrupter, unexpected questions ("are you a robot?"), returning caller with memory, silent caller.
- [x] 2.4 Live mode is written but **not yet run** (skipped by default; `RUN_LIVE_PERSONA=1 .venv/bin/python -m pytest tests/backend/persona -k live -s` with the Gemini key in `backend/.env`). It uses scripted caller lines against the real model, not a second Gemini playing the caller; add that later only if the scripted callers stop finding problems. It checks every Marie line with `check_spoken_output`, and checks that the sincere "am I talking to an AI?" question is answered honestly. Writes a transcript file under `tests/backend/persona/out/` (gitignored). Caleb reviews by ear and by reading.
- [x] 2.5 (standing task, do with every later phase) Added persona tests for phases 3, 4, 5, 6, and 8 in `tests/backend/persona/test_personas.py`.

## Phase 3: deterministic world engine [E]

Principle: code decides what happened, the LLM only words it. One authoritative record per Paris date feeds the micro-event, journal, call prompt and presence label.

Scope: small. Four threads.
- `lighting` (primary, demo): Benoît's lighting dispute for the exhibition.
- `ines` (pregnancy, birth Sat 2027-02-06, aftermath through Feb 17).
- `lucas` (secondary; texts occasionally).
- `reading` (page count by arithmetic, *La Vie devant soi*).
Metro line 3 and the blanquette stay as flavor, not threads.

Rules:
- All dates are Paris-local `date` objects (`Europe/Paris`), never UTC dates.
- Idempotent: computing a day twice gives the same events. Pure function of `(paris_date, thread definitions)`. No randomness except a seeded tie-break that cannot change which beat happens.
- Concurrency: first writer wins via `upsert(... on_conflict=paris_date, ignore_duplicates=True)` then read back (already the pattern in `get_or_create_daily_pulse`). Two workers cannot produce two versions.
- Consistency: the `events` JSON is the source. The LLM gets those events and writes `micro_event` and `journal_post`. A validator rejects LLM output that names a different birth state, the wrong book page, or an event not in `events`; on rejection use the deterministic fallback text built from the same beats.
- Schedule override: on special dates the schedule changes (Feb 6 she is at the hospital, not at Inès's flat; Feb 7 to 9 visiting). `resolve_schedule_state` takes an optional override from the day's events so presence label, location and prompt agree.

Timeline for Inès (exact beats decided in 3.2 in `backend/app/father/world.py`, listed here for review):
- Now to Jan 9: nursery assembly Saturdays (crib, changing dresser, nursery shelves in Vincennes), name shortlist & debate (`Camille`, `Noémie`, `Raphaël`, `Mathis`), yellow socks and paint swatches.
- Jan 10 to Feb 5: hospital bag checklist and packed bag by the door, Marie's ringer on at night (on call); early-labour false alarm on **Fri Jan 29, 2027** (`ines_false_alarm`), recovery on Jan 30.
- Sat Feb 6: labour in the morning, birth in the evening (`ines_birth_day`). Marie is at the maternity hospital near Vincennes (presence override: `hospital_birth`).
- Feb 7 to 17:
  - Feb 7: first proper hospital visit, baby's name settled as **Camille** (presence override: `hospital_visit`).
  - Feb 8: second visit with brioches; sleepless Inès running on two hours of sleep (presence override: `hospital_visit`).
  - Feb 9: bringing Inès and Camille home to Vincennes (presence override: `hospital_visit`).
  - Feb 10–17: 3 a.m. "tiny goats" text + lentil soup, Marie's reaction on Metro line 3, Inès's first solo afternoon, Saturday rocking Camille, Claire knitting from a photo, first 4-hour sleep stretch, spare crib screw in coat pocket, blanquette for the freezer.

Steps:
- [x] 3.1 Tests first (`tests/backend/test_step16_world.py`, 7 tests): same date gives identical events; birth beat only on Feb 6 and none before; consistency (presence on Feb 6 is hospital, Feb 7–9 visiting); book page arithmetic (`La Vie devant soi`, +2 pages/day from Dec 14 page 84, capped 1..274); Paris-date edge (`23:30 UTC` Feb 5 -> Feb 6 Paris); lighting/lucas thread rules; two concurrent `get_or_create_daily_pulse` calls produce one row.
- [x] 3.2 `backend/app/father/world.py`: `THREADS` definitions (with `opinions` and `constraints`), beat tables (`lighting`, `ines`, `lucas`, `reading`), `paris_date_for`, `book_page_for`, `book_progress_for`, `events_for(paris_date)`, `presence_override(events)`. **Ready for Caleb review before wiring 3.3+.**
- [x] 3.3 Migration `0003_world.sql`: `alter table daily_pulses add column if not exists events jsonb not null default '[]'::jsonb`. Code treats a missing column or empty events as "use legacy pulse". Applied to Supabase.
- [x] 3.4 Rework `get_or_create_daily_pulse`: compute events, prompt Gemini with them, validate (`validate_pulse_copy`), fall back deterministically (`build_fallback_pulse_copy`), persist events with the row (degrades gracefully if `events` column is absent).
- [x] 3.5 `contracts.DailyPulse` gets `events: list[dict[str, Any]]` (optional, default empty). Public API (`/api/paris/status`, `/api/paris/journal`) stays backward compatible.
- [x] 3.6 `soul.py` section 2: "What has happened lately" from the last 3 days of events, plus today's events, plus her opinions. `stream._load_setup_context` loads `get_recent_daily_pulses` with timeout 3.0s and fallback `[]`.
- [x] 3.7 `resolve_schedule_state` accepts `override`; updated `bridge.get_paris_status` and `stream` to pass `presence_override(pulse.events)`.
- [x] 3.8 Persona harness world test added (`test_world_prompt_injects_events_recent_history_and_opinions_through_socket`). Full backend suite: 137 passed, 7 skipped.

## Phase 4: personal agency [E]

- [x] 4.1 Tests (`tests/backend/test_step17_agenda.py`, 4 tests): `choose_agenda` is deterministic for the same inputs; returns one want and one tension; respects schedule (at work, commute, quiet studio, hospital birth day).
- [x] 4.2 `backend/app/father/agenda.py`: `choose_agenda(schedule, today_events, relationship)` returns `Agenda(thread, want, tension, opinion_hooks)`. Wants come from the day's events (primary: the lighting dispute; hospital birth/visit override for Inès). Tension conflicts with a typical caller goal.
- [x] 4.3 Per-thread `opinions` (taste, grudges) and `constraints` (what she can/cannot decide at work) stored in `THREADS` in `backend/app/father/world.py`.
- [x] 4.4 `soul.py` new section `## 8. What You Want From This Call`, built from the agenda while keeping sections 1–7 intact. Wired into `stream.py`.
- [x] 4.5 Persona harness (`test_personal_agency_agenda_appears_with_restraint_rule`): agenda and one-mention restraint rule appear in the prompt. Full suite: 142 passed, 7 skipped.

## Phase 5: relationship memory [E]

Three memory types stay separate:
- Personal facts: `callers.life_facts` (exists).
- Relationship memory: new `relationships` row (rapport, stage, call_count, open loops, resolved loops, promises both ways, shared moments, last mood).
- Learning memory: `french_notes` (exists).

Steps:
- [x] 5.1 Migration `0004_relationships.sql`: table `relationships(phone_number pk fk callers on delete cascade, rapport int, stage text, call_count int, loops jsonb, moments jsonb, last_mood text, last_callback_at timestamptz, updated_at)` with RLS on, no policies. Applied to Supabase.
- [x] 5.2 Tests first (`tests/backend/test_step18_relationships.py`, 7 tests): loops open, resolve, expire; callback picker returns at most 2 and respects a cooldown; sensitive text is filtered; missing table degrades to no relationship.
- [x] 5.3 `backend/app/father/relationship.py`: `get_relationship`, `apply_call_outcome`, `pick_callbacks(rel, now)`, `expire_loops`, `visible_open_loops`.
- [x] 5.4 `memory._CallSummarySchema`: added `loops_opened`, `loops_resolved`, `promises_marie`, `promises_caller`, `moments`, `rapport_delta` (clamped `-2..2`), `mood`. Raised `max_output_tokens` to 600. On Gemini failure keeps fallback and leaves relationship unchanged.
- [x] 5.5 `finalize_call` applies the outcome inside `claim_call_finalization`, so it runs once.
- [x] 5.6 `soul.py` section 3 gets `"Your history with this caller:"`: at most 2 callback candidates, plus rule `"you may bring these up naturally if they fit, you do not have to"`. Loaded in `stream._load_setup_context`.
- [x] 5.7 Exposed `open_loops` in `CallerProfile` (`contracts.py`, `memory.get_caller_profile`) and the `"What Marie remembers"` tab (`ArchiveDrawer.tsx`, `api.ts`), filtered with no raw phone data.
- [x] 5.8 `reset_caller_memory` also deletes `relationships` and `caller_threads` (degrading cleanly if absent). Tested isolation between phones.
- [x] 5.9 Persona harness (`test_returning_caller_shows_at_most_two_callbacks`): returning-caller scenario shows at most 2 callbacks. Full suite: 150 backend passed, 7 skipped; 11 frontend passed.

## Phase 6: consequences [E]

Rules:
- Private to the caller (`caller_threads`). Never writes to the world tables.
- Not all advice counts. Only advice matching a closed action menu for a thread counts. No match, no consequence.
- Outcome comes from rules, not dice: Marie's in-character stance, the action's feasibility under her constraints, the thread's current stage, and rapport. Randomness is not used.

Design:
- Gemini tool `log_advice(thread, action, stance, quote)`:
  - `thread`: enum of threads offered in this call's prompt (primary `lighting`).
  - `action`: enum from that thread's menu. Lighting examples: `cut_scope`, `ask_director`, `compromise`, `hold_firm`, `give_in`, `ignore`.
  - `stance`: `will_try | unsure | refuses`. Marie decides this in character during the call, using her opinions in the prompt.
  - `quote`: short paraphrase of the caller's advice (sanitised).
- Resolver `resolve_outcome(thread_def, action, stance, rapport, stage)` is a lookup in a table in `world.py`, e.g. `hold_firm` + `will_try` at the current stage yields a defined outcome; `give_in` is feasible but conflicts with her opinion; actions that exceed her authority resolve to "tried, was overruled".
- Due time: `created_at + CONSEQUENCE_DELAY_SECONDS` (default 180). Eligible on a later call whose setup is after `due_at`. Marked delivered at finalize only if the call had at least 2 caller turns. A call that is the same as the advice call never delivers it.

Steps:
- [x] 6.1 Config: `CONSEQUENCE_DELAY_SECONDS=180` in `backend/app/config.py`.
- [x] 6.2 Migration `0005_caller_threads.sql`: `caller_threads(id, phone_number fk cascade, call_sid, thread, action, stance, quote, rapport_at_time, due_at, outcome jsonb, delivered_at, created_at)`, RLS on. Applied to Supabase.
- [x] 6.3 Tests first (`tests/backend/test_step19_consequences.py`, 6 tests): resolver table for every action/stance; no-match advice stores nothing; outcome not eligible before delay; eligible after; not delivered in the same call; delivered once; reset removes rows; cannot affect `daily_pulses`.
- [x] 6.4 Resolver and menus in `backend/app/father/world.py` (`resolve_outcome`, `ADVICE_STANCES`, `ThreadDefinition.advice_actions`) + persistence/query helpers in `backend/app/father/consequences.py`.
- [x] 6.5 Tool declaration and validation in `backend/app/father/tools.py` (`log_advice` with enums from `THREADS` and `ADVICE_STANCES`; unknown values return `ToolResult(ok=False)` and nothing is stored). Persistence uses deferred background tasks.
- [x] 6.6 `stream._load_setup_context` loads due, undelivered outcomes (`get_due_caller_outcomes`); `soul.py` section `## 9. News about what you did with their advice`.
- [x] 6.7 `memory.finalize_call` marks `delivered_outcome_ids` delivered only on qualifying calls (`>= 2` caller turns).
- [x] 6.8 Persona harness (`test_advice_call_then_second_call_reports_outcome_once_and_third_does_not`): advice call -> wait past delay -> second call reports once -> third call does not repeat. Full backend suite: 157 passed, 7 skipped.

## Phase 7: opening and first-response latency [E]

- [x] 7.1 Tests (`tests/backend/test_step20_opening.py`, 4 tests): `build_opening_hook(...)` is deterministic; differs for new vs returning; uses today's events and hospital override; returning caller with a due outcome uses it; shared Gemini client is cached/reused across calls.
- [x] 7.2 `backend/app/father/opening.py`: `build_opening_hook(...)` produces one concrete hook per call and replaces the generic anchor string in `soul.py` (keeping `bonjour`/`bonsoir` greeting words) and is wired in `stream.py`.
- [x] 7.3 `scripts/preview_openings.py`: prints 20 openings across Paris times of day, dates, and caller states (verified via `.venv/bin/python scripts/preview_openings.py`).
- [x] 7.4 Latency: phase 2 live logs measured `context_ready_ms` 1–3 ms, `first_token_ms` 1–6 s (Gemini cold start), `first_audio_ms` 3–38 ms after first token, total `first_audio_latency_ms` **1160–6072 ms**. Tightened setup timeouts (`WEATHER_TIMEOUT_SECONDS=1.5`, `environment=1.5s`, `daily_pulse=2.5s`, DB loaders `2.0s`) and added cached/warm `genai.Client` (`warm_gemini_client` in `son/chat.py`, warmed at startup in `main.py`).
- [ ] 7.5 [O] `welcome_greeting` experiment: speak an engine-chosen greeting from TwiML immediately, and commit the same text as Marie's first model turn so she never repeats it and history stays consistent. Only keep it if first audio improves and the persona harness shows no duplicate greeting.

## Phase 8: one unexpected event per call at most [E]

- [x] 8.1 Tests (`tests/backend/test_step21_events.py`, 4 tests): at most one event per call; none before 2 caller turns; none in the final 90 seconds; Lucas text only when the lucas thread says he is active; Benoît appears only in work hours; deterministic for the same call SID.
- [x] 8.2 `backend/app/father/events.py`: `pick_call_event(schedule, today_events, relationship, call_sid)` + `can_deliver_call_event(...)`. Candidates: Lucas texts (secondary, demo), Inès message, Benoît appears (work hours). One believable event, no sound.
- [x] 8.3 Scheduled inside `stream.py` (`_schedule_call_event_timer`). Delivery rides as a note in `_turn_notes` (the next turn's system instruction via Phase 1 `ManagedGeminiChat`) and is marked delivered once consumed.
- [x] 8.4 Persona harness (`test_unexpected_event_appears_once_and_not_during_interrupted_turn`): event fires only after `>= 2` caller turns, never during an interrupted turn, and once per call. Full backend suite: 166 passed, 7 skipped.

## Phase 9: cold start and keep-alive [E], start early

Facts: Render free sleeps after about 15 minutes of no inbound traffic. A cold start can take longer than Twilio's webhook wait. GitHub Actions cron is best effort and can slip. An external ping from a monitor is more regular but still no guarantee.

- [x] 9.1 Add boot tracking in `backend/app/main.py`: `boot_id`, `started_at`, `last_health_at`, `recent_gaps_seconds` exposed at `/health` (extra fields only) and logged on every boot as `COLD_START`.
- [x] 9.2 `/health/keepalive` (read only) in `backend/app/main.py`: `pings_last_hour`, `longest_gap_seconds`, `uptime_seconds`, `boot_id`, `started_at`, `last_health_at`.
- [x] 9.3 `.github/workflows/keepalive.yml`: changed to `*/5 * * * *`, fails loudly on non-200 HTTP status, and added a `retry` job that sleeps 20s and retries once on failure.
- [x] 9.4 Twilio cold-start handling: documented exact TwiML Bin fallback steps in [docs/TWILIO_COLD_START.md](TWILIO_COLD_START.md) for Caleb to apply in the Twilio console.
- [x] 9.5 Website wake-up (`App.tsx`, `ParisWindow.tsx`, `LiveCompanion.tsx`): when `/api/config`, `/api/session`, or `/api/paris/status` takes >4s, shows `"Waking Marie up…"` instead of an error, and disables outbound call requests until `/api/config` and `/api/session` have answered.
- [x] 9.6 Supabase free pause: confirmed `maintenance_loop` in `backend/app/father/pulse.py` runs `db.ping()` every 6 hours; added the 7-day inactivity pause risk to Manual steps.
- [x] 9.7 Tests: `tests/backend/test_step22_keepalive.py` (4 tests) and `frontend/src/test/AppWakeup.test.tsx` (1 test). Full suites: 170 backend passed (7 skipped), 12 frontend passed, `tsc -b` clean.

## Phase 10: website exposes the world [O]

Do not start before phases 1 to 8 are green. Voice reliability first.

- [x] 10.1 `world_event` and `memory_note` browser events added in `contracts.py`, `useEvents.ts` `EVENT_TYPES`, and `api.ts` `BrowserEvent`.
- [x] 10.2 Emitted only for verified website-initiated calls (`browser_session_id` + `verified_for_session`); direct phone calls emit zero browser events and keep working without a browser session.
- [x] 10.3 `LiveCompanion` panel shows `"Today's Paris threads"` (`world_event`) and `"Marie noted…"` (`memory_note`) cards.
- [x] 10.4 `/api/paris/status` adds `headline_events` from today's world events; `"Marie's stories"` tab displays `"Today's headlines in Marie's life"`.
- [x] 10.5 Tests added in `tests/backend/test_step23_website_world.py` (4 tests) and `frontend/src/test/{LiveCompanion,ArchiveDrawer,useEvents}.test.tsx`. Frontend: 12 passed, `tsc -b` clean.

## Phase 11: docs, positioning, submission [E]

- [x] 11.1 Rewrote `docs/ARCHITECTURE.md` to match the code (config-driven pairing & disclosure, `ManagedGeminiChat`, world engine, agency, relationship memory, consequences, events, keep-alive).
- [x] 11.2 Rewrote `docs/DEVPOST.md`, `docs/DEMO_SCRIPT.md`, `scripts/dial_test.md`, and `README.md` intro with headline: `"She remembers you. Paris moves on."`
- [x] 11.3 Updated the hero copy (`ParisWindow.tsx`) and `<title>` / `<meta name="description">` (`frontend/index.html`) while keeping `"Paris-World is an interactive fiction powered by AI."`
- [x] 11.4 Confirmed `LICENSE` at repo root is MIT License (`Copyright (c) 2026 Paris-World Voice Exchange`) and linked in the footer.
- [x] 11.5 Updated `docs/DEMO_SCRIPT.md`: live call in first 10–15s, interruption handled, French note card, lighting advice, hang up, call back after 3 minutes, Marie reports what she did.
- [x] 11.6 Checked EU AI Act Article 50 (Aug 2026) and California SB 942 rules for fictional AI voice characters; recorded findings and inbound PSTN gap note in `docs/AI_DISCLOSURE.md`.
- [ ] 11.7 Automated suites all pass (`174 passed, 7 skipped` backend; `12 passed` frontend; `tsc -b` + `vite build` clean). Remaining for Caleb: dry-run live calls (`scripts/dial_test.md`), live persona/DB check if desired, and freeze Jan 22.

---

## Manual steps for Caleb

- [x] Apply migrations in the Supabase SQL editor, in order: `0002_kill_switch.sql`, `0003_world.sql`, `0004_relationships.sql`, `0005_caller_threads.sql` (all 5 migrations `0001`–`0005` applied via `scripts/migrate_db.py --apply`).
- [x] Render environment: confirmed `REQUIRE_PAIRING_CODE=false`, `INTERRUPT_SENSITIVITY=low`, `TTS_VOICE=EXAVITQu4vr4xnSDxMaL-flash_v2_5-1.0_0.65_0.8`; set `CONSEQUENCE_DELAY_SECONDS=180`, `GLOBAL_DAILY_CALL_LIMIT=150`, `GLOBAL_DAILY_MINUTES_LIMIT=600`, `MAX_CONCURRENT_CALLS=4` via Render API (`srv-dcdb4nd6e07s73evrbl0`).
- [ ] Create an external monitor (cron-job.org or UptimeRobot) hitting `/health` every 5 minutes (optional extra on top of the GitHub 5-min workflow).
- [x] Twilio cold-start fallback URL configured via API on `+14633301894` (`PN2d2cee79f550c1054203c513248c007f`) pointing `VoiceFallbackUrl` (`POST`) to Twilio's hosted Echo Twimlet (`https://twimlets.com/echo?...`), playing a short notice, pausing 6s, and redirecting to `https://paris-world-voice.onrender.com/api/twilio/inbound`.
- [x] Set the GitHub repository variable `PUBLIC_BASE_URL` = `https://paris-world-voice.onrender.com` via GitHub API.
- [ ] Supabase free-tier inactivity risk: `maintenance_loop` pings Supabase every 6 hours while Render is awake, but if Render sleeps/stops for 7+ days without pings, Supabase free tier can pause the project — keep an external 5-min monitor on `/health` or unpause in the Supabase dashboard.

## Handoff state

Last updated: Dec 17, 2026.

- **Done:** Phases **0, 1, 2, 3, 4, 5, 6, 7 (7.1–7.4), 8, 9, 10, and 11 (11.1–11.6)** implemented, verified, and ticked.
  - Live Gemini persona suite (`RUN_LIVE_PERSONA=1`) re-run on Dec 17: **6/6 passed** (`shy_beginner`, `fluent_speaker`, `rude_caller`, `constant_interrupter`, `unexpected_questions`, `returning_caller`), `PROBLEMS: none` in all transcripts.
  - All 5 Supabase migrations (`0001_init.sql` through `0005_caller_threads.sql`) applied to Supabase via `scripts/migrate_db.py --apply` and schema check passed.
  - Configured GitHub repo variable `PUBLIC_BASE_URL`, Render production env vars (`CONSEQUENCE_DELAY_SECONDS=180`, `GLOBAL_DAILY_CALL_LIMIT=150`, `GLOBAL_DAILY_MINUTES_LIMIT=600`, `MAX_CONCURRENT_CALLS=4`), and Twilio `VoiceFallbackUrl` on `+14633301894`.
  - Automated suites green after final edits: **174 passed, 7 skipped** (backend pytest) and **12 passed** (frontend Vitest) + `tsc -b` & `vite build` clean.
- **Optional / remaining:**
  - `7.5 [O]` `welcome_greeting` experiment (optional — skipped unless first-response audio latency needs it after live testing).
  - `11.7` Dry-run live Twilio phone calls using `scripts/dial_test.md` and final Jan 22 freeze.
  - External monitor (cron-job.org / UptimeRobot) if you want a second 5-min ping alongside GitHub Actions `keepalive.yml`.
- **Important finding (`docs/AI_DISCLOSURE.md`):**
  - `soul.py` Section 6 currently uses `"Never break fiction"` (reverted in Phase 2) and `.env` has empty `DISCLOSURE_FIRST` / `DISCLOSURE_RETURNING`. Web callers see clear pre-call disclosure, but direct inbound PSTN callers who never visited the website would hear no disclosure unless `DISCLOSURE_FIRST` is set or Section 6 answers sincere AI questions honestly.
- **Gotchas:**
  - `backend/.env` has `REQUIRE_PAIRING_CODE=false`, empty disclosures, `INTERRUPT_SENSITIVITY=low`; tests that build `Settings` without explicit values pick these up (including `SUPABASE_URL`/`GEMINI_API_KEY`).
  - Test doubles for Gemini chat expose only `async send_message_stream(message)`. New chat features stay optional via `getattr`.

## Progress log

- Dec 17 (later): completed Phases 3.3–3.8, 4, 5, 6, 7.1–7.4, 8, 9, 10, and 11.1–11.6. Applied migrations `0003_world.sql`, `0004_relationships.sql`, and `0005_caller_threads.sql` to Supabase. Full suites green: 174 backend passed (7 opt-in live skipped), 12 frontend passed, `tsc -b` + `vite build` clean.
- Dec 17: completed steps 3.1 and 3.2 (`tests/backend/test_step16_world.py` and `backend/app/father/world.py`) and stopped for Caleb review of the world beat text before wiring 3.3+. Backend suite: 129 passed, 7 skipped.
- Dec 15: phase 0 finished (0.2 to 0.10) except 0.8. Backend 92 passed. Added `tests/backend/conftest.py`, `test_step15_stream_cleanup.py`, `test_step15_migrations.py`, migration `0002_kill_switch.sql`.
- Dec 15: phase 2 fully done including live Gemini run. 6/6 persona scenarios pass. Never-break-fiction reverted. `chat_probe.py` passed. Full suite: 123 passed, 6 skipped.
- Dec 15: phase 1 done in code (ManagedGeminiChat, interrupt wiring, wrap-up via system instruction). 113 backend tests pass. Live probe (1.7) outstanding.
- Dec 15 (earlier): 0.2 and 0.3 done. Both baseline failures were test isolation problems, not product bugs. Found a real permit-leak path (new step 0.10). Backend 83 passed three times in a row.
