-- 041 - Reconhecimento do jogo passa pela equipe: o proprietário envia o print do reconhecimento para aprovação
-- e só publica o console depois que a equipe confirmar cada jogo.
alter table public.game_launch_scripts add column if not exists detection_submitted_at timestamptz;
alter table public.game_launch_scripts add column if not exists detection_approved_at timestamptz;
alter table public.game_launch_scripts add column if not exists detection_approved_by uuid references public.users(id);
alter table public.game_launch_scripts add column if not exists detection_notes text;

-- Teste de velocidade da internet do local do console (medido no navegador do proprietário, na mesma rede).
alter table public.consoles add column if not exists network_download_mbps numeric(8,1);
alter table public.consoles add column if not exists network_upload_mbps numeric(8,1);
alter table public.consoles add column if not exists network_latency_ms integer;
alter table public.consoles add column if not exists network_tested_at timestamptz;

-- Consoles já publicados continuam publicáveis: o reconhecimento deles conta como aprovado.
update public.game_launch_scripts s set detection_approved_at = coalesce(s.detected_at, s.updated_at, now())
 where s.title_id is not null and s.detection_approved_at is null
   and exists (select 1 from public.consoles c where c.id = s.console_id and c.is_published);
