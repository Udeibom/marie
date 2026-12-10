import { KeyboardEvent, useRef, useState } from "react";
import { BookOpen, Brain, Sparkles, Trash2, Volume2 } from "lucide-react";
import type { CallerProfile, DailyPulse, FrenchNote } from "../lib/api";

interface ArchiveDrawerProps {
  notes: FrenchNote[];
  profile: CallerProfile | null;
  hasVerifiedCall: boolean;
  journal: DailyPulse[];
  onResetMemory: () => Promise<void>;
}

type TabKey = "notebook" | "memory" | "stories";

const TABS: { key: TabKey; label: string }[] = [
  { key: "notebook", label: "My French Notebook" },
  { key: "memory", label: "What Marie remembers" },
  { key: "stories", label: "Marie's stories" },
];

function groupNotesByDate(notes: FrenchNote[]): Array<[string, FrenchNote[]]> {
  const groups = new Map<string, FrenchNote[]>();
  for (const note of notes) {
    const day = (note.created_at || "").slice(0, 10) || "Unknown date";
    const list = groups.get(day);
    if (list) {
      list.push(note);
    } else {
      groups.set(day, [note]);
    }
  }
  return Array.from(groups.entries()).sort((a, b) => b[0].localeCompare(a[0]));
}

export function ArchiveDrawer({
  notes,
  profile,
  hasVerifiedCall,
  journal,
  onResetMemory,
}: ArchiveDrawerProps) {
  const [activeTab, setActiveTab] = useState<TabKey>("notebook");
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<string | null>(null);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const dialogRef = useRef<HTMLDialogElement>(null);

  const canSpeakFrench =
    typeof window !== "undefined" &&
    "speechSynthesis" in window &&
    typeof window.SpeechSynthesisUtterance === "function";

  const speakFrench = (phrase: string) => {
    if (!canSpeakFrench) return;
    window.speechSynthesis.cancel();
    const utterance = new window.SpeechSynthesisUtterance(phrase);
    utterance.lang = "fr-FR";
    window.speechSynthesis.speak(utterance);
  };

  const handleTabKeyDown = (idx: number, e: KeyboardEvent<HTMLButtonElement>) => {
    let nextIdx: number | null = null;
    if (e.key === "ArrowRight") nextIdx = (idx + 1) % TABS.length;
    else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + TABS.length) % TABS.length;
    else if (e.key === "Home") nextIdx = 0;
    else if (e.key === "End") nextIdx = TABS.length - 1;

    if (nextIdx !== null) {
      e.preventDefault();
      setActiveTab(TABS[nextIdx].key);
      tabRefs.current[nextIdx]?.focus();
    }
  };

  const openResetDialog = () => {
    setResetError(null);
    const dlg = dialogRef.current;
    if (!dlg) return;
    dlg.returnValue = "";
    if (typeof dlg.showModal === "function") {
      dlg.showModal();
    } else {
      dlg.setAttribute("open", "");
    }
  };

  const closeResetDialog = () => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (typeof dlg.close === "function") {
      dlg.close();
    } else {
      dlg.removeAttribute("open");
    }
  };

  const handleConfirmReset = async () => {
    setResetting(true);
    setResetError(null);
    try {
      await onResetMemory();
      closeResetDialog();
    } catch {
      setResetError("Could not reset memory right now. Please try again.");
    } finally {
      setResetting(false);
    }
  };

  const groupedNotes = groupNotesByDate(notes);

  return (
    <section
      id="archive"
      aria-labelledby="archive-heading"
      className="rounded-2xl border border-cream-paris/15 bg-indigo-cobalt/85 p-6 sm:p-8 shadow-xl"
    >
      <h2 id="archive-heading" className="font-serif text-2xl sm:text-3xl font-semibold text-cream-paris">
        Notebook &amp; Memory
      </h2>

      <div
        role="tablist"
        aria-label="Marie's Archive"
        className="mt-5 flex overflow-x-auto border-b border-cream-paris/15 gap-2"
      >
        {TABS.map((tab, idx) => {
          const selected = activeTab === tab.key;
          return (
            <button
              key={tab.key}
              ref={(el) => {
                tabRefs.current[idx] = el;
              }}
              id={`tab-${tab.key}`}
              type="button"
              role="tab"
              aria-selected={selected}
              tabIndex={selected ? 0 : -1}
              onClick={() => setActiveTab(tab.key)}
              onKeyDown={(e) => handleTabKeyDown(idx, e)}
              className={`relative shrink-0 px-4 py-3 text-sm font-medium transition whitespace-nowrap ${
                selected ? "text-amber-tungsten" : "text-cream-paris/70 hover:text-cream-paris"
              }`}
            >
              {tab.label}
              {selected && (
                <span
                  aria-hidden="true"
                  className="absolute inset-x-0 bottom-0 border-b-2 border-amber-tungsten"
                />
              )}
            </button>
          );
        })}
      </div>

      {/* Tab 1: My French Notebook */}
      <div
        role="tabpanel"
        aria-labelledby="tab-notebook"
        hidden={activeTab !== "notebook"}
        className="pt-6"
      >
        {groupedNotes.length === 0 ? (
          <div className="rounded-xl border border-cream-paris/10 bg-indigo-paris/50 p-6 text-sm text-cream-paris/75">
            <BookOpen className="mb-2 h-5 w-5 text-amber-tungsten" aria-hidden="true" />
            <p>
              No French notes yet. Ask Marie to call you and verify the pairing code—any
              corrections she teaches during your calls will appear here.
            </p>
          </div>
        ) : (
          <div className="space-y-6">
            {groupedNotes.map(([day, dayNotes]) => (
              <div key={day}>
                <h3 className="text-xs font-semibold uppercase tracking-wider text-amber-tungsten">
                  {day}
                </h3>
                <ul className="mt-3 space-y-3">
                  {dayNotes.map((note) => (
                    <li
                      key={note.id}
                      className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border border-cream-paris/12 bg-indigo-paris/65 p-4"
                    >
                      <div>
                        <p className="text-base">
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
                        <p className="mt-1 text-sm text-cream-paris/80">{note.explanation}</p>
                      </div>

                      {canSpeakFrench && (
                        <button
                          type="button"
                          onClick={() => speakFrench(note.correction)}
                          aria-label={`Listen to ${note.correction}`}
                          className="inline-flex min-h-[40px] shrink-0 items-center gap-1.5 self-start sm:self-center rounded-lg border border-cream-paris/20 px-3 py-1.5 text-xs font-medium text-cream-paris hover:border-amber-tungsten hover:text-amber-tungsten"
                        >
                          <Volume2 className="h-4 w-4" aria-hidden="true" />
                          Listen
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Tab 2: What Marie remembers */}
      <div
        role="tabpanel"
        aria-labelledby="tab-memory"
        hidden={activeTab !== "memory"}
        className="pt-6"
      >
        {!hasVerifiedCall || !profile ? (
          <div className="rounded-xl border border-cream-paris/10 bg-indigo-paris/50 p-6 text-sm text-cream-paris/75">
            <Brain className="mb-2 h-5 w-5 text-amber-tungsten" aria-hidden="true" />
            <p>Have Marie call you once and your notebook will appear here.</p>
          </div>
        ) : (
          <div className="space-y-6">
            <dl className="grid gap-4 sm:grid-cols-3 rounded-xl border border-cream-paris/12 bg-indigo-paris/65 p-4">
              <div>
                <dt className="text-xs uppercase tracking-wider text-cream-paris/60">Name</dt>
                <dd className="mt-1 text-sm font-medium text-cream-paris">
                  {profile.name || "Not shared yet"}
                </dd>
              </div>
              <div>
                <dt className="text-xs uppercase tracking-wider text-cream-paris/60">City</dt>
                <dd className="mt-1 text-sm font-medium text-cream-paris">
                  {profile.city || "Not shared yet"}
                </dd>
              </div>
              <div>
                <dt className="text-xs uppercase tracking-wider text-cream-paris/60">
                  French level
                </dt>
                <dd className="mt-1 text-sm font-medium capitalize text-amber-tungsten">
                  {profile.french_level}
                </dd>
              </div>
            </dl>

            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-cream-paris/65">
                Life facts
              </h3>
              {profile.life_facts.length === 0 ? (
                <p className="mt-2 text-sm text-cream-paris/65">No saved facts yet.</p>
              ) : (
                <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-cream-paris/90">
                  {profile.life_facts.map((fact) => (
                    <li key={fact}>{fact}</li>
                  ))}
                </ul>
              )}
            </div>

            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-cream-paris/65">
                Recent call summaries
              </h3>
              {profile.calls.length === 0 ? (
                <p className="mt-2 text-sm text-cream-paris/65">No saved summaries yet.</p>
              ) : (
                <ul className="mt-2 space-y-2.5">
                  {profile.calls.map((call, idx) => (
                    <li
                      key={`${call.date}-${idx}`}
                      className="rounded-lg border border-cream-paris/10 bg-indigo-paris/50 p-3 text-sm"
                    >
                      <span className="block text-xs text-amber-tungsten">
                        {call.date.slice(0, 10)}
                      </span>
                      <span className="mt-1 block text-cream-paris/90">{call.summary}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="pt-2">
              <button
                type="button"
                onClick={openResetDialog}
                className="inline-flex min-h-[44px] items-center gap-2 rounded-lg border border-red-400/40 px-4 py-2 text-sm font-medium text-red-200 hover:bg-red-950/50"
              >
                <Trash2 className="h-4 w-4" aria-hidden="true" />
                Reset what Marie remembers
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Tab 3: Marie's stories */}
      <div
        role="tabpanel"
        aria-labelledby="tab-stories"
        hidden={activeTab !== "stories"}
        className="pt-6"
      >
        {journal.length === 0 ? (
          <div className="rounded-xl border border-cream-paris/10 bg-indigo-paris/50 p-6 text-sm text-cream-paris/75">
            <Sparkles className="mb-2 h-5 w-5 text-amber-tungsten" aria-hidden="true" />
            <p>Marie&apos;s daily Paris journal entries will appear here soon.</p>
          </div>
        ) : (
          <ol className="space-y-4">
            {journal.map((entry) => (
              <li
                key={entry.paris_date}
                className="rounded-xl border border-cream-paris/12 bg-indigo-paris/65 p-4"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <time
                    dateTime={entry.paris_date}
                    className="text-xs font-semibold uppercase tracking-wider text-amber-tungsten"
                  >
                    {entry.paris_date}
                  </time>
                  {entry.book_progress && (
                    <span className="text-xs text-cream-paris/60">{entry.book_progress}</span>
                  )}
                </div>
                <p className="mt-2 font-serif text-base leading-relaxed text-cream-paris">
                  {entry.journal_post}
                </p>
              </li>
            ))}
          </ol>
        )}
      </div>

      {/* Native confirmation modal for Reset */}
      <dialog
        ref={dialogRef}
        aria-labelledby="reset-dialog-title"
        className="w-full max-w-md rounded-2xl border border-cream-paris/20 bg-indigo-cobalt p-6 text-cream-paris shadow-2xl"
      >
        <h1 id="reset-dialog-title" className="font-serif text-xl font-semibold">
          Reset what Marie remembers?
        </h1>
        <p className="mt-2 text-sm text-cream-paris/80">
          This permanently deletes your saved French notes, call summaries, and personal facts
          from Marie&apos;s memory.
        </p>
        {resetError && (
          <p className="mt-3 text-sm text-red-300" role="alert">
            {resetError}
          </p>
        )}
        <div className="mt-6 flex flex-wrap justify-end gap-3">
          <button
            type="button"
            autoFocus
            disabled={resetting}
            onClick={closeResetDialog}
            className="min-h-[44px] rounded-lg border border-cream-paris/25 px-4 py-2 text-sm font-medium text-cream-paris hover:border-cream-paris/50"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={resetting}
            onClick={handleConfirmReset}
            className="min-h-[44px] rounded-lg bg-red-500 px-4 py-2 text-sm font-semibold text-white hover:bg-red-400 disabled:opacity-60"
          >
            {resetting ? "Resetting…" : "Yes, reset memory"}
          </button>
        </div>
      </dialog>
    </section>
  );
}
