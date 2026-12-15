-- Card #337: Vínculo Cloud do PS5 (ps5_cloud_duid) persistido e cifrado no banco.
-- Aditiva, reexecutável, sem backfill e sem alteração de dados existentes.
-- Espelha o modelo privado da 075_ps5_private_selection.sql, mantendo estrita
-- separação entre DUID Remote Play (ps5_console_selections) e DUID Cloud PS App.
-- Reversão normal: retornar ao código anterior preservando tabela/colunas privadas.
create table if not exists public.ps5_cloud_bindings (
    id uuid primary key default gen_random_uuid(),
    console_id uuid not null references public.consoles(id) on delete cascade,
    psn_account_id uuid not null references public.psn_accounts(id) on delete cascade,
    physical_device_id uuid not null references public.physical_console_devices(id),
    owner_user_id uuid references public.users(id),
    psapp_vault_ref uuid not null,
    psapp_link_revision bigint not null check (psapp_link_revision > 0),
    cloud_duid_enc text not null check (length(cloud_duid_enc) between 36 and 1024),
    cloud_duid_hmac text not null check (cloud_duid_hmac ~ '^[0-9a-f]{64}$'),
    display_name varchar(80),
    origin text not null check (origin in ('psapp_discovery_v1', 'reconfirmed_hardware_v1')),
    revision bigint not null check (revision > 0),
    confirmed_by uuid not null references public.users(id),
    confirmed_at timestamptz not null default clock_timestamp(),
    approved_by uuid references public.users(id),
    approved_at timestamptz,
    invalidated_at timestamptz,
    invalidation_reason text check (
        invalidation_reason is null
        or invalidation_reason in (
            'replaced', 'console_deleted', 'context_changed',
            'psapp_revoked', 'manual_unlinked', 'orphan_cleaned'
        )
    ),
    check ((approved_by is null) = (approved_at is null)),
    unique (console_id, revision),
    exclude using gist (cloud_duid_hmac with =, physical_device_id with <>) where (invalidated_at is null),
    exclude using gist (cloud_duid_hmac with =, (coalesce(owner_user_id::text, 'platform')) with <>) where (invalidated_at is null),
    exclude using gist (physical_device_id with =, cloud_duid_hmac with <>) where (invalidated_at is null),
    exclude using gist (physical_device_id with =, (coalesce(owner_user_id::text, 'platform')) with <>) where (invalidated_at is null)
);

create unique index if not exists ps5_cloud_binding_console_active_uq
    on public.ps5_cloud_bindings(console_id) where invalidated_at is null;
create index if not exists ps5_cloud_binding_account_idx
    on public.ps5_cloud_bindings(psn_account_id);
create index if not exists ps5_cloud_binding_physical_idx
    on public.ps5_cloud_bindings(physical_device_id, confirmed_at desc);

alter table public.ps5_cloud_bindings enable row level security;
revoke all on public.ps5_cloud_bindings from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.ps5_cloud_bindings from %I', role_name);
        end if;
    end loop;
end $$;
-- Sem policies públicas e sem audit_row_change: cipher/HMAC nunca vão para logs genéricos.

alter table public.console_connection_configs
    add column if not exists ps5_cloud_binding_id uuid
    references public.ps5_cloud_bindings(id) on delete set null;
alter table public.consoles
    add column if not exists owner_ps5_cloud_binding_id uuid
    references public.ps5_cloud_bindings(id) on delete set null;

