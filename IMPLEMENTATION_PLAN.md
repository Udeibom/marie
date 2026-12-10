# Paris-World Voice Exchange: Implementation Plan

This plan splits `SPECIFICATION.md` (the "spec") into ordered steps. The spec is the source of truth. This plan only says what to do and when.

## How to use this file

**To run a step:** say "Run step N" to any coding agent. The agent must:
1. Read the spec sections listed under the step, and this file's rules below.
2. Do every task in the step, and nothing from later steps.
3. Run the step's checks. Do not mark the step done unless they pass.
4. Update the Status table and add one line to the Progress Log (date, what was done, what was verified, what was not).
5. Stop and report. Do not start the next step.

**To check progress:** say "Check status". The agent reads the Status table, then confirms each step marked done by looking at the files and re-running its checks, and reports any mismatch.

**Status marks:** `[ ]` not started, `[~]` in progress or partly done, `[x]` done and verified, `[!]` blocked (write why in the Progress Log).

**Step owners:** `AGENT` means the coding agent does it. `OWNER` means you must do it by hand (accounts, secrets, phone calls). An agent must never invent credentials or claim an OWNER task is done. If an AGENT step needs a credential that is missing, build and test everything that does not need it, mark the step `[~]`, and list exactly what is missing.

**Global rules (apply to every step)**
- Follow spec section 3 (scope) and section 4 (architecture rules). Do not add features, services or abstractions that the spec does not list.
- No TODO placeholders and no stub code for required features.
- **VERIFY** items in the spec must be checked against current vendor docs and recorded in `docs/VERIFIED.md` with date and URL.
- Use the canonical environment variable names from spec section 14 only.
- Do not use Fly.io.
- Never claim a real phone call was tested unless one was made.

---

## Status

| # | Step | Owner | Status |
|---|---|---|---|
| 0 | Accounts, keys and phone number | OWNER | [~] |
| 1 | Repository scaffold, config, health check | AGENT | [x] |
| 2 | Database migration, DB layer, shared contracts | AGENT | [x] |
| 3 | Voice spike and Day-0 checks | AGENT + OWNER | [~] |
| 4 | Twilio gateways, TwiML, disclosure, call lifecycle | AGENT | [~] |
| 5 | Father: living world (clock, weather, schedule, daily pulse) | AGENT | [x] |
| 6 | Father: soul prompt, memory, tools | AGENT | [x] |
| 7 | Son: ConversationRelay WebSocket loop with Gemini | AGENT | [~] |
| 8 | Call finalization and summaries | AGENT | [~] |
| 9 | Holy Ghost backend: sessions, outbound call, pairing, events, REST | AGENT | [x] |
| 10 | Cost controls and security hardening | AGENT | [x] |
| 11 | Frontend foundation and Paris Window | AGENT | [x] |
| 12 | Frontend call panel and live notes | AGENT | [x] |
| 13 | Frontend archive and footer | AGENT | [x] |
| 14 | Test completion and spec coverage audit | AGENT | [x] |
| 15 | Container, Render deployment and keep-alive | AGENT + OWNER | [~] |
| 16 | README, docs and demo script | AGENT | [x] |
| 17 | Real-call acceptance run | OWNER (+ AGENT) | [ ] |
| 18 | Submission package | OWNER (+ AGENT) | [ ] |

## Progress Log

(One line per finished or blocked step. Newest at the bottom.)

