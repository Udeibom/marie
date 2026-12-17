# Paris-World Voice Exchange

**She remembers you. Paris moves on.**

Call Marie Moreau (28, living near Père Lachaise, working at a Le Marais art foundation) on a real phone line to chat in English and French, build a live French notebook, and watch her Paris world keep moving between calls.

> **Honest AI Disclosure:** Paris-World is an interactive fiction powered by AI. The website displays the AI disclosure in the hero, privacy section, and outbound consent checkbox before every web-initiated call; optional spoken Twilio `<Say>` disclosures (`DISCLOSURE_FIRST`, `DISCLOSURE_RETURNING`) are configurable in environment variables. Inside the conversation, Marie stays in character by default, while `soul.py` follows your configured identity rule (`never break fiction` in the current branch—see `docs/AI_DISCLOSURE.md`).

---

## Product Overview & Premise

Marie lives on **real Paris time (`Europe/Paris`)** and **real Paris weather**:
- Her weekday commute, stairwell breaks away from demanding photographer Benoît, evening walks, Saturday trips to help her pregnant friend Inès in Vincennes, and Sunday evening reflections all shift automatically with Paris time.
- A persistent daily micro-event and journal post (`daily_pulses`) move her story forward at most one step per day across callers.
- During a call, Marie follows the **Friend Rule**: conversation comes first; she only corrects French mistakes that change meaning, cause confusion, or create accidental double meanings (like *"je suis chaud"* vs *"j'ai chaud"*), speaking a brief explanation and pushing a live French note card to your browser without breaking flow.

---

## Architecture: Father, Son, Holy Ghost

One FastAPI process, one React SPA, and one Supabase Postgres database—organized into three code pillars communicating via typed Pydantic contracts in `backend/app/contracts.py`:

```
Caller Phone ──PSTN──► Twilio ConversationRelay (WSS) ──► Son (/ws/conversation, /api/twilio/*)
                                                               │   Gemini streaming + 3 tools
Browser (React) ◄──SSE── /api/events ◄── browser_events ───────┤   Father (pulse, soul, memory, tools)
Browser ──REST──► /api/* (Holy Ghost) ─────────────────────────┴──► Supabase Postgres (7 RLS tables)
```

- **Father (`backend/app/father/`)**: Real Paris world state (`pulse.py`), 7-section soul prompt (`soul.py`), caller memory & idempotent finalization (`memory.py`), and 3 Pydantic-validated Gemini tools (`tools.py`: `save_french_note`, `update_caller_fact`, `end_call`).
- **Son (`backend/app/son/`)**: Twilio signature-verified webhooks & outbound calls (`gateways.py`), TwiML & `clean_for_tts()` (`voice.py`), forward-only lifecycle machine (`lifecycle.py`), and the ConversationRelay WebSocket loop with 120-char sentence chunking, interruptions, silence nudges, and fallbacks (`stream.py`).
- **Holy Ghost (`backend/app/holy_ghost/`, `frontend/`)**: Anonymous HttpOnly `pw_session` cookie (`sessions.py`), REST API & Postgres-backed SSE (`bridge.py`), and the *L'Heure Bleue* React UI (`ParisWindow`, `LiveCompanion`, `ArchiveDrawer`).

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full diagram.

---

## Stack

- **Backend:** Python 3.12, FastAPI, Uvicorn (`--workers 1`), Pydantic v2, `twilio`, `google-genai` (`gemini-3.5-flash-lite`), `supabase`, `httpx`, `pytest`
- **Frontend:** React 18, TypeScript, Vite, Tailwind CSS, `lucide-react`, Vitest
- **Database:** Supabase Postgres (free tier, 7 RLS-locked tables)
- **Voice:** Twilio Programmable Voice & ConversationRelay (`Deepgram` STT + `ElevenLabs` TTS)
- **Weather:** Open-Meteo (`https://api.open-meteo.com/v1/forecast`, 30-minute cache, graceful fallback)
- **Hosting:** Single-container Docker service on Render Free Web Service

---

