-- MEL-0074 P1: somente preparar; aplicação exige publicação autorizada.
-- Reversão: voltar código anterior e preservar a tabela até expirar as autorizações.
create table if not exists public.ps_app_link_authorizations (
    id uuid primary key default gen_random_uuid(),
    token_hash text not null unique check (token_hash ~ '^[0-9a-f]{64}$'),
    actor_user_id uuid not null references public.users(id) on delete cascade,
    auth_session_id uuid not null references public.auth_sessions(id) on delete cascade,
    psn_account_id uuid not null references public.psn_accounts(id) on delete cascade,
    action text not null check (action in ('link','revoke')),
    version text not null,
    binding_hmac text not null check (binding_hmac ~ '^[0-9a-f]{64}$'),
    created_at timestamptz not null default clock_timestamp(),
    expires_at timestamptz not null,
    consumed_at timestamptz,
    check (expires_at > created_at and expires_at <= created_at + interval '2 minutes')
);
create index if not exists ps_app_link_authorizations_expiry_idx
    on public.ps_app_link_authorizations(expires_at);
alter table public.ps_app_link_authorizations enable row level security;
revoke all on public.ps_app_link_authorizations from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.ps_app_link_authorizations from %I', role_name);
        end if;
    end loop;
end $$;
-- Sem policy pública nem audit_row_change: somente eventos sanitizados do serviço.
