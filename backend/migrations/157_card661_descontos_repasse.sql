-- Card 661 pacote 1: descontos no repasse Pix (proprietário e streamer). Não move dinheiro.
set local lock_timeout = '3s';

create table public.payout_discounts (
  id uuid primary key default gen_random_uuid(),
  beneficiary_kind text not null check (beneficiary_kind in ('owner', 'streamer')),
  owner_user_id uuid references public.users(id) on delete restrict,
  streamer_id uuid references public.streamers(id) on delete restrict,
  reservation_id uuid not null references public.reservations(id) on delete restrict,
  source_type text not null check (source_type in ('refund', 'payment_reversal', 'incident')),
  source_id uuid not null,
  reason text not null check (length(btrim(reason)) between 5 and 500),
  amount_cents integer not null check (amount_cents > 0),
  status text not null default 'pending_notice'
    check (status in ('pending_notice', 'open', 'contested', 'confirmed', 'decided', 'released')),
  approved_cents integer check (approved_cents between 0 and amount_cents),
  applied_cents integer not null default 0 check (applied_cents between 0 and amount_cents),
  portal_visible_at timestamptz,
  email_sent_at timestamptz,
  contest_due date,
  contested_at timestamptz,
  contested_by uuid references public.users(id) on delete restrict,
  contest_text text check (length(contest_text) <= 500),
  decision_due date,
  decided_at timestamptz,
  decided_by uuid references public.users(id) on delete restrict,
  decision_text text check (length(decision_text) <= 500),
  created_by uuid not null references public.users(id) on delete restrict,
  created_at timestamptz not null default now(),
  check ((beneficiary_kind = 'owner' and owner_user_id is not null and streamer_id is null)
      or (beneficiary_kind = 'streamer' and streamer_id is not null and owner_user_id is null)),
  check ((status = 'decided') = (approved_cents is not null))
);
-- O mesmo fato não gera dois descontos para a mesma pessoa; um valor liberado pode ser lançado de novo.
create unique index payout_discounts_event_key on public.payout_discounts
  (coalesce(owner_user_id, streamer_id), source_type, source_id) where status <> 'released';
create index payout_discounts_owner_idx on public.payout_discounts(owner_user_id, created_at) where owner_user_id is not null;
create index payout_discounts_streamer_idx on public.payout_discounts(streamer_id, created_at) where streamer_id is not null;
create index payout_discounts_pending_idx on public.payout_discounts(created_at)
  where status in ('pending_notice', 'open', 'contested');

create table public.payout_discount_events (
  id uuid primary key default gen_random_uuid(),
  seq bigint generated always as identity,
  discount_id uuid not null references public.payout_discounts(id) on delete restrict,
  event text not null check (event in ('created', 'portal_visible', 'email_sent', 'opened', 'contested',
                                       'decided', 'confirmed', 'released', 'applied', 'returned')),
  actor_user_id uuid references public.users(id) on delete restrict,
  cents integer check (cents >= 0),
  owner_payout_id uuid references public.owner_payouts(id) on delete restrict,
  streamer_payout_id uuid references public.streamer_payouts(id) on delete restrict,
  occurred_at timestamptz not null default now()
);
create index payout_discount_events_idx on public.payout_discount_events(discount_id, seq);
create unique index payout_discount_events_owner_payout_key on public.payout_discount_events(discount_id, owner_payout_id)
  where owner_payout_id is not null;
create unique index payout_discount_events_streamer_payout_key on public.payout_discount_events(discount_id, streamer_payout_id)
  where streamer_payout_id is not null;

create function public.payout_discount_events_immutable() returns trigger
language plpgsql set search_path = pg_catalog, public as $$
begin
  raise exception 'Histórico de desconto é somente-inserção' using errcode = '23514';
end $$;
create trigger payout_discount_events_immutable before update or delete on public.payout_discount_events
  for each row execute function public.payout_discount_events_immutable();

create function public.payout_discounts_protect() returns trigger
language plpgsql set search_path = pg_catalog, public as $$
begin
  if tg_op = 'DELETE' then
    raise exception 'Desconto não pode ser apagado' using errcode = '23514';
  end if;
  if (new.beneficiary_kind, new.owner_user_id, new.streamer_id, new.reservation_id, new.source_type, new.source_id,
      new.reason, new.amount_cents, new.created_by, new.created_at)
     is distinct from
     (old.beneficiary_kind, old.owner_user_id, old.streamer_id, old.reservation_id, old.source_type, old.source_id,
      old.reason, old.amount_cents, old.created_by, old.created_at)
     or (old.portal_visible_at is not null and new.portal_visible_at is distinct from old.portal_visible_at)
     or (old.email_sent_at is not null and new.email_sent_at is distinct from old.email_sent_at)
     or (old.contested_at is not null and new.contested_at is distinct from old.contested_at)
     or (old.decided_at is not null and new.decided_at is distinct from old.decided_at)
     or (old.contested_by is not null and new.contested_by is distinct from old.contested_by)
     or (old.decided_by is not null and new.decided_by is distinct from old.decided_by)
     or (old.decision_text is not null and new.decision_text is distinct from old.decision_text)
     or (old.approved_cents is not null and new.approved_cents is distinct from old.approved_cents)
     or (old.contest_due is not null and new.contest_due is distinct from old.contest_due)
     or (old.decision_due is not null and new.decision_due is distinct from old.decision_due)
     -- o texto da contestação só pode ser apagado (exclusão de conta), nunca reescrito
     or (old.contested_at is not null and new.contest_text is not null
         and new.contest_text is distinct from old.contest_text) then
    raise exception 'Dados originais do desconto são imutáveis' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger payout_discounts_protect before update or delete on public.payout_discounts
  for each row execute function public.payout_discounts_protect();

revoke execute on function public.payout_discount_events_immutable() from public;
revoke execute on function public.payout_discounts_protect() from public;

do $$ declare t text; r text; begin
  foreach t in array array['payout_discounts', 'payout_discount_events'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on table public.%I from public', t);
    foreach r in array array['anon', 'authenticated'] loop
      if exists (select 1 from pg_roles where rolname = r) then
        execute format('revoke all on table public.%I from %I', t, r);
      end if;
    end loop;
  end loop;
end $$;

-- O repasse grava o valor líquido enviado por Pix e, à parte, o que foi retido (negativo: devolvido).
-- Líquido zero só existe quando o desconto consome o repasse inteiro.
alter table public.owner_payouts add column discount_cents integer not null default 0;
alter table public.owner_payouts drop constraint owner_payouts_amount_cents_check;
alter table public.owner_payouts add constraint owner_payouts_amount_cents_check
  check (amount_cents > 0 or (amount_cents = 0 and discount_cents > 0));

alter table public.streamer_payouts add column discount_cents integer not null default 0;
alter table public.streamer_payouts drop constraint streamer_payouts_amount_cents_check;
alter table public.streamer_payouts add constraint streamer_payouts_amount_cents_check
  check (amount_cents > 0 or (amount_cents = 0 and discount_cents > 0));
