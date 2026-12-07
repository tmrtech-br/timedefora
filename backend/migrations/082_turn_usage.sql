-- Contabilidade TURN sem credenciais. Contadores protegidos pelo lock mensal.
create table if not exists public.turn_usage (
    month date primary key,
    bytes bigint not null default 0 check (bytes >= 0)
);
create table if not exists public.turn_session_usage (
    month date not null references public.turn_usage(month),
    session_id uuid not null references public.game_sessions(id),
    reported_bytes bigint not null default 0 check (reported_bytes >= 0),
    reserved_bytes bigint not null default 0 check (reserved_bytes >= 0),
    reserved_until timestamptz,
    primary key (month, session_id)
);
create table if not exists public.turn_reports (
    session_id uuid not null references public.game_sessions(id),
    report_id uuid not null,
    created_at timestamptz not null default now(),
    primary key (session_id, report_id)
);
alter table public.turn_usage enable row level security;
alter table public.turn_session_usage enable row level security;
alter table public.turn_reports enable row level security;
revoke all on public.turn_usage, public.turn_session_usage, public.turn_reports from public;
