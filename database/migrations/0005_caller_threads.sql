-- Private per-caller advice and deterministic consequences (roadmap step 6.2).
-- Never modifies global world tables (daily_pulses); scoped strictly to one caller.

create table if not exists caller_threads (
  id uuid primary key default gen_random_uuid(),
  phone_number text not null references callers(phone_number) on delete cascade,
  call_sid text not null,
  thread text not null,
  action text not null,
  stance text not null,
  quote text not null,
  rapport_at_time int not null default 0,
  due_at timestamptz not null,
  outcome jsonb not null default '{}'::jsonb,
  delivered_at timestamptz,
  created_at timestamptz not null default now()
);

create index if not exists idx_caller_threads_phone_due
  on caller_threads (phone_number, delivered_at, due_at);

alter table caller_threads enable row level security;

grant select, insert, update, delete on table public.caller_threads to service_role;
