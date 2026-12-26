-- Database-backed kill switch (read by backend/app/son/gateways.py::is_kill_switch_active).
-- Before this migration the backend queried a table that did not exist and silently ignored the error,
-- so only the KILL_SWITCH environment variable worked.
--
-- Pause all calls:    update kill_switch set enabled = true,  updated_at = now() where id = 1;
-- Resume all calls:   update kill_switch set enabled = false, updated_at = now() where id = 1;
-- Idempotent: safe to run more than once. Backend service-role key only (RLS on, no policies).

create table if not exists kill_switch (
  id integer primary key,
  enabled boolean not null default false,
  updated_at timestamptz not null default now(),
  constraint kill_switch_single_row check (id = 1)
);

insert into kill_switch (id, enabled) values (1, false)
on conflict (id) do nothing;

alter table kill_switch enable row level security;

grant select on table public.kill_switch to service_role;
