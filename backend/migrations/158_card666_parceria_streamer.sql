-- Card 666: estado da parceria do streamer (pausa, saída e encerramento) e retenção de venda por fraude.
-- Aditiva: não altera linhas existentes. Sem linha em streamer_partnerships vale o streamers.status atual.
set local lock_timeout = '3s';

create table public.streamer_partnerships (
  streamer_id uuid primary key references public.streamers(id) on delete restrict,
  state text not null check (state in ('active','paused','exit_requested','exit_scheduled','ended')),
  -- A pausa pode seguir em andamento enquanto há uma saída pedida, por isso não depende só do estado.
  paused_at timestamptz,
  pause_until timestamptz,
  exit_origin text check (exit_origin in ('streamer','platform')),
  exit_requested_at timestamptz,
  portal_notice_at timestamptz,
  email_delivery_id uuid,
  email_sent_at timestamptz,
  effective_date date,
  -- Encerramento decidido com a pausa em andamento: o aviso contado levanta essa pausa (e não uma posterior).
  from_pause boolean not null default false,
  ended_at timestamptz,
  updated_at timestamptz not null default now(),
  check ((paused_at is null) = (pause_until is null)),
  check (state <> 'paused' or paused_at is not null),
  check ((state in ('exit_requested','exit_scheduled')) = (exit_origin is not null)),
  check ((state in ('exit_requested','exit_scheduled')) = (exit_requested_at is not null)),
  check ((state = 'exit_scheduled') = (effective_date is not null)),
  check ((state = 'ended') = (ended_at is not null))
);

create table public.streamer_partnership_events (
  id uuid primary key default gen_random_uuid(),
  streamer_id uuid not null references public.streamers(id) on delete restrict,
  event text not null check (event in ('paused','resumed','pause_expired','exit_requested','termination_requested',
    'exit_cancelled','termination_cancelled','notice_scheduled','return_held','ended','reactivated')),
  actor_role text not null check (actor_role in ('streamer','superadmin','system')),
  actor_user_id uuid references public.users(id) on delete restrict,
  public_reason text not null check (length(btrim(public_reason)) between 5 and 300),
  effective_date date,
  idempotency_key text check (length(btrim(idempotency_key)) between 8 and 128),
  occurred_at timestamptz not null default now(),
  check (actor_role = 'system' or actor_user_id is not null),
  unique (streamer_id, idempotency_key)
);
create index streamer_partnership_events_idx on public.streamer_partnership_events(streamer_id, occurred_at);

-- Anotações internas: só a equipe lê; nunca entram na resposta nem na exportação do streamer.
create table public.streamer_partnership_notes (
  event_id uuid primary key references public.streamer_partnership_events(id) on delete restrict,
  note text not null check (length(btrim(note)) between 1 and 2000)
);

create table public.streamer_fraud_holds (
  id uuid primary key default gen_random_uuid(),
  streamer_id uuid not null references public.streamers(id) on delete restrict,
  reservation_id uuid not null references public.reservations(id) on delete restrict,
  reason text not null check (length(btrim(reason)) between 5 and 500),
  opened_by uuid not null references public.users(id) on delete restrict,
  opened_at timestamptz not null default now(),
  decision_due date not null,
  idempotency_key text not null check (length(btrim(idempotency_key)) between 8 and 128),
  status text not null default 'open' check (status in ('open','released','confirmed')),
  decided_by uuid references public.users(id) on delete restrict,
  decided_at timestamptz,
  decision_reason text check (length(btrim(decision_reason)) between 5 and 500),
  decision_key text,
  check ((status = 'open') = (decided_at is null)),
  check ((status = 'open') = (decided_by is null)),
  check ((status = 'open') = (decision_reason is null)),
  unique (streamer_id, idempotency_key)
);
-- Uma retenção em vigor (aberta ou confirmada) por venda.
create unique index streamer_fraud_holds_sale_uidx on public.streamer_fraud_holds(reservation_id)
  where status in ('open','confirmed');

create function public.streamer_partnership_history_immutable() returns trigger
language plpgsql set search_path = pg_catalog, public as $$
begin
  raise exception 'Histórico da parceria é somente-inserção' using errcode = '23514';
end $$;
create trigger streamer_partnership_events_immutable before update or delete on public.streamer_partnership_events
  for each row execute function public.streamer_partnership_history_immutable();
create trigger streamer_partnership_notes_immutable before update or delete on public.streamer_partnership_notes
  for each row execute function public.streamer_partnership_history_immutable();

create function public.streamer_fraud_hold_protect() returns trigger
language plpgsql set search_path = pg_catalog, public as $$
begin
  if tg_op = 'DELETE' then
    raise exception 'Retenção por fraude não pode ser apagada' using errcode = '23514';
  end if;
  if old.status <> 'open' or (new.streamer_id, new.reservation_id, new.reason, new.opened_by, new.opened_at,
       new.decision_due, new.idempotency_key) is distinct from
     (old.streamer_id, old.reservation_id, old.reason, old.opened_by, old.opened_at,
       old.decision_due, old.idempotency_key) then
    raise exception 'Dados originais ou decididos da retenção por fraude são imutáveis' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger streamer_fraud_holds_protect before update or delete on public.streamer_fraud_holds
  for each row execute function public.streamer_fraud_hold_protect();

revoke execute on function public.streamer_partnership_history_immutable() from public;
revoke execute on function public.streamer_fraud_hold_protect() from public;

do $$ declare t text; r text; begin
  foreach t in array array['streamer_partnerships','streamer_partnership_events','streamer_partnership_notes',
                           'streamer_fraud_holds'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on table public.%I from public', t);
    foreach r in array array['anon','authenticated'] loop
      if exists (select 1 from pg_roles where rolname=r) then
        execute format('revoke all on table public.%I from %I', t, r);
      end if;
    end loop;
  end loop;
end $$;
