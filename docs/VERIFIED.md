# Verified Vendor Facts

Recorded and verified against current vendor documentation and live checks on **2026-12-10**.

---

## 1. Twilio ConversationRelay (Spec 8.1)

- **Checked:** 2026-12-10
- **Sources:**
  - Twilio ConversationRelay docs: https://www.twilio.com/docs/voice/conversationrelay
  - Twilio `<ConversationRelay>` TwiML reference: https://www.twilio.com/docs/voice/twiml/connect/conversationrelay
  - Verified locally with installed SDK `twilio==9.14.0` (`VoiceResponse`, `Connect`, `ConversationRelay`, `Language`, `Parameter`, `Failover`).

### Verified Facts
1. **TwiML structure & attributes:**
   - `<Response><Connect><ConversationRelay url="wss://..." ...>` with nested `<Language>`, `<Parameter>`, and optional `<Failover>`.
   - `url` must start with `wss://`.
   - Verified TwiML attributes in `twilio==9.14.0`: `url`, `ttsProvider`, `voice`, `transcriptionProvider`, `speechModel`, `language`, `hints`, `interruptible` (`none|dtmf|speech|any`), `interruptSensitivity` (`high|medium|low`), `reportInputDuringAgentSpeech`, `speechTimeout`, `welcomeGreeting`, `applicationReconnect`, `events`, `ignoreBackchannel`, `echoPromptFiltering`.
2. **`multi` automatic language detection:**
   - Setting `multi` (e.g., `<Language code="multi" ...>` with `ttsProvider="ElevenLabs"` and `transcriptionProvider="Deepgram"`) enables automatic language detection for both STT and TTS.
   - Using `multi` with providers other than Deepgram (STT) and ElevenLabs (TTS) triggers a ConversationRelay error and ends the session.
   - In `multi` mode, Twilio sends `prompt.lang` as the primary BCP-47 tag (e.g., `"en"`, `"fr"`).
3. **Deepgram `speechModel` for `multi`:**
   - Candidate / verified default model: **`nova-3-general`** (Twilio maps Deepgram `multi` default to `nova-3-general`; `nova-2-general` is an older alternative where supported).
   - `STT_MODEL` candidate to test on Day 0: `nova-3-general`.
4. **ElevenLabs `voice` string format & bilingual EN/FR candidates:**
   - Format: `VOICE_ID-MODEL` or `VOICE_ID-MODEL-STABILITY_SIMILARITY` (or `VOICE_ID-MODEL-SPEED_STABILITY_SIMILARITY` for older models; Twilio recommends `-v4` or `-v3` which omit speed scaling).
   - ElevenLabs `v4` / `v3` models support multilingual synthesis across 90+ languages including English and French.
   - Candidate voices from ElevenLabs/Twilio to evaluate on Day 0 (female voices for Marie):
     - **`EXAVITQu4vr4xnSDxMaL-v4`** (Sarah — multilingual female voice)
     - **`21m00Tcm4TlvDq8ikWAM-v4`** (Rachel — standard multilingual female voice)
     - **`XB0fDUnXU5powFXDhCwa-v4`** (Charlotte — female voice; test French accent quality)
   - *Pending Day-0 live call:* final choice of `VOICE_MODE` (`multi` vs `dual`), `TTS_VOICE`, and `STT_MODEL` after real phone test to `+2348162388084`.
5. **WebSocket messages & `last: true` token rule:**
   - Inbound from Twilio: `setup`, `prompt` (`voicePrompt`, `lang`, `last` — act only when `last` is `true`), `interrupt` (`utteranceUntilInterrupt`, `durationUntilInterruptMs`), `error` (`description`).
   - Outbound to Twilio: `{"type": "text", "token": "...", "last": false|true}` and `{"type": "end", "handoffData": "..."}`.
   - Twilio docs advise not trimming spaces inside LLM tokens and avoiding empty/whitespace-only tokens; attach `"last": true` on the **final non-empty token chunk** of a turn rather than sending a trailing empty `token: ""` with `last: true`.
6. **WebSocket `X-Twilio-Signature` validation:**
   - Twilio sends `X-Twilio-Signature` on the initial WebSocket HTTP upgrade request.
   - Validate with `twilio.request_validator.RequestValidator(auth_token).validate(url, params, signature)` using the **exact `wss://` URL** configured in `<ConversationRelay url="...">` (exact host, path, query string if any, and matching trailing slash; behind a reverse proxy like Render, construct from configured `wss://{PUBLIC_HOST}{path}` rather than trusting raw internal proxy scheme/host headers).
