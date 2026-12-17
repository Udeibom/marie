import { FormEvent, useEffect, useId, useRef, useState } from "react";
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
  backendReady?: boolean;
  wakingUp?: boolean;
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
  backendReady = true,
  wakingUp = false,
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
  const [phase, setPhase] = useState<UiCallPhase>(() => mapStatusToPhase(currentCall?.status));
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

  const liveThreads = events
    .filter((ev): ev is Extract<BrowserEvent, { type: "world_event" }> => ev.type === "world_event")
    .map((ev) => ev.payload)
    .slice(-3)
    .reverse();

  const liveMemoryNotes = events
    .filter((ev): ev is Extract<BrowserEvent, { type: "memory_note" }> => ev.type === "memory_note")
    .map((ev) => ev.payload)
    .slice(-3)
    .reverse();

  const validatePhoneValue = (value: string): string | null => {
    const trimmed = value.trim();
    if (!trimmed) {
      return "Use E.164 format starting with + and country code, e.g. +2348012345678.";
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
    if (!backendReady) {
      return;
    }
    setSubmitError(null);
    setPhoneTouched(true);

    const pErr = validatePhoneValue(phone);
    const cErr = consent
      ? null
      : "Please confirm this is your number and that you consent to the call.";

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

  const statusConfig = (() => {
    switch (phase) {
      case "calling":
        return {
          label: "Calling your phone…",
          pulse: true,
          outerClass: "bg-warning",
          innerClass: "bg-warning",
          timerClass: "text-warning",
          showRetry: false,
        };
      case "ringing":
        return {
          label: "Ringing…",
          pulse: true,
          outerClass: "bg-primary",
          innerClass: "bg-primary",
          timerClass: "text-primary",
          showRetry: false,
        };
      case "connected":
        return {
          label: "Connected with Marie",
          pulse: true,
          outerClass: "bg-success",
          innerClass: "bg-success",
          timerClass: "text-success",
          showRetry: false,
        };
      case "ended":
        return {
          label: "Call ended",
          pulse: false,
          outerClass: "",
          innerClass: "bg-outline",
          timerClass: "text-on-surface-variant",
          showRetry: false,
        };
      case "busy":
        return {
          label: "Couldn't reach you (line busy)",
          pulse: false,
          outerClass: "",
          innerClass: "bg-error",
          timerClass: "text-error",
          showRetry: true,
        };
      case "no-answer":
        return {
          label: "Couldn't reach you (no answer)",
          pulse: false,
          outerClass: "",
          innerClass: "bg-error",
          timerClass: "text-error",
          showRetry: true,
        };
      case "failed":
        return {
          label: "Couldn't reach you (call failed)",
          pulse: false,
          outerClass: "",
          innerClass: "bg-error",
          timerClass: "text-error",
          showRetry: true,
        };
      default:
        return {
          label: "Ready when you call",
          pulse: false,
          outerClass: "",
          innerClass: "bg-outline",
          timerClass: "text-on-surface-variant",
          showRetry: false,
        };
    }
  })();

  const showPairingCard = Boolean(pairingCode) && (phase === "calling" || phase === "ringing");
  const showDuration =
    phase === "connected" || (phase === "ended" && connectedSeconds > 0);

  return (
    <section
      id="call"
      aria-labelledby="call-heading"
      className="relative py-section border-b border-outline-variant/60 overflow-hidden"
    >
      {/* Subtle Belleville street rain backdrop */}
      <div className="absolute inset-0 z-0 opacity-20 pointer-events-none" aria-hidden="true">
        <img
          src="/images/belleville-street-rain.jpeg"
          alt=""
          className="w-full h-full object-cover"
        />
        <div className="absolute inset-0 bg-gradient-to-b from-surface via-surface/85 to-surface" />
      </div>

      <div className="relative z-10 max-w-6xl mx-auto px-gutter-md sm:px-gutter-lg flex flex-col gap-gutter-xl">
        <header className="flex flex-col gap-gutter-xs max-w-2xl">
          <h2
            id="call-heading"
            className="font-headline text-headline-lg-mobile sm:text-headline-lg text-on-surface"
          >
            Speak with Marie
          </h2>
          <p className="font-body text-body-lg text-on-surface-variant">
            Call her directly or have her ring your phone.
          </p>
        </header>

        {/* Split Studio Desk */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-gutter-lg items-start">
          {/* Left Column: Direct Call + Have Marie call me Form */}
          <div className="lg:col-span-5 flex flex-col gap-gutter-lg">
            {/* Direct Call Card */}
            <div className="bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-md shadow-lg">
              <div className="flex items-center justify-between gap-gutter-sm">
                <span className="font-label text-label-lg text-on-surface">
                  Marie&apos;s Paris-World number
                </span>
                <span className="material-symbols-outlined text-[20px] text-primary" aria-hidden="true">
                  call
                </span>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-gutter-sm bg-surface-container-lowest border border-outline-variant rounded-sm px-gutter-md py-3">
                <span className="font-mono text-mono-md text-primary tabular-nums">
                  {config?.marie_phone_display || "Not configured yet"}
                </span>
                {config?.marie_phone_e164 && (
                  <button
                    type="button"
                    onClick={handleCopyPhone}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-surface-container-high text-on-surface border border-outline-variant font-label text-label-sm hover:bg-surface-bright transition-colors duration-state-change"
                  >
                    <span className="material-symbols-outlined text-[15px]" aria-hidden="true">
                      {copied ? "check" : "content_copy"}
                    </span>
                    <span>{copied ? "Copied" : "Copy"}</span>
                  </button>
                )}
              </div>
            </div>

            {/* Outbound Call Form */}
            <form
              onSubmit={handleSubmit}
              noValidate
              className="bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-md shadow-lg"
            >
              <div className="flex flex-col gap-1">
                <label htmlFor={phoneInputId} className="font-label text-label-lg text-on-surface">
                  Have Marie call me
                </label>
                <p id={phoneHintId} className="font-body text-body-md text-on-surface-variant">
                  Enter your number in international E.164 format, e.g. +2348012345678.
                </p>
              </div>

              <div className="flex flex-col gap-1">
                <input
                  ref={phoneInputRef}
                  id={phoneInputId}
                  type="tel"
                  inputMode="tel"
                  autoComplete="tel"
                  value={phone}
                  onChange={(e) => {
                    const next = e.target.value;
                    setPhone(next);
                    if (phoneTouched) {
                      setPhoneError(validatePhoneValue(next));
                    }
                  }}
                  onBlur={() => {
                    setPhoneTouched(true);
                    setPhoneError(validatePhoneValue(phone));
                  }}
                  placeholder="+2348012345678"
                  aria-invalid={Boolean(phoneError)}
                  aria-describedby={phoneError ? `${phoneHintId} ${phoneErrorId}` : phoneHintId}
                  className="w-full rounded-sm bg-surface-container-lowest border border-outline-variant px-gutter-md py-3 font-mono text-mono-md text-on-surface placeholder:text-outline focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
                />
                {phoneError && (
                  <p id={phoneErrorId} role="alert" className="font-label text-label-sm text-error">
                    {phoneError}
                  </p>
                )}
              </div>

              {/* Required Consent Checkbox */}
              <div className="flex flex-col gap-1">
                <label className="flex items-start gap-gutter-sm cursor-pointer">
                  <input
                    ref={consentRef}
                    id={consentId}
                    type="checkbox"
                    checked={consent}
                    onChange={(e) => {
                      const next = e.target.checked;
                      setConsent(next);
                      if (next) setConsentError(null);
                    }}
                    aria-invalid={Boolean(consentError)}
                    aria-describedby={consentError ? consentErrorId : undefined}
                    className="mt-1 h-4 w-4 rounded-sm bg-surface-container-lowest border border-outline-variant accent-primary shrink-0"
                  />
                  <span className="font-body text-body-md text-on-surface-variant">
                    This is my number and I agree to receive a call from an AI-voiced fictional
                    character
                  </span>
                </label>
                {consentError && (
                  <p id={consentErrorId} role="alert" className="font-label text-label-sm text-error">
                    {consentError}
                  </p>
                )}
              </div>

              {wakingUp && !backendReady && (
                <div
                  role="status"
                  className="bg-surface-container-high border border-primary/40 rounded-sm p-gutter-md flex items-center gap-gutter-sm"
                >
                  <span
                    className="material-symbols-outlined text-[18px] text-primary animate-spin shrink-0"
                    aria-hidden="true"
                  >
                    progress_activity
                  </span>
                  <p className="font-body text-body-md text-on-surface">
                    Waking Marie up… the call button will unlock as soon as Paris answers.
                  </p>
                </div>
              )}

              {/* Submission Alert Banner */}
              {submitError && (
                <div
                  role="alert"
                  className="bg-error-container/35 border border-error/50 rounded-sm p-gutter-md flex items-start justify-between gap-gutter-sm"
                >
                  <p className="font-body text-body-md text-error">{submitError}</p>
                  <button
                    type="button"
                    onClick={() => setSubmitError(null)}
                    aria-label="Dismiss error"
                    className="text-error hover:text-on-surface shrink-0"
                  >
                    <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                      close
                    </span>
                  </button>
                </div>
              )}

              <button
                type="submit"
                disabled={submitting || !backendReady}
                className="w-full inline-flex items-center justify-center gap-gutter-sm px-gutter-lg py-3 rounded bg-primary text-on-primary font-label text-label-lg transition-colors duration-state-change hover:bg-primary-container disabled:opacity-60 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
              >
                <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                  phone_in_talk
                </span>
                <span>
                  {submitting
                    ? "Requesting call…"
                    : wakingUp && !backendReady
                      ? "Waking Marie up…"
                      : "Have Marie call me"}
                </span>
              </button>
            </form>
          </div>

          {/* Right Column: Live Companion Panel */}
          <div className="lg:col-span-7 bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-lg shadow-lg">
            {/* Header + Reconnecting Indicator */}
            <div className="flex flex-wrap items-center justify-between gap-gutter-sm pb-gutter-md border-b border-outline-variant/60">
              <div className="flex items-center gap-gutter-sm">
                <span className="material-symbols-outlined text-[22px] text-primary" aria-hidden="true">
                  graphic_eq
                </span>
                <h3 className="font-headline text-headline-md text-on-surface">Live Companion</h3>
              </div>

              {connectionState === "reconnecting" && (
                <span
                  role="status"
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-surface-container-high border border-outline-variant font-label text-label-sm text-warning"
                >
                  <span className="w-2 h-2 rounded-full bg-warning inline-block" aria-hidden="true" />
                  <span>Reconnecting live updates…</span>
                </span>
              )}
            </div>

            {/* 4-Digit Pairing Code Card */}
            {showPairingCard && (
              <div className="bg-surface-container-high border border-primary/40 rounded p-gutter-md flex flex-col sm:flex-row sm:items-center justify-between gap-gutter-md">
                <div className="flex flex-col gap-1">
                  <span className="font-label text-label-sm text-primary uppercase tracking-wider">
                    Pairing code
                  </span>
                  <p className="font-body text-body-md text-on-surface-variant">
                    Answer the call and enter this code on your keypad
                  </p>
                </div>
                <div className="bg-surface-container-lowest border border-outline-variant rounded-sm px-gutter-lg py-2 text-center shrink-0">
                  <span className="font-mono text-mono-lg-mobile sm:text-mono-lg text-primary tabular-nums">
                    {pairingCode}
                  </span>
                </div>
              </div>
            )}

            {/* Live Call Status Indicator */}
            <div
              aria-live="polite"
              className="bg-surface-container-low border border-outline-variant rounded p-gutter-md flex flex-col gap-gutter-sm"
            >
              <div className="flex flex-wrap items-center justify-between gap-gutter-md">
                <div className="flex items-center gap-gutter-md">
                  <span className="relative flex h-4 w-4 items-center justify-center" aria-hidden="true">
                    {statusConfig.pulse && (
                      <span
                        className={`animate-call-pulse absolute inline-flex h-full w-full rounded-full opacity-75 ${statusConfig.outerClass}`}
                      />
                    )}
                    <span
                      className={`relative inline-flex rounded-full h-2.5 w-2.5 ${statusConfig.innerClass}`}
                    />
                  </span>
                  <span className="font-title text-title-lg text-on-surface">
                    {statusConfig.label}
                  </span>
                </div>

                <div className="flex items-center gap-gutter-sm">
                  {showDuration && (
                    <span
                      className={`font-mono text-mono-md tabular-nums ${statusConfig.timerClass}`}
                    >
                      {formatDuration(connectedSeconds)}
                    </span>
                  )}
                  {statusConfig.showRetry && (
                    <button
                      type="button"
                      onClick={() => phoneInputRef.current?.focus()}
                      className="inline-flex items-center gap-1 px-3 py-1.5 rounded bg-primary text-on-primary font-label text-label-sm hover:bg-primary-container transition-colors duration-state-change"
                    >
                      <span className="material-symbols-outlined text-[15px]" aria-hidden="true">
                        refresh
                      </span>
                      <span>Retry</span>
                    </button>
                  )}
                </div>
              </div>

              {phase === "connected" && (
                <p className="font-label text-label-sm text-on-surface-variant">
                  Visual indicator only — audio is on your phone
                </p>
              )}
            </div>

            {/* Live French Notes Feed */}
            <div className="flex flex-col gap-gutter-md">
              <div className="flex items-center justify-between gap-gutter-sm">
                <h4 className="font-title text-title-md text-on-surface">Live French Notes</h4>
              </div>

              {latestThreeNotes.length === 0 ? (
                <div className="bg-surface-container-low border border-dashed border-outline-variant rounded p-gutter-lg text-center">
                  <p className="font-body text-body-md text-on-surface-variant">
                    When Marie shares a correction during your call, a card will appear here live.
                  </p>
                </div>
              ) : (
                <div className="flex flex-col gap-gutter-sm">
                  {latestThreeNotes.map((note, idx) => (
                    <article
                      key={note.id || `${note.correction}-${idx}`}
                      className="bg-surface-container-low border border-outline-variant rounded p-gutter-md flex flex-col gap-1"
                    >
                      <p className="font-title text-title-md text-on-surface">
                        <span className="line-through text-outline">{note.mistake}</span>
                        <span className="mx-1.5 text-on-surface-variant" aria-hidden="true">
                          →
                        </span>
                        <span className="text-primary">{note.correction}</span>
                      </p>
                      <p className="font-body text-body-md text-on-surface-variant">
                        {note.explanation}
                      </p>
                    </article>
                  ))}

                  {liveNotes.length > 3 && (
                    <p className="font-label text-label-sm text-secondary pt-1">
                      Showing latest 3 notes — earlier ones are saved in My French Notebook below.
                    </p>
                  )}
                </div>
              )}
            </div>

            {/* Active Paris Threads & "Marie noted..." cards */}
            {(liveThreads.length > 0 || liveMemoryNotes.length > 0) && (
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-gutter-md">
                {liveThreads.length > 0 && (
                  <div className="bg-surface-container-low border border-outline-variant rounded p-gutter-md flex flex-col gap-2">
                    <h4 className="font-title text-title-sm text-on-surface">
                      Today&apos;s Paris threads
                    </h4>
                    <ul className="flex flex-col gap-1.5">
                      {liveThreads.map((ev, idx) => (
                        <li
                          key={`${ev.thread}-${idx}`}
                          className="font-body text-body-sm text-on-surface-variant"
                        >
                          <span className="font-mono text-mono-sm text-secondary uppercase mr-1.5">
                            {ev.thread}
                          </span>
                          <span>{ev.headline}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {liveMemoryNotes.length > 0 && (
                  <div className="bg-surface-container-low border border-outline-variant rounded p-gutter-md flex flex-col gap-2">
                    <h4 className="font-title text-title-sm text-on-surface">Marie noted…</h4>
                    <ul className="flex flex-col gap-1.5">
                      {liveMemoryNotes.map((item, idx) => (
                        <li
                          key={`${item.text}-${idx}`}
                          className="font-body text-body-sm text-on-surface-variant"
                        >
                          {item.text}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
