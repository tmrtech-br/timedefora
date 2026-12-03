-- MEL-0068 fase 2 / etapa 3. Aditiva, reexecutável, sem backfill/config local.
-- Reversão normal: desligar ps5_psn_enabled e retornar ao código anterior;
-- preservar tabela/colunas privadas para diagnóstico. Não converter para LAN.
-- Remoção estrutural (somente em janela aprovada e sem consumidores): remover
-- triggers ps5_* abaixo, as duas colunas de referência, tabela e funções ps5_*.
-- Nunca apagar contas, credenciais ou physical_console_devices na reversão.
create table if not exists public.ps5_console_selections (
    id uuid primary key default gen_random_uuid(),
    console_id uuid not null references public.consoles(id) on delete cascade,
    psn_account_id uuid not null references public.psn_accounts(id) on delete cascade,
    physical_device_id uuid not null references public.physical_console_devices(id),
    owner_user_id uuid references public.users(id),
    device_identity_enc text not null check (length(device_identity_enc) between 100 and 1024),
    device_hmac text not null check (device_hmac ~ '^[0-9a-f]{64}$'),
    origin text not null check (origin='psn_discovery_v1'),
    revision bigint not null check (revision>0),
    created_at timestamptz not null default clock_timestamp(),
    invalidated_at timestamptz,
    unique(console_id, revision),
    -- Contas alias podem descobrir o mesmo hardware; titular e físico precisam
    -- coincidir. Exclusões GiST também protegem snapshots/INSERTs concorrentes.
    exclude using gist (device_hmac with =, physical_device_id with <>) where (invalidated_at is null),
    -- NULL representa a plataforma. A expressão nunca é NULL e o marcador
    -- textual não pode colidir com um UUID de titular: plataforma <> usuário
    -- continua conflitando, enquanto dois cadastros da plataforma são compatíveis.
    exclude using gist (device_hmac with =, (coalesce(owner_user_id::text, 'platform')) with <>) where (invalidated_at is null),
    exclude using gist (physical_device_id with =, device_hmac with <>) where (invalidated_at is null),
    exclude using gist (physical_device_id with =, (coalesce(owner_user_id::text, 'platform')) with <>) where (invalidated_at is null)
);
create unique index if not exists ps5_selection_console_active_uq
    on public.ps5_console_selections(console_id) where invalidated_at is null;
create index if not exists ps5_selection_account_idx on public.ps5_console_selections(psn_account_id);
alter table public.ps5_console_selections enable row level security;
revoke all on public.ps5_console_selections from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.ps5_console_selections from %I', role_name);
        end if;
    end loop;
end $$;
-- Sem policies: acesso exclusivo pelo serviço. Sem audit_row_change nesta
-- tabela: cipher/HMAC nunca são copiados para logs ou auditoria genérica.
alter table public.console_connection_configs add column if not exists ps5_selection_id uuid
    references public.ps5_console_selections(id) on delete set null;
alter table public.consoles add column if not exists owner_ps5_selection_id uuid
    references public.ps5_console_selections(id) on delete set null;

create or replace function public.ps5_guard_selection() returns trigger
language plpgsql set search_path=public as $$
declare c record; a record; cfg record;
begin
    if TG_OP='UPDATE' then
        if (to_jsonb(NEW)-'invalidated_at') is distinct from (to_jsonb(OLD)-'invalidated_at')
           or OLD.invalidated_at is not null then
            raise exception 'Associação imutável' using errcode='23514';
        end if;
        return NEW;
    end if;
    select x.*, p.code platform_code into c from consoles x join platforms p on p.id=x.platform_id
        where x.id=NEW.console_id for update of x;
    -- Mesma linha usada pelos guards físicos existentes. Escrita real também
    -- rejeita snapshots repeatable-read anteriores a mudanças de titular/alias.
    update physical_console_devices set revision=revision+1 where id=NEW.physical_device_id;
    select * into a from psn_accounts where id=NEW.psn_account_id for share;
    select * into cfg from console_connection_configs where console_id=NEW.console_id for share;
    if c.id is null or a.id is null or cfg.console_id is null or c.deleted_at is not null
       or c.platform_code<>'PS5' or c.owner_user_id is distinct from NEW.owner_user_id
       or a.owner_user_id is distinct from NEW.owner_user_id or a.status<>'linked'
       or a.account_id is null or a.agent_action is not null
       or c.physical_device_id<>NEW.physical_device_id
       or exists(select 1 from consoles alias join platforms p on p.id=alias.platform_id
                 where alias.physical_device_id=NEW.physical_device_id and alias.deleted_at is null
                   and (alias.owner_user_id is distinct from NEW.owner_user_id or p.code<>'PS5'))
       or (cfg.psn_account_id is not null and cfg.psn_account_id<>NEW.psn_account_id)
       or (c.owner_requested_psn_account_id is not null and c.owner_requested_psn_account_id<>NEW.psn_account_id)
       or (a.agent_id is not null and a.agent_id is distinct from coalesce(c.owner_onboarding_agent_id,cfg.agent_id)) then
        raise exception 'Associação incompatível' using errcode='23514';
    end if;
    return NEW;
end $$;
drop trigger if exists ps5_selection_guard on public.ps5_console_selections;
create trigger ps5_selection_guard before insert or update on public.ps5_console_selections
    for each row execute function public.ps5_guard_selection();

