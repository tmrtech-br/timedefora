set local lock_timeout = '3s';

-- Vínculo explícito para comprovar a devolução de um pedido aprovado.
alter table public.refunds add column if not exists cancellation_request_id uuid
    references public.cancellation_requests(id) on delete restrict;
create index if not exists refunds_cancellation_request_idx
    on public.refunds (cancellation_request_id) where cancellation_request_id is not null;

-- A API anterior pode ter deixado apurações liberadas após falha de estorno.
-- Serializa com envio e marcação manual antes de mudar apurações e repasses.
lock table public.owner_payouts in share row exclusive mode;
lock table public.owner_settlements in share row exclusive mode;

with held as (
    update owner_settlements st set status='held', updated_at=now()
    where st.status='eligible'
      and not exists (select 1 from owner_payouts paid
                      where paid.settlement_id=st.id and paid.status='paid')
      and exists (
        select 1 from cancellation_requests cr
        where cr.reservation_id=st.reservation_id and cr.status='approved'
          and (
            exists (select 1 from refunds rf join payments p on p.id=rf.payment_id
                    where p.reservation_id=cr.reservation_id and not p.is_duplicate
                      and rf.status in ('requested','processing'))
            or (coalesce(cr.refund_cents, (select max(p.amount_cents) from payments p
                  where p.reservation_id=cr.reservation_id and not p.is_duplicate), 0) > 0
                and not exists (select 1 from refunds rf join payments p on p.id=rf.payment_id
                    where p.reservation_id=cr.reservation_id and not p.is_duplicate
                      and rf.status='completed' and rf.cancellation_request_id=cr.id
                      and rf.amount_cents >= coalesce(cr.refund_cents, p.amount_cents))
                and not exists (select 1 from payments p where p.reservation_id=cr.reservation_id
                    and not p.is_duplicate and p.amount_cents <= (
                      select coalesce(sum(rf.amount_cents),0) from refunds rf
                      where rf.payment_id=p.id and rf.status='completed')))
          )
      )
    returning st.id
)
update owner_payouts p set status='cancelled', updated_at=now(),
       last_error='Apuração retida por cancelamento com devolução não comprovada.'
from held where p.settlement_id=held.id
  and p.status in ('scheduled','waiting_destination','awaiting_manual','failed');
