-- Card 581: preparo inerte de outra reserva não revoga espectador.
-- Aplicar o arquivo inteiro em uma única transação (set local). Ver o .md ao lado.
set local lock_timeout = '3s';
create or replace function public.spectator_preparation_authority_changed()
returns trigger language plpgsql set search_path = public as $$
declare
    new_device uuid;
    old_device uuid;
    preparation_owner uuid;
    occupies boolean;
    vacated boolean := false;
begin
    select physical_device_id into new_device from public.consoles where id=NEW.console_id;
    if TG_OP='UPDATE' then
        select physical_device_id into old_device from public.consoles where id=OLD.console_id;
    end if;
    occupies := coalesce(NEW.status='ready' or NEW.attempt_until>clock_timestamp(), false);
    if TG_OP='UPDATE' and old_device is distinct from new_device then
        vacated := coalesce(OLD.status='ready' or OLD.attempt_until>clock_timestamp(), false);
    end if;
    -- Só a ocupação efetiva serializa com a admissão. Escrita inerte não pode travar o
    -- aparelho: quem a faz sem travar o console antes (expire_due) entraria em deadlock
    -- com a reserva, que trava console e depois aparelho.
    if occupies or vacated then
        perform id from public.physical_console_devices
            where (occupies and id=new_device) or (vacated and id=old_device)
            order by id for no key update;
    end if;
    select user_id into preparation_owner from public.reservations where id=NEW.reservation_id;

    update public.spectator_grants g set revoked_at=clock_timestamp(), revoke_reason='preparation'
    where g.revoked_at is null and g.physical_device_id=new_device
      and (occupies or g.user_id=preparation_owner);

    if vacated then
        update public.spectator_grants set revoked_at=clock_timestamp(), revoke_reason='preparation'
        where revoked_at is null and physical_device_id=old_device;
    end if;
    return NEW;
end $$;
create or replace trigger spectator_preparation_changed before insert or update on public.console_preparations
for each row execute function public.spectator_preparation_authority_changed();
