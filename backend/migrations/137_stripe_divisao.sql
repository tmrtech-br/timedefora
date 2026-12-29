-- Card 597 (pacote 3): divisão por venda paga no Stripe de teste e transferências com source_transaction.
set local lock_timeout = '3s';

create table if not exists public.stripe_splits (
    payment_id uuid primary key references public.payments(id) on delete restrict,
    total_cents integer not null check (total_cents >= 0),
    refunded_cents integer not null check (refunded_cents >= 0),
    owner_cents integer not null check (owner_cents >= 0),
    streamer_cents integer not null check (streamer_cents >= 0),
    platform_cents integer not null,   -- negativo = a venda não cobre as partes; fica retida
    excess_cents integer not null default 0 check (excess_cents >= 0),   -- transferido a mais (estorno/revisão)
    owner_user_id uuid references public.users(id) on delete restrict,
    streamer_user_id uuid references public.users(id) on delete restrict,
    hold_reason text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

-- Uma transferência por venda e pessoa; cada parte (proprietário, streamer) sai no máximo uma vez por venda.
create table if not exists public.stripe_transfers (
    id uuid primary key default gen_random_uuid(),
    payment_id uuid not null references public.payments(id) on delete restrict,
    recipient_user_id uuid references public.users(id) on delete restrict,
    owner_cents integer not null check (owner_cents >= 0),
    streamer_cents integer not null check (streamer_cents >= 0),
    status text not null check (status in ('held', 'sending', 'failed', 'created')),
    hold_reason text,
    attempts integer not null default 0 check (attempts >= 0),
    claimed_at timestamptz,
    account_id text,
    stripe_transfer_id text unique,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    check (owner_cents + streamer_cents > 0),
    check ((status = 'created') = (stripe_transfer_id is not null))
);
create unique index if not exists stripe_transfers_owner_share_uq on public.stripe_transfers(payment_id) where owner_cents > 0;
create unique index if not exists stripe_transfers_streamer_share_uq on public.stripe_transfers(payment_id) where streamer_cents > 0;

create index if not exists stripe_transfers_payment_idx on public.stripe_transfers(payment_id);
create index if not exists stripe_transfers_recipient_idx on public.stripe_transfers(recipient_user_id);

alter table public.stripe_splits enable row level security;
alter table public.stripe_transfers enable row level security;
revoke all on public.stripe_splits, public.stripe_transfers from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon', 'authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.stripe_splits, public.stripe_transfers from %I', role_name);
        end if;
    end loop;
end $$;
