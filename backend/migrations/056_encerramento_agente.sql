alter table public.game_sessions
    add column agent_cleanup_pending boolean not null default false,
    add column agent_cleanup_attempt_until timestamptz;
create index game_sessions_agent_cleanup_pending_idx on public.game_sessions (ended_at) where agent_cleanup_pending;