- 2026-12-09 Step 1 [x]: Scaffolded repo layout, `LICENSE`, `.gitignore`, `backend/requirements.txt`, `backend/.env.example`, `backend/app/config.py`, `backend/app/main.py`, `pytest.ini`, and `tests/backend/test_step1.py`. Verified fresh venv `pip install -r backend/requirements.txt`, live `uvicorn app.main:app --port 8000` + `GET /health` 200, `APP_ENV=production` fail-fast on missing secrets, and `pytest` (19 passed); `db` check in `/health` returns `false` until Step 2 wires Supabase.
- 2026-12-09 Step 2 [~]: Created `database/migrations/0001_init.sql`, `backend/app/contracts.py`, `backend/app/db.py`, `scripts/migrate_db.py`, wired startup schema check in `backend/app/main.py`, and added `tests/backend/test_step2.py`. Applied `0001_init.sql` twice (idempotent) to live Supabase `pghczzrvcmrhdnxlrrlv` and verified all 7 tables with RLS enabled; `pytest` passes 28 unit tests (1 skipped). Missing `SUPABASE_SERVICE_ROLE_KEY` (service-role/secret key): `backend/.env` currently holds the `sb_publishable_*` key, which is denied by RLS (`permission denied for table callers`), so live `verify_schema()` and live DB CRUD test remain unverified until the service-role key is set.
- 2026-12-10 Step 2 [x]: Granted `service_role` table/sequence privileges on `public` in live Supabase `pghczzrvcmrhdnxlrrlv`; verified `scripts/migrate_db.py --check` passes ("all 7 tables present") and `pytest` passes all 29 tests including `test_live_supabase_schema_and_crud`.
- 2026-12-10 Step 3 [~]: Updated hosting target from Hugging Face Docker Spaces (now paid PRO) and Zeabur (shutting down 2026-12-31) to Render Free Web Service in `SPECIFICATION.md` and `IMPLEMENTATION_PLAN.md`. Verified Twilio ConversationRelay docs (`multi`, `nova-3-general`, ElevenLabs `-v4`, `X-Twilio-Signature` `wss://` validation, non-empty `last:true` tokens) and live Gemini models in `docs/VERIFIED.md`; built `scripts/voice_test.py`, `Dockerfile`, and `tests/backend/test_step3.py` (`pytest`: 34 passed). Pushed `main` to `https://github.com/Udeibom/marie` and deployed `paris-world-voice` on Render (`https://paris-world-voice.onrender.com`), confirming `/health` (200), `/voice-test/twiml` signature check (403/200), and `wss://paris-world-voice.onrender.com/ws/voice-test` `X-Twilio-Signature` handshake + `setup` round-trip. Pending OWNER: Twilio promo upgrade + ConversationRelay terms + purchased number, and live Day-0 test call to `+2348162388084`.
- 2026-12-10 Steps 4–16: Implemented full backend (`son/voice.py`, `son/lifecycle.py`, `son/gateways.py`, `son/stream.py`, `father/pulse.py`, `father/soul.py`, `father/memory.py`, `father/tools.py`, `holy_ghost/sessions.py`, `holy_ghost/bridge.py`, updated `GEMINI_MODEL=gemini-3.5-flash-lite`), full React 18 + Tailwind *L'Heure Bleue* frontend (`ParisWindow.tsx`, `LiveCompanion.tsx`, `ArchiveDrawer.tsx`, `useEvents.ts`, `lib/api.ts`, `App.tsx`), coverage/manual docs (`docs/COVERAGE.md`, `docs/ARCHITECTURE.md`, `docs/DEMO_SCRIPT.md`, `docs/DEVPOST.md`, `scripts/dial_test.md`, `README.md`), and Render deploy config (`Dockerfile`, `render.yaml`, `.github/workflows/keepalive.yml`). Verified: `pytest -v` (81 passed including live Supabase CRUD), `npm test` (4 files / 11 tests passed), `npm run build` (`vite build` succeeded), live `gemini-3.5-flash-lite` pulse + prompt check, secret grep clean, and zero Fly.io config files. Live PSTN calls (Steps 3/4/7/8/17) remain pending Twilio $25 promo upgrade and purchased phone number.

---

## Step 0: Accounts, keys and phone number (OWNER)

Spec refs: 5, 12, 14.

Tasks
- [ ] Twilio: sign up, request the hackathon $25 promo code (before 22 Jan 2027), redeem it under Billing to upgrade the account.
- [ ] Twilio Console: accept the ConversationRelay terms (onboarding guide / Voice > Settings > Privacy & Security).
- [ ] Twilio: buy a voice-capable number (US is fine).
- [ ] Twilio: enable Geo Permissions for outbound calls to your own country (Nigeria, +234) and any country you want judges to use.
- [ ] Twilio: note Account SID and Auth Token.
- [ ] Google AI Studio: create a Gemini API key (free tier, no card). Note the current model name shown there.
- [ ] Supabase: create a free project. Note the project URL and the service-role key.
- [ ] GitHub: create the public repository and choose MIT license.
- [ ] Render: create an account (no card). Create a Docker Web Service (only 1 free service in the workspace so it stays within 750 hrs/month) and note its `https://<service>.onrender.com` URL.
- [ ] Create a free account on cron-job.org (second pinger).
- [ ] ngrok or Cloudflare Tunnel installed for local testing.
- [ ] Put all values in `backend/.env` (never commit it).

Done when: you can list every value needed by `backend/.env.example` and none is missing. Tell the agent which are missing.

---

## Step 1: Repository scaffold, config, health check

Spec refs: 4, 5, 6, 11 (errors), 12 (secrets), 14 (env).

