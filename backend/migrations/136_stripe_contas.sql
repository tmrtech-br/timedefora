-- Card 597 (pacote 2): conta conectada do Stripe (modo de teste) de quem recebe repasse.
-- Uma conta por pessoa: quem é proprietário e streamer recebe tudo na mesma.
set local lock_timeout = '3s';

create table if not exists public.stripe_accounts (
    user_id uuid primary key references public.users(id) on delete restrict,
    account_id text unique,
    status text not null default 'pending' check (status in ('pending', 'restricted', 'active')),
    returned_at timestamptz,
    last_synced_at timestamptz,
    last_reminder_at timestamptz,
    reminder_count integer not null default 0 check (reminder_count >= 0),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
alter table public.stripe_accounts enable row level security;
revoke all on public.stripe_accounts from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon', 'authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.stripe_accounts from %I', role_name);
        end if;
    end loop;
end $$;
