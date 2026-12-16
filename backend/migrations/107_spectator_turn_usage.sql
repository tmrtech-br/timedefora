set local lock_timeout = '3s';
-- Separate per-grant reservations; global budget/locks reuse turn_usage (082).
create table if not exists public.turn_spectator_usage (
    month date not null references public.turn_usage(month),
    grant_id uuid not null references public.spectator_grants(id) on delete cascade,
    reported_bytes bigint not null default 0 check (reported_bytes >= 0),
    reserved_bytes bigint not null default 0 check (reserved_bytes >= 0),
    reserved_until timestamptz,
    primary key (month, grant_id)
);
create index if not exists turn_spectator_usage_grant on public.turn_spectator_usage(grant_id);
alter table public.turn_spectator_usage enable row level security;
revoke all on public.turn_spectator_usage from public;
