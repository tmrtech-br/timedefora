-- 042 - Perfis de permissão: conjuntos nomeados de telas/ações liberadas.
-- Perfis com role_code são o padrão do papel (valem para todos com aquele papel); os demais são atribuídos por usuário.
-- Permissão efetiva = perfil do papel + perfil do usuário + ajustes individuais (o papel continua limitando o acesso).
create table if not exists public.permission_profiles (
  id uuid primary key default gen_random_uuid(),
  name text not null unique check (char_length(name) between 2 and 60),
  description text not null default '' check (char_length(description) <= 300),
  role_code text unique check (role_code in ('operator', 'admin', 'superadmin')),
  overrides jsonb not null default '{}' check (jsonb_typeof(overrides) = 'object'),
  version integer not null default 1 check (version > 0),
  created_by uuid references public.users(id),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

alter table public.user_permissions add column if not exists profile_id uuid references public.permission_profiles(id) on delete set null;

insert into public.permission_profiles(name, description, role_code) values
  ('Operador', 'Padrão para todos os operadores.', 'operator'),
  ('Administrador', 'Padrão para todos os administradores.', 'admin'),
  ('Superadministrador', 'Padrão para todos os superadministradores.', 'superadmin')
on conflict do nothing;

drop trigger if exists permission_profiles_audit on public.permission_profiles;
create trigger permission_profiles_audit after insert or update or delete on public.permission_profiles
  for each row execute function public.audit_row_change();
drop trigger if exists permission_profiles_updated_at on public.permission_profiles;
create trigger permission_profiles_updated_at before update on public.permission_profiles
  for each row execute function public.set_updated_at();

alter table public.permission_profiles enable row level security;
do $$ begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on public.permission_profiles from anon, authenticated';
  end if;
end $$;
