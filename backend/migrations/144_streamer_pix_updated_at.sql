-- Card 597: data da alteração da chave Pix; data histórica desconhecida.
set local lock_timeout = '3s';
alter table public.streamers add column if not exists pix_updated_at timestamptz;
