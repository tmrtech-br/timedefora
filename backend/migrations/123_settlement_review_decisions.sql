-- Card 467: decisões imutáveis de revisão de apurações retidas e versionamento.
set local lock_timeout = '3s';

-- 1. Versionamento otimista e registro de causas explicitamente liberadas.
alter table public.owner_settlements
  add column if not exists version integer not null default 1 check (version >= 1),
  add column if not exists released_causes text[] not null default '{}'::text[];

-- 2. Estado terminal 'rejected' em owner_settlements.
alter table public.owner_settlements drop constraint if exists owner_settlements_status_check;
alter table public.owner_settlements add constraint owner_settlements_status_check
  check (status in ('held', 'eligible', 'cancelled', 'paid', 'rejected'));

-- 3. Rejeição é definitiva: bloqueia reabertura ou alteração de valores históricos no banco.
create or replace function public.owner_settlements_rejected_terminal() returns trigger
language plpgsql as $$
begin
  if old.status = 'rejected' and (
    new.status <> 'rejected'
    or new.owner_cents <> old.owner_cents
    or new.base_cents <> old.base_cents
  ) then
    raise exception 'Apuração rejeitada é definitiva e não pode ser reaberta' using errcode = '23514';
  end if;
  return new;
end $$;

drop trigger if exists owner_settlements_rejected_terminal on public.owner_settlements;
create trigger owner_settlements_rejected_terminal
  before update on public.owner_settlements
  for each row execute function public.owner_settlements_rejected_terminal();

-- 4. Tabela de decisões imutáveis de revisão (somente-inserção, sem PII desnecessária).
create table if not exists public.owner_settlement_decisions (
  id uuid primary key default gen_random_uuid(),
  settlement_id uuid not null references public.owner_settlements(id) on delete restrict,
  reservation_id uuid not null references public.reservations(id) on delete restrict,
  owner_user_id uuid not null references public.users(id) on delete restrict,
  action text not null check (action in ('release', 'reject')),
  reason text not null check (length(btrim(reason)) > 0 and length(reason) <= 500),
  actor_user_id uuid not null references public.users(id) on delete restrict,
  idempotency_key text not null check (length(btrim(idempotency_key)) between 8 and 128),
  expected_version integer not null check (expected_version >= 1),
  resulting_version integer not null check (resulting_version > expected_version),
  decided_cause text not null check (length(btrim(decided_cause)) > 0 and length(decided_cause) <= 80),
  origin_classification text not null check (origin_classification in ('real', 'coupon', 'test', 'check')),
  amount_cents integer not null check (amount_cents >= 0),
  status_before text not null check (status_before in ('held', 'eligible', 'cancelled', 'paid', 'rejected')),
  status_after text not null check (status_after in ('held', 'eligible', 'cancelled', 'paid', 'rejected')),
  hold_reason_before text,
  hold_reason_after text,
  snapshot jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  unique (settlement_id, idempotency_key),
  unique (settlement_id, expected_version)
);

create index if not exists owner_settlement_decisions_settlement_idx
  on public.owner_settlement_decisions(settlement_id, created_at desc);
create index if not exists owner_settlement_decisions_created_idx
  on public.owner_settlement_decisions(created_at desc);
create index if not exists owner_settlement_decisions_actor_idx
  on public.owner_settlement_decisions(actor_user_id, created_at desc);

-- 5. Imutabilidade da tabela de decisões.
create or replace function public.owner_settlement_decisions_immutable() returns trigger
language plpgsql as $$
begin
  raise exception 'owner_settlement_decisions é somente-inserção' using errcode = '23514';
end $$;

drop trigger if exists owner_settlement_decisions_immutable on public.owner_settlement_decisions;
create trigger owner_settlement_decisions_immutable
  before update or delete on public.owner_settlement_decisions
  for each row execute function public.owner_settlement_decisions_immutable();

-- 6. Barreira de exclusão LGPD, RLS e revogação de acesso direto.
drop trigger if exists deletion_lifecycle_lock on public.owner_settlement_decisions;
create trigger deletion_lifecycle_lock
  before insert or update or delete on public.owner_settlement_decisions
  for each statement execute function public.deletion_lifecycle_lock();

alter table public.owner_settlement_decisions enable row level security;
revoke all on table public.owner_settlement_decisions from public;
do $$ declare r text; begin
  foreach r in array array['anon','authenticated'] loop
    if exists (select 1 from pg_roles where rolname=r) then
      execute format('revoke all on table public.owner_settlement_decisions from %I', r);
    end if;
  end loop;
end $$;
