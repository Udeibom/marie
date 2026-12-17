# Paris-World Voice Exchange: Architecture

Paris-World runs as **one FastAPI process**, **one React SPA**, and **one Supabase Postgres database**, organized internally around three pillars (**Father**, **Son**, **Holy Ghost**) communicating through typed Pydantic contracts in [`backend/app/contracts.py`](../backend/app/contracts.py).

## System Diagram

```
  Caller Phone (PSTN)
         │
         ▼
  Twilio Programmable Voice (with TwiML Bin cold-start fallback)
   ├─ HTTP POST /api/twilio/inbound          (X-Twilio-Signature verified)
   ├─ HTTP POST /api/twilio/outbound-connect (Optional 4-digit DTMF pairing code)
   ├─ HTTP POST /api/twilio/status           (Forward-only lifecycle + finalization)
   └─ WSS  /ws/conversation                  (Twilio ConversationRelay, multi or dual)
         │
         ▼
  FastAPI Process (`uvicorn --workers 1`, Render Free Docker Web Service)
   ├── Son (`backend/app/son/`)
   │    ├── `voice.py`     : TwiML builder (optional <Say> disclosure), clean_for_tts(), signed callToken
   │    ├── `chat.py`      : `ManagedGeminiChat` (app-owned history, interrupt fidelity, cached client)
   │    ├── `lifecycle.py` : Forward-only call state machine & active-call registry
   │    ├── `gateways.py`  : Twilio webhooks, outbound call API, cost limits, env/DB kill switch
   │    └── `stream.py`    : WebSocket loop, 120-char chunker, barge-in, silence/duration/event timers
   ├── Father (`backend/app/father/`)
   │    ├── `world.py`     : Deterministic Paris threads (`lighting`, `ines`, `lucas`, `reading`), validator, consequence resolver
   │    ├── `pulse.py`     : Europe/Paris clock, Open-Meteo 30m cache, schedule + overrides, persistent daily pulses
   │    ├── `agenda.py`    : Deterministic per-call `Agenda(want, tension, opinion_hooks)`
   │    ├── `opening.py`   : Concrete deterministic opening hook per call (new, returning, due outcomes)
   │    ├── `events.py`    : At-most-one unexpected mid-call event per call (`pick_call_event`)
   │    ├── `relationship.py`: Per-caller rapport, stage, open/resolved loops, promises, cooldown callbacks
   │    ├── `consequences.py`: Private `caller_threads` advice persistence & delay-gated outcome delivery
   │    ├── `soul.py`      : 8–9 section dynamic system prompt (Friend Rule, sincere AI transparency rule, agency, outcomes)
   │    ├── `memory.py`    : Caller profile, notes, atomic `finalize_call()` (summary, facts, relationship, delivery)
   │    └── `tools.py`     : 4 Gemini tools (`save_french_note`, `update_caller_fact`, `end_call`, `log_advice`)
   └── Holy Ghost (`backend/app/holy_ghost/`)
        ├── `sessions.py`  : Anonymous `pw_session` HttpOnly cookie (SHA-256 hashed in DB)
        └── `bridge.py`    : Public/private REST API + `/api/events` SSE stream (1s DB poll)
         │
         ├──► Google Gemini (`gemini-3.5-flash-lite` streaming + function calling + JSON summaries)
         ├──► Open-Meteo (`api.open-meteo.com/v1/forecast`, Paris coordinates)
         └──► Supabase Postgres (9 RLS-locked tables: `callers`, `web_sessions`, `call_sessions`,
                                 `french_notes`, `daily_pulses`, `browser_events`, `outbound_attempts`,
                                 `kill_switch`, `relationships`, `caller_threads`)
         ▲
         │ HTTPS REST + SSE (`/api/events`)
  Browser (`frontend/`, React 18 + Tailwind + Vite)
   ├── `ParisWindow`   : Live Paris sky, rain animation, clock, weather, presence pill, micro-event, waking state
   ├── `LiveCompanion` : Copy number, "Have Marie call me", optional pairing code, live notes, threads, "Marie noted…"
   └── `ArchiveDrawer` : French Notebook (with `fr-FR` playback), Memory + Open Loops + Reset modal, Marie's Stories
```

## Key Design Decisions

- **Config-driven disclosure & pairing:** Spoken Twilio `<Say>` disclosure (`DISCLOSURE_FIRST`, `DISCLOSURE_RETURNING`) defaults to empty when pre-call disclosure is shown on the website and consent checkbox; `REQUIRE_PAIRING_CODE` defaults to `false` in production (supported when enabled).
- **App-owned Gemini history (`ManagedGeminiChat`):** Turns commit explicitly so mid-sentence barge-ins record only `utteranceUntilInterrupt` + `[interrupted]` and never drop caller turns or split function call/response pairs.
- **Deterministic world, private consequences:** Global Paris life (`daily_pulses.events`) advances on one deterministic calendar timeline across callers, while caller advice (`caller_threads`) stays strictly private to that phone number and unlocks after `CONSEQUENCE_DELAY_SECONDS=180` on a later call.
- **Privacy & cost guards:** No audio recordings or full transcripts are saved (`finalize_call` summarizes and discards the transcript); `reset_caller_memory` wipes `french_notes`, `relationships`, `caller_threads`, call summaries, and caller fields; per-phone/session/IP limits, global daily caps, 15-minute call cap, and `kill_switch` protect operations.
