-- Relationship memory per caller (roadmap step 5.1).
-- Kept separate from callers.life_facts (personal facts) and french_notes (learning memory).
-- RLS enabled with no policies; accessed exclusively via backend service-role key.

create table if not exists relationships (
  phone_number text primary key references callers(phone_number) on delete cascade,
  rapport int not null default 0,
  stage text not null default 'new',
  call_count int not null default 0,
  loops jsonb not null default '[]'::jsonb,
  moments jsonb not null default '[]'::jsonb,
  last_mood text,
  last_callback_at timestamptz,
  updated_at timestamptz not null default now()
);

alter table relationships enable row level security;

grant select, insert, update, delete on table public.relationships to service_role;
