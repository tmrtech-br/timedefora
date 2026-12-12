set local lock_timeout = '3s';
-- MEL-0133: durable authority, independent from player input credentials.
-- Written only: production application requires separate owner authorization.
create table public.spectator_attempts (
    id uuid primary key,
    user_id uuid not null references public.users(id) on delete cascade,
    reservation_id uuid not null references public.reservations(id) on delete cascade,
    cancelled boolean not null default false,
    created_at timestamptz not null default clock_timestamp()
);
create table public.spectator_grants (
    id uuid primary key default gen_random_uuid(),
    token_hash text not null unique check (length(token_hash)=64),
    user_id uuid not null references public.users(id) on delete cascade,
    reservation_id uuid not null references public.reservations(id) on delete cascade,
    console_id uuid not null references public.consoles(id),
    physical_device_id uuid not null references public.physical_console_devices(id),
    session_id uuid not null references public.game_sessions(id) on delete cascade,
    media_generation integer not null,
    created_at timestamptz not null default clock_timestamp(),
    expires_at timestamptz not null,
    revoked_at timestamptz,
    revoke_reason text,
    check (expires_at > created_at and expires_at <= created_at + interval '60 seconds')
);
create index spectator_grants_console on public.spectator_grants(physical_device_id,expires_at) where revoked_at is null;
create index spectator_grants_user on public.spectator_grants(user_id,created_at);

-- Transactional queue: receipts contain peer identity only, never token or media.
create table public.spectator_revocations (
    grant_id uuid primary key,
    console_id uuid not null,
    session_id uuid not null,
    created_at timestamptz not null default clock_timestamp(),
    delivered_at timestamptz
);
create function public.spectator_revoked() returns trigger language plpgsql as $$
begin
    if NEW.revoked_at is not null and OLD.revoked_at is null then
        insert into public.spectator_revocations(grant_id,console_id,session_id)
        values (NEW.id,NEW.console_id,NEW.session_id) on conflict do nothing;
    end if;
    return NEW;
end $$;
create trigger spectator_revoked after update on public.spectator_grants
for each row execute function public.spectator_revoked();

create function public.spectator_authority_changed() returns trigger language plpgsql as $$
begin
    if TG_TABLE_NAME='users' then
        update public.spectator_grants set revoked_at=clock_timestamp(),revoke_reason='user_changed'
        where revoked_at is null and (user_id=NEW.id or session_id in (
            select id from public.game_sessions where user_id=NEW.id));
    elsif TG_TABLE_NAME='reservations' then
        update public.spectator_grants g set revoked_at=clock_timestamp(),revoke_reason='reservation_changed'
        where revoked_at is null and (g.reservation_id=NEW.id or
          g.session_id in (select id from public.game_sessions where reservation_id=NEW.id));
    elsif TG_TABLE_NAME='game_sessions' then
        update public.spectator_grants set revoked_at=clock_timestamp(),revoke_reason='session_changed'
        where session_id=NEW.id and revoked_at is null;
    elsif TG_TABLE_NAME='global_settings' then
        if NEW.key in ('spectator_mode_enabled','spectator_console_ids','spectator_max_per_console') then
            update public.spectator_grants set revoked_at=clock_timestamp(),revoke_reason='settings_changed'
            where revoked_at is null;
        end if;
    elsif TG_TABLE_NAME='console_preparations' then
        -- Before any new preparation may expose an account/profile screen.
        update public.spectator_grants set revoked_at=clock_timestamp(),revoke_reason='preparation'
        where revoked_at is null and physical_device_id=(
            select physical_device_id from public.consoles where id=NEW.console_id);
    elsif TG_TABLE_NAME='consoles' then
        update public.spectator_grants set revoked_at=clock_timestamp(),revoke_reason='console_changed'
        where revoked_at is null and physical_device_id in (OLD.physical_device_id,NEW.physical_device_id);
    end if;
    return NEW;
end $$;
create trigger spectator_user_changed after update of status,deleted_at on public.users
for each row execute function public.spectator_authority_changed();
create trigger spectator_reservation_changed after update of status,console_id,game_id,mode,starts_at,ends_at,spectator_broadcast_allowed on public.reservations
for each row execute function public.spectator_authority_changed();
create trigger spectator_session_changed after update of status,console_id,console_video_generation,spectator_broadcast_allowed,contract_ends_at on public.game_sessions
for each row execute function public.spectator_authority_changed();
create trigger spectator_settings_changed after insert or update on public.global_settings
for each row execute function public.spectator_authority_changed();
create trigger spectator_preparation_changed before insert or update on public.console_preparations
for each row execute function public.spectator_authority_changed();
create trigger spectator_console_changed after update of physical_device_id on public.consoles
for each row execute function public.spectator_authority_changed();

-- No browser/PostgREST access, including hashed credentials.
alter table public.spectator_grants enable row level security;
alter table public.spectator_attempts enable row level security;
alter table public.spectator_revocations enable row level security;
revoke all on public.spectator_grants, public.spectator_revocations, public.spectator_attempts from public;
do $$
declare role_name text;
begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists (select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on table public.spectator_grants, public.spectator_revocations, public.spectator_attempts from %I',role_name);
        end if;
    end loop;
end $$;
