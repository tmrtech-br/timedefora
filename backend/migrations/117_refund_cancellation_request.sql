-- Vínculo explícito para comprovar a devolução de um pedido aprovado.
alter table public.refunds add column if not exists cancellation_request_id uuid
    references public.cancellation_requests(id) on delete restrict;
create index if not exists refunds_cancellation_request_idx
    on public.refunds (cancellation_request_id) where cancellation_request_id is not null;
