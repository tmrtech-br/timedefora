-- Card 581: serializa admissão e escrita de preparo no aparelho físico.
-- Rollback em nova migração: recriar spectator_preparation_changed apontando
-- para public.spectator_authority_changed() e remover a função abaixo.
set local lock_timeout = '3s';
create or replace function public.spectator_preparation_authority_changed()
returns trigger language plpgsql set search_path = public as $$
declare
    new_device uuid;
    old_device uuid;
    preparation_owner uuid;
begin
    select physical_device_id into new_device from public.consoles where id=NEW.console_id;
    if TG_OP='UPDATE' then
        select physical_device_id into old_device from public.consoles where id=OLD.console_id;
    end if;
    -- A admissão usa a mesma trava antes de consultar preparos. A ordenação
    -- também cobre remapeamentos entre dois aparelhos em transação única.
    perform id from public.physical_console_devices
        where id in (new_device, old_device) order by id for update;
    select user_id into preparation_owner from public.reservations where id=NEW.reservation_id;

    update public.spectator_grants g set revoked_at=clock_timestamp(), revoke_reason='preparation'
    where g.revoked_at is null and g.physical_device_id=new_device
      and (NEW.status='ready' or NEW.attempt_until>clock_timestamp()
           or g.user_id=preparation_owner);

    if TG_OP='UPDATE' and old_device is distinct from new_device
       and (OLD.status='ready' or OLD.attempt_until>clock_timestamp()) then
        update public.spectator_grants set revoked_at=clock_timestamp(), revoke_reason='preparation'
        where revoked_at is null and physical_device_id=old_device;
    end if;
    return NEW;
end $$;
drop trigger if exists spectator_preparation_changed on public.console_preparations;
create trigger spectator_preparation_changed before insert or update on public.console_preparations
for each row execute function public.spectator_preparation_authority_changed();
