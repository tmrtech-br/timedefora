-- Quedas são intervalos de mídia do console, independentes da internet do jogador.
alter table public.game_sessions
    add column console_down_since timestamptz,
    add column console_reconnect_deadline timestamptz,
    add column console_observed_at timestamptz,
    add column console_status_checked_at timestamptz,
    add column console_video_generation integer not null default 0,
    add column uncredited_seconds integer not null default 0 check (uncredited_seconds >= 0);

create table public.session_console_outages (
    id bigint generated always as identity primary key,
    session_id uuid not null references public.game_sessions(id) on delete cascade,
    started_at timestamptz not null,
    ended_at timestamptz,
    credited_seconds integer not null default 0 check (credited_seconds >= 0),
    agent_sequence bigint,
    check (ended_at is null or ended_at >= started_at)
);
create unique index session_console_one_open on public.session_console_outages(session_id) where ended_at is null;
create index session_console_outages_session on public.session_console_outages(session_id);
create unique index session_console_outage_sequence on public.session_console_outages(session_id, agent_sequence)
where agent_sequence is not null;
alter table public.session_console_outages enable row level security;

insert into public.global_settings(key, value) values ('console_reconnect_timeout_seconds', '120') on conflict do nothing;
insert into public.notification_templates(code, channel, subject, body_text) values
 ('console_reconnecting', 'in_app', 'Reconectando ao console', 'O console parou de enviar imagem. Estamos tentando reconectar até {prazo}. Seus controles foram soltos.'),
 ('console_reconnected', 'in_app', 'Console reconectado', 'A imagem do console voltou. Tempo acrescentado à sessão: {segundos} segundos. Tempo não creditado: {perdidos} segundos.'),
 ('console_recovery', 'in_app', 'Tempo perdido disponível para recuperação', 'Sua reserva foi afetada por uma falha do console. Abra a reserva para escolher remarcar ou pedir o estorno proporcional. O suporte pode ajudar.')
on conflict (code, channel) do nothing;
