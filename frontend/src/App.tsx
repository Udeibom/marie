import { useCallback, useEffect, useState } from "react";
import { ArchiveDrawer } from "./components/ArchiveDrawer";
import { LiveCompanion } from "./components/LiveCompanion";
import { ParisWindow } from "./components/ParisWindow";
import { useEvents } from "./hooks/useEvents";
import {
  ApiError,
  type CallerProfile,
  type CurrentCallResponse,
  type DailyPulse,
  type FrenchNote,
  type ParisStatusResponse,
  type PublicConfigResponse,
  ensureSession,
  fetchConfig,
  fetchCurrentCall,
  fetchMyNotes,
  fetchMyProfile,
  fetchParisJournal,
  fetchParisStatus,
  resetMyMemory,
} from "./lib/api";

export function App() {
  const [sessionReady, setSessionReady] = useState(false);
  const [status, setStatus] = useState<ParisStatusResponse | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);
  const [statusError, setStatusError] = useState<string | null>(null);

  const [config, setConfig] = useState<PublicConfigResponse | null>(null);
  const [wakingUp, setWakingUp] = useState(false);
  const [currentCall, setCurrentCall] = useState<CurrentCallResponse | null>(null);
  const [notes, setNotes] = useState<FrenchNote[]>([]);
  const [profile, setProfile] = useState<CallerProfile | null>(null);
  const [hasVerifiedCall, setHasVerifiedCall] = useState(false);
  const [journal, setJournal] = useState<DailyPulse[]>([]);

  const { events, connectionState } = useEvents(sessionReady);

  const loadParisStatus = useCallback(async () => {
    try {
      const next = await fetchParisStatus();
      setStatus(next);
      setStatusError(null);
    } catch (err) {
      const msg =
        err instanceof ApiError ? err.message : "Could not reach the Paris-World server.";
      setStatusError(msg);
    } finally {
      setStatusLoading(false);
    }
  }, []);

  const loadPrivateData = useCallback(async () => {
    try {
      const [notesResp, callResp] = await Promise.all([fetchMyNotes(), fetchCurrentCall()]);
      setNotes(notesResp.notes);
      setCurrentCall(callResp);
    } catch {
      // Ignore if session not yet active
    }

    try {
      const prof = await fetchMyProfile();
      setProfile(prof);
      setHasVerifiedCall(true);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setProfile(null);
        setHasVerifiedCall(false);
      }
    }
  }, []);

  useEffect(() => {
    let active = true;
    const wakeTimer = window.setTimeout(() => {
      if (active) {
        setWakingUp(true);
      }
    }, 4000);

    async function bootstrap() {
      try {
        const statusPromise = loadParisStatus();
        const configPromise = fetchConfig()
          .then((cfg) => {
            if (active) setConfig(cfg);
          })
          .catch(() => {
            // Handled by waking state / retry
          });
        const journalPromise = fetchParisJournal()
          .then((jrn) => {
            if (active) setJournal(jrn.entries);
          })
          .catch(() => {
            // Handled by status error banner if backend stays unreachable
          });
        const sessionPromise = ensureSession()
          .then(async () => {
            if (active) {
              setSessionReady(true);
              await loadPrivateData();
            }
          })
          .catch(() => {
            // Session creation will retry on next load
          });

        await Promise.all([statusPromise, configPromise, journalPromise, sessionPromise]);
      } finally {
        window.clearTimeout(wakeTimer);
        if (active) {
          setWakingUp(false);
        }
      }
    }

    bootstrap();
    return () => {
      active = false;
      window.clearTimeout(wakeTimer);
    };
  }, [loadParisStatus, loadPrivateData]);

  // Refresh Paris status every 30s to keep clock and presence synced
  useEffect(() => {
    const id = window.setInterval(() => {
      loadParisStatus();
    }, 30000);
    return () => window.clearInterval(id);
  }, [loadParisStatus]);

  // Refresh archive whenever a live note or call completion arrives
  useEffect(() => {
    if (!sessionReady || events.length === 0) return;
    const latest = events[events.length - 1];
    if (latest.type === "french_note" || latest.type === "call_ended") {
      loadPrivateData();
    }
  }, [events, sessionReady, loadPrivateData]);

  const handleResetMemory = async () => {
    await resetMyMemory();
    setNotes([]);
    setProfile({
      name: null,
      city: null,
      french_level: "beginner",
      life_facts: [],
      calls: [],
      last_called_at: null,
    });
  };

  return (
    <div className="min-h-screen bg-surface text-on-surface font-body flex flex-col">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[60] rounded bg-primary px-3 py-2 font-label text-label-lg text-on-primary shadow-lg"
      >
        Skip to content
      </a>

      {/* Sticky Top Header */}
      <header className="sticky top-0 z-50 bg-surface-container-lowest/90 border-b border-outline-variant/70 backdrop-blur-md">
        <div className="max-w-6xl mx-auto px-gutter-md sm:px-gutter-lg py-3 flex items-center justify-between gap-gutter-md">
          <a
            href="#paris"
            className="inline-flex items-center gap-gutter-sm group focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary rounded-sm"
          >
            <span className="w-2.5 h-2.5 rounded-full bg-primary inline-block" aria-hidden="true" />
            <span className="font-headline text-title-lg text-on-surface tracking-tight">
              Paris-World
            </span>
          </a>

          <nav aria-label="Primary sections" className="flex items-center gap-gutter-sm sm:gap-gutter-lg">
            <a
              href="#paris"
              className="font-label text-label-lg text-on-surface-variant hover:text-primary transition-colors duration-state-change px-2 py-1 rounded-sm"
            >
              Paris
            </a>
            <a
              href="#call"
              className="font-label text-label-lg text-on-surface-variant hover:text-primary transition-colors duration-state-change px-2 py-1 rounded-sm"
            >
              Call Marie
            </a>
            <a
              href="#notebook"
              className="font-label text-label-lg text-on-surface-variant hover:text-primary transition-colors duration-state-change px-2 py-1 rounded-sm"
            >
              Notebook
            </a>
          </nav>
        </div>
      </header>

      <main id="main-content" tabIndex={-1} className="w-full flex-1 focus:outline-none">
        <ParisWindow
          status={status}
          loading={statusLoading}
          error={wakingUp ? null : statusError}
          wakingUp={wakingUp}
          onRetry={loadParisStatus}
        />

        <LiveCompanion
          config={config}
          currentCall={currentCall}
          events={events}
          connectionState={connectionState}
          backendReady={Boolean(config) && sessionReady}
          wakingUp={wakingUp}
          onCallInitiated={loadPrivateData}
        />

        <ArchiveDrawer
          notes={notes}
          profile={profile}
          hasVerifiedCall={hasVerifiedCall}
          journal={journal}
          headlineEvents={status?.headline_events}
          onResetMemory={handleResetMemory}
        />

        {/* Privacy Notice & Footer */}
        <section id="privacy" aria-labelledby="privacy-heading" className="py-section bg-surface">
          <div className="max-w-5xl mx-auto px-gutter-md sm:px-gutter-lg flex flex-col gap-gutter-xl">
            <div className="bg-surface-container-low border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-sm">
              <h2 id="privacy-heading" className="font-headline text-headline-md text-on-surface">
                Privacy &amp; AI Disclosure
              </h2>
              <p className="font-body text-body-md text-on-surface-variant text-pretty max-w-prose">
                Paris-World is an AI-powered interactive fiction; voice calls route through Twilio
                ConversationRelay (Deepgram speech recognition + ElevenLabs voice), replies use
                Google Gemini, and only name, city, French level, short non-sensitive facts, call
                summaries, and French notes are stored in Supabase (no audio recordings or full
                transcripts saved).
              </p>
            </div>

            <footer className="flex flex-wrap items-center justify-between gap-gutter-md pt-gutter-md border-t border-outline-variant/60">
              <p className="font-label text-label-sm text-outline">
                Paris-World is an interactive fiction powered by AI.
              </p>
              <div className="flex flex-wrap items-center gap-gutter-md font-label text-label-sm">
                <a
                  href="#privacy"
                  className="text-on-surface-variant hover:text-primary transition-colors"
                >
                  Privacy
                </a>
                <a
                  href="https://github.com/Udeibom/marie/blob/main/LICENSE"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-on-surface-variant hover:text-primary transition-colors"
                >
                  MIT License
                </a>
                <a
                  href="https://github.com/Udeibom/marie"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-on-surface-variant hover:text-primary transition-colors"
                >
                  GitHub
                </a>
              </div>
            </footer>
          </div>
        </section>
      </main>
    </div>
  );
}
export default App;
