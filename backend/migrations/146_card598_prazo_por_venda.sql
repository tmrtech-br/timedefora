-- Card 598: NULL preserva a regra anterior da origem. Novas vendas guardam o prazo aceito.
set local lock_timeout = '3s';
alter table public.reservations
  add column if not exists owner_payout_days smallint,
  add column if not exists streamer_payout_days smallint;
do $$ begin
  if not exists (select 1 from pg_constraint where conrelid='public.reservations'::regclass and conname='reservations_owner_payout_days_check') then
    alter table public.reservations add constraint reservations_owner_payout_days_check check (owner_payout_days between 1 and 30);
  end if;
  if not exists (select 1 from pg_constraint where conrelid='public.reservations'::regclass and conname='reservations_streamer_payout_days_check') then
    alter table public.reservations add constraint reservations_streamer_payout_days_check check (streamer_payout_days between 1 and 30);
  end if;
end $$;
