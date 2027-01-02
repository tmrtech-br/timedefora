-- Card 661 pacote 2: motivo e comprovante da devolução manual no histórico permanente do desconto. Aditiva.
set local lock_timeout = '3s';

alter table public.payout_discount_events add column manual_reason text;
alter table public.payout_discount_events add column manual_proof text;
alter table public.payout_discount_events add constraint payout_discount_events_manual_check check (
  (manual_reason is null and manual_proof is null)
  or (event = 'returned' and owner_payout_id is null and streamer_payout_id is null
      and manual_reason is not null and manual_proof is not null
      and length(manual_reason) between 5 and 500 and length(manual_proof) between 5 and 200));
create index payout_discount_events_proof_idx on public.payout_discount_events(manual_proof)
  where manual_proof is not null;
