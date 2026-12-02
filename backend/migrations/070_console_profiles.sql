-- PERFIL-F2A: aditiva, sem ativação, backfill de aprovações ou alteração de oferta.
alter table public.physical_console_devices
    add column profile_version bigint not null default 0,
    add column profile_requirement_enabled boolean not null default false,
    add column profile_first_enabled_at timestamptz,
    add column profile_required_since timestamptz,
    add column profile_deadline timestamptz,
    add column profile_expired_at timestamptz,
    add constraint profile_deadline_ck check (
        (profile_required_since is null and profile_deadline is null) or
        (profile_required_since is not null and profile_deadline=profile_required_since + interval '7 days'));

create table public.console_profiles (
    id uuid primary key default gen_random_uuid(),
    physical_device_id uuid not null references public.physical_console_devices(id),
    version bigint not null check (version > 0),
    profile_kind text not null default 'padrao' check (profile_kind in ('padrao','cliente_exclusivo')),
    -- Reserva estrutural para M-005 B; nenhuma API cria vínculos de cliente nesta fase.
    client_user_id uuid references public.users(id),
    display_name text not null check (length(btrim(display_name)) between 1 and 80),
    -- Snapshot informado do Online ID, independente da conta vinculada e do nome na barra.
    psn_online_id text not null check (length(btrim(psn_online_id)) between 1 and 80),
    psn_account_id uuid references public.psn_accounts(id) on delete set null,
    expected_account_enc text not null,
    expected_account_hash text not null,
    state text not null default 'proposto' check
        (state in ('proposto','aprovado_para_teste','verificado','habilitado','suspenso','retirado')),
    is_current boolean not null default true,
    proposed_by uuid not null references public.users(id),
    proposed_at timestamptz not null,
    approved_by uuid references public.users(id),
    approved_at timestamptz,
    verified_at timestamptz,
    verification_reference text,
    constraint console_profile_version_uk unique(physical_device_id,version),
    constraint console_profile_client_ck check
        ((profile_kind='padrao' and client_user_id is null) or
         (profile_kind='cliente_exclusivo' and client_user_id is not null)),
    constraint console_profile_approval_ck check
        ((approved_by is null)=(approved_at is null)),
    constraint console_profile_approved_state_ck check
        (state not in ('aprovado_para_teste','verificado','habilitado') or approved_at is not null),
    constraint console_profile_proof_ck check
        (state not in ('verificado','habilitado') or
         (approved_at is not null and verified_at is not null and verification_reference is not null)),
    constraint console_profile_current_ck check (not is_current or state<>'retirado')
);
create unique index console_profile_current_default_uk on public.console_profiles(physical_device_id)
    where profile_kind='padrao' and is_current;
alter table public.console_profiles enable row level security;
revoke all on public.console_profiles from public;
-- Mesmo isolamento das demais tabelas privadas; nunca dar acesso direto ao navegador.
do $$ declare role_name text; begin
    foreach role_name in array array['anon','authenticated'] loop
        if exists(select 1 from pg_roles where rolname=role_name) then
            execute format('revoke all on public.console_profiles from %I',role_name);
        end if;
    end loop;
end $$;

alter table public.game_launch_scripts add column profile_version bigint;
alter table public.console_connection_tests add column profile_invalidated_at timestamptz;
alter table public.consoles add column publication_revision bigint not null default 0;
alter table public.consoles add column profile_unpublished_revision bigint;
alter table public.console_connection_configs add column profile_version bigint not null default 0;
alter table public.console_connection_configs add column profile_validation_versions jsonb not null default '{}';
alter table public.remote_play_pairings add column profile_version bigint not null default 0;
alter table public.reservations add column profile_resolution_required boolean not null default false;
insert into public.notification_templates(code,channel,subject,body_text) values
('profile_adequacy_expired','in_app','Reserva aguardando análise da equipe',
 'O prazo de adequação do aparelho da reserva {codigo} encerrou. A equipe analisará a disponibilidade e os próximos passos. Nenhum reembolso foi iniciado automaticamente.'),
('profile_adequacy_expired','email','Reserva aguardando análise da equipe',
 'O prazo de adequação do aparelho da reserva {codigo} encerrou. A equipe analisará a disponibilidade e os próximos passos. Nenhum reembolso foi iniciado automaticamente.');

