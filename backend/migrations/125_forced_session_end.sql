-- Card 475: pagamento devolvido por inteiro encerra a partida em andamento após 1 minuto.
-- Coluna aditiva e nula; o prazo no banco sobrevive a reinício da API.
alter table public.game_sessions add column if not exists forced_end_at timestamptz;
create index if not exists game_sessions_forced_end_idx on public.game_sessions (forced_end_at)
  where forced_end_at is not null and status in ('ready','active');
