-- Card 597 (pacote 6): fotografia do relatório semanal do lote. Requer a 138.
set local lock_timeout = '3s';
alter table public.stripe_batches add column if not exists report jsonb;