## Repository Structure

```
.
├── Dockerfile
├── render.yaml
├── LICENSE
├── README.md
├── SPECIFICATION.md
├── IMPLEMENTATION_PLAN.md
├── .github/workflows/keepalive.yml
├── backend/
│   ├── .env.example
│   ├── requirements.txt
│   └── app/
│       ├── config.py
│       ├── contracts.py
│       ├── db.py
│       ├── main.py
│       ├── father/{pulse.py, soul.py, memory.py, tools.py}
│       ├── son/{voice.py, lifecycle.py, gateways.py, stream.py}
│       └── holy_ghost/{sessions.py, bridge.py}
├── frontend/
│   ├── package.json
│   └── src/
│       ├── App.tsx
│       ├── hooks/useEvents.ts
│       ├── lib/api.ts
│       └── components/{ParisWindow.tsx, LiveCompanion.tsx, ArchiveDrawer.tsx}
├── database/migrations/0001_init.sql
├── docs/{VERIFIED.md, ARCHITECTURE.md, COVERAGE.md, DEMO_SCRIPT.md, DEVPOST.md}
├── scripts/{migrate_db.py, voice_test.py, dial_test.md}
└── tests/backend/
```

---

## Setup

### 1. External Accounts & Keys
1. **Twilio:** Create an account, redeem the hackathon $25 promo code under **Billing** to upgrade from Trial (required for ConversationRelay), accept the **ConversationRelay / AI-ML terms** (*Voice > Settings > Privacy & Security*), buy a voice-capable number, and enable **Geo Permissions** for your destination countries (e.g. `+234`).
2. **Google AI Studio:** Create a free-tier `GEMINI_API_KEY` (active model verified Dec 2026: `gemini-3.5-flash-lite`).
3. **Supabase:** Create a free project, copy `SUPABASE_URL` and the **secret / service-role key** (`SUPABASE_SERVICE_ROLE_KEY`).
4. **Apply the database schema:** Run `database/migrations/0001_init.sql` in the Supabase **SQL Editor** (and if running via Management API, grant `service_role` usage/table/sequence privileges on `public`), then verify:
   ```bash
   PYTHONPATH=backend .venv/bin/python scripts/migrate_db.py --check
   ```
5. **Configure environment:** Copy `backend/.env.example` to `backend/.env`, generate `APP_SECRET_KEY`:
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
   and fill in all required variables. Never commit `backend/.env`.

---

## Local Run

### Backend
```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
Check health: `curl http://localhost:8000/health`

### Frontend (Development)
```bash
cd frontend
npm install
npm run dev
```
Open `http://localhost:5173` (Vite proxies `/api` and `/ws` to port `8000`).

### Production Static Build (Single Process)
```bash
cd frontend && npm run build && cd ..
PYTHONPATH=backend .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 10000 --workers 1
```

### Tunnel for Local Twilio Webhooks
Expose port `8000` over HTTPS/WSS with `cloudflared` or `ngrok`, set `PUBLIC_BASE_URL` in `backend/.env` to the tunnel URL, and point your Twilio phone number's Voice webhook (`POST`) to:
`https://<your-tunnel>/api/twilio/inbound`

---

## Deployment (Render Free Web Service)

- **Host:** Single Docker container on Render Free Web Service (`Dockerfile` + `render.yaml`, 512 MB RAM, 750 free hours/month per workspace — keep only one free web service in the workspace).
- **Important:** Use `--workers 1` because live `CallSession` state lives in process memory.
- **Sleep mitigation (required):** Render free services spin down after **15 minutes** without traffic (~50–60s cold start, too slow for Twilio webhooks). Keep it warm with:
  1. **cron-job.org** pinging `GET https://<service>.onrender.com/health` every **5 minutes**.
  2. **`.github/workflows/keepalive.yml`** pinging `/health` every **10 minutes** (configure GitHub repo variable `PUBLIC_BASE_URL`).
  3. Cold-start log lines (`Cold start: Paris-World backend initializing...`) in Render logs to verify no unintended sleeps occur.
