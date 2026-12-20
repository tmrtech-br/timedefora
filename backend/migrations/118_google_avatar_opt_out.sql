set local lock_timeout = '3s';

-- Respeita a remoção manual da foto de perfil em logins e vínculos Google futuros.
alter table public.users add column if not exists avatar_google_opt_out boolean not null default false;
