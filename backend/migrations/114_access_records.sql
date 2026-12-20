-- Card 426: registros de acesso (conta, IP, data e hora) guardados por 6 meses (Marco Civil),
-- independentes da exclusão da conta e da retenção da auditoria. Tabela privada e mínima:
-- sem user_agent, sem conteúdo da requisição e sem chave estrangeira (a conta pode ser anonimizada).
set local lock_timeout = '3s';

create table if not exists public.access_records (
  id bigint generated always as identity primary key,
  user_id uuid not null,
  ip text not null,
  occurred_at timestamptz not null,
  origin text not null check (origin in ('login','stream_start','stream_end','activity'))
);
create index if not exists access_records_occurred_idx on public.access_records (occurred_at);
create index if not exists access_records_user_idx on public.access_records (user_id, ip, occurred_at);
alter table public.access_records enable row level security;

create or replace function public.access_record_login() returns trigger
language plpgsql security definer set search_path = pg_catalog, public as $$
begin
  if coalesce(new.ip, '') <> '' then
    insert into public.access_records(user_id, ip, occurred_at, origin)
    values (new.user_id, new.ip, new.created_at, 'login');
  end if;
  return null;
end $$;

create or replace function public.access_record_stream() returns trigger
language plpgsql security definer set search_path = pg_catalog, public as $$
declare v_start boolean := tg_op = 'INSERT';
begin
  if coalesce(new.ip, '') <> '' then
    insert into public.access_records(user_id, ip, occurred_at, origin)
    select s.user_id, new.ip,
           case when v_start then new.connected_at else new.disconnected_at end,
           case when v_start then 'stream_start' else 'stream_end' end
      from public.game_sessions s where s.id = new.session_id;
  end if;
  return null;
end $$;

-- Atividade autenticada: no máximo um registro por conta, IP e minuto. Sem índice único de
-- propósito: um conflito faria transações do mesmo usuário esperarem umas pelas outras.
create or replace function public.access_record_activity() returns trigger
language plpgsql security definer set search_path = pg_catalog, public as $$
declare v_minute timestamptz := date_trunc('minute', new.occurred_at);
begin
  if new.actor_user_id is not null and coalesce(new.actor_ip, '') <> '' then
    insert into public.access_records(user_id, ip, occurred_at, origin)
    select new.actor_user_id, new.actor_ip, new.occurred_at, 'activity'
     where not exists (select 1 from public.access_records r
                        where r.user_id = new.actor_user_id and r.ip = new.actor_ip and r.origin = 'activity'
                          and r.occurred_at >= v_minute and r.occurred_at < v_minute + interval '1 minute');
  end if;
  return null;
end $$;

drop trigger if exists access_record_login on public.auth_sessions;
create trigger access_record_login after insert on public.auth_sessions
  for each row execute function public.access_record_login();
drop trigger if exists access_record_stream_start on public.session_connections;
create trigger access_record_stream_start after insert on public.session_connections
  for each row execute function public.access_record_stream();
drop trigger if exists access_record_stream_end on public.session_connections;
create trigger access_record_stream_end after update of disconnected_at on public.session_connections
  for each row when (old.disconnected_at is null and new.disconnected_at is not null)
  execute function public.access_record_stream();
drop trigger if exists access_record_activity on public.audit_logs;
create trigger access_record_activity after insert on public.audit_logs
  for each row execute function public.access_record_activity();

-- Expurgo: único prazo de retenção. Lotes limitados.
create or replace function public.access_records_purge() returns integer
language plpgsql security definer set search_path = pg_catalog, public set row_security = off as $$
declare v_count integer;
begin
  delete from public.access_records where id in (
    select id from public.access_records
     where occurred_at < statement_timestamp() - interval '6 months'
     order by occurred_at limit 5000 for update skip locked);
  get diagnostics v_count = row_count;
  return v_count;
end $$;

-- Carga inicial do que ainda existe dentro do prazo. Pode ser repetida sem duplicar.
insert into public.access_records(user_id, ip, occurred_at, origin)
select h.user_id, h.ip, h.occurred_at, h.origin from (
  select user_id, ip, created_at as occurred_at, 'login' as origin from public.auth_sessions
  union all
  select s.user_id, c.ip, c.connected_at, 'stream_start'
    from public.session_connections c join public.game_sessions s on s.id = c.session_id
  union all
  select s.user_id, c.ip, c.disconnected_at, 'stream_end'
    from public.session_connections c join public.game_sessions s on s.id = c.session_id
  union all
  select actor_user_id, actor_ip, min(occurred_at), 'activity' from public.audit_logs
   where actor_user_id is not null and occurred_at >= statement_timestamp() - interval '6 months'
   group by actor_user_id, actor_ip, date_trunc('minute', occurred_at)
) h
where coalesce(h.ip, '') <> '' and h.occurred_at >= statement_timestamp() - interval '6 months'
  and not exists (select 1 from public.access_records r
                   where r.user_id = h.user_id and r.ip = h.ip
                     and r.occurred_at = h.occurred_at and r.origin = h.origin);

-- Acesso restrito: remove inclusive grants herdados de ALTER DEFAULT PRIVILEGES.
revoke all on public.access_records from public;
revoke all on sequence public.access_records_id_seq from public;
revoke execute on function public.access_record_login(), public.access_record_stream(),
  public.access_record_activity(), public.access_records_purge() from public;
do $$
declare r record;
begin
  for r in
    select x.grantee::regrole as role_name from pg_class c
    cross join lateral aclexplode(c.relacl) x
    where c.oid = 'public.access_records'::regclass and x.grantee <> 0 and x.grantee <> c.relowner
    group by x.grantee
  loop
    execute format('revoke all on table public.access_records from %s', r.role_name);
  end loop;
  for r in
    select x.grantee::regrole as role_name from pg_class c
    cross join lateral aclexplode(c.relacl) x
    where c.oid = 'public.access_records_id_seq'::regclass and x.grantee <> 0 and x.grantee <> c.relowner
    group by x.grantee
  loop
    execute format('revoke all on sequence public.access_records_id_seq from %s', r.role_name);
  end loop;
  for r in
    select p.oid::regprocedure as fn, x.grantee::regrole as role_name from pg_proc p
    cross join lateral aclexplode(p.proacl) x
    where p.oid in ('public.access_record_login()'::regprocedure, 'public.access_record_stream()'::regprocedure,
        'public.access_record_activity()'::regprocedure, 'public.access_records_purge()'::regprocedure)
      and x.grantee <> 0 and x.grantee <> p.proowner
    group by p.oid, x.grantee
  loop
    execute format('revoke all on function %s from %s', r.fn, r.role_name);
  end loop;
end $$;
