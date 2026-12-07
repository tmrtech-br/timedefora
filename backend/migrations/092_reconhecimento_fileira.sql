-- MEL-0058. Preparada para revisão; não aplicar em produção pelo executor.
-- Material antigo continua usando o fluxo anterior até novo reconhecimento.
alter table public.game_launch_scripts
    add column row_name_verified boolean not null default false;

-- Fence físico independente das flags de perfil/PSN. Sem expiração por tempo:
-- perda de rede exige consultar o resultado do agente antes de liberar a oferta.
-- claimed_at protege a janela entre claim e despacho; idade sozinha não libera
-- o fence. A recuperação exige resposta alcançável e ociosa do agente.
alter table public.physical_console_devices
    add column recognition_token uuid,
    add column recognition_claimed_at timestamptz;
create function public.guard_recognition_maintenance() returns trigger
language plpgsql set search_path=public as $$
declare token uuid;
begin
    if NEW.physical_device_id is distinct from OLD.physical_device_id then
        select recognition_token into token from physical_console_devices
            where id=NEW.physical_device_id for update;
        if token is not null then
            raise exception 'recognition_in_progress' using errcode='23P01';
        end if;
    end if;
    -- A admissão trava todos os consoles antes de gravar o token físico.
    -- O UPDATE de status já possui a trava do console: não inverter essa
    -- ordem tomando o aparelho também quando não existe reconhecimento.
    select recognition_token into token from physical_console_devices
        where id=OLD.physical_device_id;
    if token is not null and (NEW.status<>'maintenance'
        or NEW.physical_device_id is distinct from OLD.physical_device_id) then
        raise exception 'recognition_in_progress' using errcode='23P01';
    end if;
    return NEW;
end $$;
create trigger recognition_maintenance before update of status,physical_device_id on public.consoles
    for each row execute function public.guard_recognition_maintenance();

create function public.guard_recognition_profile() returns trigger
language plpgsql set search_path=public as $$
begin
    if OLD.recognition_token is not null and NEW.profile_version is distinct from OLD.profile_version then
        raise exception 'recognition_in_progress' using errcode='23P01';
    end if;
    return NEW;
end $$;
create trigger recognition_profile before update of profile_version on public.physical_console_devices
    for each row execute function public.guard_recognition_profile();