-- Escrita real na linha usada também pelos guards de reserva/preparo/sessão da 062.
-- A adequação inicial não depende da existência/versão de propostas. Seu prazo é único.
create function public.profile_requirement_enforced(device uuid, moment timestamptz) returns boolean
language sql stable set search_path=public as $$
    select coalesce((select profile_requirement_enabled and
        (profile_first_enabled_at is not null or profile_deadline is null or moment>=profile_deadline)
        from public.physical_console_devices where id=device),false)
$$;

-- Evidência histórica permanente: retirar um perfil habilitado não cria sete dias novos.
create function public.record_profile_first_enabled() returns trigger
language plpgsql set search_path=public as $$
begin
    if NEW.state='habilitado' then
        update public.physical_console_devices set profile_first_enabled_at=clock_timestamp()
            where id=NEW.physical_device_id and profile_first_enabled_at is null;
    end if;
    return NEW;
end $$;
create trigger profile_first_enabled before insert or update of state on public.console_profiles
    for each row execute function public.record_profile_first_enabled();

-- Toda intenção de publicação, inclusive false -> false, consome a revisão anterior.
create function public.record_console_publication_revision() returns trigger
language plpgsql as $$
begin
    NEW.publication_revision:=OLD.publication_revision+1;
    return NEW;
end $$;
create trigger profile_publication_revision before update of is_published on public.consoles
    for each row execute function public.record_console_publication_revision();

create function public.unpublish_profile_device(device uuid) returns void
language sql set search_path=public as $$
    update public.consoles set is_published=false,profile_unpublished_revision=publication_revision+1
        where physical_device_id=device and is_published
$$;

create function public.lock_profile_device(device uuid, moment timestamptz) returns void
language plpgsql set search_path=public as $$
begin
    update public.physical_console_devices set revision=revision+1 where id=device;
    if not public.profile_requirement_enforced(device,moment) then return; end if;
    if exists(select 1 from public.reservations r join public.consoles c on c.id=r.console_id
              where c.physical_device_id=device and r.status in ('pending_payment','confirmed','active')
              and r.blocked_until>moment)
       or exists(select 1 from public.game_sessions s join public.consoles c on c.id=s.console_id
                 where c.physical_device_id=device and (s.status in ('ready','active') or s.agent_cleanup_pending))
       or exists(select 1 from public.console_preparations p join public.consoles c on c.id=p.console_id
                 join public.reservations r on r.id=p.reservation_id where c.physical_device_id=device
                 and (p.attempt_until>moment or (p.status in ('pending','ready') and r.status in ('confirmed','active'))))
       or exists(select 1 from public.console_diagnostic_runs t join public.consoles c on c.id=t.console_id
                 where c.physical_device_id=device and t.status in ('running','cancelling')) then
        raise exception 'profile_device_busy' using errcode='23P01';
    end if;
end $$;

create function public.invalidate_profile_device(device uuid) returns bigint
language plpgsql set search_path=public as $$
declare next_version bigint;
begin
    update public.physical_console_devices set profile_version=profile_version+1
        where id=device returning profile_version into next_version;
    update public.console_profiles set is_current=false,state='retirado'
        where physical_device_id=device and is_current;
    -- Desligada ou em adequação inicial, o cadastro não altera a oferta legada.
    if not public.profile_requirement_enforced(device,clock_timestamp()) then return next_version; end if;
    perform public.unpublish_profile_device(device);
    -- Incrementa a geração para descartar diagnósticos atrasados, sem apagar seus dados.
    update public.console_connection_configs set version=version+1
        where console_id in(select id from public.consoles where physical_device_id=device);
    update public.console_connection_tests set profile_invalidated_at=clock_timestamp()
        where profile_invalidated_at is null and console_id in
        (select id from public.consoles where physical_device_id=device);
    -- Reconhecimento, imagens, roteiros e pareamento ficam preservados na versão de origem.
    -- Os consumidores exigem a versão atual somente enquanto a exigência estiver ligada.
    return next_version;
end $$;

-- A18: relogin no mesmo UUID não pode manter aprovação da conta anterior.
-- OAuth existente guarda base64 de oito bytes little-endian; F1 também conhece decimal.
create function public.profile_sony_account(value text) returns text
language plpgsql immutable as $$
declare raw bytea; number numeric:=0; i integer;
begin
    if value is null or value='' then return null; end if;
    if value ~ '^[0-9]{1,20}$' then
        number:=value::numeric;
    else
        raw:=decode(value,'base64');
        if octet_length(raw)<>8 or encode(raw,'base64')<>value then return null; end if;
        for i in 0..7 loop number:=number+get_byte(raw,i)*power(256::numeric,i); end loop;
    end if;
    if number<=0 or number>=18446744073709551616::numeric then return null; end if;
    return trunc(number)::text;
