-- Card 604: vigência agendada das versões dos Termos do Streamer. Aditiva: não muda versão vigente nem aceite.
set local lock_timeout = '3s';

alter table public.policy_documents
  add column scheduled_for timestamptz,          -- quando passa a valer; nulo depois que entrou em vigor
  add column announced_at timestamptz,           -- quando os vinculados foram avisados
  add column immediate_reason text,              -- vigência imediata: motivo do superadministrador
  add column replaces_id uuid references public.policy_documents(id) on delete set null,  -- vigente ao agendar
  add column superseded_at timestamptz,          -- agendada que foi substituída ou cancelada antes de valer
  add column frozen_retention_days integer;      -- prazo de retenção que a vigente mostra até a próxima entrar
alter table public.policy_documents add constraint policy_documents_scheduled_ck
  check (scheduled_for is null or (kind = 'streamer_terms' and not is_current));
create unique index policy_documents_scheduled_uq on public.policy_documents (kind) where scheduled_for is not null;

create table public.streamer_terms_notices (
  policy_id uuid not null references public.policy_documents(id) on delete cascade,
  user_id uuid not null references public.users(id) on delete cascade,
  notified_at timestamptz not null,
  primary key (policy_id, user_id)
);
alter table public.streamer_terms_notices enable row level security;
revoke all on public.streamer_terms_notices from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on public.streamer_terms_notices from anon, authenticated;
  end if;
end $$;
