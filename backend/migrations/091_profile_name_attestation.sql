-- MEL-0012/P8. Somente preparar; aplicação depende de publicação autorizada.
-- Aprovações anteriores NÃO são convertidas em atestado de bancada.
alter table public.console_profiles
    add column name_unique_attested_by uuid references public.users(id),
    add column name_unique_attested_at timestamptz,
    add column name_unique_attested_version bigint,
    add constraint console_profile_name_attestation_ck check (
        (name_unique_attested_by is null and name_unique_attested_at is null and name_unique_attested_version is null)
        or (name_unique_attested_by is not null and name_unique_attested_at is not null
            and name_unique_attested_version is not null and name_unique_attested_version=version
            and is_current and state in ('aprovado_para_teste','verificado','habilitado'))
    );

create function public.invalidate_profile_name_attestation() returns trigger
language plpgsql set search_path=public as $$
begin
    if not NEW.is_current or NEW.state not in ('aprovado_para_teste','verificado','habilitado')
       or NEW.version is distinct from OLD.version
       or NEW.display_name is distinct from OLD.display_name
       or NEW.psn_online_id is distinct from OLD.psn_online_id
       or NEW.physical_device_id is distinct from OLD.physical_device_id
       or NEW.psn_account_id is distinct from OLD.psn_account_id
       or NEW.expected_account_enc is distinct from OLD.expected_account_enc
       or NEW.expected_account_hash is distinct from OLD.expected_account_hash
       -- A primeira aprovação é precisamente a operação que pode atestar.
       or (OLD.state<>'proposto' and (NEW.approved_by is distinct from OLD.approved_by
                                    or NEW.approved_at is distinct from OLD.approved_at)) then
        NEW.name_unique_attested_by := null;
        NEW.name_unique_attested_at := null;
        NEW.name_unique_attested_version := null;
    end if;
    return NEW;
end $$;

create trigger profile_name_attestation_invalidation before update on public.console_profiles
    for each row execute function public.invalidate_profile_name_attestation();
