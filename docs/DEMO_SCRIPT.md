# Paris-World Voice Exchange: Demo Video Script (< 3 Minutes)

**She remembers you. Paris moves on.**

Target total runtime: **2:45** (under the 3-minute Devpost limit). No setup screens, no dead air—start with a live call inside the first 10 to 15 seconds.

| Time | Visual | Spoken / Action Script |
|---|---|---|
| **0:00 – 0:15** | Split screen: phone on speaker + browser showing **ParisWindow** | Click **"Have Marie call me"** (or dial Marie's Twilio number directly; pairing code only if `REQUIRE_PAIRING_CODE=true`). Marie picks up in real time with a concrete Paris opening matching the local hour, weather, and today's exhibition lighting drama. |
| **0:15 – 0:50** | Phone + **LiveCompanion** panel | Interrupt Marie mid-sentence—she stops immediately and pivots honestly using `utteranceUntilInterrupt`. Say *"Je suis chaud"* meaning hot weather: under **The Friend Rule**, Marie gently explains *"j'ai chaud"* while a **Live French Note** card slides into the browser via SSE alongside today's Paris threads and `"Marie noted…"` cards. |
| **0:50 – 1:25** | Phone + **LiveCompanion** | Marie brings up Benoît demanding expensive warm tungsten spots at the Le Marais foundation. Give her concrete advice (e.g. *"Hold firm on the budget cap and show him the electrical circuit limit"*). Marie reacts in character and logs the advice privately via `log_advice`. Hang up cleanly. |
| **1:25 – 1:55** | **ParisWindow** & **ArchiveDrawer** (`What Marie remembers`, `Marie's stories`) | Show the synchronized Paris clock, weather, today's world headline events, saved French note with `fr-FR` audio playback, and open conversational threads/loops. Wait past the 3-minute consequence delay (`CONSEQUENCE_DELAY_SECONDS=180`; or trim cleanly in editing). |
| **1:55 – 2:25** | Second live call on speaker | Call Marie back from the same number. She remembers your name and immediately reports what happened when she acted on your lighting advice (and only reports it once, privately to you—never altering the shared world for other callers). |
| **2:25 – 2:45** | `docs/ARCHITECTURE.md` + browser hero | 20-second wrap on the Father / Son / Holy Ghost architecture, `ManagedGeminiChat` interruption handling, MIT license, and the live URL / phone number for judges to call. |
