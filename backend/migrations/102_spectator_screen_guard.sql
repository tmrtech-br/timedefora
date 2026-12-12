-- Screen protection is mandatory for spectator media. No environment bypass.
create function public.spectator_guard_disabled() returns trigger language plpgsql as $$
begin
    if NEW.key='screen_guard_enabled' and NEW.value is distinct from 'true'::jsonb then
        update public.spectator_grants set revoked_at=clock_timestamp(),revoke_reason='screen_guard_disabled'
        where revoked_at is null;
    end if;
    return NEW;
end $$;
create trigger spectator_guard_disabled after insert or update on public.global_settings
for each row execute function public.spectator_guard_disabled();