exception when invalid_parameter_value or invalid_text_representation then return null;
end $$;

create function public.profile_psn_identity_changed() returns trigger
language plpgsql set search_path=public as $$
declare device uuid;
begin
    if TG_OP='UPDATE' then
        if NEW.account_id is not distinct from OLD.account_id and
           not (NEW.status='disabled' and OLD.status<>'disabled') then return NEW; end if;
        if public.profile_sony_account(NEW.account_id) is not null and
           public.profile_sony_account(NEW.account_id)=public.profile_sony_account(OLD.account_id) and
           not (NEW.status='disabled' and OLD.status<>'disabled') then return NEW; end if;
    end if;
    for device in select distinct physical_device_id from public.console_profiles
                  where psn_account_id=OLD.id and is_current order by physical_device_id loop
        -- A identidade real já mudou: registrar e retirar da oferta mesmo havendo ocupação.
        -- Renovação da mesma conta retorna acima, antes de qualquer trava/invalidação.
        perform public.invalidate_profile_device(device);
        insert into public.audit_logs(source,action,table_name,record_id,details)
            values('app','profile.account_revoked','physical_console_devices',device::text,
                   jsonb_build_object('reason_code','psn_identity_changed'));
    end loop;
    if TG_OP='DELETE' then return OLD; end if;
    return NEW;
end $$;
create trigger psn_profile_identity before update of account_id,status or delete on public.psn_accounts
    for each row execute function public.profile_psn_identity_changed();

-- Trocar o transporte para outra conta também revoga o perfil aprovado.
create function public.profile_transport_account_changed() returns trigger
language plpgsql set search_path=public as $$
declare device uuid;
begin
    if NEW.psn_account_id is not distinct from OLD.psn_account_id then return NEW; end if;
    select physical_device_id into device from public.consoles where id=NEW.console_id;
    if exists(select 1 from public.console_profiles where physical_device_id=device and is_current) then
        perform public.lock_profile_device(device,clock_timestamp());
        perform public.invalidate_profile_device(device);
    end if;
    return NEW;
end $$;
create trigger config_profile_account after update of psn_account_id on public.console_connection_configs
    for each row execute function public.profile_transport_account_changed();

-- Reconciliação de hardware com identidade cadastrada requer fluxo próprio (não implementado).
create function public.guard_profile_reassociation() returns trigger
language plpgsql set search_path=public as $$
begin
    if NEW.physical_device_id is distinct from OLD.physical_device_id and exists(
        select 1 from public.physical_console_devices where id in(OLD.physical_device_id,NEW.physical_device_id)
        and profile_requirement_enabled) then
        raise exception 'profile_reassociation_requires_review' using errcode='23514';
    end if;
    return NEW;
end $$;
create trigger console_profile_reassociation before update of physical_device_id on public.consoles
    for each row execute function public.guard_profile_reassociation();

-- Versão na gravação impede reutilizar reconhecimento anterior (inclusive aprovação atrasada).
create function public.stamp_script_profile() returns trigger
language plpgsql set search_path=public as $$
declare current_version bigint;
begin
    select d.profile_version into current_version from public.consoles c
        join public.physical_console_devices d on d.id=c.physical_device_id
        where c.id=NEW.console_id and public.profile_requirement_enforced(d.id,clock_timestamp());
    if current_version is null or current_version=0 then return NEW; end if;
    if TG_OP='UPDATE' and NEW.title_id is not null and
       (NEW.detection_approved_at is distinct from OLD.detection_approved_at) and
       OLD.profile_version is distinct from current_version and NEW.profile_version is distinct from current_version then
        raise exception 'stale_profile_material' using errcode='23514';
    end if;
    if TG_OP='INSERT' then NEW.profile_version:=current_version; end if;
    return NEW;
end $$;
create trigger script_profile_version before insert or update on public.game_launch_scripts
    for each row execute function public.stamp_script_profile();

