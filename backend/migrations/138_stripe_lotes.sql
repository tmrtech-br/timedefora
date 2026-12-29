-- Card 597 (pacote 4): repasse semanal do Stripe de teste. Requer a 137.
set local lock_timeout = '3s';

create table if not exists public.stripe_batches (
    id uuid primary key default gen_random_uuid(),
    slot timestamptz not null unique,   -- o horário agendado que este lote cumpre
    finished_at timestamptz,
    created_at timestamptz not null default now()
);
create table if not exists public.stripe_batch_items (
    batch_id uuid not null references public.stripe_batches(id) on delete restrict,
    payment_id uuid not null references public.payments(id) on delete restrict,
    status text not null check (status in ('sent', 'held', 'retry', 'failed')),
    attempts integer not null default 0 check (attempts >= 0),
    reason text,
    updated_at timestamptz not null default now(),
    primary key (batch_id, payment_id)
);
-- Transferência que o Stripe tem e não bate com a nossa: conta no teto e nunca é refeita.
create table if not exists public.stripe_divergences (
    transfer_id text primary key,
    payment_id uuid not null references public.payments(id) on delete restrict,
    roles text not null,
    amount_cents integer not null check (amount_cents >= 0),
    created_at timestamptz not null default now()
);
create index if not exists stripe_divergences_payment_idx on public.stripe_divergences(payment_id);
alter table public.stripe_transfers add column if not exists batch_id uuid references public.stripe_batches(id) on delete restrict;
alter table public.stripe_transfers add column if not exists checked_at timestamptz;
alter table public.stripe_transfers add column if not exists sent_since timestamptz;   -- primeiro envio com a chave atual
create index if not exists stripe_transfers_batch_idx on public.stripe_transfers(batch_id);

alter table public.stripe_batches enable row level security;
alter table public.stripe_batch_items enable row level security;
alter table public.stripe_divergences enable row level security;
revoke all on public.stripe_batches, public.stripe_batch_items, public.stripe_divergences from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon', 'authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.stripe_batches, public.stripe_batch_items, public.stripe_divergences from %I', role_name);
        end if;
    end loop;
end $$;