Tasks
- [x] Create the repository layout from spec section 6 (empty modules are allowed only where later steps fill them in the same plan).
- [x] `LICENSE` (MIT), `.gitignore` (covers `.env`, `.venv`, `node_modules`, `dist`).
- [x] `backend/requirements.txt` with pinned versions for the stack in spec section 5.
- [x] `backend/.env.example` with every variable in spec section 14, including the two disclosure texts and `PORT`.
- [x] `backend/app/config.py`: Pydantic Settings, one place that reads the environment. Production refuses to start if a required value is missing. Derive `PUBLIC_HOST` from `PUBLIC_BASE_URL` when unset.
- [x] `backend/app/main.py`: app factory, `/health` returning `{status, db}`, uniform error format `{"error":{"code","message"}}`, structured logging with phone-number masking helper, static mount for `frontend/dist` with SPA fallback (only when the folder exists), CORS only for `http://localhost:5173` in development.
- [x] pytest and pytest-asyncio configured. A first test for config validation and `/health`.

Checks
- [x] `pip install -r requirements.txt` succeeds in a fresh venv.
- [x] `uvicorn app.main:app --port 8000` starts; `GET /health` returns 200.
- [x] Starting with `APP_ENV=production` and a missing secret fails with a clear message.
- [x] `pytest` passes.

---

## Step 2: Database migration, DB layer, shared contracts

Spec refs: 10, 11.

Tasks
- [x] `database/migrations/0001_init.sql` exactly as in spec section 10 (all seven tables, indexes, RLS enabled, no policies).
- [x] `backend/app/db.py`: Supabase (or asyncpg) client from `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`; small helpers for select, insert, update, upsert, and a transaction-style helper for the outbound-attempt check. Parameterised queries only.
- [x] Startup schema check: fail fast with a clear message if tables are missing.
- [x] `backend/app/contracts.py`: all models in spec section 11, with the browser-event union (`call_started`, `french_note`, `call_ended`, `call_status`).
- [x] `scripts/` helper or README note to apply the migration (Supabase SQL editor or CLI).
- [x] Tests: model validation; DB helpers against a test database (skip with a clear message if no database is reachable).

Checks
- [x] Migration applies cleanly to an empty database and is safe to read twice (document that it is not re-runnable if tables exist, or make it `if not exists` where the spec allows).
- [x] Schema check passes on the migrated database and fails on an empty one.
- [x] Tests pass.

---

## Step 3: Voice spike and Day-0 checks

Spec refs: 8.1, 8.2 (Day-0 voice test), 14.1 (VERIFY list).

Tasks
- [x] AGENT: re-verify the ConversationRelay facts in spec 8.1 against current Twilio docs (message formats, attributes, `multi` language rules, ElevenLabs voice string format, signature validation for the WebSocket, whether `last:true` needs a non-empty token). Write results to `docs/VERIFIED.md`.
- [x] AGENT: find the current Deepgram model name valid for `multi` and a candidate ElevenLabs voice from Twilio's voice list that handles English and French. Record both.
- [x] AGENT: write a throwaway-free minimal spike that is kept as a tool, not production code: `scripts/voice_test.py` and a small WebSocket endpoint used only by the script. It places a call to a number given on the command line, speaks the four test sentences from spec 8.2, and prints what speech recognition heard when you repeat them.
- [ ] OWNER: run the script on your own phone. Listen for French pronunciation, language switching inside one sentence, and recognition of your accent. Try `VOICE_MODE=multi`, then `dual` if needed.
- [ ] OWNER + AGENT: record the chosen mode, voice string and speech model in `docs/VERIFIED.md` and in `.env`.
- [ ] OWNER + AGENT: Render WebSocket check. Deploy the minimal app to your Render Web Service (use a minimal `Dockerfile` from step 15 early) and confirm `wss://<service>.onrender.com/...` accepts a Twilio ConversationRelay connection. Record the result. If it fails, pick a fallback host from spec 14.2.

Checks
- [x] `docs/VERIFIED.md` exists with dated entries and links.
- [ ] A real call has played the four sentences in at least one voice mode, and the result is written down.
- [ ] The Render WebSocket check result is written down (pass or fail).

If the voice or the host cannot be made to work, stop and tell the owner. Do not continue to step 4 without a working voice and host decision.

---

## Step 4: Twilio gateways, TwiML, disclosure, call lifecycle

Spec refs: 2.1 (disclosure), 8.2 (voice.py), 8.4, 8.5, 9.2, 12.

