# Devpost Submission Draft (Track 2)

## Inspiration
Language apps drill vocabulary cards in isolation, while real fluency comes from talking with someone whose own day keeps moving even when you hang up. **Paris-World Voice Exchange** asks: what if practising French meant calling a fictional Parisian friend—Marie Moreau, 28, working at a Le Marais art foundation—who lives on real Paris time and weather, remembers your life, and only corrects the French mistakes that actually matter?

## What it does
- **Phone-first bilingual companion:** Call Marie directly on her PSTN phone number or click **"Have Marie call me"** on the website (with E.164 validation, explicit AI-call consent, and a 4-digit DTMF pairing code).
- **Live Paris Window:** The web companion shows the real `Europe/Paris` clock, live Paris weather (with CSS rain when it drizzles), Marie's schedule-driven presence pill, and her persistent daily micro-event.
- **The Friend Rule & Live French Notes:** Marie prioritizes real conversation over grammar nitpicking, correcting only meaning-changing slips or double entendres (like *"je suis chaud"* vs *"j'ai chaud"*). Each correction pushes a live French note card onto the website over SSE while she keeps talking.
- **Persistent, Private Memory:** After each call, an atomic finalizer summarizes the conversation, extracts safe non-sensitive facts, and discards the transcript—while the browser archive lets verified callers review their French notebook (with `fr-FR` playback), inspect what Marie remembers, or wipe it completely.

## How Twilio ConversationRelay powers it
Twilio ConversationRelay (`<Connect><ConversationRelay>`) bridges PSTN audio to our FastAPI WebSocket loop (`/ws/conversation`) using Deepgram STT (`multi` auto-language detection) and ElevenLabs multilingual TTS:
- **Disclosure first, character inside:** Every call begins with a Twilio `<Say>` AI-voice disclosure before `<ConversationRelay>` connects, so Marie never breaks character mid-call.
- **Low-latency sentence chunking:** Gemini responses stream token-by-token, flush on sentence boundaries or 120-character word boundaries, sanitize markdown/stage directions via `clean_for_tts()`, and deliver `"last": true` cleanly.
- **Natural interruptions & lifecycle:** `interrupt` events cancel in-flight Gemini generation immediately and record `utteranceUntilInterrupt` with an internal `[interrupted]` marker; `end_call` waits for speech completion before sending `{"type": "end"}` and a Twilio REST backstop.

## Architecture & What's Original
Inside one FastAPI process + React SPA + Supabase Postgres database, the codebase follows a clean **Father / Son / Holy Ghost** separation:
1. **Father (`father/`)**: Real Paris world state (clock, Open-Meteo weather, schedule, persistent Gemini daily pulse), 7-section soul prompt, memory, and 3 Pydantic-validated tools (`save_french_note`, `update_caller_fact`, `end_call`).
2. **Son (`son/`)**: Signed Twilio HTTP webhooks (`X-Twilio-Signature` verified), TwiML, forward-only lifecycle machine, and the ConversationRelay WebSocket loop with silence nudges and failure fallbacks.
3. **Holy Ghost (`holy_ghost/`, `frontend/`)**: Anonymous SHA-256-hashed `pw_session` cookies, pairing-code ownership isolation (so nobody can look up another phone number's archive), and Postgres-backed SSE (`Last-Event-ID` replay).

## Challenges & What we verified
- **Voice & host verification:** Verified ConversationRelay `multi` rules (`Deepgram` + `ElevenLabs`), WebSocket `X-Twilio-Signature` validation over `wss://`, and updated `GEMINI_MODEL` to `gemini-3.5-flash-lite` after testing live model availability.
- **No-card hosting pivot:** When Hugging Face Docker Spaces moved to paid PRO and Zeabur announced its Dec 31, 2026 shutdown, we adapted to a single-container Render Free Web Service with a dual keep-alive plan (`cron-job.org` + GitHub Actions) and verified live `/health` and `wss://` proxy handshakes.

## Built With
Python 3.12, FastAPI, Uvicorn, Pydantic v2, Twilio Programmable Voice & ConversationRelay (Deepgram STT, ElevenLabs TTS), Google Gemini (`google-genai`), Supabase Postgres, React 18, TypeScript, Vite, Tailwind CSS, Vitest, Pytest, Docker, Render.
