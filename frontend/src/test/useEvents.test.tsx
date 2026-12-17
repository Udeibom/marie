import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useEvents } from "../hooks/useEvents";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((ev: MessageEvent<string>) => void) | null = null;
  listeners: Record<string, Array<(ev: MessageEvent<string>) => void>> = {};
  closed = false;

  constructor(public url: string) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, cb: (ev: MessageEvent<string>) => void) {
    this.listeners[type] = this.listeners[type] || [];
    this.listeners[type].push(cb);
  }

  emit(type: string, data: unknown) {
    const msg = new MessageEvent(type, { data: JSON.stringify(data) });
    for (const cb of this.listeners[type] || []) {
      cb(msg);
    }
  }

  close() {
    this.closed = true;
  }
}

describe("useEvents", () => {
  const origES = globalThis.EventSource;

  beforeEach(() => {
    FakeEventSource.instances = [];
    // @ts-expect-error test mock
    globalThis.EventSource = FakeEventSource;
  });

  afterEach(() => {
    globalThis.EventSource = origES;
    vi.useRealTimers();
  });

  it("deduplicates events by id and transitions to reconnecting on error", () => {
    const { result } = renderHook(() => useEvents(true));
    const es = FakeEventSource.instances[0];
    expect(es.url).toBe("/api/events");

    act(() => {
      es.onopen?.();
      es.emit("french_note", {
        id: 7,
        type: "french_note",
        payload: {
          id: "n7",
          mistake: "a",
          correction: "b",
          explanation: "c",
          created_at: "2026-12-10T18:00:00Z",
        },
      });
      // Duplicate event id=7 must be ignored
      es.emit("french_note", {
        id: 7,
        type: "french_note",
        payload: {
          id: "n7",
          mistake: "a",
          correction: "b",
          explanation: "c",
          created_at: "2026-12-10T18:00:00Z",
        },
      });
      es.emit("world_event", {
        id: 8,
        type: "world_event",
        payload: { call_id: "c1", thread: "lighting", headline: "Benoît moved two spots." },
      });
      es.emit("memory_note", {
        id: 9,
        type: "memory_note",
        payload: { call_id: "c1", text: "Lives in Lagos", kind: "fact" },
      });
    });

    expect(result.current.connectionState).toBe("open");
    expect(result.current.events).toHaveLength(3);

    act(() => {
      es.onerror?.();
    });
    expect(result.current.connectionState).toBe("reconnecting");
  });
});
