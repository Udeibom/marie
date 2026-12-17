import { KeyboardEvent, useRef, useState } from "react";
import type { CallerProfile, DailyPulse, FrenchNote, ParisHeadlineEvent } from "../lib/api";

interface ArchiveDrawerProps {
  notes: FrenchNote[];
  profile: CallerProfile | null;
  hasVerifiedCall: boolean;
  journal: DailyPulse[];
  headlineEvents?: ParisHeadlineEvent[];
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
  headlineEvents = [],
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
  const oldestFirstJournal = [...journal].sort((a, b) =>
    a.paris_date.localeCompare(b.paris_date)
  );

  return (
    <section
      id="notebook"
      aria-labelledby="archive-heading"
      className="py-section border-b border-outline-variant/60 bg-surface-container-lowest"
    >
      <div className="max-w-5xl mx-auto px-gutter-md sm:px-gutter-lg flex flex-col gap-gutter-xl">
        <header className="flex flex-col gap-gutter-xs">
          <h2
            id="archive-heading"
            className="font-headline text-headline-lg-mobile sm:text-headline-lg text-on-surface"
          >
            Notebook &amp; Memory
          </h2>
          <p className="font-body text-body-md text-on-surface-variant">
            Your French corrections, what Marie remembers from your calls, and her daily journal
            from the 20e.
          </p>
        </header>

        {/* 3-Tab Component */}
        <div className="flex flex-col gap-gutter-lg">
          <div
            role="tablist"
            aria-label="Notebook and memory sections"
            className="flex flex-wrap gap-gutter-sm border-b border-outline-variant pb-gutter-sm"
          >
            {TABS.map((tab, idx) => {
              const selected = activeTab === tab.key;
              return (
                <button
                  key={tab.key}
                  ref={(el) => {
                    tabRefs.current[idx] = el;
                  }}
                  type="button"
                  role="tab"
                  id={`tab-${tab.key}`}
                  aria-selected={selected}
                  aria-controls={`panel-${tab.key}`}
                  tabIndex={selected ? 0 : -1}
                  onClick={() => setActiveTab(tab.key)}
                  onKeyDown={(e) => handleTabKeyDown(idx, e)}
                  className={
                    selected
                      ? "px-gutter-md py-2 rounded bg-primary text-on-primary font-label text-label-lg transition-colors duration-state-change"
                      : "px-gutter-md py-2 rounded bg-surface-container-high text-on-surface-variant hover:text-on-surface font-label text-label-lg transition-colors duration-state-change"
                  }
                >
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>

          {/* TAB 1: My French Notebook */}
          <div
            role="tabpanel"
            id="panel-notebook"
            aria-labelledby="tab-notebook"
            tabIndex={0}
            hidden={activeTab !== "notebook"}
            className="flex flex-col gap-gutter-lg"
          >
            {groupedNotes.length === 0 ? (
              <div className="bg-surface-container border border-dashed border-outline-variant rounded p-gutter-xl text-center">
                <p className="font-body text-body-lg text-on-surface-variant max-w-lg mx-auto">
                  No French notes yet. Call Marie or ask her to call you—any corrections she
                  teaches during your calls will appear here.
                </p>
              </div>
            ) : (
              <div className="flex flex-col gap-gutter-xl">
                {groupedNotes.map(([dateKey, dayNotes]) => (
                  <div key={dateKey} className="flex flex-col gap-gutter-md">
                    <h3 className="font-mono text-mono-sm text-secondary uppercase tracking-wider border-b border-outline-variant/50 pb-1">
                      {dateKey}
                    </h3>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-gutter-md items-stretch">
                      {dayNotes.map((note, idx) => (
                        <article
                          key={note.id || `${dateKey}-${idx}`}
                          className="h-full bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col justify-between gap-gutter-md"
                        >
                          <div className="flex flex-col gap-gutter-xs">
                            <h4 className="font-title text-title-md text-on-surface">
                              <span className="line-through text-outline">{note.mistake}</span>{" "}
                              <span aria-hidden="true">→</span>{" "}
                              <span className="text-primary">{note.correction}</span>
                            </h4>
                            <p className="font-body text-body-md text-on-surface-variant">
                              {note.explanation}
                            </p>
                          </div>
                          {canSpeakFrench && (
                            <footer className="flex items-center justify-end pt-gutter-sm border-t border-outline-variant/50">
                              <button
                                type="button"
                                onClick={() => speakFrench(note.correction)}
                                className="inline-flex items-center gap-gutter-xs px-gutter-md py-1.5 rounded bg-surface-container-high text-primary border border-outline-variant font-label text-label-sm hover:bg-surface-bright transition-colors duration-state-change"
                              >
                                <span
                                  className="material-symbols-outlined text-[16px]"
                                  aria-hidden="true"
                                >
                                  volume_up
                                </span>
                                <span>Listen</span>
                              </button>
                            </footer>
                          )}
                        </article>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* TAB 2: What Marie remembers */}
          <div
            role="tabpanel"
            id="panel-memory"
            aria-labelledby="tab-memory"
            tabIndex={0}
            hidden={activeTab !== "memory"}
            className="flex flex-col gap-gutter-lg"
          >
            {!hasVerifiedCall || !profile ? (
              <div className="bg-surface-container border border-dashed border-outline-variant rounded p-gutter-xl text-center">
                <p className="font-body text-body-lg text-on-surface-variant max-w-lg mx-auto">
                  Have Marie call you once and your notebook will appear here.
                </p>
              </div>
            ) : (
              <div className="flex flex-col gap-gutter-lg">
                {/* Profile Details Grid */}
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-gutter-md">
                  <div className="bg-surface-container border border-outline-variant rounded p-gutter-md flex flex-col gap-1">
                    <span className="font-label text-label-sm text-outline">Name</span>
                    <span className="font-title text-title-md text-on-surface">
                      {profile.name || "Not shared yet"}
                    </span>
                  </div>
                  <div className="bg-surface-container border border-outline-variant rounded p-gutter-md flex flex-col gap-1">
                    <span className="font-label text-label-sm text-outline">City</span>
                    <span className="font-title text-title-md text-on-surface">
                      {profile.city || "Not shared yet"}
                    </span>
                  </div>
                  <div className="bg-surface-container border border-outline-variant rounded p-gutter-md flex flex-col gap-1">
                    <span className="font-label text-label-sm text-outline">French level</span>
                    <span className="font-title text-title-md text-primary capitalize">
                      {profile.french_level}
                    </span>
                  </div>
                </div>

                {/* Life Facts & Call Summaries */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-gutter-lg">
                  <div className="bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-md">
                    <h3 className="font-title text-title-lg text-on-surface">Life facts</h3>
                    {profile.life_facts.length === 0 ? (
                      <p className="font-body text-body-md text-on-surface-variant">
                        No personal facts saved yet.
                      </p>
                    ) : (
                      <ul className="flex flex-col gap-gutter-sm font-body text-body-md text-on-surface-variant list-disc pl-5">
                        {profile.life_facts.map((fact, idx) => (
                          <li key={`${fact}-${idx}`}>{fact}</li>
                        ))}
                      </ul>
                    )}
                  </div>

                  <div className="bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-md">
                    <h3 className="font-title text-title-lg text-on-surface">
                      Recent call summaries
                    </h3>
                    {profile.calls.length === 0 ? (
                      <p className="font-body text-body-md text-on-surface-variant">
                        No call summaries saved yet.
                      </p>
                    ) : (
                      <ul className="flex flex-col gap-gutter-md">
                        {profile.calls.map((call, idx) => (
                          <li
                            key={`${call.date}-${idx}`}
                            className="flex flex-col gap-1 border-b border-outline-variant/50 pb-gutter-sm last:border-b-0 last:pb-0"
                          >
                            <span className="font-mono text-mono-sm text-secondary">
                              {call.date.slice(0, 10)}
                            </span>
                            <p className="font-body text-body-md text-on-surface-variant">
                              {call.summary}
                            </p>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>

                {/* Open Threads & Promises */}
                {profile.open_loops && profile.open_loops.length > 0 && (
                  <div className="bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-md">
                    <h3 className="font-title text-title-lg text-on-surface">
                      Ongoing threads &amp; promises
                    </h3>
                    <ul className="flex flex-col gap-gutter-sm font-body text-body-md text-on-surface-variant list-disc pl-5">
                      {profile.open_loops.map((loop, idx) => (
                        <li key={`${loop}-${idx}`}>{loop}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Destructive Reset Action */}
                <div className="flex flex-wrap items-center justify-between gap-gutter-md bg-surface-container-low border border-error/30 rounded p-gutter-md">
                  <p className="font-body text-body-md text-on-surface-variant">
                    Want a clean slate? You can erase everything Marie has saved from your calls.
                  </p>
                  <button
                    type="button"
                    onClick={openResetDialog}
                    className="inline-flex items-center justify-center gap-gutter-sm px-gutter-md py-2 rounded bg-error-container text-on-error-container border border-error/40 font-label text-label-lg hover:bg-error hover:text-on-error transition-colors duration-state-change"
                  >
                    <span>Reset what Marie remembers</span>
                  </button>
                </div>
              </div>
            )}
          </div>

          {/* TAB 3: Marie's stories */}
          <div
            role="tabpanel"
            id="panel-stories"
            aria-labelledby="tab-stories"
            tabIndex={0}
            hidden={activeTab !== "stories"}
            className="flex flex-col gap-gutter-lg"
          >
            {headlineEvents.length > 0 && (
              <div className="bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-sm">
                <h3 className="font-title text-title-md text-on-surface">
                  Today&apos;s headlines in Marie&apos;s life
                </h3>
                <ul className="flex flex-col gap-1.5">
                  {headlineEvents.map((ev, idx) => (
                    <li
                      key={`${ev.thread}-${idx}`}
                      className="font-body text-body-md text-on-surface-variant"
                    >
                      <span className="font-mono text-mono-sm text-secondary uppercase mr-2">
                        {ev.thread}
                      </span>
                      <span>{ev.headline}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {oldestFirstJournal.length === 0 ? (
              <div className="bg-surface-container border border-dashed border-outline-variant rounded p-gutter-xl text-center">
                <p className="font-body text-body-lg text-on-surface-variant">
                  No journal entries yet.
                </p>
              </div>
            ) : (
              <ol className="flex flex-col gap-gutter-md">
                {oldestFirstJournal.map((entry) => (
                  <li key={entry.paris_date}>
                    <article className="bg-surface-container border border-outline-variant rounded p-gutter-lg flex flex-col gap-gutter-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-mono text-mono-sm text-secondary">
                          {entry.paris_date}
                        </span>
                        <span className="font-label text-label-sm text-outline">
                          {entry.book_progress}
                        </span>
                      </div>
                      <p className="font-body text-body-lg text-on-surface text-pretty">
                        {entry.journal_post}
                      </p>
                    </article>
                  </li>
                ))}
              </ol>
            )}
          </div>
        </div>
      </div>

      {/* Native Reset Confirmation Modal */}
      <dialog
        ref={dialogRef}
        role="alertdialog"
        aria-labelledby="reset-dialog-title"
        aria-describedby="reset-dialog-body"
        className="reset-dialog bg-surface-container text-on-surface border border-error/40 rounded p-gutter-lg max-w-md w-[calc(100%-2rem)] shadow-2xl"
      >
        <header className="mb-gutter-sm">
          <h2 id="reset-dialog-title" className="font-headline text-headline-md text-on-surface">
            Reset what Marie remembers?
          </h2>
        </header>

        <div id="reset-dialog-body" className="mb-gutter-lg flex flex-col gap-gutter-sm">
          <p className="font-body text-body-md text-on-surface-variant">
            This permanently deletes your saved French notes, call summaries, and personal facts
            from Marie&apos;s memory.
          </p>
          {resetError && (
            <p role="alert" className="font-label text-label-sm text-error">
              {resetError}
            </p>
          )}
        </div>

        <footer className="flex flex-wrap justify-end gap-gutter-sm">
          <button
            type="button"
            autoFocus
            disabled={resetting}
            onClick={closeResetDialog}
            className="px-gutter-md py-2 rounded bg-surface-container-high text-on-surface border border-outline-variant font-label text-label-lg hover:bg-surface-bright transition-colors duration-state-change"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={resetting}
            onClick={handleConfirmReset}
            className="px-gutter-md py-2 rounded bg-error-container text-on-error-container border border-error/40 font-label text-label-lg hover:bg-error hover:text-on-error disabled:opacity-60 transition-colors duration-state-change"
          >
            {resetting ? "Resetting…" : "Yes, reset memory"}
          </button>
        </footer>
      </dialog>
    </section>
  );
}
