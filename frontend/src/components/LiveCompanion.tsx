import { FormEvent, useEffect, useId, useRef, useState } from "react";
import { Check, Copy, PhoneCall, PhoneOff, RefreshCw } from "lucide-react";
import {
  ApiError,
  type BrowserEvent,
  type CurrentCallResponse,
  type FrenchNote,
  type PublicConfigResponse,
  isValidE164,
  requestOutboundCall,
} from "../lib/api";
import type { EventStreamState } from "../hooks/useEvents";

interface LiveCompanionProps {
  config: PublicConfigResponse | null;
  currentCall: CurrentCallResponse | null;
  events: BrowserEvent[];
  connectionState: EventStreamState;
  onCallInitiated: () => void;
}

type UiCallPhase =
  | "idle"
  | "calling"
  | "ringing"
  | "connected"
  | "ended"
  | "busy"
  | "no-answer"
  | "failed";

function mapStatusToPhase(status: string | null | undefined): UiCallPhase {
  switch (status) {
    case "initiated":
      return "calling";
    case "ringing":
      return "ringing";
    case "answered":
    case "active":
      return "connected";
    case "completed":
      return "ended";
    case "busy":
      return "busy";
    case "no-answer":
    case "no_answer":
      return "no-answer";
    case "failed":
      return "failed";
    default:
      return "idle";
  }
}

function formatDuration(seconds: number): string {
  const mins = String(Math.floor(seconds / 60)).padStart(2, "0");
  const secs = String(seconds % 60).padStart(2, "0");
  return `${mins}:${secs}`;
}