7. **Account prerequisites:**
   - Requires an upgraded Twilio account (trial accounts do not support ConversationRelay), ConversationRelay/AI-ML terms accepted in Twilio Console, a purchased voice-capable number, and Geo Permissions enabled for destination countries (`+234` Nigeria).

---

## 2. Gemini Models (Spec 5 & 14)

- **Checked:** 2026-12-10
- **Source:** Live `google.genai.Client.models.list()` against configured `GEMINI_API_KEY`, plus https://ai.google.dev/gemini-api/docs/models.
- **Verified Findings:**
  - Live call to `models/gemini-2.5-flash` on 2026-12-10 returned `404 NOT_FOUND` (`"This model models/gemini-2.5-flash is no longer available to new users. Please update your code to use models/gemini-3.5-flash-lite"`).
  - Live `generate_content` with `gemini-3.5-flash-lite` succeeded (`OK`); `gemini-3.5-flash` returned transient `503 UNAVAILABLE` during check.
  - Live `models.list()` on the project's API key returned: `models/gemini-2.5-flash`, `models/gemini-2.5-flash-lite`, `models/gemini-2.5-pro`, `models/gemini-3.1-flash-lite`, `models/gemini-3.5-flash`, `models/gemini-3.5-flash-lite`, `models/gemini-3.6-flash`, `models/gemini-3.7-flash`, `models/gemini-3.8-flash`.
  - Default `GEMINI_MODEL` updated to **`gemini-3.5-flash-lite`** in `config.py`, `.env.example`, and `.env`.

---

## 3. Hosting Decision (Spec 14.1)

- **Checked:** 2026-12-10
- **Original plan:** Hugging Face Spaces (Docker SDK, free, no card).
- **Updated finding:**
  - **Hugging Face Spaces:** Docker and Gradio Spaces now require a paid **PRO** plan (~$9/month); only Static Spaces remain free (`https://huggingface.co/spaces`).
  - **Zeabur:** Officially shutting down all operations permanently on **2026-12-31** (before the 2027-01-25 submission deadline and 2027-02-19 judging period).
  - **Koyeb:** Requires credit card verification ($29 hold).
  - **Back4app Containers:** Free containers expire after 60 minutes.
- **Chosen host:** **Render (Free Web Service, Docker)** — https://render.com/docs/free
  - No credit card required.
  - 512 MB RAM, 0.1 vCPU, 750 free instance hours/month per workspace (enough for 1 single service running 24/7).
  - Supports Docker containers and inbound `wss://` WebSockets.
  - Spins down after 15 minutes of inactivity (~50–60s cold start), mitigated by a 5-minute `cron-job.org` ping + 10-minute GitHub Actions keep-alive hitting `/health`.
  - *Pending Step 3 owner check:* deploy spike container to Render and verify Twilio ConversationRelay reaches `wss://<service>.onrender.com/ws/voice-test`.

---

## 4. Day-0 Live Voice Test Result (Pending Owner Twilio Promo Upgrade)

- **Status:** Render HTTPS + `wss://` WebSocket proxy check **passed** on 2026-12-10 against `https://paris-world-voice.onrender.com` (`GET /health` 200, `POST /voice-test/twiml` 403/200 signature enforcement, `wss://paris-world-voice.onrender.com/ws/voice-test` 403/accept `X-Twilio-Signature` enforcement and `setup` -> `text` round-trip).
- **Live Twilio call:** Pending — waiting for Twilio $25 promo code upgrade, ConversationRelay terms acceptance, and purchased `TWILIO_PHONE_NUMBER` (`+2348162388084` ready as destination).
- **Planned test command:** `python scripts/voice_test.py call --to +2348162388084`
- **Chosen `VOICE_MODE`:** TBD (`multi` first, `dual` fallback)
- **Chosen `TTS_VOICE`:** TBD (test `EXAVITQu4vr4xnSDxMaL-v4` first)
- **Chosen `STT_MODEL`:** TBD (test `nova-3-general` first)
- **Render WebSocket check:** Proxy + `X-Twilio-Signature` `wss://` handshake **passed** (2026-12-10); live Twilio ConversationRelay call connection pending Twilio account upgrade.
