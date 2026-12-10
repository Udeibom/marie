-- Paris-World Voice Exchange initial database schema (SPECIFICATION.md section 10).
-- Idempotent for re-reads/re-runs via IF NOT EXISTS; intended to apply cleanly to an empty database.
-- All tables enable Row Level Security with no policies so anon/publishable keys get no access;
-- only the backend service-role key is used.

create extension if not exists pgcrypto;

create table if not exists callers (
  phone_number text primary key,
  name text,
  city text,
  french_level text not null default 'beginner',
  life_facts jsonb not null default '[]'::jsonb,
  last_called_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists web_sessions (
  id uuid primary key default gen_random_uuid(),
  token_hash text not null unique,
  expires_at timestamptz not null,
  created_at timestamptz not null default now()
);

create table if not exists call_sessions (
  call_sid text primary key,
  phone_number text not null references callers(phone_number) on delete cascade,
  direction text not null check (direction in ('inbound','outbound')),
  browser_session_id uuid references web_sessions(id) on delete set null,
  pairing_code_hash text,
  verified_for_session boolean not null default false,
  status text not null default 'initiated',
  summary text,
  started_at timestamptz,
  ended_at timestamptz,
  finalized_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists french_notes (
  id uuid primary key default gen_random_uuid(),
  phone_number text not null references callers(phone_number) on delete cascade,
  call_sid text references call_sessions(call_sid) on delete set null,
  mistake text not null,
  correction text not null,
  explanation text not null,
  created_at timestamptz not null default now()
);

create table if not exists daily_pulses (
  paris_date date primary key,
  micro_event text not null,
  journal_post text not null,
  book_progress text,
  source text not null default 'gemini',
  created_at timestamptz not null default now()
);

create table if not exists browser_events (
  id bigserial primary key,
  session_id uuid not null references web_sessions(id) on delete cascade,
  type text not null,
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create table if not exists outbound_attempts (
  id bigserial primary key,
  phone_hash text not null,
  session_id uuid,
  ip_hash text,
  created_at timestamptz not null default now()
);

create index if not exists idx_call_sessions_phone_created on call_sessions (phone_number, created_at desc);
create index if not exists idx_french_notes_phone_created on french_notes (phone_number, created_at desc);
create index if not exists idx_browser_events_session_id on browser_events (session_id, id);
create index if not exists idx_outbound_attempts_phone_created on outbound_attempts (phone_hash, created_at);
create index if not exists idx_outbound_attempts_created_at on outbound_attempts (created_at);

alter table callers enable row level security;
alter table web_sessions enable row level security;
alter table call_sessions enable row level security;
alter table french_notes enable row level security;
alter table daily_pulses enable row level security;
alter table browser_events enable row level security;
alter table outbound_attempts enable row level security;
