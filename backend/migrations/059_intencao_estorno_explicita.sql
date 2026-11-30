alter table public.refunds add column intent_id uuid;
create unique index refunds_payment_intent_idx on public.refunds (payment_id, intent_id) where intent_id is not null;
