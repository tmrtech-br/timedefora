set local lock_timeout = '3s';
-- Screen protection is mandatory for spectator media. No environment bypass.
create function public.spectator_guard_disabled() returns trigger language plpgsql as $$
declare setting_key text; setting_value jsonb;
begin
    if TG_OP='DELETE' then
        setting_key=OLD.key;
        setting_value=null;
    else
        setting_key=NEW.key;
        setting_value=NEW.value;
    end if;
    if setting_key='screen_guard_enabled' and setting_value is distinct from 'true'::jsonb then
        update public.spectator_grants set revoked_at=clock_timestamp(),revoke_reason='screen_guard_disabled'
        where revoked_at is null;
    end if;
    if TG_OP='DELETE' then return OLD; end if;
    return NEW;
end $$;
create trigger spectator_guard_disabled after insert or update or delete on public.global_settings
for each row execute function public.spectator_guard_disabled();
