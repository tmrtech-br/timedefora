-- Card 597 (pacote 5): reversão de transferência com excesso, dívida e compensação. Requer a 137, 138 e 139.
set local lock_timeout = '3s';

alter table public.stripe_transfers add column if not exists offset_cents integer not null default 0
    check (offset_cents >= 0);   -- parte não enviada porque abateu dívida
alter table public.stripe_transfers drop constraint if exists stripe_transfers_status_check;
alter table public.stripe_transfers add constraint stripe_transfers_status_check
    check (status in ('held', 'sending', 'failed', 'created', 'offset'));

-- Recuperação de valor transferido a mais: revertido no Stripe ou dívida de quem recebeu.
create table if not exists public.stripe_recoveries (
    id uuid primary key default gen_random_uuid(),
    payment_id uuid not null references public.payments(id) on delete restrict,
    transfer_id uuid not null references public.stripe_transfers(id) on delete restrict,
    recipient_user_id uuid references public.users(id) on delete restrict,
    owner_cents integer not null check (owner_cents >= 0),
    streamer_cents integer not null check (streamer_cents >= 0),
    status text not null check (status in ('sending', 'reversed', 'debt')),
    attempts integer not null default 0 check (attempts >= 0),
    claimed_at timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    check (owner_cents + streamer_cents > 0)
);
create index if not exists stripe_recoveries_payment_idx on public.stripe_recoveries(payment_id);
create index if not exists stripe_recoveries_debt_idx on public.stripe_recoveries(recipient_user_id) where status = 'debt';

-- Quanto de cada dívida foi abatido em cada transferência (refeita a transferência, o abatimento some junto).
create table if not exists public.stripe_debt_offsets (
    recovery_id uuid not null references public.stripe_recoveries(id) on delete restrict,
    transfer_id uuid not null references public.stripe_transfers(id) on delete cascade,
    cents integer not null check (cents > 0),
    primary key (recovery_id, transfer_id)
);
create index if not exists stripe_debt_offsets_transfer_idx on public.stripe_debt_offsets(transfer_id);

alter table public.stripe_recoveries enable row level security;
alter table public.stripe_debt_offsets enable row level security;
revoke all on public.stripe_recoveries, public.stripe_debt_offsets from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon', 'authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.stripe_recoveries, public.stripe_debt_offsets from %I', role_name);
        end if;
    end loop;
end $$;
