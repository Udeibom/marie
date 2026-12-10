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
      const [notesResp, callResp] = await Promise.all([
        fetchMyNotes(),
        fetchCurrentCall(),
      ]);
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

    async function bootstrap() {
      await loadParisStatus();

      try {
        const [cfg, jrn] = await Promise.all([fetchConfig(), fetchParisJournal()]);
        if (active) {
          setConfig(cfg);
          setJournal(jrn.entries);
        }
      } catch {
        // Handled via status error banner if backend is unreachable
      }

      try {
        await ensureSession();
        if (active) {
          setSessionReady(true);
          await loadPrivateData();
        }
      } catch {
        // Session creation will retry on next load
      }
    }

    bootstrap();
    return () => {
      active = false;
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
    <div className="min-h-screen bg-indigo-paris text-cream-paris flex flex-col">
      <a
        href="#main-content"
        className="visually-hidden fixed left-3 top-3 z-50 rounded-md bg-amber-tungsten px-3 py-2 text-sm font-semibold text-indigo-paris"
      >
        Skip to content
      </a>

      <header className="sticky top-0 z-30 border-b border-cream-paris/10 bg-indigo-paris/85 backdrop-blur-md">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-4 py-3.5 sm:px-6">
          <a href="#window" className="font-serif text-lg sm:text-xl font-semibold text-cream-paris">
            Paris-World
          </a>
          <nav aria-label="Primary" className="flex items-center gap-4 sm:gap-6 text-sm text-cream-paris/80">
            <a href="#window" className="hover:text-amber-tungsten">
              Paris
            </a>
            <a href="#call" className="hover:text-amber-tungsten">
              Call Marie
            </a>
            <a href="#archive" className="hover:text-amber-tungsten">
              Notebook
            </a>
          </nav>
        </div>
      </header>

      <main
        id="main-content"
        tabIndex={-1}
        className="mx-auto w-full max-w-5xl flex-1 space-y-8 px-4 py-6 sm:px-6 sm:py-10"
      >
        <ParisWindow
          status={status}
          loading={statusLoading}
          error={statusError}
          onRetry={loadParisStatus}
        />

        <LiveCompanion
          config={config}
          currentCall={currentCall}
          events={events}
          connectionState={connectionState}
          onCallInitiated={loadPrivateData}
        />

        <ArchiveDrawer
          notes={notes}
          profile={profile}
          hasVerifiedCall={hasVerifiedCall}
          journal={journal}
          onResetMemory={handleResetMemory}
        />

        <section
          id="privacy"
          aria-labelledby="privacy-heading"
          className="rounded-2xl border border-cream-paris/10 bg-indigo-cobalt/50 p-5 sm:p-6 text-xs sm:text-sm text-cream-paris/75"
        >
          <h2 id="privacy-heading" className="font-serif text-base font-semibold text-cream-paris">
            Privacy &amp; AI Disclosure
          </h2>
          <p className="mt-1.5 leading-relaxed">
            Paris-World is an interactive fiction powered by AI. Voice calls are routed via
            Twilio ConversationRelay (Deepgram speech recognition and ElevenLabs voice synthesis),
            responses are generated with Google Gemini, and only your chosen name, city, French
            level, short non-sensitive facts, call summaries, and French notes are stored in
            Supabase—no audio recordings or full transcripts are saved.
          </p>
        </section>
      </main>

      <footer className="border-t border-cream-paris/10 py-6 text-xs text-cream-paris/65">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-4 px-4 sm:px-6">
          <p>Paris-World is an interactive fiction powered by AI.</p>
          <div className="flex items-center gap-4">
            <a href="#privacy" className="hover:text-amber-tungsten">
              Privacy
            </a>
            <a
              href="https://github.com/Udeibom/marie/blob/main/LICENSE"
              target="_blank"
              rel="noreferrer"
              className="hover:text-amber-tungsten"
            >
              MIT License
            </a>
            <a
              href="https://github.com/Udeibom/marie"
              target="_blank"
              rel="noreferrer"
              className="hover:text-amber-tungsten"
            >
              GitHub
            </a>
          </div>
        </div>
      </footer>
    </div>
  );
}

export default App;
