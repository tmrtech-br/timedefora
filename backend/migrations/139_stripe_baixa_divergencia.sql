-- Card 597 (pacote 4b): baixa de transferência divergente. Requer a 138.
set local lock_timeout = '3s';

alter table public.stripe_divergences add column if not exists resolved_at timestamptz;
alter table public.stripe_divergences add column if not exists resolved_by uuid references public.users(id);
alter table public.stripe_divergences add column if not exists resolve_reason text;
