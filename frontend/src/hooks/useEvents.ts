import { useEffect, useRef, useState } from "react";
import type { BrowserEvent } from "../lib/api";

export type EventStreamState = "idle" | "connecting" | "open" | "reconnecting";

const EVENT_TYPES = [
  "call_started",
  "french_note",
  "call_ended",
  "call_status",
  "world_event",
  "memory_note",
] as const;

export function useEvents(enabled: boolean): {
  events: BrowserEvent[];
  connectionState: EventStreamState;
} {
  const [events, setEvents] = useState<BrowserEvent[]>([]);
  const [connectionState, setConnectionState] = useState<EventStreamState>(
    enabled ? "connecting" : "idle"
  );
  const seenIdsRef = useRef<Set<number>>(new Set());
  const lastIdRef = useRef<number>(0);

  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") {
      setConnectionState("idle");
      return;
    }

    let closed = false;
    let source: EventSource | null = null;
    let retryTimer: number | null = null;
    let attempt = 0;

    const handleRawEvent = (ev: MessageEvent<string>) => {
      try {
        const parsed = JSON.parse(ev.data) as BrowserEvent;
        if (typeof parsed?.id !== "number") return;
        if (seenIdsRef.current.has(parsed.id)) return;
        seenIdsRef.current.add(parsed.id);
        if (parsed.id > lastIdRef.current) {
          lastIdRef.current = parsed.id;
        }
        setEvents((prev) => [...prev, parsed]);
      } catch {
        // Ignore malformed payloads
      }
    };

    const connect = () => {
      if (closed) return;
      setConnectionState(attempt === 0 ? "connecting" : "reconnecting");
      const url =
        lastIdRef.current > 0 ? `/api/events?after=${lastIdRef.current}` : "/api/events";
      source = new EventSource(url, { withCredentials: true });

      source.onopen = () => {
        attempt = 0;
        setConnectionState("open");
      };

      for (const eventType of EVENT_TYPES) {
        source.addEventListener(eventType, handleRawEvent as EventListener);
      }
      source.onmessage = handleRawEvent;

      source.onerror = () => {
        if (closed) return;
        source?.close();
        source = null;
        setConnectionState("reconnecting");
        const delayMs = Math.min(15000, 1000 * 2 ** Math.min(attempt, 4));
        attempt += 1;
        retryTimer = window.setTimeout(connect, delayMs);
      };
    };

    connect();

    return () => {
      closed = true;
      if (retryTimer !== null) {
        window.clearTimeout(retryTimer);
      }
      source?.close();
    };
  }, [enabled]);

  return { events, connectionState };
}
