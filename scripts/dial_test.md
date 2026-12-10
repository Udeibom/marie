# Paris-World Voice Exchange: Manual Call Acceptance Checklist

Use this checklist for Step 17 (once the Twilio $25 promo code is redeemed, ConversationRelay terms are accepted, and a Twilio number is purchased). Record **Pass** / **Fail** and observed notes for each step.

| # | Test Scenario | Expected Outcome | Result | Notes |
|---|---|---|---|---|
| 1 | Inbound call from a real phone as a **new caller** | Twilio `<Say>` plays first-time disclosure; Marie greets with time-appropriate `bonjour`/`bonsoir` anchor | | |
| 2 | Speak English, then French, then mixed English/French | Marie switches naturally, speaks French with proper accent, and matches caller pace | | |
| 3 | Interrupt Marie mid-sentence | Marie stops speaking immediately, keeps only what was spoken before interruption, and responds to new input | | |
| 4 | Say `"Je suis chaud"` meaning hot | Friend Rule triggers: Marie reacts playfully, explains `"j'ai chaud"` in plain English, calls `save_french_note`, and saves the note | | |
| 5 | Call again from the same number | Returning-caller disclosure plays; Marie greets by name/city/previous summary without sounding robotic | | |
| 6 | Website outbound call (`Have Marie call me`) with consent and pairing code | Pairing code enters via DTMF keypad; live status updates (`Calling` -> `Connected`); live French note card slides in via SSE | | |
| 7 | Stay silent for 60 seconds | Marie nudges around 20s and 35s, then says goodbye and ends the call around 55s | | |
| 8 | Abusive or persistent boundary-violating input | One firm warning on first sexual/creepy offense; goodbye + `end_call` hang-up on repeat or hate/abuse; summary saved once | | |
| 9 | Temporarily disable `GEMINI_API_KEY` | Marie speaks graceful fallback line; after 3 consecutive failures, says goodbye and hangs up cleanly | | |
| 10 | Second phone number isolation check | Second number gets new-caller greeting and cannot read or reset the first caller's memory | | |
| 11 | ParisWindow & idle keep-alive check | ParisWindow matches real Paris time, weather, schedule pill, and journal; Render responds after >15 min idle | | |