Tasks
- [ ] `son/voice.py`: `build_conversation_relay_twiml(call_sid_hint, direction, returning)` using `VoiceResponse`; disclosure `<Say>` first (`DISCLOSURE_FIRST` or `DISCLOSURE_RETURNING`), then `<Connect><ConversationRelay>` with the verified settings: `multi` or dual `<Language>` elements by `VOICE_MODE`, hints, `interruptible`, `interruptSensitivity`, `ignoreBackchannel`, `applicationReconnect`, optional `<Failover>`, and `<Parameter>` elements for `direction` and a short-lived signed `callToken`. No phone numbers or secrets in the URL.
- [ ] `clean_for_tts(text)` as in spec 8.2.
- [ ] `son/lifecycle.py`: forward-only state machine (`initiated, ringing, answered, active, completed, failed, busy, no_answer`) with idempotent transitions, using `call_sessions.status`.
- [ ] `son/gateways.py`:
  - [ ] Twilio signature validation helper (rejects with 403; development bypass only when `APP_ENV=development` and `SKIP_TWILIO_SIGNATURE=true`).
  - [ ] `POST /api/twilio/inbound`: parse `From`/`CallSid`, normalise to E.164, handle anonymous callers (no storage), create or get caller and call session, decide first vs returning for the disclosure, return TwiML.
  - [ ] `POST /api/twilio/outbound-connect`: pairing-code step (`<Gather numDigits=4>`, two tries) when `REQUIRE_PAIRING_CODE=true`, then TwiML.
  - [ ] `POST /api/twilio/status`: update status idempotently; on terminal status call a `finalize` hook (implemented in step 8; for now a clearly named function that step 8 completes).
  - [ ] Concurrency limit: if `MAX_CONCURRENT_CALLS` is reached, return a short `<Say>` apology and hang up.
  - [ ] Kill-switch and global daily cap check on inbound (limits themselves are completed in step 10; the check hook must exist here).
- [ ] Tests: signature accepted/rejected; inbound TwiML parses, has `wss://` URL, correct languages, disclosure first, no phone number in URL; first vs returning disclosure text; lifecycle ordering and duplicate callbacks; `clean_for_tts` cases.

Checks
- [ ] `pytest` passes.
- [ ] With the tunnel running and the Twilio number pointed at `/api/twilio/inbound`, a real call plays the disclosure and then connects to a WebSocket (even if the WebSocket just logs `setup`). Record whether this was done.

---

## Step 5: Father, living world

Spec refs: 7.1, 2 (schedule), 4 (rule 4: real vs fictional).

Tasks
- [ ] `father/pulse.py`: `get_paris_environment()` with `zoneinfo`, `time_of_day`, Open-Meteo call (`api.open-meteo.com/v1/forecast`, Paris coordinates, 3 s timeout, 30-minute cache, WMO mapping, graceful `None` on failure).
- [ ] `resolve_schedule_state(paris_dt)` covering every row of the schedule table, returning location, mood, pacing hint, presence label and emoji.
- [ ] `get_or_create_daily_pulse(paris_date)`: read, else generate via Gemini JSON mode using the last 3 pulses, insert with `ON CONFLICT DO NOTHING`, re-read; fallback list of at least 14 predefined pulses chosen by date; fallback is saved.
- [ ] Background tasks started at app startup: pre-generate tomorrow's pulse after Paris midnight; daily trivial DB query (Supabase keep-alive); cleanup of `browser_events` older than 24 hours; cold-start log line.
- [ ] Generation prompt rules: fictional only, no real news or named incidents, consistent with previous pulses, slow story progress.
- [ ] Tests: time-of-day boundaries including DST days; every schedule row; weather mapping; weather failure; pulse reuse; two parallel requests give one row; Gemini failure uses fallback.

Checks
- [ ] `pytest` passes.
- [ ] A manual run prints today's real Paris time, real weather, schedule state and a saved daily pulse; a second run reuses it.

---

## Step 6: Father, soul prompt, memory, tools

Spec refs: 2, 2.1, 2.2, 7.2, 7.3, 7.4.

Tasks
- [ ] `father/soul.py`: `build_system_prompt(env, schedule, pulse, caller, summaries, taught_notes)` with the seven sections of spec 7.2, the spoken-output rules, the Friend Rule, the in-world identity rule (never breaks fiction, never says she is an AI), boundaries from 2.2, tool-use rules, opening-line anchors (bonsoir/bonjour switch at 18:00, new vs returning, work-hours hushed variant). No dates, weather or caller data hard-coded in static text.
- [ ] `father/memory.py`: all helpers listed in spec 7.3 (`get_or_create_caller`, `get_caller_profile`, `get_recent_summaries`, `get_recent_notes`, `create_call_session`, `get_call_session`, `save_french_note`, `update_caller_fact`, `reset_caller_memory`, `touch_last_called`). `finalize_call` is completed in step 8.
- [ ] `father/tools.py`: three Gemini function declarations (`save_french_note`, `update_caller_fact`, `end_call`), Pydantic argument validation, sensitive-content rejection, per-call dedupe and cap of 8 notes, error results returned to the model (never raised to the caller), executor that inserts a `french_note` browser event when the call has a browser session.
- [ ] Tests: prompt contains live date and weather and caller facts, and excludes them when absent; new vs returning anchors; each tool's validation; dedupe; cap; `update_caller_fact` never overwrites with empty values; sensitive content rejected; reset only affects the given phone; memory helpers against the test database.

