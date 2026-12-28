-- Card 580: evidência privada para cada tentativa de preparo.
-- Snapshot separado evita alterar updated_at e disparar auditoria em todo o histórico.
create table if not exists public.preparation_cleanup_cutovers (
    preparation_id uuid primary key,
    required_from integer not null check (required_from > 1),
    is_legacy boolean not null default true
);
alter table public.preparation_cleanup_cutovers enable row level security;
revoke all on public.preparation_cleanup_cutovers from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon', 'authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.preparation_cleanup_cutovers from %I', role_name);
        end if;
    end loop;
    lock table public.console_preparations in share row exclusive mode;
    if not exists (select 1 from public.global_settings where key='_preparation_cleanup_cutover') then
        insert into public.preparation_cleanup_cutovers(preparation_id,required_from)
            select id,attempts+1 from public.console_preparations where attempts>0
            on conflict (preparation_id) do nothing;
        insert into public.global_settings(key,value)
            values ('_preparation_cleanup_cutover', jsonb_build_object('at', clock_timestamp()));
    end if;
end $$;

create table if not exists public.preparation_cleanup_receipts (
    -- Snapshot preservado quando uma remarcação remove a linha operacional.
    preparation_id uuid not null,
    reservation_id uuid not null references public.reservations(id) on delete cascade,
    console_id uuid not null,
    attempt integer not null check (attempt > 0),
    generation bigint,
    agent_id uuid,
    dispatch_agent_id uuid,
    binding text,
    requested_at timestamptz not null default clock_timestamp(),
    not_dispatched_at timestamptz,
    unleased_confirmed_at timestamptz,
    confirmed_at timestamptz,
    primary key (preparation_id, attempt),
    check ((generation is null and agent_id is null and binding is null and confirmed_at is null
            and (unleased_confirmed_at is null or (dispatch_agent_id is not null and not_dispatched_at is null)))
        or (generation is not null and agent_id is not null and binding is not null
            and not_dispatched_at is null and unleased_confirmed_at is null))
);
create index if not exists preparation_cleanup_receipts_generation_idx
    on public.preparation_cleanup_receipts(generation, reservation_id);
alter table public.preparation_cleanup_receipts enable row level security;
revoke all on public.preparation_cleanup_receipts from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon', 'authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.preparation_cleanup_receipts from %I', role_name);
        end if;
    end loop;
end $$;
create table if not exists public.preparation_legacy_resolutions (
    preparation_id uuid primary key,
    reservation_id uuid not null,
    console_id uuid not null,
    reason text not null check (length(reason) >= 5),
    actor_user_id uuid not null,
    resolved_at timestamptz not null default clock_timestamp()
);
alter table public.preparation_legacy_resolutions enable row level security;
revoke all on public.preparation_legacy_resolutions from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon', 'authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.preparation_legacy_resolutions from %I', role_name);
        end if;
    end loop;
end $$;
create table if not exists public.preparation_unleased_resolutions (
    preparation_id uuid not null,
    reservation_id uuid not null,
    console_id uuid not null,
    attempt integer not null check (attempt > 0),
    reason text not null check (length(reason) >= 5),
    actor_user_id uuid not null,
    resolved_at timestamptz not null default clock_timestamp(),
    fence_resolved_at timestamptz,
    primary key (preparation_id,attempt)
);
alter table public.preparation_unleased_resolutions enable row level security;
revoke all on public.preparation_unleased_resolutions from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon', 'authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.preparation_unleased_resolutions from %I', role_name);
        end if;
    end loop;
end $$;
-- Reverter apenas após drenar preparos: drop table public.preparation_cleanup_receipts;