-- Validações ficam preservadas, mas cada canal exige reteste da versão vigente.
create function public.stamp_connection_profile() returns trigger
language plpgsql set search_path=public as $$
declare version bigint; field text; all_current boolean:=true;
begin
    select d.profile_version into version from public.consoles c join public.physical_console_devices d
        on d.id=c.physical_device_id where c.id=NEW.console_id and public.profile_requirement_enforced(d.id,clock_timestamp());
    if version is null then return NEW; end if;
    if TG_TABLE_NAME='remote_play_pairings' then NEW.profile_version:=version; return NEW; end if;
    foreach field in array array['video_validated_at','audio_validated_at','control_validated_at','heartbeat_validated_at'] loop
        if TG_OP='INSERT' or (to_jsonb(NEW)->field is distinct from to_jsonb(OLD)->field) then
            if to_jsonb(NEW)->>field is not null then
                NEW.profile_validation_versions:=jsonb_set(NEW.profile_validation_versions,array[field],to_jsonb(version));
            else
                NEW.profile_validation_versions:=NEW.profile_validation_versions-field;
            end if;
        end if;
        if (NEW.profile_validation_versions->>field)::bigint is distinct from version then all_current:=false; end if;
    end loop;
    if all_current then NEW.profile_version:=version; end if;
    return NEW;
end $$;
create trigger config_profile_validation before insert or update on public.console_connection_configs
    for each row execute function public.stamp_connection_profile();
create trigger pairing_profile_version before insert or update of paired_at on public.remote_play_pairings
    for each row execute function public.stamp_connection_profile();

-- F2 não oferece API de prova física. Não há promoção administrativa para habilitado.
create function public.guard_profile_publication() returns trigger
language plpgsql set search_path=public as $$
declare device public.physical_console_devices;
begin
    if not NEW.is_published then return NEW; end if;
    select * into device from public.physical_console_devices where id=NEW.physical_device_id;
    if public.profile_requirement_enforced(device.id,clock_timestamp()) and
       (not exists(select 1 from public.console_profiles p where p.physical_device_id=device.id
                  and p.version=device.profile_version and p.is_current and p.state='habilitado') or
        not exists(select 1 from public.console_connection_configs cfg where cfg.console_id=NEW.id
                   and cfg.profile_version=device.profile_version)) then
        raise exception 'profile_not_enabled' using errcode='23514';
    end if;
    return NEW;
end $$;
create trigger console_profile_publication before insert or update of is_published on public.consoles
    for each row execute function public.guard_profile_publication();

-- Executa depois de reservations_physical_guard, sob a mesma trava do hardware.
-- Fecha também a corrida entre uma busca de oferta antiga e a troca do perfil.
create function public.guard_profile_booking() returns trigger
language plpgsql set search_path=public as $$
declare device public.physical_console_devices;
begin
    if NEW.status not in ('pending_payment','confirmed','active') then return NEW; end if;
    if TG_OP='UPDATE' then
        if OLD.console_id=NEW.console_id and OLD.status in ('pending_payment','confirmed','active')
           and NEW.starts_at>=OLD.starts_at and NEW.blocked_until<=OLD.blocked_until then return NEW; end if;
    end if;
    select d.* into device from public.physical_console_devices d join public.consoles c
        on c.physical_device_id=d.id where c.id=NEW.console_id;
    -- Nova obrigação deve caber inteira (incluindo margem) antes do prazo inicial.
    -- Compromissos anteriores à ativação seguem a resolução explícita no vencimento.
    if device.profile_requirement_enabled and
       (public.profile_requirement_enforced(device.id,clock_timestamp()) or NEW.blocked_until>device.profile_deadline) and
       (not exists(select 1 from public.console_profiles p where p.physical_device_id=device.id
                  and p.version=device.profile_version and p.is_current and p.state='habilitado') or
        not exists(select 1 from public.console_connection_configs cfg where cfg.console_id=NEW.console_id
                   and cfg.profile_version=device.profile_version)) then
        raise exception 'profile_not_enabled' using errcode='23514';
    end if;
    return NEW;
end $$;
create trigger reservations_profile_guard before insert or update on public.reservations
    for each row execute function public.guard_profile_booking();

revoke all on function public.lock_profile_device(uuid,timestamptz),
    public.invalidate_profile_device(uuid), public.profile_psn_identity_changed(),
    public.stamp_script_profile(), public.guard_profile_publication(),
    public.profile_transport_account_changed(), public.guard_profile_reassociation(),public.guard_profile_booking(),
    public.profile_sony_account(text), public.stamp_connection_profile(),
    public.profile_requirement_enforced(uuid,timestamptz), public.record_profile_first_enabled(),
    public.record_console_publication_revision(),public.unpublish_profile_device(uuid) from public;
