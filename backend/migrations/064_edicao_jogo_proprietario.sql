-- Propostas privadas: a linha de games continua sendo a versão aprovada.
create table public.owner_game_revisions (
  id uuid primary key default gen_random_uuid(),
  game_id uuid not null unique references public.games(id) on delete cascade,
  console_id uuid not null references public.consoles(id) on delete cascade,
  owner_user_id uuid not null references public.users(id),
  revision_id uuid not null,
  status text not null check (status in ('pending','approved','rejected')),
  before_data jsonb not null,
  after_data jsonb not null,
  notes text not null default '',
  submitted_at timestamptz not null default now(),
  reviewed_at timestamptz,
  reviewed_by uuid references public.users(id)
);
alter table public.owner_game_revisions enable row level security;
create trigger owner_game_revisions_audit after insert or update or delete on public.owner_game_revisions
  for each row execute function public.audit_row_change();
do $$ begin
  if exists (select 1 from pg_roles where rolname='anon') then
    revoke all on public.owner_game_revisions from anon;
  end if;
  if exists (select 1 from pg_roles where rolname='authenticated') then
    revoke all on public.owner_game_revisions from authenticated;
  end if;
end $$;
insert into public.notification_templates(code, channel, subject, body_text, body_html) values
 ('owner_game_review', 'in_app', 'Alteração do jogo {jogo}: {resultado}', '{mensagem}', ''),
 ('owner_game_review', 'email', 'Alteração do jogo {jogo}: {resultado}', '{mensagem} Acesse: {link}',
  '<p>{mensagem}</p><p><a href="{link}">Abrir portal do proprietário</a></p>');