export function LiveCompanion({
  config,
  currentCall,
  events,
  connectionState,
  onCallInitiated,
}: LiveCompanionProps) {
  const phoneInputId = useId();
  const phoneHintId = useId();
  const phoneErrorId = useId();
  const consentId = useId();
  const consentErrorId = useId();
  const phoneInputRef = useRef<HTMLInputElement>(null);
  const consentRef = useRef<HTMLInputElement>(null);

  const [phone, setPhone] = useState("");
  const [phoneTouched, setPhoneTouched] = useState(false);
  const [phoneError, setPhoneError] = useState<string | null>(null);
  const [consent, setConsent] = useState(false);
  const [consentError, setConsentError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [copied, setCopied] = useState(false);
  const [pairingCode, setPairingCode] = useState<string | null>(null);
  const [phase, setPhase] = useState<UiCallPhase>(() =>
    mapStatusToPhase(currentCall?.status)
  );
  const [connectedSeconds, setConnectedSeconds] = useState(0);

  // Sync initial call state from /api/calls/current
  useEffect(() => {
    if (currentCall?.status) {
      setPhase(mapStatusToPhase(currentCall.status));
    }
  }, [currentCall?.status]);

  // Apply incoming SSE call events
  useEffect(() => {
    for (const ev of events) {
      if (ev.type === "call_status") {
        setPhase(mapStatusToPhase(ev.payload.status));
      } else if (ev.type === "call_started") {
        setPhase("connected");
      } else if (ev.type === "call_ended") {
        setPhase("ended");
      }
    }
  }, [events]);

  // Duration timer while connected
  useEffect(() => {
    if (phase !== "connected") {
      if (phase === "idle" || phase === "calling") {
        setConnectedSeconds(0);
      }
      return;
    }
    const timer = window.setInterval(() => {
      setConnectedSeconds((prev) => prev + 1);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [phase]);

  const liveNotes: FrenchNote[] = events
    .filter((ev): ev is Extract<BrowserEvent, { type: "french_note" }> => ev.type === "french_note")
    .map((ev) => ev.payload);
  const latestThreeNotes = liveNotes.slice(-3).reverse();

  const validatePhoneValue = (value: string): string | null => {
    const trimmed = value.trim();
    if (!trimmed) {
      return "Enter your phone number in international format, e.g. +2348012345678.";
    }
    if (!isValidE164(trimmed)) {
      return "Use E.164 format starting with + and country code, e.g. +2348012345678.";
    }
    return null;
  };

  const handleCopyPhone = async () => {
    if (!config?.marie_phone_e164) return;
    try {
      await navigator.clipboard?.writeText(config.marie_phone_e164);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setSubmitError(null);
    setPhoneTouched(true);

    const pErr = validatePhoneValue(phone);
    const cErr = consent
      ? null
      : "Please confirm this is your number and that you agree to receive an AI-voiced call.";

    setPhoneError(pErr);
    setConsentError(cErr);

    if (pErr) {
      phoneInputRef.current?.focus();
      return;
    }
    if (cErr) {
      consentRef.current?.focus();
      return;
    }

    setSubmitting(true);
    try {
      const resp = await requestOutboundCall({
        phone_number: phone.trim(),
        consent: true,
      });
      setPairingCode(resp.require_pairing_code ? resp.pairing_code : null);
      setPhase("calling");
      setConnectedSeconds(0);
      onCallInitiated();
    } catch (err) {
      if (err instanceof ApiError) {
        setSubmitError(err.message);
      } else {
        setSubmitError("Could not start the call right now.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  const statusLabel = (() => {
    switch (phase) {
      case "calling":
        return "Calling your phone…";
      case "ringing":
        return "Ringing…";
      case "connected":
        return "Connected with Marie";
      case "ended":
        return "Call ended";
      case "busy":
        return "Couldn't reach you (line busy)";
      case "no-answer":
        return "Couldn't reach you (no answer)";
      case "failed":
        return "Couldn't reach you (call failed)";
      default:
        return null;
    }
  })();

  const isFailurePhase = phase === "busy" || phase === "no-answer" || phase === "failed";
  const showNumberPlaceholder =
    !config?.marie_phone_e164 || config.marie_phone_e164.includes("X");

  return (
    <section
      id="call"
      aria-labelledby="call-heading"
      className="rounded-2xl border border-cream-paris/15 bg-indigo-cobalt/85 p-6 sm:p-8 shadow-xl"
    >
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-cream-paris/10 pb-6">
        <div>
          <h2 id="call-heading" className="font-serif text-2xl sm:text-3xl font-semibold text-cream-paris">
            Speak with Marie
          </h2>
          <p className="mt-1 text-sm text-cream-paris/75">
            Call her directly or have her ring your phone.
          </p>
        </div>

        <div className="rounded-xl border border-cream-paris/15 bg-indigo-paris/75 px-4 py-3">
          <p className="text-xs uppercase tracking-wider text-cream-paris/65">
            Marie&apos;s Paris-World number
          </p>
          <div className="mt-1 flex items-center gap-3">
            <span className="font-mono text-base sm:text-lg font-medium text-amber-tungsten">
              {showNumberPlaceholder
                ? "Number pending setup"
                : config?.marie_phone_display || config?.marie_phone_e164}
            </span>
            {!showNumberPlaceholder && (
              <button
                type="button"
                onClick={handleCopyPhone}
                aria-label="Copy Marie's phone number"
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-md border border-cream-paris/20 px-2.5 py-1 text-xs text-cream-paris hover:border-amber-tungsten hover:text-amber-tungsten"
              >
                {copied ? (
                  <>
                    <Check className="h-3.5 w-3.5" aria-hidden="true" />
                    Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                    Copy
                  </>
                )}
              </button>
            )}
          </div>
        </div>
      </div>

      <div className="mt-6 grid gap-8 lg:grid-cols-2">
        <form onSubmit={handleSubmit} noValidate className="space-y-5">
          <div>
            <label
              htmlFor={phoneInputId}
              className="block text-sm font-medium text-cream-paris"
            >
              Have Marie call me
            </label>
            <p id={phoneHintId} className="mt-1 text-xs text-cream-paris/70">
              Enter your number in international E.164 format, e.g. +2348012345678.
            </p>
            <input
              ref={phoneInputRef}
              id={phoneInputId}
              name="phone_number"
              type="tel"
              inputMode="tel"
              autoComplete="tel"
              placeholder="+2348012345678"
              value={phone}
              aria-invalid={phoneError ? "true" : "false"}
              aria-describedby={phoneError ? `${phoneHintId} ${phoneErrorId}` : phoneHintId}
              onChange={(e) => {
                const next = e.target.value;
                setPhone(next);
                if (phoneTouched && phoneError) {
                  setPhoneError(validatePhoneValue(next));
                }
              }}
              onBlur={() => {
                if (phone.trim()) {
                  setPhoneTouched(true);
                  setPhoneError(validatePhoneValue(phone));
                }
              }}
              className="mt-2 block w-full min-h-[48px] rounded-lg border border-cream-paris/25 bg-indigo-paris/90 px-3.5 py-2.5 text-base text-cream-paris placeholder:text-cream-paris/40"
            />
            {phoneError && (
              <p id={phoneErrorId} className="mt-1.5 text-sm text-red-300" role="alert">
                {phoneError}
              </p>
            )}
          </div>

          <div className="flex items-start gap-3">
            <input
              ref={consentRef}
              id={consentId}
              name="consent"
              type="checkbox"
              checked={consent}
              aria-invalid={consentError ? "true" : "false"}
              aria-describedby={consentError ? consentErrorId : undefined}
              onChange={(e) => {
                setConsent(e.target.checked);
                if (e.target.checked) setConsentError(null);
              }}
              className="mt-1 h-5 w-5 shrink-0 accent-amber-tungsten rounded"
            />
            <label htmlFor={consentId} className="text-sm leading-snug text-cream-paris/90">
              This is my number and I agree to receive a call from an AI-voiced fictional character
            </label>
          </div>
          {consentError && (
            <p id={consentErrorId} className="text-sm text-red-300" role="alert">
              {consentError}
            </p>
          )}

          {submitError && (
            <div
              role="alert"
              className="rounded-lg border border-red-400/35 bg-red-950/40 px-3.5 py-2.5 text-sm text-red-200"
            >
              {submitError}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="inline-flex min-h-[48px] w-full sm:w-auto items-center justify-center gap-2 rounded-lg bg-amber-tungsten px-5 py-3 text-sm font-semibold text-indigo-paris transition hover:brightness-105 disabled:opacity-60"
          >
            <PhoneCall className="h-4 w-4" aria-hidden="true" />
            {submitting ? "Requesting call…" : "Have Marie call me"}
          </button>
        </form>

        <div className="flex flex-col justify-between gap-5 rounded-xl border border-cream-paris/10 bg-indigo-paris/60 p-5">
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-semibold uppercase tracking-wider text-cream-paris/65">
                Live Companion
              </span>
              {connectionState === "reconnecting" && (
                <span className="text-xs text-amber-tungsten" role="status">
                  Reconnecting live updates…
                </span>
              )}
            </div>

            {pairingCode && phase !== "connected" && phase !== "ended" && (
              <div
                className="rounded-xl border border-amber-tungsten/40 bg-amber-tungsten/10 p-4 text-center"
                role="status"
              >
                <p className="text-xs uppercase tracking-wider text-amber-tungsten">
                  Pairing code
                </p>
                <p className="mt-1 font-serif text-4xl font-semibold tracking-[0.25em] text-cream-paris">
                  {pairingCode}
                </p>
                <p className="mt-1.5 text-xs text-cream-paris/85">
                  Answer the call and enter this code on your keypad
                </p>
              </div>
            )}

            {statusLabel && (
              <div className="flex items-center justify-between gap-3" role="status" aria-live="polite">
                <div className="flex items-center gap-3">
                  {phase === "connected" ? (
                    <span
                      className="orb-breathing inline-block h-5 w-5 rounded-full"
                      aria-hidden="true"
                    />
                  ) : isFailurePhase ? (
                    <PhoneOff className="h-5 w-5 text-red-300" aria-hidden="true" />
                  ) : (
                    <PhoneCall className="h-5 w-5 text-amber-tungsten" aria-hidden="true" />
                  )}
                  <div>
                    <p className="text-sm font-medium text-cream-paris">{statusLabel}</p>
                    {phase === "connected" && (
                      <p className="text-xs text-cream-paris/65">
                        Visual cue only — audio is on your phone ·{" "}
                        <span className="font-mono tabular-nums">
                          {formatDuration(connectedSeconds)}
                        </span>
                      </p>
                    )}
                  </div>
                </div>

                {isFailurePhase && (
                  <button
                    type="button"
                    onClick={() => phoneInputRef.current?.focus()}
                    className="inline-flex items-center gap-1.5 rounded-md border border-cream-paris/25 px-3 py-1.5 text-xs text-cream-paris hover:border-amber-tungsten"
                  >
                    <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                    Retry
                  </button>
                )}
              </div>
            )}

            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-cream-paris/65">
                Live French Notes
              </h3>
              {latestThreeNotes.length === 0 ? (
                <p className="mt-2 text-sm text-cream-paris/60">
                  When Marie shares a correction during your call, a card will appear here live.
                </p>
              ) : (
                <ul className="mt-3 space-y-3">
                  {latestThreeNotes.map((note) => (
                    <li
                      key={note.id}
                      className="note-card-enter rounded-xl border border-amber-tungsten/25 bg-indigo-cobalt/90 p-3.5"
                    >
                      <p className="text-sm">
                        <span className="line-through text-cream-paris/55" lang="fr">
                          {note.mistake}
                        </span>{" "}
                        <span aria-hidden="true" className="text-amber-tungsten">
                          →
                        </span>{" "}
                        <strong className="font-semibold text-amber-tungsten" lang="fr">
                          {note.correction}
                        </strong>
                      </p>
                      <p className="mt-1 text-xs text-cream-paris/85">{note.explanation}</p>
                    </li>
                  ))}
                </ul>
              )}
              {liveNotes.length > 3 && (
                <p className="mt-2 text-xs text-cream-paris/65">
                  Showing latest 3 notes — earlier ones are saved in My French Notebook below.
                </p>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
