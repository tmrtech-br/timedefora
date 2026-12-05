-- Incidentes de abertura cloud PS5 inconclusiva (motivo + regra da última recusa)
create table if not exists public.ps5_cloud_incidents (
  id uuid primary key default gen_random_uuid(),
  preparation_id uuid not null references public.console_preparations(id) on delete cascade,
  reservation_id uuid not null references public.reservations(id) on delete cascade,
  console_id uuid not null references public.consoles(id) on delete cascade,
  game_id uuid not null references public.games(id) on delete cascade,
  reason text not null,
  rule text not null default '',
  attempt integer not null check (attempt >= 1),
  outcome text not null check (outcome in ('paused', 'failed')),
  created_at timestamptz not null default now()
);

create index if not exists ps5_cloud_incidents_prep_reason_rule_idx
  on public.ps5_cloud_incidents(preparation_id, reason, rule);

create index if not exists ps5_cloud_incidents_created_at_idx
  on public.ps5_cloud_incidents(created_at desc);

alter table public.ps5_cloud_incidents enable row level security;
revoke all on table public.ps5_cloud_incidents from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on table public.ps5_cloud_incidents from anon;
  end if;
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    revoke all on table public.ps5_cloud_incidents from authenticated;
  end if;
end $$;
