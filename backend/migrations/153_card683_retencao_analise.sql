-- Card 683: histórico de análise, sem cálculo de vencimento nem movimentação financeira.
set local lock_timeout = '3s';

create table public.streamer_review_holds (
  id uuid primary key default gen_random_uuid(),
  commission_id uuid not null references public.streamer_commissions(id) on delete restrict,
  held_at timestamptz not null,
  initial_reason text,
  original_days integer not null check (original_days between 1 and 365),
  original_external_days integer not null check (original_external_days between 1 and 365),
  original_day_type text not null check (original_day_type in ('business', 'calendar')),
  original_external_day_type text not null check (original_external_day_type in ('business', 'calendar')),
  original_basis text not null check (original_basis in ('general', 'bank_dispute')),
  original_holidays jsonb not null check (jsonb_typeof(original_holidays) = 'array'),
  ended_at timestamptz,
  end_status text check (end_status in ('eligible', 'paid', 'rejected', 'cancelled', 'expired')),
  check ((ended_at is null) = (end_status is null))
);
create unique index streamer_review_one_open on public.streamer_review_holds(commission_id) where ended_at is null;

create table public.streamer_review_history (
  id uuid primary key default gen_random_uuid(),
  hold_id uuid not null references public.streamer_review_holds(id) on delete restrict,
  event text not null check (event in ('held', 'reason_changed', 'closed', 'platform_delay')),
  reason text,
  status text,
  actor_user_id uuid references public.users(id) on delete restrict,
  idempotency_key text,
  occurred_at timestamptz not null default now(),
  check (event <> 'platform_delay' or (actor_user_id is not null and length(btrim(coalesce(reason,''))) between 5 and 200 and length(coalesce(idempotency_key,'')) between 8 and 128))
);
create unique index streamer_review_delay_key on public.streamer_review_history(hold_id, idempotency_key) where event='platform_delay';
create index streamer_review_history_hold_idx on public.streamer_review_history(hold_id, occurred_at);
create function public.streamer_review_history_immutable() returns trigger language plpgsql set search_path = pg_catalog, public as $$
begin
  raise exception 'Histórico de retenção é somente-inserção' using errcode = '23514';
end $$;
create trigger streamer_review_history_immutable before update or delete on public.streamer_review_history
  for each row execute function public.streamer_review_history_immutable();

create function public.streamer_review_protect_original() returns trigger language plpgsql set search_path = pg_catalog, public as $$
begin
  if tg_op = 'DELETE' then raise exception 'Retenção não pode ser apagada'; end if;
  if (new.commission_id, new.held_at, new.initial_reason, new.original_days, new.original_external_days,
      new.original_day_type, new.original_external_day_type, new.original_basis, new.original_holidays)
     is distinct from
     (old.commission_id, old.held_at, old.initial_reason, old.original_days, old.original_external_days,
      old.original_day_type, old.original_external_day_type, old.original_basis, old.original_holidays)
     or old.ended_at is not null then
    raise exception 'Dados originais da retenção são imutáveis';
  end if;
  return new;
end $$;
create trigger streamer_review_protect_original before update or delete on public.streamer_review_holds
  for each row execute function public.streamer_review_protect_original();

-- Os parâmetros são fotografados quando a retenção começa, inclusive o calendário configurado.
create function public.streamer_review_open(p_commission uuid, p_reason text, p_time timestamptz) returns uuid
language plpgsql set search_path = pg_catalog, public as $$
declare h uuid; days integer; external_days integer; day_type text; external_type text; holidays jsonb;
begin
  select coalesce((select (value #>> '{}')::integer from public.global_settings where key='streamer_review_days'), 10),
         coalesce((select (value #>> '{}')::integer from public.global_settings where key='streamer_review_external_days'), 30),
         coalesce((select value #>> '{}' from public.global_settings where key='streamer_review_day_type'), 'business'),
         coalesce((select value #>> '{}' from public.global_settings where key='streamer_review_external_day_type'), 'calendar'),
         coalesce((select value from public.global_settings where key='streamer_review_holidays'), '[]'::jsonb)
    into days, external_days, day_type, external_type, holidays;
  insert into public.streamer_review_holds(commission_id, held_at, initial_reason, original_days,
       original_external_days, original_day_type, original_external_day_type, original_basis, original_holidays)
    values (p_commission, p_time, p_reason, days, external_days, day_type, external_type,
            case when exists (select 1 from public.streamer_commissions c join public.payments p on p.reservation_id=c.reservation_id
                              where c.id=p_commission and p.status='charged_back' and not p.is_duplicate
                                and not ('chargeback' = any(c.released_causes)))
                 then 'bank_dispute' else 'general' end,
            holidays) returning id into h;
  insert into public.streamer_review_history(hold_id, event, reason, status, occurred_at, actor_user_id)
    values (h, 'held', p_reason, 'held', p_time, nullif(current_setting('app.actor_id', true),'')::uuid);
  return h;
end $$;

-- Retenções já existentes começam na data da migração, sem inferir datas históricas.
select public.streamer_review_open(id, hold_reason, now()) from public.streamer_commissions where status='held';

create function public.streamer_review_track() returns trigger language plpgsql set search_path = pg_catalog, public as $$
declare h uuid; previous_status text; previous_reason text;
begin
  if tg_op = 'UPDATE' then previous_status := old.status; previous_reason := old.hold_reason; end if;
  if new.status = 'held' and (tg_op = 'INSERT' or previous_status <> 'held') then
    perform public.streamer_review_open(new.id, new.hold_reason, now());
  elsif tg_op = 'UPDATE' and previous_status = 'held' then
    select id into h from public.streamer_review_holds where commission_id=new.id and ended_at is null for update;
    if h is null then raise exception 'Retenção sem histórico'; end if;
    if new.status <> 'held' then
      update public.streamer_review_holds set ended_at=now(), end_status=new.status where id=h;
      insert into public.streamer_review_history(hold_id,event,reason,status,actor_user_id) values (h,'closed',new.hold_reason,new.status,nullif(current_setting('app.actor_id', true),'')::uuid);
    elsif new.hold_reason is distinct from previous_reason then
      insert into public.streamer_review_history(hold_id,event,reason,status,actor_user_id) values (h,'reason_changed',new.hold_reason,new.status,nullif(current_setting('app.actor_id', true),'')::uuid);
    end if;
  end if;
  return new;
end $$;

revoke execute on function public.streamer_review_open(uuid,text,timestamptz) from public;
revoke execute on function public.streamer_review_track() from public;
revoke execute on function public.streamer_review_protect_original() from public;
revoke execute on function public.streamer_review_history_immutable() from public;
create trigger streamer_review_track after insert or update of status, hold_reason on public.streamer_commissions
  for each row execute function public.streamer_review_track();

do $$ declare t text; r text; begin
  foreach t in array array['streamer_review_holds','streamer_review_history'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on table public.%I from public', t);
    foreach r in array array['anon','authenticated'] loop
      if exists (select 1 from pg_roles where rolname=r) then
        execute format('revoke all on table public.%I from %I', t, r);
      end if;
    end loop;
  end loop;
end $$;
