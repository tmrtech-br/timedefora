-- Uma resposta recente de status não garante que o vídeo tenha recebido quadro novo.
alter table public.game_sessions add column console_last_video_at timestamptz;
