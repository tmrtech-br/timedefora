-- Card 449: falta de vídeo por lotação da placa, por sessão e episódio (compensação integral ao cliente).
-- Somente aditiva. Os intervalos creditados continuam indo para session_console_outages.
set local lock_timeout = '3s';

create table public.session_capacity_video_outages (
    id bigint generated always as identity primary key,
    session_id uuid not null references public.game_sessions(id) on delete cascade,
    episode text not null check (length(episode) between 8 and 64),
    started_at timestamptz not null,
    last_seen_at timestamptz not null,
    ended_at timestamptz,
    settled_at timestamptz,
    unique (session_id, episode),
    check (ended_at is null or ended_at >= started_at)
);

do $$
declare r text;
begin
  alter table public.session_capacity_video_outages enable row level security;
  revoke all on table public.session_capacity_video_outages from public;
  foreach r in array array['anon','authenticated'] loop
    if exists (select 1 from pg_roles where rolname=r) then
      execute format('revoke all on table public.session_capacity_video_outages from %I', r);
    end if;
  end loop;
end $$;