create or replace function public.ps5_cloud_guard_binding() returns trigger
language plpgsql set search_path=public as $$
declare c record; a record; cfg record; l record;
begin
    if TG_OP = 'UPDATE' then
        if OLD.invalidated_at is not null then
            raise exception 'Vínculo Cloud imutável' using errcode='23514';
        end if;
        if NEW.invalidated_at is not null then
            if (to_jsonb(NEW) - 'invalidated_at' - 'invalidation_reason')
               is distinct from (to_jsonb(OLD) - 'invalidated_at' - 'invalidation_reason') then
                raise exception 'Vínculo Cloud imutável' using errcode='23514';
            end if;
            return NEW;
        end if;
        if OLD.approved_at is null and NEW.approved_at is not null and NEW.approved_by is not null then
            if (to_jsonb(NEW) - 'approved_by' - 'approved_at')
               is distinct from (to_jsonb(OLD) - 'approved_by' - 'approved_at') then
                raise exception 'Vínculo Cloud imutável' using errcode='23514';
            end if;
            return NEW;
        end if;
        raise exception 'Vínculo Cloud imutável' using errcode='23514';
    end if;

    select x.*, p.code platform_code into c
        from consoles x join platforms p on p.id = x.platform_id
        where x.id = NEW.console_id for update of x;
    update physical_console_devices set revision = revision + 1 where id = NEW.physical_device_id;
    select * into a from psn_accounts where id = NEW.psn_account_id for share;
    select * into cfg from console_connection_configs where console_id = NEW.console_id for share;
    select * into l from psapp_links where psn_account_id = NEW.psn_account_id for share;

    if c.id is null or a.id is null or cfg.console_id is null or l.psn_account_id is null
       or c.deleted_at is not null or c.platform_code <> 'PS5'
       or c.owner_user_id is distinct from NEW.owner_user_id
       or a.owner_user_id is distinct from NEW.owner_user_id
       or a.status <> 'linked' or a.account_id is null or a.agent_action is not null
       or l.state <> 'active' or l.cleanup_pending
       or l.vault_ref is distinct from NEW.psapp_vault_ref
       or l.revision <> NEW.psapp_link_revision
       or c.physical_device_id <> NEW.physical_device_id
       or exists (
           select 1 from consoles alias join platforms p on p.id = alias.platform_id
           where alias.physical_device_id = NEW.physical_device_id and alias.deleted_at is null
             and (alias.owner_user_id is distinct from NEW.owner_user_id or p.code <> 'PS5')
       )
       or (cfg.psn_account_id is not null and cfg.psn_account_id <> NEW.psn_account_id)
       or (c.owner_requested_psn_account_id is not null and c.owner_requested_psn_account_id <> NEW.psn_account_id)
       or (a.agent_id is not null and a.agent_id is distinct from coalesce(c.owner_onboarding_agent_id, cfg.agent_id)) then
        raise exception 'Vínculo Cloud incompatível' using errcode='23514';
    end if;
    return NEW;
end $$;

drop trigger if exists ps5_cloud_binding_guard on public.ps5_cloud_bindings;
create trigger ps5_cloud_binding_guard before insert or update on public.ps5_cloud_bindings
    for each row execute function public.ps5_cloud_guard_binding();

create or replace function public.ps5_cloud_clear_references() returns trigger
language plpgsql set search_path=public as $$
begin
    if OLD.invalidated_at is null and NEW.invalidated_at is not null then
        update console_connection_configs set ps5_cloud_binding_id = null
            where ps5_cloud_binding_id = NEW.id;
        update consoles set owner_ps5_cloud_binding_id = null
            where owner_ps5_cloud_binding_id = NEW.id;
    end if;
    return NEW;
end $$;

drop trigger if exists ps5_cloud_binding_clear on public.ps5_cloud_bindings;
create trigger ps5_cloud_binding_clear after update on public.ps5_cloud_bindings
    for each row execute function public.ps5_cloud_clear_references();

create or replace function public.ps5_cloud_validate_reference() returns trigger
language plpgsql set search_path=public as $$
declare ref uuid; cid uuid;
begin
    if TG_TABLE_NAME = 'consoles' then
        ref := NEW.owner_ps5_cloud_binding_id;
        cid := NEW.id;
        if TG_OP = 'UPDATE' and ref is not distinct from OLD.owner_ps5_cloud_binding_id then
            return NEW;
        end if;
        if ref is not null and not exists (
            select 1 from ps5_cloud_bindings
            where id = ref and console_id = cid and invalidated_at is null for share
        ) then
            raise exception 'Vínculo Cloud proposto inválido' using errcode='23514';
        end if;
    else
        ref := NEW.ps5_cloud_binding_id;
        cid := NEW.console_id;
        if TG_OP = 'UPDATE' and ref is not distinct from OLD.ps5_cloud_binding_id then
            return NEW;
        end if;
        if ref is not null and not exists (
            select 1 from ps5_cloud_bindings
            where id = ref and console_id = cid
              and invalidated_at is null and approved_at is not null for share
        ) then
            raise exception 'Vínculo Cloud ativo exige aprovação' using errcode='23514';
        end if;
    end if;
    return NEW;
end $$;

drop trigger if exists ps5_cloud_config_reference on public.console_connection_configs;
create trigger ps5_cloud_config_reference before insert or update on public.console_connection_configs
    for each row execute function public.ps5_cloud_validate_reference();
drop trigger if exists ps5_cloud_proposal_reference on public.consoles;
create trigger ps5_cloud_proposal_reference before insert or update on public.consoles
    for each row execute function public.ps5_cloud_validate_reference();