create or replace function public.ps5_clear_selection_references() returns trigger
language plpgsql set search_path=public as $$
begin
    if OLD.invalidated_at is null and NEW.invalidated_at is not null then
        update console_connection_configs set ps5_selection_id=null where ps5_selection_id=NEW.id;
        update consoles set owner_ps5_selection_id=null where owner_ps5_selection_id=NEW.id;
    end if;
    return NEW;
end $$;
drop trigger if exists ps5_selection_clear on public.ps5_console_selections;
create trigger ps5_selection_clear after update on public.ps5_console_selections
    for each row execute function public.ps5_clear_selection_references();

create or replace function public.ps5_validate_selection_reference() returns trigger
language plpgsql set search_path=public as $$
declare ref uuid; cid uuid;
begin
    if TG_TABLE_NAME='consoles' then
        ref:=NEW.owner_ps5_selection_id; cid:=NEW.id;
        if TG_OP='UPDATE' and ref is not distinct from OLD.owner_ps5_selection_id then return NEW; end if;
    else
        ref:=NEW.ps5_selection_id; cid:=NEW.console_id;
        if TG_OP='UPDATE' and ref is not distinct from OLD.ps5_selection_id then return NEW; end if;
    end if;
    if ref is not null and not exists(select 1 from ps5_console_selections
            where id=ref and console_id=cid and invalidated_at is null for share) then
        raise exception 'Seleção inválida' using errcode='23514';
    end if;
    return NEW;
end $$;
drop trigger if exists ps5_config_reference on public.console_connection_configs;
create trigger ps5_config_reference before insert or update on public.console_connection_configs
    for each row execute function public.ps5_validate_selection_reference();
drop trigger if exists ps5_proposal_reference on public.consoles;
create trigger ps5_proposal_reference before insert or update on public.consoles
    for each row execute function public.ps5_validate_selection_reference();

create or replace function public.ps5_invalidate_context() returns trigger
language plpgsql set search_path=public as $$
begin
    if TG_TABLE_NAME='consoles' then
        -- Não modifica aliases LAN. Mudanças de inventário incompatíveis só
        -- invalidam a seleção PSN; cadastro novo também participa da arbitragem.
        if TG_OP='INSERT' then
            update physical_console_devices set revision=revision+1 where id=NEW.physical_device_id;
        elsif row(NEW.owner_user_id,NEW.platform_id,NEW.physical_device_id,NEW.deleted_at) is distinct from
              row(OLD.owner_user_id,OLD.platform_id,OLD.physical_device_id,OLD.deleted_at) then
            perform id from physical_console_devices
                where id in (OLD.physical_device_id,NEW.physical_device_id) order by id for update;
            update physical_console_devices set revision=revision+1
                where id in (OLD.physical_device_id,NEW.physical_device_id);
        end if;
        if TG_OP='UPDATE' then
          if row(NEW.owner_user_id,NEW.platform_id,NEW.physical_device_id,NEW.deleted_at,
               NEW.owner_requested_psn_account_id,NEW.owner_onboarding_agent_id,
               NEW.owner_pending->'connection'->>'psn_account_id') is distinct from
           row(OLD.owner_user_id,OLD.platform_id,OLD.physical_device_id,OLD.deleted_at,
               OLD.owner_requested_psn_account_id,OLD.owner_onboarding_agent_id,
               OLD.owner_pending->'connection'->>'psn_account_id') then
            update ps5_console_selections set invalidated_at=clock_timestamp()
                where console_id=NEW.id and invalidated_at is null;
          end if;
        end if;
        if NEW.deleted_at is null then
            update ps5_console_selections s set invalidated_at=clock_timestamp()
                where s.physical_device_id=NEW.physical_device_id and s.invalidated_at is null
                  and (s.owner_user_id is distinct from NEW.owner_user_id
                       or not exists(select 1 from platforms where id=NEW.platform_id and code='PS5'));
        end if;
    elsif TG_TABLE_NAME='console_connection_configs' then
        if row(NEW.psn_account_id,NEW.agent_id) is distinct from row(OLD.psn_account_id,OLD.agent_id) then
            update ps5_console_selections set invalidated_at=clock_timestamp()
                where console_id=NEW.console_id and invalidated_at is null;
        end if;
    else
        if row(NEW.owner_user_id,NEW.account_id,NEW.status,NEW.agent_id,NEW.agent_action) is distinct from
           row(OLD.owner_user_id,OLD.account_id,OLD.status,OLD.agent_id,OLD.agent_action) then
            update ps5_console_selections set invalidated_at=clock_timestamp()
                where psn_account_id=NEW.id and invalidated_at is null;
        end if;
    end if;
    return NEW;
end $$;
drop trigger if exists ps5_console_context on public.consoles;
create trigger ps5_console_context after insert or update on public.consoles
    for each row execute function public.ps5_invalidate_context();
drop trigger if exists ps5_config_context on public.console_connection_configs;
create trigger ps5_config_context after update on public.console_connection_configs
    for each row execute function public.ps5_invalidate_context();
drop trigger if exists ps5_account_context on public.psn_accounts;
create trigger ps5_account_context after update on public.psn_accounts
    for each row execute function public.ps5_invalidate_context();
