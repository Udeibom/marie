# Paris-World Voice Exchange: Architecture

Paris-World runs as **one FastAPI process**, **one React SPA**, and **one Supabase Postgres database**, organized internally around three pillars (**Father**, **Son**, **Holy Ghost**) communicating through typed Pydantic contracts in `backend/app/contracts.py`.

## System Diagram

```
  Caller Phone (PSTN)
         │
         ▼
  Twilio Programmable Voice
   ├─ HTTP POST /api/twilio/inbound          (X-Twilio-Signature verified)
   ├─ HTTP POST /api/twilio/outbound-connect (Disclosure + optional 4-digit DTMF Gather)
   ├─ HTTP POST /api/twilio/status           (Forward-only lifecycle + finalization)
   └─ WSS  /ws/conversation                  (Twilio ConversationRelay)
         │
         ▼
  FastAPI Process (`uvicorn --workers 1`, Render Free Docker Web Service)
   ├── Son (`backend/app/son/`)
   │    ├── `voice.py`     : TwiML builder, clean_for_tts(), signed callToken
   │    ├── `lifecycle.py` : Forward-only call state machine
   │    ├── `gateways.py`  : Twilio webhooks, outbound call API, cost limits, kill switch
   │    └── `stream.py`    : WebSocket loop, 120-char sentence chunker, interrupts, silence & max-duration timers
   ├── Father (`backend/app/father/`)
   │    ├── `pulse.py`     : Europe/Paris clock, Open-Meteo 30m cache, schedule, Gemini daily pulse + 14-day fallback
   │    ├── `soul.py`      : 7-section dynamic system prompt, Friend Rule, spoken-output rules
   │    ├── `memory.py`    : Caller profile, notes, atomic `finalize_call()` (summary + facts)
   │    └── `tools.py`     : 3 Gemini tools (`save_french_note`, `update_caller_fact`, `end_call`)
   └── Holy Ghost (`backend/app/holy_ghost/`)
        ├── `sessions.py`  : Anonymous `pw_session` HttpOnly cookie (SHA-256 hashed in DB)
        └── `bridge.py`    : Public/private REST API + `/api/events` SSE stream (1s DB poll)
         │
         ├──► Google Gemini (`gemini-3.5-flash-lite` streaming + function calling + JSON summaries)
         ├──► Open-Meteo (`api.open-meteo.com/v1/forecast`, Paris coordinates)
         └──► Supabase Postgres (7 RLS-locked tables: `callers`, `web_sessions`, `call_sessions`,
                                 `french_notes`, `daily_pulses`, `browser_events`, `outbound_attempts`)
         ▲
         │ HTTPS REST + SSE (`/api/events`)
  Browser (`frontend/`, React 18 + Tailwind + Vite)
   ├── `ParisWindow`   : Live Paris sky, rain animation, clock, weather, presence pill, micro-event
   ├── `LiveCompanion` : Copy number, "Have Marie call me", pairing code, breathing orb, live note cards
   └── `ArchiveDrawer` : French Notebook (with `fr-FR` playback), Memory + Reset modal, Marie's Stories
```

## Privacy & Security Boundaries

- **Session ownership:** Inbound callers get full phone memory, while the website archive only exposes calls initiated by that browser session and verified via the 4-digit pairing code.
- **No stored audio or transcripts:** Calls are never recorded; the in-memory transcript is discarded immediately after `finalize_call()` generates a short summary.
- **Cost & abuse guards:** Per-phone hourly/daily limits, per-session and per-IP daily limits (`outbound_attempts`), global daily call/minute caps, 15-minute call cap, and an env/DB `KILL_SWITCH`.
