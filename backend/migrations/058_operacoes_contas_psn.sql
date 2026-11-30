alter table public.psn_accounts
    add column agent_action text check (agent_action in ('pending','disabled','delete')),
    add column agent_action_until timestamptz,
    add constraint psn_agent_action_consistent check ((agent_action is null) = (agent_action_until is null));

create function public.guard_psn_account_action() returns trigger
language plpgsql set search_path = public as $$
declare
    account uuid;
    previous_account uuid;
    action text;
begin
    if tg_table_name = 'consoles' then
        account := new.owner_requested_psn_account_id;
        if tg_op = 'UPDATE' then previous_account := old.owner_requested_psn_account_id; end if;
    else
        account := new.psn_account_id;
        if tg_op = 'UPDATE' then previous_account := old.psn_account_id; end if;
    end if;
    if account is not null and account is distinct from previous_account then
        select p.agent_action into action from public.psn_accounts p where p.id = account for share;
        if action is not null then
            raise exception 'Existe uma operação pendente para a conta PSN.' using errcode = '23514';
        end if;
    end if;
    return new;
end;
$$;

create trigger guard_psn_config_action before insert or update of psn_account_id on public.console_connection_configs
for each row execute function public.guard_psn_account_action();
create trigger guard_psn_owner_action before insert or update of owner_requested_psn_account_id on public.consoles
for each row execute function public.guard_psn_account_action();