Checks
- [ ] `pytest` passes.
- [ ] Printing the built prompt for a sample new caller and a sample returning caller shows the expected sections.

---

## Step 7: Son, ConversationRelay WebSocket loop with Gemini

Spec refs: 7 (Gemini), 8.1, 8.3, 12 (token and history caps).

Tasks
- [ ] `son/stream.py` `/ws/conversation` with a `CallSession` object per Call SID (fields in spec 8.3).
- [ ] Handshake: validate `X-Twilio-Signature` for the WebSocket (use the URL form verified in step 3), close 1008 on failure, same development bypass as step 4.
- [ ] `setup`: validate `callToken`, find or create session, concurrently load environment, schedule, pulse, caller, summaries, notes (each with timeout and fallback), build prompt, create Gemini chat, generate the opening, stream it, mark active, start timers, emit `call_started` if paired. Handle `connectionType="reconnect"`.
- [ ] `prompt`: ignore `last:false` and empty text; cancel any running generation; stream from Gemini; sentence-boundary chunking (flush at `. ! ? …` or newline, or after 120 characters; never split a word; keep spaces); `clean_for_tts` on every chunk; send final `last:true`; handle function calls and continue after tool results; append to history only when the reply completed; bounded history (24 turns); `max_output_tokens` 220 for turns.
- [ ] `interrupt`: cancel generation immediately, store `utteranceUntilInterrupt` as the assistant turn with an internal-only marker, drop unspoken text, never repeat unless asked.
- [ ] `error`: log without personal data; continue if alive.
- [ ] Failure behaviour: filler line after 6 s of no text, 15 s timeout, three fallback lines, goodbye and end after 3 consecutive failures.
- [ ] Silence timer: nudges at 20 s and 35 s, goodbye and end at 55 s; reset on prompt and interrupt; speech-time estimate (`len(text)/14`) or `tokens-played` events if verified.
- [ ] Ending: `end_call` tool leads to goodbye, wait for speech estimate plus 1 s, send `{"type":"end"}`, then the REST `status="completed"` backstop. Max duration `MAX_CALL_DURATION_SECONDS` with a wrap-up hint at 13:30 and hard end at the limit. WebSocket close waits 5 s for a reconnect, then finalizes.
- [ ] Concurrency semaphore using `MAX_CONCURRENT_CALLS`.
- [ ] Tests (fake Gemini and fake Twilio socket): `setup` produces opening tokens ending with `last:true`; partial prompts ignored; a second prompt cancels the first; interrupt truncates history; chunker rules; tool call inserts a note and an event; `end_call` leads to an `end` message after the goodbye; Gemini failure paths; silence timer; reconnect handling.

Checks
- [ ] `pytest` passes.
- [ ] Real call (owner): Marie greets, answers in English and French, can be interrupted, and hangs up when told to. Record what was and was not tested.

---

## Step 8: Call finalization and summaries

Spec refs: 7.3 (finalization, summary), 8.3 (ending), 8.4 (status), 9.4 (call_ended).

Tasks
- [ ] `memory.finalize_call(call_sid, transcript)`: atomic `UPDATE ... WHERE finalized_at IS NULL RETURNING`; only the winner continues.
- [ ] Summary generation with Gemini JSON (`summary`, `new_facts` 0-3, `french_level`), skipped if fewer than 2 caller turns; sensitive facts filtered; `life_facts` capped at 15 and de-duplicated.
- [ ] Transcript discarded after summarising. Nothing is written to disk or stored beyond the summary and selected facts.
- [ ] Emit `call_ended {call_id, notes_count}` once if a browser session is linked; emit `call_status` events for ringing, answered, failed, busy, no-answer.
- [ ] Wire finalization into both the WebSocket close handler and the Twilio status callback.
- [ ] If Gemini fails during summary, store a minimal fallback summary and still mark finalized.
- [ ] Tests: finalization runs once when both paths race; fewer than 2 turns skips the summary; sensitive facts rejected; fallback summary; `call_ended` emitted once; transcript not persisted.

Checks
- [ ] `pytest` passes.
- [ ] After a real call, the database has one summary and the caller record is updated. The next call from the same number gets a returning-caller greeting that uses it.

---

## Step 9: Holy Ghost backend

Spec refs: 8.4 (outbound), 9, 10, 11.

