-- Card 422 (parte 2): marca a venda feita só para conexão direta (teto do relé curto).
-- Aplicar (com autorização do owner) antes de publicar a API com este código.
set local lock_timeout = '3s';
alter table public.reservations add column if not exists direct_only_sale boolean not null default false;
alter table public.reservations add column if not exists direct_join_attempt_at timestamptz;
alter table public.game_sessions add column if not exists direct_only_sale boolean not null default false;
