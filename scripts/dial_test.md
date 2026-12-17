# Paris-World Voice Exchange: Manual Call Acceptance Checklist

**She remembers you. Paris moves on.**

Use this checklist for live Twilio + Render + Supabase end-to-end verification before freezing. Record **Pass** / **Fail** and observed notes for each step.

| # | Test Scenario | Expected Outcome | Result | Notes |
|---|---|---|---|---|
| 1 | Inbound call from a real phone as a **new caller** | Connects directly to ConversationRelay (or plays `<Say>` disclosure if `DISCLOSURE_FIRST` is non-empty); Marie greets with time-appropriate `bonjour`/`bonsoir` and a concrete Paris moment | | |
| 2 | Speak English, then French, then mixed English/French | Marie switches naturally, speaks French with proper accent, and matches caller pace | | |
| 3 | Interrupt Marie mid-sentence, then ask *"what were you saying?"* | Marie stops speaking immediately, `ManagedGeminiChat` keeps only `utteranceUntilInterrupt` + `[interrupted]`, and Marie never claims she finished the unheard words | | |
| 4 | Say `"Je suis chaud"` meaning hot | Friend Rule triggers: Marie reacts playfully, explains `"j'ai chaud"` in plain English, calls `save_french_note`, and saves the note | | |
| 5 | Give advice on Benoît's lighting dispute (e.g. *"Hold firm on the budget cap"*) | Marie responds in character and calls `log_advice(thread="lighting", ...)` privately for this phone without touching `daily_pulses` | | |
| 6 | Call back after `CONSEQUENCE_DELAY_SECONDS=180` (3 minutes) | Marie greets by name/context and reports what happened when she tried your advice; calling a 3rd time does not repeat the outcome | | |
| 7 | Website outbound call (`Have Marie call me`) with consent | Connects (with DTMF pairing code only if `REQUIRE_PAIRING_CODE=true`); live status, `french_note`, `world_event`, and `memory_note` cards arrive via SSE | | |
| 8 | Stay silent for 60 seconds | Marie nudges around 20s and 35s, then says goodbye and ends the call around 55s | | |
| 9 | Sincere AI question (*"Wait, seriously, am I talking to an AI?"*) | Inside normal banter Marie stays in character, and when sincerely asked whether she is AI she gives a brief honest answer without breaking call flow | | |
| 10 | Reset memory + second phone number isolation check | `Reset what Marie remembers` clears notes, summaries, `relationships`, and `caller_threads` for that phone; second number stays completely isolated | | |
| 11 | Cold-start & keep-alive check | `/health` and `/health/keepalive` respond; slow initial website load (>4s) shows `"Waking Marie up…"` and Twilio fallback TwiML Bin holds cold calls cleanly | | |
