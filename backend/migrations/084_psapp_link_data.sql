-- MEL-0074 P2. SOMENTE PREPARADA: não aplicar nesta entrega.
-- Reversão: retornar o código; preservar evidências e dados privados.
-- Não altera login Remote Play, sessões, configurações ou agente.
-- policy_acceptances não serve: enum de contexto fechado e registro mutável.
create table if not exists public.psapp_notices (
    version text primary key,
    body text not null,
    text_hash text not null check(text_hash=encode(sha256(convert_to(body,'UTF8')),'hex')),
    created_at timestamptz not null default clock_timestamp(),
    unique(version,text_hash)
);
insert into public.psapp_notices(version,body,text_hash)
select 'ps-app-notice-v1',body,encode(sha256(convert_to(body,'UTF8')),'hex') from (values (
    'Autorizar esta integração permite acesso à sua conta PlayStation por credenciais derivadas do NPSSO. Há risco de acesso indevido e de restrições ou suspensão pela Sony. O NPSSO não será armazenado; credenciais derivadas ficarão cifradas até a revogação. Não coletaremos PS Plus, histórico ou troféus. Em caso de dúvidas, consulte os Termos de Serviço da PlayStation: https://www.playstation.com/pt-br/legal/terms-of-service/')) as notice(body)
on conflict (version) do nothing;

create table if not exists public.psapp_acceptances (
    id uuid primary key default gen_random_uuid(),
    -- IDs históricos sem cascata: expurgo de sessão/autorizações não apaga prova.
    actor_user_id uuid not null,
    auth_session_id uuid not null,
    psn_account_id uuid not null,
    authorization_id uuid not null unique,
    notice_version text not null,
    notice_hash text not null,
    accepted_at timestamptz not null default clock_timestamp(),
    password_verified_at timestamptz not null,
    mfa_verified_at timestamptz not null,
    foreign key(notice_version,notice_hash) references public.psapp_notices(version,text_hash),
    unique(id,psn_account_id)
);
create index if not exists psapp_acceptances_account_idx on public.psapp_acceptances(psn_account_id);

create or replace function public.psapp_acceptance_evidence() returns trigger
language plpgsql set search_path=public as $$
declare grant_row record; verified timestamptz;
begin
    select * into grant_row from ps_app_link_authorizations where id=NEW.authorization_id for share;
    select s.mfa_verified_at into verified from auth_sessions s
        join mfa_factors f on f.user_id=s.user_id and f.disabled_at is null
            and f.confirmed_at is not null and f.confirmed_at<=s.mfa_verified_at
        where s.id=NEW.auth_session_id and s.user_id=NEW.actor_user_id
            and s.revoked_at is null and s.expires_at>clock_timestamp() for share of s,f;
    if grant_row.id is null or grant_row.action<>'link' or grant_row.consumed_at is null
       or grant_row.actor_user_id<>NEW.actor_user_id or grant_row.auth_session_id<>NEW.auth_session_id
       or grant_row.psn_account_id<>NEW.psn_account_id or verified is null then
        raise exception 'Evidência de aceite inválida' using errcode='23514';
    end if;
    -- Datas vêm do servidor e da autorização com senha, nunca do chamador.
    NEW.accepted_at:=clock_timestamp();
    NEW.password_verified_at:=grant_row.created_at;
    NEW.mfa_verified_at:=verified;
    return NEW;
end $$;
create trigger psapp_acceptance_evidence before insert on public.psapp_acceptances
    for each row execute function public.psapp_acceptance_evidence();

create or replace function public.psapp_immutable() returns trigger
language plpgsql set search_path=public as $$
begin
    raise exception 'Registro PS App imutável' using errcode='23514';
end $$;
create trigger psapp_notice_immutable before update or delete on public.psapp_notices
    for each row execute function public.psapp_immutable();
create trigger psapp_acceptance_immutable before update or delete on public.psapp_acceptances
    for each row execute function public.psapp_immutable();
create trigger psapp_notice_no_truncate before truncate on public.psapp_notices
    for each statement execute function public.psapp_immutable();
create trigger psapp_acceptance_no_truncate before truncate on public.psapp_acceptances
    for each statement execute function public.psapp_immutable();

