-- MEL-0049 P2: estado durável; nenhum console é inscrito ou liberado por esta migração.
set local lock_timeout = '3s';

create table if not exists public.multiplayer_session_gates (
    console_id uuid primary key references public.consoles(id),
    physical_device_id uuid not null unique references public.physical_console_devices(id),
    state text not null check (state in ('ready', 'opening', 'active', 'guest_active', 'waiting', 'retry_wait', 'blocked')),
    generation bigint not null default 0 check (generation >= 0),
    -- Snapshots como no ledger operacional: a limpeza não depende de FKs de posse.
    lease_generation bigint,
    agent_id uuid,
    agent_boot_id uuid,
    attempts smallint not null default 0 check (attempts between 0 and 2),
    interval_seconds integer not null default 10 check (interval_seconds between 1 and 600),
    retry_seconds integer not null default 30 check (retry_seconds between 1 and 3600 and retry_seconds > interval_seconds),
    closed_at timestamptz,
    opened_at timestamptz,
    retry_after timestamptz,
    updated_at timestamptz not null default clock_timestamp(),
    check (state <> 'retry_wait' or (retry_after is not null and attempts = 1)),
    check (state <> 'waiting' or closed_at is not null)
);

alter table public.multiplayer_session_gates enable row level security;
