-- MEL-0074 P3. Preparada para revisão; não aplicar em produção nesta entrega.
-- História privada e imutável, sem NPSSO, tokens ou referências ao cofre.
create table public.psapp_link_history (
    psn_account_id uuid not null,
    revision bigint not null,
    state text not null check(state in ('incomplete','active','revoked')),
    confirmed_account_id text,
    confirmed_online_id text,
    acceptance_id uuid,
    confirmed_at timestamptz,
    revoked_at timestamptz,
    recorded_at timestamptz not null default clock_timestamp(),
    primary key(psn_account_id,revision)
);
create or replace function public.psapp_record_history() returns trigger
language plpgsql set search_path=public as $$
begin
    insert into psapp_link_history(psn_account_id,revision,state,confirmed_account_id,
        confirmed_online_id,acceptance_id,confirmed_at,revoked_at)
    values (NEW.psn_account_id,NEW.revision,NEW.state,NEW.confirmed_account_id,
        NEW.confirmed_online_id,NEW.acceptance_id,NEW.confirmed_at,NEW.revoked_at);
    return NEW;
end $$;
create trigger psapp_link_history after insert or update on public.psapp_links
    for each row execute function public.psapp_record_history();
-- Backfill somente de metadados já existentes; não ativa contas nem interrompe sessões.
insert into public.psapp_link_history(psn_account_id,revision,state,confirmed_account_id,
    confirmed_online_id,acceptance_id,confirmed_at,revoked_at)
select psn_account_id,revision,state,confirmed_account_id,confirmed_online_id,
    acceptance_id,confirmed_at,revoked_at from public.psapp_links;
create trigger psapp_history_immutable before update or delete on public.psapp_link_history
    for each row execute function public.psapp_immutable();
create trigger psapp_history_no_truncate before truncate on public.psapp_link_history
    for each statement execute function public.psapp_immutable();
alter table public.psapp_link_history enable row level security;
revoke all on public.psapp_link_history from public;
revoke all on function public.psapp_record_history() from public;
do $$ declare role_name text; begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.psapp_link_history from %I',role_name);
        end if;
    end loop;
end $$;
