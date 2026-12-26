-- Least-privilege table grants for backend service_role on post-init tables.
-- Keeps Row Level Security enabled with no anon/authenticated policies.
-- Idempotent: safe to run more than once on existing or fresh databases.

grant select on table public.kill_switch to service_role;
grant select, insert, update, delete on table public.relationships to service_role;
grant select, insert, update, delete on table public.caller_threads to service_role;
