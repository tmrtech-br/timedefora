-- Card 664: fatos usados pelas regras deixam de depender de audit_logs, que tem prazo de descarte. Aditiva.
set local lock_timeout = '5s';

create table public.psn_account_disable_proofs (
  psn_account_id uuid primary key references public.psn_accounts(id) on delete cascade,
  disabled_by text not null check (disabled_by in ('owner', 'team')),
  requested_at timestamptz not null
);
create table public.reservation_purchase_facts (
  reservation_id uuid primary key references public.reservations(id) on delete cascade,
  confirmed_starts_at timestamptz not null
);
create table public.streamer_release_proofs (
  streamer_id uuid primary key references public.streamers(id) on delete cascade,
  released_at timestamptz not null
);
alter table public.stripe_accounts add column activated_at timestamptz;

do $$ declare t text; r text; begin
  foreach t in array array['psn_account_disable_proofs', 'reservation_purchase_facts', 'streamer_release_proofs'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on public.%I from public', t);
    foreach r in array array['anon', 'authenticated'] loop
      if exists (select 1 from pg_roles where rolname = r) then
        execute format('revoke all on public.%I from %I', t, r);
      end if;
    end loop;
  end loop;
end $$;

-- Mesma ordem de quem grava (tabela de origem antes da auditoria). Nenhuma escrita passa entre a criação
-- dos gatilhos e o preenchimento do histórico.
lock table public.psn_accounts, public.reservations, public.streamers, public.stripe_accounts
  in share row exclusive mode;
lock table public.audit_logs in share row exclusive mode;

-- Gravação no banco: a API anterior continua alimentando os registros durante a publicação.
create function public.card664_record_event() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  if new.action = 'psn.account_disable_requested' and new.table_name = 'psn_accounts' then
    insert into public.psn_account_disable_proofs as p (psn_account_id, disabled_by, requested_at)
      select a.id, case when new.details ->> 'by' = 'owner' then 'owner' else 'team' end, new.occurred_at
        from public.psn_accounts a where a.id::text = new.record_id
      on conflict (psn_account_id) do update
        set disabled_by = excluded.disabled_by, requested_at = excluded.requested_at
        where excluded.requested_at >= p.requested_at;
  elsif new.action = 'streamer.account_released' then
    insert into public.streamer_release_proofs (streamer_id, released_at)
      select s.id, new.occurred_at from public.streamers s where s.id::text = new.record_id
      on conflict (streamer_id) do nothing;
  elsif new.action = 'payment.stripe_status_changed' and new.table_name = 'stripe_accounts'
        and new.details ->> 'to' = 'active' then
    update public.stripe_accounts set activated_at = greatest(activated_at, new.occurred_at)
      where user_id::text = new.record_id;
  end if;
  return null;
end $$;
create trigger card664_record_event after insert on public.audit_logs
  for each row when (new.action in ('psn.account_disable_requested', 'streamer.account_released',
                                    'payment.stripe_status_changed'))
  execute function public.card664_record_event();

-- Só a primeira confirmação fica: é o horário informado na compra.
create function public.card664_record_purchase() returns trigger
language plpgsql security definer set search_path = pg_catalog, public, pg_temp as $$
begin
  insert into public.reservation_purchase_facts (reservation_id, confirmed_starts_at)
    values (new.id, new.starts_at)
    on conflict (reservation_id) do nothing;
  return null;
end $$;
create trigger card664_record_purchase after insert or update on public.reservations
  for each row when (new.status = 'confirmed')
  execute function public.card664_record_purchase();

-- Fatos gravados uma única vez não mudam; a exclusão em cascata continua permitida.
create function public.card664_keep_fact() returns trigger
language plpgsql set search_path = pg_catalog, public, pg_temp as $$
begin
  raise exception '% não aceita alteração', tg_table_name;
end $$;
create trigger card664_keep_fact before update on public.reservation_purchase_facts
  for each row execute function public.card664_keep_fact();
create trigger card664_keep_fact before update on public.streamer_release_proofs
  for each row execute function public.card664_keep_fact();

revoke all on function public.card664_keep_fact() from public;
revoke all on function public.card664_record_event() from public;
revoke all on function public.card664_record_purchase() from public;

-- Histórico, com o mesmo critério das consultas anteriores. Pode ser repetido.
-- backfill:begin
insert into public.psn_account_disable_proofs as p (psn_account_id, disabled_by, requested_at)
  select distinct on (a.id) a.id, case when d.details ->> 'by' = 'owner' then 'owner' else 'team' end, d.occurred_at
    from public.audit_logs d join public.psn_accounts a on a.id::text = d.record_id
   where d.action = 'psn.account_disable_requested' and d.table_name = 'psn_accounts'
   order by a.id, d.occurred_at desc, d.id desc
  on conflict (psn_account_id) do update
    set disabled_by = excluded.disabled_by, requested_at = excluded.requested_at
    where excluded.requested_at > p.requested_at;

insert into public.reservation_purchase_facts (reservation_id, confirmed_starts_at)
  select distinct on (r.id) r.id, (d.new_data ->> 'starts_at')::timestamptz
    from public.audit_logs d join public.reservations r on r.id::text = d.record_id
   where d.table_name = 'reservations' and d.new_data ->> 'status' = 'confirmed'
     and d.new_data ->> 'starts_at' is not null
   order by r.id, d.id
  on conflict (reservation_id) do nothing;

insert into public.streamer_release_proofs (streamer_id, released_at)
  select s.id, min(d.occurred_at)
    from public.audit_logs d join public.streamers s on s.id::text = d.record_id
   where d.action = 'streamer.account_released'
   group by s.id
  on conflict (streamer_id) do nothing;

update public.stripe_accounts a set activated_at = e.at
  from (select record_id, max(occurred_at) as at from public.audit_logs
         where table_name = 'stripe_accounts' and action = 'payment.stripe_status_changed'
           and details ->> 'to' = 'active'
         group by record_id) e
 where e.record_id = a.user_id::text and (a.activated_at is null or a.activated_at < e.at);
-- backfill:end
