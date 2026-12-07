-- MEL-0054: oferta por jogo; ocupação e arbitragem por aparelho físico.
-- Sem alterações em reservas existentes. Reexecutável; não aplicar automaticamente.
alter table public.console_game_assignments drop constraint if exists cga_no_overlap;
alter table public.console_game_assignments add constraint cga_no_overlap
    exclude using gist (console_id with =, game_id with =, period with &&)
    where (status='active');

create or replace function public.physical_reservation_available(rid uuid) returns boolean
language plpgsql volatile as $$
declare candidate public.reservations%rowtype; device uuid; moment timestamptz;
        candidate_paid boolean; candidate_live boolean;
begin
    select * into candidate from public.reservations where id=rid;
    if not found then return false; end if;
    select physical_device_id into device from public.consoles where id=candidate.console_id for share;
    -- Escrita real serializa aliases e invalida snapshots repeatable read antigos.
    update public.physical_console_devices set revision=revision+1 where id=device;
    moment := clock_timestamp();
    candidate_paid := candidate.status in ('confirmed','active');
    candidate_live := candidate_paid or
        (candidate.status='pending_payment' and candidate.hold_expires_at>moment);
    if exists (
        select 1 from public.reservations r join public.consoles c on c.id=r.console_id
        where c.physical_device_id=device and r.id<>rid
          and r.status in ('pending_payment','confirmed','active')
          and (r.status<>'pending_payment' or r.hold_expires_at>moment)
          and r.starts_at<candidate.blocked_until and r.blocked_until>candidate.starts_at
          and (not candidate_live
               or (r.status in ('confirmed','active') and not candidate_paid)
               or ((r.status in ('confirmed','active'))=candidate_paid
                   and (r.created_at,r.id)<(candidate.created_at,candidate.id)))
    ) or exists (
        select 1 from public.game_sessions s join public.consoles c on c.id=s.console_id
        where c.physical_device_id=device and s.reservation_id<>rid
          and s.status in ('ready','active')
          and s.contract_starts_at<candidate.blocked_until and s.contract_ends_at>candidate.starts_at
    ) or exists (
        select 1 from public.console_preparations p join public.consoles c on c.id=p.console_id
        where c.physical_device_id=device and p.reservation_id<>rid
          and p.attempt_until>moment and candidate.starts_at<p.attempt_until
          and candidate.blocked_until>moment
    ) then return false; end if;
    return true;
end $$;

create or replace function public.guard_physical_reservation() returns trigger language plpgsql as $$
declare device uuid;
begin
    if NEW.status not in ('pending_payment','confirmed','active') then return NEW; end if;
    -- Confirmações no mesmo intervalo também arbitram conflitos legados.
    if TG_OP='UPDATE' then
        if NEW.status='confirmed' and OLD.status<>NEW.status and OLD.console_id=NEW.console_id
           and NEW.starts_at=OLD.starts_at and NEW.blocked_until=OLD.blocked_until then
            if not public.physical_reservation_available(NEW.id) then
                raise exception 'Conflito legado de aparelho físico'
                    using errcode='23P01', constraint='physical_reservations_no_overlap';
            end if;
            return NEW;
        end if;
        -- Metadados/reduções sem transição preservam o legado. Remarcações validam NEW abaixo.
        -- confirmed -> active preserva a reserva paga; o guard de runtime decide preparo/sessao.
        if OLD.console_id=NEW.console_id
           and (OLD.status=NEW.status or (OLD.status='confirmed' and NEW.status='active'))
           and NEW.starts_at>=OLD.starts_at and NEW.blocked_until<=OLD.blocked_until then
            return NEW;
        end if;
    end if;
    select physical_device_id into device from public.consoles where id=NEW.console_id for share;
    update public.physical_console_devices set revision=revision+1 where id=device;
    if exists(select 1 from public.reservations r join public.consoles c on c.id=r.console_id
              where c.physical_device_id=device and r.id<>NEW.id
              and r.status in ('pending_payment','confirmed','active')
              and (r.status<>'pending_payment' or r.hold_expires_at>clock_timestamp())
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

create or replace function public.guard_physical_runtime() returns trigger language plpgsql as $$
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
    if not public.physical_reservation_available(rid) then
        raise exception 'Outra reserva tem prioridade neste aparelho' using errcode='23P01';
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
