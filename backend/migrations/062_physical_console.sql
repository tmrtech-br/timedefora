-- Identidade do hardware, independente de jogo, perfil, PC ou credencial de pareamento.
-- Não valida retroativamente intervalos: conflitos legados ficam preservados.
create table public.physical_console_devices (
    id uuid primary key default gen_random_uuid(),
    hardware_key text unique,
    revision bigint not null default 0
);
alter table public.physical_console_devices enable row level security;
alter table public.consoles add column physical_device_id uuid;

-- Serial com namespace da plataforma; normaliza apenas caixa, espaços e hífens.
-- Sem serial, cada cadastro permanece independente até conferência do hardware.
create function public.console_serial_key(platform uuid, serial text) returns text
language sql immutable as $$
    select platform::text || ':serial:' || nullif(upper(regexp_replace(serial, '[[:space:]-]', '', 'g')), '')
$$;
insert into public.physical_console_devices(hardware_key)
select distinct public.console_serial_key(platform_id, serial_number) from public.consoles
where public.console_serial_key(platform_id, serial_number) is not null;
update public.consoles c set physical_device_id=d.id from public.physical_console_devices d
where d.hardware_key=public.console_serial_key(c.platform_id, c.serial_number);
update public.consoles set physical_device_id=id where physical_device_id is null;
insert into public.physical_console_devices(id)
select distinct physical_device_id from public.consoles on conflict do nothing;
alter table public.consoles alter column physical_device_id set not null;
alter table public.consoles add foreign key(physical_device_id) references public.physical_console_devices(id);
create index consoles_physical_device_idx on public.consoles(physical_device_id);

create function public.set_console_physical_device() returns trigger language plpgsql as $$
declare key text; device uuid;
begin
    if TG_OP='INSERT' and NEW.physical_device_id is null then
        key := public.console_serial_key(NEW.platform_id, NEW.serial_number);
        if key is not null then
            insert into public.physical_console_devices(hardware_key) values(key)
            on conflict(hardware_key) do update set hardware_key=excluded.hardware_key returning id into device;
        else
            insert into public.physical_console_devices default values returning id into device;
        end if;
        NEW.physical_device_id := device;
    elsif TG_OP='UPDATE' and NEW.physical_device_id is distinct from OLD.physical_device_id then
        -- Serializa associação com novas ocupações; não muda nem encerra reservas existentes.
        perform id from public.physical_console_devices
        where id in (OLD.physical_device_id, NEW.physical_device_id) order by id for update;
        if exists(select 1 from public.game_sessions s join public.consoles c on c.id=s.console_id
                  where c.physical_device_id in (OLD.physical_device_id, NEW.physical_device_id)
                  and (s.status in ('ready','active') or s.agent_cleanup_pending))
           or exists(select 1 from public.console_preparations p join public.consoles c on c.id=p.console_id
                     join public.reservations r on r.id=p.reservation_id
                     where c.physical_device_id in (OLD.physical_device_id, NEW.physical_device_id)
                     and (p.attempt_until > clock_timestamp() or (p.status='ready' and r.status='confirmed'))) then
            raise exception 'Aguarde o aparelho ficar ocioso para associar cadastros' using errcode='23P01';
        end if;
    end if;
    return NEW;
end $$;
create trigger consoles_physical_device before insert or update of physical_device_id on public.consoles
for each row execute function public.set_console_physical_device();

create function public.physical_console_ids(cid uuid) returns setof uuid language sql stable as $$
    select c.id from public.consoles c where c.physical_device_id=(
        select physical_device_id from public.consoles where id=cid)
$$;

-- Uma escrita real na linha do hardware serializa até conexões em repeatable read
-- (estas recebem serialization_failure em vez de aceitar um snapshot antigo).
create function public.guard_physical_reservation() returns trigger language plpgsql as $$
declare device uuid;
begin
    if NEW.status not in ('pending_payment','confirmed','active') then return NEW; end if;
    -- Atualizações que não ampliam o intervalo preservam inclusive sobreposições legadas.
    if TG_OP='UPDATE' then
        if OLD.console_id=NEW.console_id and OLD.status in ('pending_payment','confirmed','active')
           and NEW.starts_at>=OLD.starts_at and NEW.blocked_until<=OLD.blocked_until then
            return NEW;
        end if;
    end if;
    select physical_device_id into device from public.consoles where id=NEW.console_id for share;
    update public.physical_console_devices set revision=revision+1 where id=device;
    if exists(select 1 from public.reservations r join public.consoles c on c.id=r.console_id
              where c.physical_device_id=device and r.id<>NEW.id
              and r.status in ('pending_payment','confirmed','active')
              and r.starts_at<NEW.blocked_until and r.blocked_until>NEW.starts_at)
       or exists(select 1 from public.game_sessions s join public.consoles c on c.id=s.console_id
                 where c.physical_device_id=device and s.reservation_id<>NEW.id
                 and s.status in ('ready','active') and s.contract_starts_at<NEW.blocked_until
                 and s.contract_ends_at>NEW.starts_at)
       or exists(select 1 from public.console_preparations p join public.consoles c on c.id=p.console_id
                 where c.physical_device_id=device and p.reservation_id<>NEW.id
                 and p.attempt_until>clock_timestamp() and NEW.starts_at<p.attempt_until
                 and NEW.blocked_until>clock_timestamp()) then
        raise exception 'Aparelho físico ocupado neste horário' using errcode='23P01', constraint='physical_reservations_no_overlap';
    end if;
    return NEW;
end $$;
create trigger reservations_physical_guard before insert or update on public.reservations
for each row execute function public.guard_physical_reservation();

create function public.guard_physical_runtime() returns trigger language plpgsql as $$
declare device uuid; rid uuid;
begin
    rid := NEW.reservation_id;
    if TG_TABLE_NAME='game_sessions' then
        if NEW.status not in ('ready','active') then return NEW; end if;
        if TG_OP='UPDATE' then
            if OLD.status in ('ready','active') and OLD.console_id=NEW.console_id then return NEW; end if;
        end if;
    else
        if NEW.status='failed' then return NEW; end if;
        -- Criar a linha pendente não inicia hardware; o claim é attempt_until.
        if NEW.attempt_until is null and NEW.status<>'ready' then return NEW; end if;
    end if;
    select physical_device_id into device from public.consoles where id=NEW.console_id for share;
    update public.physical_console_devices set revision=revision+1 where id=device;
    if exists(select 1 from public.game_sessions s join public.consoles c on c.id=s.console_id
              where c.physical_device_id=device and s.reservation_id<>rid and s.status in ('ready','active'))
       or exists(select 1 from public.console_preparations p join public.consoles c on c.id=p.console_id
                 join public.reservations r on r.id=p.reservation_id
                 where c.physical_device_id=device and p.reservation_id<>rid
                 and (p.attempt_until>clock_timestamp() or (p.status='ready' and r.status in ('confirmed','active')))) then
        raise exception 'Aparelho físico em sessão ou preparação' using errcode='23P01';
    end if;
    return NEW;
end $$;
create trigger sessions_physical_guard before insert or update on public.game_sessions
for each row execute function public.guard_physical_runtime();
create trigger preparations_physical_guard before insert or update on public.console_preparations
for each row execute function public.guard_physical_runtime();