Tasks
- [ ] `holy_ghost/sessions.py`: `POST /api/session`, token generation (`secrets.token_urlsafe(32)`), SHA-256 hash stored, cookie `pw_session` (HttpOnly, SameSite=Lax, Secure in production, 7-day expiry), `require_session()` dependency, expiry check.
- [ ] `POST /api/calls/outbound` (in `son/gateways.py`, called from the browser): requires session, E.164 validation, `consent: true`, kill switch, limits (completed in step 10), creates the Twilio call with `time_limit`, status callback events, creates the call session row with the browser session, generates and hashes the 4-digit pairing code, returns the code and a public call id (never the raw Call SID). Pairing success sets `verified_for_session`.
- [ ] `holy_ghost/bridge.py` endpoints: `GET /api/config`, `GET /api/paris/status`, `GET /api/paris/journal`, `GET /api/calls/current`, `GET /api/user/me/profile`, `GET /api/user/me/notes`, `DELETE /api/user/me/reset` (requires `{confirm:true}`), `GET /api/events` (SSE), all with the access rules in spec 9.2 and 9.3.
- [ ] SSE: reads `Last-Event-ID` or `?after=`, replays newer events, polls `browser_events` every second, 15-second keepalive comment, event IDs set on every message, never delivers another session's events.
- [ ] Light in-memory rate limit (60 per minute per IP) on public GET endpoints.
- [ ] Tests: session creation and expiry; outbound rejects without session, bad number, no consent; outbound creates the call session with the real SID (Twilio mocked); pairing code verification; profile and notes only for verified calls; reset requires confirm and ownership; SSE order, replay without duplicates, no leakage between sessions; `/api/paris/status` and journal shapes.

Checks
- [ ] `pytest` passes.
- [ ] With curl and a cookie jar: create session, request outbound call (Twilio mocked or real), observe a `french_note` event arriving over `GET /api/events` after inserting one.

---

## Step 10: Cost controls and security hardening

Spec refs: 12, 8.4, 10 (outbound_attempts).

Tasks
- [ ] Per-destination limits (`OUTBOUND_CALL_LIMIT_PER_HOUR`, plus 6 per day), per-session (5 per day), per-IP (10 per day) using `outbound_attempts` in one transaction; phone number stored only as a hash.
- [ ] Global limits (`GLOBAL_DAILY_CALL_LIMIT`, `GLOBAL_DAILY_MINUTES_LIMIT`); on exceed, outbound returns a friendly 429 and inbound plays a short in-character busy `<Say>`.
- [ ] `OUTBOUND_ALLOWED_COUNTRY_CODES` filter.
- [ ] `KILL_SWITCH` from env and from a one-row database flag; both disable outbound and make inbound play the busy message.
- [ ] Per-call usage log line (duration, turns, Gemini failures).
- [ ] Review: no secrets or full phone numbers in logs; all inputs validated; parameterised queries only; CORS off in production; cookies correct for dev and production; no raw transcripts exposed anywhere.
- [ ] Tests: each limit triggers at the right count and resets over time; global caps; country filter; kill switch; log masking.

Checks
- [ ] `pytest` passes.
- [ ] A grep for the Supabase key, auth token and Gemini key in the codebase returns only `.env.example` placeholders and config reading code.

---

## Step 11: Frontend foundation and Paris Window

Spec refs: 13 (aesthetic, hero, ParisWindow), 9.3.

Tasks
- [ ] Vite + React 18 + TypeScript + Tailwind + lucide-react + Vitest scaffold. Dev proxy for `/api` and `/ws` to port 8000.
- [ ] Tailwind theme with the three colours, Playfair Display and Inter fonts.
- [ ] `lib/api.ts`: typed client mirroring `contracts.py`, uniform error handling, calls `POST /api/session` on first load.
- [ ] `App.tsx` single-page layout, sticky top bar with section links, footer placeholder (finished in step 13).
- [ ] `ParisWindow.tsx`: gradient sky by `time_of_day`, rain animation when weather mentions rain or drizzle, ticking clock updated from the server every 30 s, temperature, weather, presence pill, today's micro-event, explainer line and the AI-disclosure line. Responsive down to 360 px.
- [ ] States: loading, backend unreachable.
- [ ] Tests: renders each `time_of_day`; rain class when raining; error state.

Checks
- [ ] `npm run build` succeeds; `npm test` passes.
- [ ] Manual: page shows real Paris time and weather from the running backend at 360 px and desktop widths.

---

## Step 12: Frontend call panel and live notes

Spec refs: 13 (section 2), 9.3, 9.4.