- Set your Twilio number's Voice webhook (`POST`) to `https://<service>.onrender.com/api/twilio/inbound`.
- *(Note: Fly.io is not used; Hugging Face Docker Spaces moved to paid PRO and Zeabur announced shutdown for Dec 31, 2026.)*

---

## Testing

### Backend
```bash
.venv/bin/pytest -v
```
*(Live Supabase integration test runs automatically when `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` are configured and reachable; external Twilio REST, Gemini, and Open-Meteo calls are mocked in unit/integration tests.)*

### Frontend
```bash
cd frontend && npm test && npm run build
```

---

## Privacy, Processors & Cost Controls

- **Data stored:** Caller name, city, French level, up to 15 non-sensitive `life_facts`, short call summaries, French notes, hashed browser session tokens, and hashed outbound rate-limit records (`outbound_attempts`). **No audio recordings and no full call transcripts are stored.**
- **Third-party processors:** Twilio Programmable Voice & ConversationRelay, Deepgram (STT), ElevenLabs (TTS), Google Gemini free tier (per Google's free-tier terms, prompts sent to the free tier may be used by Google to improve products — never send secrets or raw credentials), Supabase (Postgres storage), and Render (container hosting).
- **Cost & abuse controls:**
  - Outbound limits (`outbound_attempts`): `OUTBOUND_CALL_LIMIT_PER_HOUR` (default `3`), 6/day per phone hash, 5/day per browser session, 10/day per IP hash.
  - Global daily caps: `GLOBAL_DAILY_CALL_LIMIT` (default `60`) and `GLOBAL_DAILY_MINUTES_LIMIT` (default `240`).
  - Per-call cap: `MAX_CALL_DURATION_SECONDS` (default `900` / 15 min) and `MAX_CONCURRENT_CALLS` (default `3`).
  - Optional country allowlist (`OUTBOUND_ALLOWED_COUNTRY_CODES`) and immediate `KILL_SWITCH` (env var or DB flag).
  - Twilio cost per minute: *pending live call measurement in Twilio Console once promo credit is active.*

---

## What Was Tested & What Was Not Tested

- **Tested (verified):**
  - Full automated backend test suite (`pytest`) covering config validation, Supabase schema & live CRUD, TwiML generation & signature enforcement, `clean_for_tts`, Paris time/DST/schedule/weather fallback, Gemini `gemini-3.5-flash-lite` daily pulse generation & fallback, 7-section soul prompt, memory isolation & reset, all 3 tool validators/caps, ConversationRelay WebSocket loop (mocked Gemini/Twilio WS for setup, chunking, interrupt, tool call, `end_call`, 3-failure goodbye, silence timer, reconnect), idempotent call finalization race, browser sessions, pairing ownership, SSE replay/isolation, and rate limits/kill switch.
  - Full frontend Vitest suite (`npm test`) and TypeScript + Vite production build (`npm run build`).
  - Live Render deployment check (`https://paris-world-voice.onrender.com/health` HTTP 200, `/voice-test/twiml` signature check, and `wss://paris-world-voice.onrender.com/ws/voice-test` `X-Twilio-Signature` handshake).
- **Not yet tested (pending owner Twilio $25 promo upgrade & purchased number):**
  - Live PSTN phone calls (`scripts/voice_test.py call --to +2348162388084` Day-0 voice/accent verification and the manual checklist in [`scripts/dial_test.md`](scripts/dial_test.md)).
  - Final `VOICE_MODE` (`multi` vs `dual`), `TTS_VOICE`, and `STT_MODEL` tuning on real cellular audio, and measured Twilio cost/minute.

---

## Known Limitations

- Single-worker in-memory `CallSession` state (`--workers 1`) means a Render container restart drops any call currently in progress.
- Free-tier Gemini rate limits or transient 503s fall back to in-character filler/fallback lines (`stream.py`) or deterministic daily pulses (`pulse.py`).
- Render Free Web Service sleeps after 15 minutes without keep-alive pings.

---

## License

[MIT](LICENSE)
