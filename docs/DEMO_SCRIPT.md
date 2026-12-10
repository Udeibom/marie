# Paris-World Voice Exchange: Demo Video Script (< 3 Minutes)

Target total runtime: **2:50** (under the 3-minute Devpost limit). Cut setup screens and dead air; show a real live call within the first 15 seconds.

| Time | Visual | Spoken / Action Script |
|---|---|---|
| **0:00 – 0:15** | Split screen: phone on speaker + browser showing **ParisWindow** | Dial Marie's Twilio number (or trigger outbound call). Twilio plays the brief AI disclosure, then Marie answers naturally in real time—bilingual greeting matching the Paris hour and weather. |
| **0:15 – 0:50** | Phone + **LiveCompanion** panel | Speak in mixed English & French. Interrupt Marie mid-sentence—she stops immediately and pivots. Say *"Je suis chaud"* meaning hot weather: Marie catches the double meaning under the Friend Rule, explains *"j'ai chaud"* gently, and a live French note card slides onto the web page via SSE without refreshing. |
| **0:50 – 1:20** | Browser scroll: **ParisWindow** & **ArchiveDrawer** (`Marie's stories`) | Show how Paris time (`Europe/Paris`), live Open-Meteo weather, Marie's schedule presence pill (e.g., in the Le Marais stairwell or at home near Père Lachaise), and today's persistent `daily_pulses` story stay synced across the call and website. |
| **1:20 – 1:50** | Hang up, check **What Marie remembers**, call again | Show the call summary and saved life fact appear after finalization. Call Marie a second time from the same number: she recognizes you by name and brings up what you talked about earlier. Demonstrate `"Reset what Marie remembers"` confirmation dialog. |
| **1:50 – 2:30** | `docs/ARCHITECTURE.md` diagram | Walk briefly through the Trinity architecture: **Son** (Twilio ConversationRelay `wss://` + TwiML + sentence chunking + barge-in), **Father** (Paris world clock/weather/pulse + Gemini 3.5 Flash-Lite streaming & 3 validated tools + Supabase memory), **Holy Ghost** (HttpOnly session cookie + pairing-code ownership + Postgres-backed SSE). |
| **2:30 – 2:50** | Browser top view + URL/phone card | Show Marie's public phone number and live Render URL so judges can call or click **"Have Marie call me"** directly. Close with MIT license & GitHub repository link. |
