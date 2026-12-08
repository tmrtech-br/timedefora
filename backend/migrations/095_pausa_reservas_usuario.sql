-- AUD-0007: usuário com chargeback fica sem criar novas reservas até a equipe liberar.
alter table public.users add column if not exists booking_blocked_at timestamptz;
alter table public.users add column if not exists booking_block_reason text;
