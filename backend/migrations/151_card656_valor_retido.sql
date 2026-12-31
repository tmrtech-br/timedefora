-- Card 656: desde quando cada valor está parado por falta de dados de recebimento e quais avisos já saíram.
set local lock_timeout = '3s';

create table public.retained_values (
  role text not null check (role in ('streamer', 'owner')),
  item_id uuid not null,            -- streamer_commissions.id ou owner_settlements.id
  user_id uuid not null references public.users(id) on delete cascade,
  since timestamptz not null,       -- início dos 12 meses deste ciclo
  cleared_at timestamptz,           -- cadastro completo; voltar a faltar dado abre um ciclo novo
  notice_30_at timestamptz,
  notice_180_at timestamptz,
  notice_335_at timestamptz,
  primary key (role, item_id)
);
alter table public.retained_values enable row level security;
revoke all on public.retained_values from public;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on public.retained_values from anon;
  end if;
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    revoke all on public.retained_values from authenticated;
  end if;
end $$;
