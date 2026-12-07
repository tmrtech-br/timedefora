-- MEL-0068 fase 2 etapa 5. Ledger privado; expiração NÃO libera recursos.
-- Identidades são snapshots, sem FK para permitir limpeza após exclusão/reconfiguração.
create sequence if not exists public.operational_lease_generation;
create table if not exists public.operational_leases (
    generation bigint primary key default nextval('public.operational_lease_generation'),
    console_id uuid not null,
    agent_id uuid not null,
    owner_user_id uuid, -- NULL = console da plataforma
    binding text not null check (binding ~ '^[0-9a-f]{64}$'),
    resources text[] not null check (cardinality(resources)>0),
    expires_at timestamptz not null,
    released_at timestamptz,
    created_at timestamptz not null default clock_timestamp()
);
create unique index if not exists operational_lease_console_active
    on public.operational_leases(console_id) where released_at is null;
alter table public.operational_leases add column if not exists requested_by uuid;
alter table public.operational_leases add column if not exists diagnostic_run_id uuid;
alter table public.operational_leases add column if not exists job_permission text;
create table if not exists public.operational_lease_resources (
    resource text primary key,
    generation bigint not null references public.operational_leases(generation) on delete cascade
);
create index if not exists operational_lease_resource_generation
    on public.operational_lease_resources(generation);
alter table public.operational_leases enable row level security;
alter table public.operational_lease_resources enable row level security;
revoke all on public.operational_leases, public.operational_lease_resources from public;
revoke all on sequence public.operational_lease_generation from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.operational_leases, public.operational_lease_resources from %I', role_name);
            execute format('revoke all on sequence public.operational_lease_generation from %I', role_name);
        end if;
    end loop;
end $$;
-- Índice de drenagem lido junto dos parâmetros que console_ref já consulta.
-- Não contém tokens, identidades Sony ou autoridade para emitir concessões.
insert into public.global_settings(key,value)
select '_operational_active_leases', coalesce(jsonb_object_agg(console_id::text,to_jsonb(generation)), '{}'::jsonb)
from public.operational_leases where released_at is null
on conflict(key) do update set value=excluded.value;
-- Sem policies ou auditoria genérica. Nenhum identificador Sony em claro.
-- Rollback: desligar ps5_psn_enabled; preservar ledger e drenar/confirmar limpeza.
