-- MEL-0091: base de soluções aprovadas para incidentes de abertura (sem IA).
-- Uma orientação vale para UM jogo, UM motivo e UMA regra exatos, só depois de aprovada,
-- e nunca libera acesso nem envia comando ao console: é texto para a equipe.
create table if not exists public.incident_solutions (
  id uuid primary key default gen_random_uuid(),
  game_id uuid not null references public.games(id) on delete cascade,
  platform text not null default 'PS5' check (platform in ('PS5')),
  reason text not null check (length(btrim(reason)) between 1 and 120),
  rule text not null default '' check (length(rule) <= 200),
  guidance text not null check (length(btrim(guidance)) between 5 and 2000),
  status text not null default 'pending' check (status in ('pending','approved','retired')),
  created_by uuid references public.users(id),
  created_at timestamptz not null default now(),
  approved_by uuid references public.users(id),
  approved_at timestamptz,
  retired_by uuid references public.users(id),
  retired_at timestamptz,
  constraint incident_solutions_approval_chk check (
    (status = 'pending' and approved_at is null and retired_at is null)
    or (status = 'approved' and approved_at is not null and approved_by is not null and retired_at is null)
    or (status = 'retired' and retired_at is not null)
  )
);

-- No máximo uma solução aprovada por jogo + motivo + regra.
create unique index if not exists incident_solutions_one_approved_idx
  on public.incident_solutions(game_id, platform, reason, rule) where status = 'approved';
create index if not exists incident_solutions_game_idx on public.incident_solutions(game_id, status);

alter table public.incident_solutions enable row level security;
revoke all on table public.incident_solutions from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on table public.incident_solutions from anon;
  end if;
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    revoke all on table public.incident_solutions from authenticated;
  end if;
end $$;