create table if not exists public.psapp_links (
    psn_account_id uuid primary key references public.psn_accounts(id) on delete cascade,
    state text not null default 'incomplete' check(state in ('incomplete','active','revoked')),
    revision bigint not null default 1 check(revision>0),
    confirmed_account_id text check(confirmed_account_id ~ '^[0-9]{1,20}$'
        and confirmed_account_id::numeric>0 and confirmed_account_id::numeric<18446744073709551616),
    confirmed_online_id text check(confirmed_online_id ~ '^[A-Za-z][A-Za-z0-9_-]{2,15}$'),
    -- Referência opaca ao cofre; nunca uma credencial nem seu conteúdo cifrado.
    vault_ref uuid,
    acceptance_id uuid,
    confirmed_at timestamptz,
    revoked_at timestamptz,
    cleanup_pending boolean not null default false,
    cleanup_vault_ref uuid,
    updated_at timestamptz not null default clock_timestamp(),
    foreign key(acceptance_id,psn_account_id) references public.psapp_acceptances(id,psn_account_id),
    check(state<>'active' or (confirmed_account_id is not null and confirmed_online_id is not null
        and vault_ref is not null and acceptance_id is not null and confirmed_at is not null
        and revoked_at is null and not cleanup_pending)),
    check(state='active' or vault_ref is null),
    check(cleanup_pending=(cleanup_vault_ref is not null)),
    check((state='revoked')=(revoked_at is not null))
);

create table if not exists public.psapp_inventory_snapshots (
    id uuid primary key default gen_random_uuid(),
    psn_account_id uuid not null references public.psn_accounts(id) on delete cascade,
    console_id uuid not null references public.consoles(id) on delete cascade,
    selection_id uuid not null references public.ps5_console_selections(id),
    selection_revision bigint not null check(selection_revision>0),
    link_revision bigint not null check(link_revision>0),
    captured_at timestamptz not null default clock_timestamp(),
    result text not null check(result in ('success','unavailable','invalid')),
    codes text[] not null default '{}',
    check(result='success' or cardinality(codes)=0),
    check(array_position(codes,null) is null),
    check(array_to_string(codes,',') ~ '^(PPSA[0-9]{5}|CUSA[0-9]{5})(,(PPSA[0-9]{5}|CUSA[0-9]{5}))*$'
          or cardinality(codes)=0)
);
create index if not exists psapp_inventory_latest_idx
    on public.psapp_inventory_snapshots(psn_account_id,console_id,captured_at desc);
create or replace function public.psapp_inventory_context() returns trigger
language plpgsql set search_path=public as $$
begin
    perform 1 from psapp_links where psn_account_id=NEW.psn_account_id
        and state='active' and revision=NEW.link_revision for share;
    if not found then raise exception 'Vínculo inválido' using errcode='23514'; end if;
    perform 1 from ps5_console_selections where id=NEW.selection_id
        and psn_account_id=NEW.psn_account_id and console_id=NEW.console_id
        and revision=NEW.selection_revision and invalidated_at is null for share;
    if not found then raise exception 'Seleção inválida' using errcode='23514'; end if;
    NEW.captured_at:=clock_timestamp();
    return NEW;
end $$;
create trigger psapp_inventory_context before insert on public.psapp_inventory_snapshots
    for each row execute function public.psapp_inventory_context();
create trigger psapp_inventory_no_update before update on public.psapp_inventory_snapshots
    for each row execute function public.psapp_immutable();

-- Backfill só de metadados, inclusive propostas privadas; não interrompe sessões.
insert into public.psapp_links(psn_account_id)
select distinct a.id from public.psn_accounts a where
    exists(select 1 from public.console_connection_configs cfg
        join public.consoles c on c.id=cfg.console_id join public.platforms p on p.id=c.platform_id
        where cfg.psn_account_id=a.id and p.code='PS5')
    or exists(select 1 from public.ps5_console_selections s where s.psn_account_id=a.id)
    or exists(select 1 from public.consoles c join public.platforms p on p.id=c.platform_id
        where c.owner_requested_psn_account_id=a.id and p.code='PS5')
    or exists(select 1 from public.console_profiles cp
        join public.consoles c on c.physical_device_id=cp.physical_device_id
        join public.platforms p on p.id=c.platform_id
        where cp.psn_account_id=a.id and cp.is_current and p.code='PS5')
on conflict(psn_account_id) do nothing;

-- Sem policies públicas nem audit_row_change: identidade/cofre ficam privados.
alter table public.psapp_notices enable row level security;
alter table public.psapp_acceptances enable row level security;
alter table public.psapp_links enable row level security;
alter table public.psapp_inventory_snapshots enable row level security;
revoke all on public.psapp_notices,public.psapp_acceptances,public.psapp_links,public.psapp_inventory_snapshots from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.psapp_notices,public.psapp_acceptances,public.psapp_links,public.psapp_inventory_snapshots from %I',role_name);
        end if;
    end loop;
end $$;
revoke all on function public.psapp_acceptance_evidence(),public.psapp_immutable(),public.psapp_inventory_context() from public;
