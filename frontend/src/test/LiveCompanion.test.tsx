import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LiveCompanion } from "../components/LiveCompanion";
import * as api from "../lib/api";

describe("LiveCompanion", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  const baseConfig: api.PublicConfigResponse = {
    marie_phone_display: "+1 (555) 123-4567",
    marie_phone_e164: "+15551234567",
    require_pairing_code: true,
  };

  it("validates E.164 phone number and required consent before submitting", async () => {
    const spy = vi.spyOn(api, "requestOutboundCall");
    render(
      <LiveCompanion
        config={baseConfig}
        currentCall={null}
        events={[]}
        connectionState="open"
        onCallInitiated={vi.fn()}
      />
    );

    const phoneInput = screen.getByLabelText(/Have Marie call me/i);
    await userEvent.type(phoneInput, "08162388084");
    await userEvent.click(screen.getByRole("button", { name: /Have Marie call me/i }));

    expect(screen.getByText(/Use E.164 format/i)).toBeInTheDocument();
    expect(spy).not.toHaveBeenCalled();

    await userEvent.clear(phoneInput);
    await userEvent.type(phoneInput, "+2348162388084");
    await userEvent.click(screen.getByRole("button", { name: /Have Marie call me/i }));

    expect(screen.getByText(/confirm this is your number/i)).toBeInTheDocument();
    expect(spy).not.toHaveBeenCalled();
  });

  it("shows pairing code on outbound submit and updates status and live note cards", async () => {
    vi.spyOn(api, "requestOutboundCall").mockResolvedValue({
      call_sid_public_id: "pub-123",
      status: "initiated",
      pairing_code: "4829",
      require_pairing_code: true,
    });
    const onCallInitiated = vi.fn();

    const { rerender } = render(
      <LiveCompanion
        config={baseConfig}
        currentCall={null}
        events={[]}
        connectionState="open"
        onCallInitiated={onCallInitiated}
      />
    );

    await userEvent.type(screen.getByLabelText(/Have Marie call me/i), "+2348162388084");
    await userEvent.click(screen.getByRole("checkbox"));
    await userEvent.click(screen.getByRole("button", { name: /Have Marie call me/i }));

    await waitFor(() => {
      expect(screen.getByText("4829")).toBeInTheDocument();
    });
    expect(screen.getByText(/Answer the call and enter this code/i)).toBeInTheDocument();
    expect(screen.getByText(/Calling your phone/i)).toBeInTheDocument();
    expect(onCallInitiated).toHaveBeenCalledTimes(1);

    const noteEvent: api.BrowserEvent = {
      id: 2,
      type: "french_note",
      payload: {
        id: "n-1",
        mistake: "je suis chaud",
        correction: "j'ai chaud",
        explanation: "Use avoir chaud for feeling hot.",
        created_at: "2026-12-10T18:00:00Z",
      },
    };

    rerender(
      <LiveCompanion
        config={baseConfig}
        currentCall={null}
        events={[
          { id: 1, type: "call_started", payload: { call_id: "pub-123" } },
          noteEvent,
          {
            id: 3,
            type: "world_event",
            payload: { call_id: "pub-123", thread: "lighting", headline: "Benoît asked for tungsten spots." },
          },
          {
            id: 4,
            type: "memory_note",
            payload: { call_id: "pub-123", text: "Lives near Ikeja", kind: "fact" },
          },
        ]}
        connectionState="reconnecting"
        onCallInitiated={onCallInitiated}
      />
    );

    expect(screen.getByText(/Connected with Marie/i)).toBeInTheDocument();
    expect(screen.getByText("je suis chaud")).toBeInTheDocument();
    expect(screen.getByText("j'ai chaud")).toBeInTheDocument();
    expect(screen.getByText(/Benoît asked for tungsten spots/i)).toBeInTheDocument();
    expect(screen.getByText(/Lives near Ikeja/i)).toBeInTheDocument();
    expect(screen.getByText(/Reconnecting live updates/i)).toBeInTheDocument();
  });
});
