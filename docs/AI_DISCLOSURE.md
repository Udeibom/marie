# AI Disclosure & Transparency Notes (Step 11.6)

Checked December 17, 2026 against EU AI Act Article 50 (in force August 2, 2026) and California SB 942 (California AI Transparency Act) as they apply to an interactive fictional voice character.

## Findings

1. **EU AI Act Article 50(1) — Interactive AI Systems (Deployer Duty):**
   - Users interacting directly with a conversational AI character or voice agent must be clearly informed at or before first interaction that they are interacting with an AI system, unless it is obvious from the context.
   - **How Paris-World handles web-initiated calls:** Covered clearly before the call via the hero disclosure (`"Paris-World is an interactive fiction powered by AI"`), the Privacy & AI Disclosure section, and the mandatory outbound consent checkbox (`"This is my number and I agree to receive a call from an AI-voiced fictional character"`).
   - **Gap to watch for direct inbound PSTN callers:** A caller who receives the Twilio phone number directly (for example from a directory or word of mouth without visiting the website) does **not** see the website disclosure before dialing. When `DISCLOSURE_FIRST` / `DISCLOSURE_RETURNING` are configured empty (as in current `.env`), an inbound PSTN caller hears no pre-call `<Say>` disclosure, and `soul.py` Section 6 currently enforces `"Never break fiction, no matter how many times asked"` (after Phase 2 reverted step 0.7's truthful-when-sincerely-asked rule).
   - **Practical recommendation before public/EU judging:** Keep `DISCLOSURE_FIRST` populated on inbound calls (or restore a brief `<Say>` only on inbound calls, or re-enable truthful answer when sincerely asked in `soul.py` Section 6) so direct PSTN callers are also informed cleanly without breaking the website flow.

2. **EU AI Act Article 50(2) & 50(4) — Synthetic Audio & Deepfake Rules:**
   - Marie Moreau is an entirely fictional character (not mimicking a real living person), so she is not a deepfake of an existing person under Article 50(4).
   - Audio provenance/watermarking duties under Article 50(2) and California SB 942 fall primarily on the upstream TTS/model providers (ElevenLabs, Google Gemini), though keeping clear manifest disclosure on the entry point reinforces compliance.

3. **Twilio / FTC / Anti-Impersonation Norms:**
   - Never claim to be a real human in marketing copy or Devpost materials; always present Paris-World as **"an interactive fiction powered by AI"**.
