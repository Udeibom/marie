# Specification Coverage Matrix (Sections 2 to 15)

| Spec Section | Topic | Implementation | Automated Tests / Step Verification | Status |
|---|---|---|---|---|
| 2, 2.1, 2.2 | Marie Moreau character bible, schedule, AI disclosure, boundaries | `backend/app/father/soul.py`, `backend/app/father/pulse.py`, `backend/app/son/voice.py` | `tests/backend/test_step4.py`, `tests/backend/test_step5.py`, `tests/backend/test_step6.py` | Covered (unit + integration) |
| 3, 4 | Scope & Trinity architecture boundaries | `backend/app/contracts.py`, `father/`, `son/`, `holy_ghost/` | Verified across `tests/backend/test_step2.py`–`test_step10.py` | Covered |
| 5 | Stack (`FastAPI`, `google-genai`, `supabase`, `twilio`, `React 18`, `Vite`, `Tailwind`, `Vitest`) | `backend/requirements.txt`, `frontend/package.json` | Fresh venv install + `npm install` + `pytest` + `vitest` | Covered |
| 6 | Repository layout | Repo root, `backend/app/`, `frontend/src/`, `database/`, `scripts/`, `docs/`, `tests/` | Step 1 scaffold + file tree | Covered |
| 7.1 | Father living world (`pulse.py`: Paris TZ, Open-Meteo 30m cache, schedule, daily pulse, maintenance) | `backend/app/father/pulse.py`, `backend/app/main.py` | `tests/backend/test_step5.py` + live Gemini 3.5 Flash-Lite pulse run | Covered |
| 7.2 | Father soul prompt (7 sections, spoken rules, Friend Rule, anchors) | `backend/app/father/soul.py` | `tests/backend/test_step6.py` | Covered |
| 7.3 | Father memory & idempotent finalization (`memory.py`) | `backend/app/father/memory.py` | `tests/backend/test_step6.py`, `tests/backend/test_step8.py` | Covered |
| 7.4 | Father Gemini tools (`save_french_note`, `update_caller_fact`, `end_call`) | `backend/app/father/tools.py` | `tests/backend/test_step6.py`, `tests/backend/test_step7.py` | Covered |
| 8.1, 8.2 | ConversationRelay verified facts, `voice.py`, `clean_for_tts`, Day-0 spike | `docs/VERIFIED.md`, `scripts/voice_test.py`, `backend/app/son/voice.py` | `tests/backend/test_step3.py`, `tests/backend/test_step4.py`, Render `wss://` check (`2026-12-10`); **live PSTN call pending Twilio promo upgrade** | Partially covered (live PSTN call pending owner promo code) |
| 8.3 | Son ConversationRelay WebSocket loop (`stream.py`) | `backend/app/son/stream.py` | `tests/backend/test_step7.py`, `tests/backend/test_step14.py` | Covered (mocked Gemini/Twilio WS); live call pending Step 17 |
| 8.4, 8.5 | Twilio HTTP gateways & forward-only call lifecycle | `backend/app/son/gateways.py`, `backend/app/son/lifecycle.py` | `tests/backend/test_step4.py`, `tests/backend/test_step8.py`, `tests/backend/test_step14.py` | Covered (mocked Twilio REST); live webhook pending Step 17 |
| 9.1–9.4 | Holy Ghost sessions, ownership rules, REST endpoints, SSE events | `backend/app/holy_ghost/sessions.py`, `backend/app/holy_ghost/bridge.py`, `backend/app/son/gateways.py` | `tests/backend/test_step9.py`, `tests/backend/test_step14.py` | Covered |
| 10 | Database schema (`0001_init.sql`, 7 tables, RLS, startup check, query helpers) | `database/migrations/0001_init.sql`, `backend/app/db.py`, `scripts/migrate_db.py` | `tests/backend/test_step2.py` (including live Supabase CRUD) | Covered |
| 11 | Shared contracts & uniform error envelope | `backend/app/contracts.py`, `backend/app/main.py` | `tests/backend/test_step1.py`, `tests/backend/test_step2.py` | Covered |
| 12 | Security, privacy, cost controls, kill switch, log masking | `backend/app/son/gateways.py`, `backend/app/db.py`, `backend/app/main.py` | `tests/backend/test_step10.py`, secret grep | Covered |
| 13 | Frontend (`L'Heure Bleue`, `ParisWindow`, `LiveCompanion`, `ArchiveDrawer`, `useEvents`) | `frontend/src/*` | `frontend/src/test/*.test.tsx`, `npm run build` | Covered |
| 14 | Container, Render Free Web Service deployment, keep-alive plan | `Dockerfile`, `render.yaml`, `.github/workflows/keepalive.yml` | Render live `/health` + `wss://` verified; **full app redeploy + cron-job.org after build** | Covered (Step 15 finalizing) |
| 15 | Cross-cutting & acceptance tests | `tests/backend/test_step14.py`, `scripts/dial_test.md` | Automated suite passes; **9-step manual call checklist pending Twilio promo upgrade** | Partially covered (manual PSTN run pending Step 17) |