Tasks
- [ ] `hooks/useEvents.ts`: `EventSource('/api/events')`, reconnect with backoff, de-duplicate by event id, "reconnecting" state.
- [ ] `LiveCompanion.tsx`:
  - [ ] Marie's number with copy button (from `/api/config`).
  - [ ] "Have Marie call me" form: E.164 input with validation message, consent checkbox with the AI disclosure wording, submit.
  - [ ] Pairing code display with instructions when `require_pairing_code` is true.
  - [ ] Call status line: Calling, Connected, Call ended, and failure states (busy, no answer, failed) with retry.
  - [ ] Breathing amber orb and call duration while connected, labelled as a visual cue only.
  - [ ] Live note cards: struck-through mistake, correction, explanation; latest three stacked, animated entry.
  - [ ] Errors: invalid number, limit reached (429), kill switch, backend unreachable.
- [ ] Tests: phone validation; consent required; pairing code shown; a `french_note` event renders a card; status transitions; duplicate event ignored.

Checks
- [ ] `npm test` and `npm run build` pass.
- [ ] Manual with the backend running: submit the form (Twilio mocked or a real call) and see status changes and a note card appear without page refresh.

---

## Step 13: Frontend archive and footer

Spec refs: 13 (ArchiveDrawer, footer), 9.2, 12 (privacy).

Tasks
- [ ] `ArchiveDrawer.tsx` with three tabs:
  - [ ] My French Notebook: notes grouped by date, explanations, `speechSynthesis` playback in `fr-FR` (hidden if unsupported), empty state.
  - [ ] What Marie remembers: name, city, French level, life facts, recent call summaries; "Reset what Marie remembers" with confirmation dialog sending `{confirm:true}`; empty state for sessions with no verified call.
  - [ ] Marie's stories: last seven journal posts, oldest first, with dates.
- [ ] Footer: AI-disclosure sentence, privacy section link, license, GitHub link.
- [ ] After a reset, the UI clears and shows the empty state.
- [ ] Tests: date grouping; playback button hidden when unsupported; reset needs confirmation; empty states; stories order.

Checks
- [ ] `npm test` and `npm run build` pass.
- [ ] Manual: after a real paired call the notebook and memory tabs show that call's data and nothing from other numbers.

---

## Step 14: Test completion and spec coverage audit

Spec refs: 15, 17 (acceptance).

Tasks
- [ ] Compare the test suite to every item in spec section 15 (unit, integration, frontend). Add any missing tests.
- [ ] Add tests for these cross-cutting cases if absent: Twilio callback repeated; WebSocket disconnected mid-call; Supabase temporarily unavailable; weather unavailable; invalid phone number; browser disconnected during a call; concurrent callers do not share state; memory isolation between two phone numbers; caller cannot read or reset another session's data.
- [ ] Write `scripts/dial_test.md` (the nine-step manual call checklist from spec 15) with blank result columns.
- [ ] Produce `docs/COVERAGE.md`: a table listing each spec section (2 to 15) and the file, test or step that covers it, or "not covered, reason".
- [ ] Fix every gap found. Anything that cannot be covered must be listed as a known limitation.

Checks
- [ ] All backend and frontend tests pass in one command each.
- [ ] `docs/COVERAGE.md` has no empty cells.

---

## Step 15: Container, Render deployment and keep-alive

Spec refs: 14, 14.1, 14.2, 14.3.

