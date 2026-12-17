export type TimeOfDay = "morning" | "afternoon" | "blue_hour" | "night";
export type FrenchLevel = "beginner" | "intermediate" | "advanced";

export interface PublicConfigResponse {
  marie_phone_display: string;
  marie_phone_e164: string;
  require_pairing_code: boolean;
}

export interface ParisHeadlineEvent {
  thread: string;
  headline: string;
}

export interface ParisStatusResponse {
  date: string;
  weekday: string;
  local_time: string;
  weather: string | null;
  temperature: number | null;
  time_of_day: TimeOfDay;
  presence_label: string;
  presence_emoji: string;
  micro_event: string;
  book_progress: string | null;
  headline_events?: ParisHeadlineEvent[];
}

export interface DailyPulse {
  paris_date: string;
  micro_event: string;
  journal_post: string;
  book_progress: string | null;
  source: "gemini" | "fallback";
  events?: Array<{ thread?: string; headline?: string }>;
  created_at?: string | null;
}

export interface ParisJournalResponse {
  entries: DailyPulse[];
}

export interface OutboundCallRequest {
  phone_number: string;
  consent: boolean;
}

export interface OutboundCallResponse {
  call_sid_public_id: string;
  status: string;
  pairing_code: string | null;
  require_pairing_code: boolean;
}

export interface CurrentCallResponse {
  status: string | null;
  started_at: string | null;
  call_id: string | null;
}

export interface CallSummaryItem {
  date: string;
  summary: string;
}

export interface CallerProfile {
  name: string | null;
  city: string | null;
  french_level: FrenchLevel;
  life_facts: string[];
  open_loops?: string[];
  calls: CallSummaryItem[];
  last_called_at: string | null;
}

export interface FrenchNote {
  id: string;
  mistake: string;
  correction: string;
  explanation: string;
  created_at: string;
}

export interface UserNotesResponse {
  notes: FrenchNote[];
}

export type BrowserEvent =
  | {
      id: number;
      type: "call_started";
      payload: { call_id: string };
      created_at?: string;
    }
  | {
      id: number;
      type: "french_note";
      payload: FrenchNote;
      created_at?: string;
    }
  | {
      id: number;
      type: "call_ended";
      payload: { call_id: string; notes_count: number };
      created_at?: string;
    }
  | {
      id: number;
      type: "call_status";
      payload: {
        call_id: string;
        status: "ringing" | "answered" | "failed" | "busy" | "no-answer";
      };
      created_at?: string;
    }
  | {
      id: number;
      type: "world_event";
      payload: { call_id: string; thread: string; headline: string };
      created_at?: string;
    }
  | {
      id: number;
      type: "memory_note";
      payload: { call_id: string; text: string; kind?: string };
      created_at?: string;
    };

export class ApiError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

export const E164_REGEX = /^\+[1-9]\d{6,14}$/;

export function isValidE164(phone: string): boolean {
  return E164_REGEX.test(phone.trim());
}

async function requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...(init.headers || {}),
      },
      ...init,
    });
  } catch {
    throw new ApiError(0, "network_error", "Unable to reach the Paris-World server.");
  }

  let data: unknown = null;
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    data = await response.json().catch(() => null);
  }

  if (!response.ok) {
    const errObj =
      data && typeof data === "object" && "error" in data
        ? (data as { error?: { code?: string; message?: string } }).error
        : undefined;
    throw new ApiError(
      response.status,
      errObj?.code || `http_${response.status}`,
      errObj?.message || `Request failed (${response.status}).`
    );
  }

  return data as T;
}

export async function ensureSession(): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>("/api/session", { method: "POST" });
}

export async function fetchConfig(): Promise<PublicConfigResponse> {
  return requestJson<PublicConfigResponse>("/api/config");
}

export async function fetchParisStatus(): Promise<ParisStatusResponse> {
  return requestJson<ParisStatusResponse>("/api/paris/status");
}

export async function fetchParisJournal(): Promise<ParisJournalResponse> {
  return requestJson<ParisJournalResponse>("/api/paris/journal");
}

export async function fetchCurrentCall(): Promise<CurrentCallResponse> {
  return requestJson<CurrentCallResponse>("/api/calls/current");
}

export async function requestOutboundCall(
  payload: OutboundCallRequest
): Promise<OutboundCallResponse> {
  return requestJson<OutboundCallResponse>("/api/calls/outbound", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchMyProfile(): Promise<CallerProfile> {
  return requestJson<CallerProfile>("/api/user/me/profile");
}

export async function fetchMyNotes(): Promise<UserNotesResponse> {
  return requestJson<UserNotesResponse>("/api/user/me/notes");
}

export async function resetMyMemory(): Promise<{ ok: boolean }> {
  return requestJson<{ ok: boolean }>("/api/user/me/reset", {
    method: "DELETE",
    body: JSON.stringify({ confirm: true }),
  });
}
