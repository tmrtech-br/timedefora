-- =====================================================================
-- 096 — Conversas do assistente de IA (MEL-0086 Fase 2)
-- Só o servidor acessa (RLS ligado, sem acesso anon/authenticated).
-- Retenção pelo worker conforme ai_provider_config.retention_days.
-- =====================================================================

create table if not exists public.ai_conversations (
  id              uuid primary key default gen_random_uuid(),
  user_id         uuid not null references public.users(id) on delete cascade,
  created_at      timestamptz not null default now(),
  last_message_at timestamptz not null default now()
);
create index if not exists ai_conversations_user_idx on public.ai_conversations(user_id, last_message_at desc);

create table if not exists public.ai_messages (
  id              uuid primary key default gen_random_uuid(),
  conversation_id uuid not null references public.ai_conversations(id) on delete cascade,
  user_id         uuid not null references public.users(id) on delete cascade,
  role            text not null check (role in ('user', 'assistant')),
  content         text not null check (char_length(content) between 1 and 6000),
  created_at      timestamptz not null default now()
);
create index if not exists ai_messages_conv_idx on public.ai_messages(conversation_id, created_at);
create index if not exists ai_messages_user_day_idx on public.ai_messages(user_id, created_at desc) where role = 'user';

alter table public.ai_conversations enable row level security;
alter table public.ai_messages enable row level security;
revoke all on table public.ai_conversations from public;
revoke all on table public.ai_messages from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on table public.ai_conversations from anon, authenticated';
    execute 'revoke all on table public.ai_messages from anon, authenticated';
  end if;
end $$;
