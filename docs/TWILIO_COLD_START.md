# Twilio Cold-Start Fallback (TwiML Bin)

Render's free plan sleeps after roughly 15 minutes with no inbound HTTP traffic. If a caller dials Marie while the backend is asleep, a cold start can take longer than Twilio's primary webhook timeout.

This fallback uses a Twilio-hosted **TwiML Bin** (zero extra hosting) to hold the call briefly while Render boots, then redirect Twilio back to `/api/twilio/inbound`.

## Steps in the Twilio Console

1. Open **Twilio Console** -> **Explore Products** -> **Developer Tools** -> **TwiML Bins** -> **Create new TwiML Bin** (`+`).
2. Name it `Marie Cold-Start Fallback`.
3. Paste this exact TwiML (replace `<PUBLIC_BASE_URL>` with your Render URL, e.g. `https://paris-world-voice.onrender.com`):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Say voice="Polly.Joanna">One moment, waking up the line to Paris.</Say>
  <Pause length="6"/>
  <Redirect method="POST">https://<YOUR-RENDER-HOST>/api/twilio/inbound</Redirect>
</Response>
```

4. Click **Create** and copy the TwiML Bin's URL.
5. Go to **Phone Numbers** -> **Manage** -> **Active Numbers** -> select Marie's Twilio number.
6. Under **Voice Configuration**:
   - Keep **A call comes in** set to `Webhook`: `https://<YOUR-RENDER-HOST>/api/twilio/inbound` (`HTTP POST`).
   - Set **Primary handler fails** (Fallback URL) to the **TwiML Bin** you just created (`HTTP POST`).
7. Click **Save configuration**.

## How it behaves

- **Warm backend:** `/api/twilio/inbound` answers immediately; the TwiML Bin is never used.
- **Cold backend:** Twilio's first POST to `/api/twilio/inbound` wakes Render and times out; Twilio immediately invokes the TwiML Bin, plays the brief line, pauses 6 seconds while Render finishes booting, and redirects `POST /api/twilio/inbound` cleanly into ConversationRelay.
