# Devpost Submission Draft (Track 2)

**She remembers you. Paris moves on.**

## Inspiration
Language apps drill vocabulary cards in isolation, while real fluency comes from talking with someone whose own day keeps moving even when you hang up. **Paris-World Voice Exchange** asks: what if practising French meant calling a fictional Parisian friend—Marie Moreau, 28, working at a Le Marais art foundation—who lives on real Paris time and weather, has her own ongoing dilemmas, remembers your life and promises, and reports back later on what happened when she acted on your advice?

## What it does
- **Phone-first bilingual companion:** Call Marie directly on her PSTN phone number or click **"Have Marie call me"** on the website (with E.164 validation, explicit AI-call consent, and config-driven 4-digit DTMF pairing when enabled).
- **She remembers you:** Beyond facts and call summaries, Marie tracks open conversational loops, mutual promises, and rapport (`relationships`), plus French corrections under **The Friend Rule**—correcting only meaning-changing slips or double entendres and pushing live French note, thread, and `"Marie noted…"` cards to verified web sessions over SSE.
- **Paris moves on:** A deterministic world engine (`Europe/Paris`) drives Marie's schedule, book progress (*La Vie devant soi*), Benoît's exhibition lighting dispute, Inès's pregnancy/birth timeline, and occasional texts from Lucas—and when you give Marie concrete advice about the lighting dispute (`log_advice`), she acts on it in character and tells you how it went when you call back after 3 minutes (`CONSEQUENCE_DELAY_SECONDS=180`) without altering the shared global world for other callers.

## How Twilio ConversationRelay powers it
Twilio ConversationRelay (`<Connect><ConversationRelay>`) bridges PSTN audio to our FastAPI WebSocket loop (`/ws/conversation`) using Deepgram STT (`multi` auto-language detection) and ElevenLabs multilingual TTS:
- **App-owned streaming & barge-in (`ManagedGeminiChat`):** Instead of relying on the SDK's buffered chat history, our application owns Gemini's `Content` list. When a caller interrupts Marie mid-sentence, generation cancels immediately and only `utteranceUntilInterrupt` (plus `[interrupted]`) is committed alongside paired tool calls/responses.
- **Low-latency sentence chunking:** Gemini responses stream token-by-token, flush on sentence boundaries or 120-character word boundaries, sanitize markdown/stage directions via `clean_for_tts()`, and deliver `"last": true` cleanly with a warmed `genai.Client` and bounded parallel setup loaders.
- **Cold-start resilience:** Render Free sleeps after ~15 minutes of inactivity, so we pair a 5-minute GitHub Actions keep-alive (with retry), `/health/keepalive` telemetry, a website `"Waking Marie up…"` state, and a Twilio TwiML Bin fallback URL.

## Architecture & What's Original
Inside one FastAPI process + React SPA + Supabase Postgres database, the codebase follows a clean **Father / Son / Holy Ghost** separation:
1. **Father (`father/`)**: Deterministic Paris world engine (`world.py`), real Paris clock/weather/schedule (`pulse.py`), per-call agency (`agenda.py`), concrete opening hooks (`opening.py`), mid-call events (`events.py`), relationship memory (`relationship.py`), private caller consequences (`consequences.py`), dynamic prompt builder (`soul.py`), atomic finalizer (`memory.py`), and 4 Pydantic-validated tools (`save_french_note`, `update_caller_fact`, `end_call`, `log_advice`).
2. **Son (`son/`)**: Signed Twilio HTTP webhooks (`X-Twilio-Signature` verified), TwiML, forward-only lifecycle machine, `ManagedGeminiChat`, and the ConversationRelay WebSocket loop with silence nudges and failure fallbacks.
3. **Holy Ghost (`holy_ghost/`, `frontend/`)**: Anonymous SHA-256-hashed `pw_session` cookies, verified-session ownership isolation, Postgres-backed SSE (`Last-Event-ID` replay), and full memory reset across all caller-specific tables.

## Built With
Python 3.12, FastAPI, Uvicorn, Pydantic v2, Twilio Programmable Voice & ConversationRelay (Deepgram STT, ElevenLabs TTS), Google Gemini (`google-genai`), Supabase Postgres, React 18, TypeScript, Vite, Tailwind CSS, Vitest, Pytest, Docker, Render.
