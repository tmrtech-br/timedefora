-- Card #349: geração real da mídia, independente da época de ACK do jogador.
-- Sem backfill/rewrite. Falhar rapidamente em vez de aguardar locks operacionais.
set local lock_timeout = '2s';
set local statement_timeout = '10s';

alter table public.game_sessions
    add column if not exists agent_video_generation bigint,
    add column if not exists agent_video_observed_at timestamptz;

create or replace function public.spectator_agent_generation_changed() returns trigger
language plpgsql set search_path=public as $$
begin
    update public.spectator_grants
        set revoked_at=clock_timestamp(), revoke_reason='agent_generation_changed'
        where session_id=NEW.id and revoked_at is null;
    return NEW;
end $$;

drop trigger if exists spectator_agent_generation_changed on public.game_sessions;
create trigger spectator_agent_generation_changed
after update of agent_video_generation on public.game_sessions
for each row when (OLD.agent_video_generation is distinct from NEW.agent_video_generation)
execute function public.spectator_agent_generation_changed();