create or replace function public.ps5_cloud_invalidate_context() returns trigger
language plpgsql set search_path=public as $$
declare reason text;
begin
    if TG_TABLE_NAME = 'consoles' then
        -- Renomear name/code/description/location/notes NUNCA invalida o vínculo Cloud.
        if TG_OP = 'UPDATE' then
            if row(NEW.owner_user_id, NEW.platform_id, NEW.physical_device_id, NEW.deleted_at,
                   NEW.owner_requested_psn_account_id, NEW.owner_onboarding_agent_id) is distinct from
               row(OLD.owner_user_id, OLD.platform_id, OLD.physical_device_id, OLD.deleted_at,
                   OLD.owner_requested_psn_account_id, OLD.owner_onboarding_agent_id) then
                reason := case when NEW.deleted_at is not null then 'console_deleted' else 'context_changed' end;
                update ps5_cloud_bindings
                    set invalidated_at = clock_timestamp(), invalidation_reason = reason
                    where console_id = NEW.id and invalidated_at is null;
            end if;
        end if;
        if NEW.deleted_at is null then
            update ps5_cloud_bindings b
                set invalidated_at = clock_timestamp(), invalidation_reason = 'context_changed'
                where b.physical_device_id = NEW.physical_device_id and b.invalidated_at is null
                  and (b.owner_user_id is distinct from NEW.owner_user_id
                       or not exists (select 1 from platforms where id = NEW.platform_id and code = 'PS5'));
        end if;
    elsif TG_TABLE_NAME = 'console_connection_configs' then
        if NEW.psn_account_id is distinct from OLD.psn_account_id then
            update ps5_cloud_bindings
                set invalidated_at = clock_timestamp(), invalidation_reason = 'context_changed'
                where console_id = NEW.console_id and invalidated_at is null
                  and (NEW.psn_account_id is null or psn_account_id <> NEW.psn_account_id);
        end if;
        if NEW.agent_id is distinct from OLD.agent_id then
            update ps5_cloud_bindings b
                set invalidated_at = clock_timestamp(), invalidation_reason = 'context_changed'
                where b.console_id = NEW.console_id and b.invalidated_at is null
                  and (
                      NEW.agent_id is null
                      or OLD.agent_id is not null
                      or exists (
                          select 1 from psn_accounts a
                          where a.id = b.psn_account_id and a.agent_id is not null and a.agent_id <> NEW.agent_id
                      )
                  );
        end if;
    elsif TG_TABLE_NAME = 'psn_accounts' then
        if row(NEW.owner_user_id, NEW.account_id, NEW.status, NEW.agent_id, NEW.agent_action) is distinct from
           row(OLD.owner_user_id, OLD.account_id, OLD.status, OLD.agent_id, OLD.agent_action) then
            update ps5_cloud_bindings
                set invalidated_at = clock_timestamp(), invalidation_reason = 'context_changed'
                where psn_account_id = NEW.id and invalidated_at is null;
        end if;
    elsif TG_TABLE_NAME = 'psapp_links' then
        if NEW.state <> 'active' or NEW.cleanup_pending
           or NEW.vault_ref is distinct from OLD.vault_ref
           or NEW.confirmed_account_id is distinct from OLD.confirmed_account_id then
            update ps5_cloud_bindings
                set invalidated_at = clock_timestamp(), invalidation_reason = 'psapp_revoked'
                where psn_account_id = NEW.psn_account_id and invalidated_at is null;
        end if;
    end if;
    return NEW;
end $$;

drop trigger if exists ps5_cloud_console_context on public.consoles;
create trigger ps5_cloud_console_context after insert or update on public.consoles
    for each row execute function public.ps5_cloud_invalidate_context();
drop trigger if exists ps5_cloud_config_context on public.console_connection_configs;
create trigger ps5_cloud_config_context after update on public.console_connection_configs
    for each row execute function public.ps5_cloud_invalidate_context();
drop trigger if exists ps5_cloud_account_context on public.psn_accounts;
create trigger ps5_cloud_account_context after update on public.psn_accounts
    for each row execute function public.ps5_cloud_invalidate_context();
drop trigger if exists ps5_cloud_psapp_context on public.psapp_links;
create trigger ps5_cloud_psapp_context after update on public.psapp_links
    for each row execute function public.ps5_cloud_invalidate_context();

revoke all on function
    public.ps5_cloud_guard_binding(),
    public.ps5_cloud_clear_references(),
    public.ps5_cloud_validate_reference(),
    public.ps5_cloud_invalidate_context()
from public;
