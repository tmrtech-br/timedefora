-- BUG-0036: início persistente da espera pela imagem no navegador.
-- Idempotente; preparar somente, sem aplicação em produção.
alter table public.game_sessions
    add column if not exists console_agent_video_at timestamptz;
