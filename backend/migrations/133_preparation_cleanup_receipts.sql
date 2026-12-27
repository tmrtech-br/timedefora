-- Card 580: evidência privada para cada tentativa de preparo.
create table if not exists public.preparation_cleanup_receipts (
    preparation_id uuid not null references public.console_preparations(id) on delete cascade,
    reservation_id uuid not null references public.reservations(id) on delete cascade,
    console_id uuid not null,
    attempt integer not null check (attempt > 0),
    generation bigint references public.operational_leases(generation),
    agent_id uuid,
    binding text,
    requested_at timestamptz not null default clock_timestamp(),
    confirmed_at timestamptz,
    primary key (preparation_id, attempt),
    check ((generation is null and agent_id is null and binding is null and confirmed_at is null)
        or (generation is not null and agent_id is not null and binding is not null))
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
-- Reverter apenas após drenar preparos: drop table public.preparation_cleanup_receipts;