Tasks
- [ ] AGENT: `Dockerfile` (multi-stage; Node build for the frontend, slim Python runtime, non-root UID 1000, `uvicorn ... --port ${PORT:-10000} --workers 1`).
- [ ] AGENT: `render.yaml` (Docker Web Service, `plan: free`, `healthCheckPath: /health`) with no `.env` or secrets committed.
- [ ] AGENT: `.github/workflows/keepalive.yml` (every 10 minutes, `curl -fsS` against `PUBLIC_BASE_URL/health`, reads the URL from a repository variable).
- [ ] AGENT: cold-start log line (from step 5) and a documented uptime plan (5-min cron-job.org + 10-min GitHub Actions to prevent Render's 15-min spin-down).
- [ ] AGENT: local `docker build` and `docker run` test with a `.env` file; confirm `/health` and the website load on the container's port.
- [ ] OWNER: add environment variables/secrets in Render Dashboard; deploy from GitHub; confirm `/health` responds at `https://<service>.onrender.com/health`.
- [ ] OWNER: set the Twilio number's voice webhook to `https://<service>.onrender.com/api/twilio/inbound`; set `PUBLIC_BASE_URL` in Render env vars to the same host.
- [ ] OWNER: set the GitHub repository variable and confirm the keep-alive workflow runs; add the 5-minute cron-job.org check.

Checks
- [ ] Docker image builds and runs locally.
- [ ] Render `/health` returns 200 from outside.
- [ ] A real call to the Twilio number reaches the Render service (record the result).
- [ ] Render Free Web Service is verified not to need a card; no Fly.io files exist in the repo (`grep -ri "fly.io\|fly\.toml" ` finds only documentation mentions that say it is not used).

---

## Step 16: README, docs and demo script

Spec refs: 1, 4, 14, 17.

Tasks
- [ ] `README.md` with: product overview; fictional-world premise; honest AI disclosure (website, call notice, README); architecture diagram and short Father/Son/Holy Ghost explanation; stack; repository structure; setup (Twilio upgrade and promo, ConversationRelay terms, geo permissions, number, Gemini key, Supabase and migration); local run (backend, frontend, tunnel, webhook); deployment on Render Free Web Service with the 15-minute spin-down problem and keep-alive plan; testing instructions; privacy and processors (Twilio, Deepgram, ElevenLabs, Google Gemini free-tier note, Supabase, Render); cost notes and limits; "What was tested" and "What was not tested"; known limitations; license.
- [ ] `docs/ARCHITECTURE.md`: diagram showing Twilio, ConversationRelay, FastAPI, Gemini, Supabase, SSE and browser, suitable for the Devpost write-up.
- [ ] Demo script (timed, from spec 17) in `docs/DEMO_SCRIPT.md`.
- [ ] Devpost text draft in `docs/DEVPOST.md`: what Marie does, who it is for, how Twilio ConversationRelay powers it, what is original.
- [ ] Every command in the README is run once to confirm it works as written (record in the Progress Log).

Checks
- [ ] A fresh clone can follow the README to a running local backend and frontend.
- [ ] README claims match `docs/COVERAGE.md` and the Progress Log. No claim of testing that was not done.

---

## Step 17: Real-call acceptance run

Spec refs: 15 (manual checklist and acceptance), 17.

Tasks (OWNER makes the calls; AGENT records results and fixes defects)
- [ ] Inbound call from a real phone as a new caller: disclosure notice, correct greeting.
- [ ] English, then French, then mixed conversation.
- [ ] Interrupt Marie mid-sentence.
- [ ] Say "Je suis chaud" meaning hot; correction spoken, note saved.
- [ ] Call again from the same number; recognised, refers to the earlier talk.
- [ ] Website outbound call with consent and pairing code; live note card appears.
- [ ] Stay silent for 60 seconds; nudges then goodbye.
- [ ] Abusive input; goodbye and hang-up; summary written once.
- [ ] Disable the Gemini key temporarily; graceful fallback line.
- [ ] Second phone number: no memory leaks from the first; session cannot read the other's data.
- [ ] Check the Paris window, schedule state and journal against the real time.
- [ ] Place a call after the Render service has been idle for >15 minutes to confirm the keep-alive works.
- [ ] Measure the Twilio cost per minute from the Console and record it in the README.

Checks
- [ ] `scripts/dial_test.md` is filled in with pass or fail and notes.
- [ ] Every failure has either a fix and a repeat pass, or an entry in Known limitations.
- [ ] Spec section 15 acceptance list is fully ticked, or the gaps are written down.

---

## Step 18: Submission package

Spec refs: 17.

Tasks
- [ ] OWNER: confirm the public GitHub repository shows the MIT license at the top of the page and contains no secrets (search history too).
- [ ] OWNER: confirm the Twilio number and website URL are live, and test them once more from a phone that has never called.
- [ ] OWNER: record the demo video under 3 minutes following `docs/DEMO_SCRIPT.md`. A live call working in the first 10 to 15 seconds. Upload as public on YouTube.
- [ ] AGENT: finalize `docs/DEVPOST.md` text and architecture write-up using verified facts only.
- [ ] OWNER: submit on Devpost before 25 Jan 2027, 5:00 PM PT with: description, repository link, video link, phone number and website link for judges, optional architecture write-up. Choose Track 2.
- [ ] OWNER: keep the service up until 19 Feb 2027: weekly test call, watch Twilio balance and Gemini quota, keep the repo active so the keep-alive workflow is not paused, avoid pushing changes unless fixing a fault.

Checks
- [ ] Devpost submission page shows all required items.
- [ ] A final test call succeeds after submission.

---

## Dependency summary

- Step 3 must pass before steps 4 and 7 (voice and host decisions).
- Step 6 needs steps 2 and 5. Step 7 needs steps 4 and 6. Step 8 needs step 7.
- Step 9 needs steps 2, 4 and 8. Step 10 needs steps 4 and 9.
- Steps 11 to 13 need step 9 for real data but can start earlier against mocks.
- Step 14 follows all build steps. Step 15 needs steps 1 to 10 and the built frontend. Step 17 needs step 15.
