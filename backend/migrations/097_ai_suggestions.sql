-- 097 — Sugestões do assistente de IA (MEL-0086 fases 3 a 5): rascunhos, pré-análises e respostas automáticas.
create table if not exists public.ai_suggestions (
  id          uuid primary key default gen_random_uuid(),
  kind        text not null check (kind in ('ticket_draft', 'console_review', 'auto_reply')),
  ticket_id   uuid references public.support_tickets(id) on delete cascade,
  console_id  uuid references public.consoles(id) on delete cascade,
  content     text not null check (char_length(content) between 1 and 6000),
  status      text not null default 'pending' check (status in ('pending', 'sent', 'discarded')),
  created_by  uuid references public.users(id),
  created_at  timestamptz not null default now()
);
create index if not exists ai_suggestions_ticket_idx on public.ai_suggestions(ticket_id, kind);
create index if not exists ai_suggestions_console_idx on public.ai_suggestions(console_id, created_at desc);
alter table public.ai_suggestions enable row level security;
revoke all on table public.ai_suggestions from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on table public.ai_suggestions from anon, authenticated';
  end if;
end $$;
