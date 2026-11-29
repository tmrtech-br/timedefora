-- Avaliação da partida pelo jogador: 1 a 5 estrelas e comentário opcional, uma por sessão.
-- Sem o gatilho de auditoria de propósito: o comentário é texto livre e deve poder ser apagado
-- na anonimização da conta sem ficar copiado no registro de auditoria.
create table if not exists public.session_feedback (
  id          uuid primary key default gen_random_uuid(),
  session_id  uuid not null unique references public.game_sessions(id) on delete cascade,
  user_id     uuid not null references public.users(id),
  rating      smallint not null check (rating between 1 and 5),
  comment     text not null default '' check (char_length(comment) <= 1000),
  created_at  timestamptz not null default now()
);
create index if not exists session_feedback_created_idx on public.session_feedback(created_at desc);
create index if not exists session_feedback_user_idx on public.session_feedback(user_id);
alter table public.session_feedback enable row level security;
