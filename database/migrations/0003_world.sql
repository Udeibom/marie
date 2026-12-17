-- Deterministic world engine events stored per Paris date (roadmap step 3.3).
-- Idempotent for re-runs; legacy rows keep '[]'::jsonb and are treated as legacy pulses.

alter table daily_pulses
  add column if not exists events jsonb not null default '[]'::jsonb;
