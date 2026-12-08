-- AUD-0003: repasse cancelado quando a apuração muda depois do agendamento (estorno, incidente, valor reduzido).
alter table public.owner_payouts drop constraint if exists owner_payouts_status_check;
alter table public.owner_payouts add constraint owner_payouts_status_check
  check (status in ('scheduled','waiting_destination','awaiting_manual','processing','paid','failed','cancelled'));
