import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ArchiveDrawer } from "../components/ArchiveDrawer";
import type { CallerProfile, DailyPulse, FrenchNote } from "../lib/api";

const SAMPLE_NOTES: FrenchNote[] = [
  {
    id: "n1",
    mistake: "je suis chaud",
    correction: "j'ai chaud",
    explanation: "Use avoir chaud for temperature.",
    created_at: "2026-12-10T18:00:00Z",
  },
  {
    id: "n2",
    mistake: "visiter mon ami",
    correction: "rendre visite à mon ami",
    explanation: "Use rendre visite à for people.",
    created_at: "2026-12-09T17:00:00Z",
  },
];

const SAMPLE_PROFILE: CallerProfile = {
  name: "Caleb",
  city: "Lagos",
  french_level: "intermediate",
  life_facts: ["Plays piano"],
  open_loops: ["Tell Marie how the gallery opening went"],
  calls: [{ date: "2026-12-10T18:00:00Z", summary: "Practised café French." }],
  last_called_at: "2026-12-10T18:00:00Z",
};

const SAMPLE_JOURNAL: DailyPulse[] = [
  {
    paris_date: "2026-12-08",
    micro_event: "Oldest micro event",
    journal_post: "First journal post.",
    book_progress: "page 90",
    source: "gemini",
  },
  {
    paris_date: "2026-12-10",
    micro_event: "Newest micro event",
    journal_post: "Second journal post.",
    book_progress: "page 112",
    source: "gemini",
  },
];

describe("ArchiveDrawer", () => {
  const origSpeech = window.speechSynthesis;

  afterEach(() => {
    Object.defineProperty(window, "speechSynthesis", {
      value: origSpeech,
      configurable: true,
    });
  });

  it("groups notes by date and hides playback button when speechSynthesis is unsupported", () => {
    // Ensure speechSynthesis is absent in jsdom
    // @ts-expect-error test removal
    delete window.speechSynthesis;

    render(
      <ArchiveDrawer
        notes={SAMPLE_NOTES}
        profile={SAMPLE_PROFILE}
        hasVerifiedCall={true}
        journal={SAMPLE_JOURNAL}
        onResetMemory={vi.fn()}
      />
    );

    const notebookPanel = screen.getByRole("tabpanel", { name: /My French Notebook/i });
    expect(within(notebookPanel).getByText("2026-12-10")).toBeInTheDocument();
    expect(within(notebookPanel).getByText("2026-12-09")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /listen/i })).not.toBeInTheDocument();
  });

  it("requires dialog confirmation before calling reset and shows empty states", async () => {
    const onReset = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(
      <ArchiveDrawer
        notes={SAMPLE_NOTES}
        profile={SAMPLE_PROFILE}
        hasVerifiedCall={true}
        journal={SAMPLE_JOURNAL}
        onResetMemory={onReset}
      />
    );

    await userEvent.click(screen.getByRole("tab", { name: /What Marie remembers/i }));
    expect(screen.getByText("Caleb")).toBeInTheDocument();
    expect(screen.getByText("Plays piano")).toBeInTheDocument();
    expect(screen.getByText("Tell Marie how the gallery opening went")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Reset what Marie remembers/i }));
    expect(onReset).not.toHaveBeenCalled();

    const dialog = document.querySelector("dialog")!;
    await userEvent.click(within(dialog).getByRole("button", { name: /Yes, reset memory/i }));
    expect(onReset).toHaveBeenCalledTimes(1);

    rerender(
      <ArchiveDrawer
        notes={[]}
        profile={null}
        hasVerifiedCall={false}
        journal={SAMPLE_JOURNAL}
        headlineEvents={[{ thread: "lighting", headline: "Benoît argued over warm tungsten spots." }]}
        onResetMemory={onReset}
      />
    );
    expect(
      screen.getByText(/Have Marie call you once and your notebook will appear here/i)
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: /Marie's stories/i }));
    const storiesPanel = screen.getByRole("tabpanel", { name: /Marie's stories/i });
    expect(within(storiesPanel).getByText(/Benoît argued over warm tungsten spots/i)).toBeInTheDocument();
    const items = within(storiesPanel).getAllByRole("listitem");
    expect(items.some((el) => el.textContent?.includes("2026-12-08"))).toBe(true);
    expect(items.some((el) => el.textContent?.includes("2026-12-10"))).toBe(true);
  });
});
