import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import * as api from "../lib/api";

describe("App cold-start wake-up", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("shows 'Waking Marie up' when /api/config or /api/session takes over 4 seconds and unlocks outbound once answered", async () => {
    let resolveConfig!: (val: api.PublicConfigResponse) => void;
    let resolveSession!: (val: { ok: boolean }) => void;

    vi.spyOn(api, "fetchParisStatus").mockResolvedValue({
      date: "2027-01-15",
      weekday: "Friday",
      local_time: "20:15",
      weather: "clear sky",
      temperature: 9.0,
      time_of_day: "night",
      presence_label: "At home near Père Lachaise",
      presence_emoji: "🪴",
      micro_event: "Quiet evening in Paris.",
      book_progress: "page 148 of La Vie devant soi",
    });
    vi.spyOn(api, "fetchParisJournal").mockResolvedValue({ entries: [] });
    vi.spyOn(api, "fetchMyNotes").mockResolvedValue({ notes: [] });
    vi.spyOn(api, "fetchCurrentCall").mockResolvedValue({
      status: null,
      started_at: null,
      call_id: null,
    });
    vi.spyOn(api, "fetchMyProfile").mockRejectedValue(
      new api.ApiError(404, "no_verified_call", "No verified call")
    );

    vi.spyOn(api, "fetchConfig").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveConfig = resolve;
        })
    );
    vi.spyOn(api, "ensureSession").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveSession = resolve;
        })
    );
    const outboundSpy = vi.spyOn(api, "requestOutboundCall");

    render(<App />);

    // Before 4s: not yet showing the waking banner, and outbound button is locked until backend responds
    expect(screen.queryByText(/Waking Marie up/i)).not.toBeInTheDocument();
    const submitBtnBefore = screen.getByRole("button", { name: /Have Marie call me/i });
    expect(submitBtnBefore).toBeDisabled();

    // Advance past 4 seconds while /api/config and /api/session are still pending
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4100);
    });

    expect(screen.getAllByText(/Waking Marie up/i).length).toBeGreaterThan(0);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(outboundSpy).not.toHaveBeenCalled();

    // Now backend responds to /api/config and /api/session
    await act(async () => {
      resolveConfig({
        marie_phone_display: "+1 (555) 123-4567",
        marie_phone_e164: "+15551234567",
        require_pairing_code: false,
      });
      resolveSession({ ok: true });
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.queryByText(/Waking Marie up/i)).not.toBeInTheDocument();
    const submitBtnAfter = screen.getByRole("button", { name: /Have Marie call me/i });
    expect(submitBtnAfter).toBeEnabled();
  });
});
