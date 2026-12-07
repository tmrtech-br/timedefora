-- MEL-0105. Aditiva; aplicar somente em publicação autorizada.
-- 092 já está ocupada pelo MEL-0058 na referência origin/main inspecionada.
alter table public.data_subject_requests drop constraint data_subject_requests_status_check;
alter table public.data_subject_requests add constraint data_subject_requests_status_check
    check(status in ('open','in_progress','completed','rejected','excluido'));
alter table public.data_subject_requests add constraint deletion_completed_status_ck
    check(status<>'excluido' or request_type='deletion');
alter table public.data_subject_requests
    add column origin text not null default 'legacy' check(origin in ('legacy','profile','data_requests')),
    add column requested_by uuid references public.users(id),
    add column completed_at timestamptz,
    add column execution_state text not null default 'idle'
        check(execution_state in ('idle','blocked','cleanup_pending','done'));
alter table public.data_subject_requests
    add constraint deletion_execution_type_ck check(execution_state='idle' or request_type='deletion'),
    add constraint deletion_execution_done_ck check((status='excluido')=(execution_state='done')),
    add constraint deletion_execution_pending_ck check(execution_state<>'cleanup_pending' or status='in_progress');
-- Duplicados legados continuam como prova; um único protocolo fica em andamento.
with ranked as (
    select id,row_number() over(partition by user_id order by created_at,id) n
    from public.data_subject_requests where request_type='deletion' and status in ('open','in_progress')
) update public.data_subject_requests set status='rejected',resolution='Protocolo duplicado consolidado.'
    where id in(select id from ranked where n>1);
create unique index deletion_request_open_uq on public.data_subject_requests(user_id)
    where request_type='deletion' and status in ('open','in_progress');

create table public.deletion_idempotency (
    user_id uuid not null references public.users(id),
    key uuid not null,
    request_id uuid not null references public.data_subject_requests(id),
    primary key(user_id,key)
);
create table public.deleted_email_key_versions (
    key_version text primary key,
    key_check text not null check(key_check ~ '^[0-9a-f]{64}$')
);
create table public.deleted_email_blocks (
    key_version text not null references public.deleted_email_key_versions(key_version),
    email_hmac text not null check(email_hmac ~ '^[0-9a-f]{64}$'),
    created_at timestamptz not null default clock_timestamp(),
    primary key(key_version,email_hmac)
);
-- Sem FK ao titular, sem cópia do e-mail original e sem auditoria genérica do digest.
create table public.account_deletion_outbox (
    id uuid primary key default gen_random_uuid(),
    request_id uuid not null references public.data_subject_requests(id),
    kind text not null check(kind in ('avatar','attachment','finalize')),
    resource text,
    done_at timestamptz,
    attempts integer not null default 0,
    retry_at timestamptz not null default clock_timestamp(),
    unique(request_id,kind,resource),
    check(done_at is not null or resource is not null)
);
create index account_deletion_retry_idx on public.account_deletion_outbox(retry_at) where done_at is null;
do $$ declare t text; r text; begin
    foreach t in array array['deletion_idempotency','deleted_email_key_versions','deleted_email_blocks','account_deletion_outbox'] loop
        execute format('alter table public.%I enable row level security',t);
        execute format('revoke all on public.%I from public',t);
        foreach r in array array['anon','authenticated'] loop
            if exists(select 1 from pg_roles where rolname=r) then
                execute format('revoke all on public.%I from %I',t,r);
            end if;
        end loop;
    end loop;
end $$;

-- Barreira de ciclo de vida compartilhada. tx() entra ANTES de locks de
-- console/reserva/sessão. Exclusão: 1052026 exclusivo -> 8162026 -> titular -> recursos.
-- FOR EACH STATEMENT também protege INSERT SELECT e atualizações sem linha alvo.
create function public.deletion_lifecycle_lock() returns trigger language plpgsql as $$
begin perform pg_advisory_xact_lock_shared(1052026); return null; end $$;
do $$ declare t text; begin
    foreach t in array array['users','role_assignments','reservations','reservation_holds','payments',
        'refunds','owner_settlements','owner_payouts','consoles','game_sessions','console_preparations',
        'operational_leases','psn_accounts','psapp_links','console_profiles','auth_sessions',
        'linked_accounts','mfa_factors','support_attachments','notification_deliveries'] loop
        execute format('create trigger deletion_lifecycle_lock before insert or update or delete on public.%I
            for each statement execute function public.deletion_lifecycle_lock()',t);
    end loop;
end $$;

create function public.deletion_user_guard() returns trigger language plpgsql as $$
begin
    if TG_OP='UPDATE' and (OLD.status='deleted' or OLD.deleted_at is not null) and
       (NEW.deleted_at is null or NEW.status not in ('deleted','suspended') or NEW.password_hash is not null) then
        raise exception 'Conta excluída não pode ser reativada' using errcode='23514';
    end if;
    return NEW;
end $$;
create trigger deletion_user_guard before update on public.users
    for each row execute function public.deletion_user_guard();

create function public.deletion_access_guard() returns trigger language plpgsql as $$
declare uid uuid; owner_id uuid; live boolean:=false;
begin
    case TG_TABLE_NAME
      when 'reservations' then
        uid:=NEW.user_id; owner_id:=NEW.owner_user_id;
        live:=NEW.status in ('pending_payment','confirmed','active','needs_resolution');
      when 'game_sessions' then uid:=NEW.user_id; live:=NEW.status in ('ready','active');
      when 'auth_sessions' then uid:=NEW.user_id; live:=NEW.revoked_at is null;
      when 'linked_accounts' then uid:=NEW.user_id; live:=NEW.unlinked_at is null;
      when 'role_assignments' then uid:=NEW.user_id; live:=NEW.revoked_at is null;
      when 'consoles' then uid:=NEW.owner_user_id; live:=NEW.is_published;
      when 'payments' then uid:=NEW.user_id; live:=NEW.status in ('created','pending');
      when 'owner_settlements' then uid:=NEW.owner_user_id; live:=NEW.status in ('held','eligible');
      when 'owner_payouts' then uid:=NEW.owner_user_id; live:=NEW.status<>'paid';
    end case;
    if live and exists(select 1 from public.users where id in(uid,owner_id)
                       and (deleted_at is not null or status='deleted')) then
        raise exception 'Conta excluída não pode obter novo acesso ou obrigação' using errcode='23514';
    end if;
    return NEW;
end $$;
do $$ declare t text; begin
    foreach t in array array['reservations','game_sessions','auth_sessions','linked_accounts',
        'role_assignments','consoles','payments','owner_settlements','owner_payouts'] loop
        execute format('create trigger deletion_access_guard before insert or update on public.%I
            for each row execute function public.deletion_access_guard()',t);
    end loop;
end $$;

-- Minimiza NOVOS snapshots sem tocar uma única evidência legada/imutável.
create or replace function public.audit_row_change() returns trigger
language plpgsql security definer set search_path = public as $$
declare
  v_old jsonb; v_new jsonb; v_changed text[]; k text;
  v_redact text[] := array['password_hash','code_hash','token_hash','state_hash','code_verifier',
    'totp_secret_enc','secret_reference','credential_hash','secret_enc','outbound_token_enc',
    'credentials_enc','api_key_enc','destination_enc','expected_account_enc',
    'full_name','username','email','target_email','provider_email','provider_subject',
    'display_name','public_url','avatar_url','input_bindings','to_address','payload',
    'body','body_text','body_html','technical_context','storage_key'];
begin
  if tg_op in ('UPDATE','DELETE') then v_old := to_jsonb(old); end if;
  if tg_op in ('INSERT','UPDATE') then v_new := to_jsonb(new); end if;
  if tg_op='UPDATE' then
    select array_agg(n.key order by n.key) into v_changed from jsonb_each(v_new) n
      where n.value is distinct from v_old -> n.key and n.key<>'updated_at';
    if v_changed is null then return new; end if;
  end if;
  foreach k in array v_redact loop
    if v_old ? k and v_old ->> k is not null then v_old:=jsonb_set(v_old,array[k],'"[REDACTED]"'); end if;
    if v_new ? k and v_new ->> k is not null then v_new:=jsonb_set(v_new,array[k],'"[REDACTED]"'); end if;
  end loop;
  insert into public.audit_logs(source,action,table_name,record_id,actor_user_id,actor_ip,
    request_id,old_data,new_data,changed_fields)
  values ('db_trigger',tg_op,tg_table_name,coalesce(v_new ->> 'id',v_old ->> 'id'),
    nullif(current_setting('app.actor_id',true),'')::uuid,
    nullif(current_setting('app.actor_ip',true),''),nullif(current_setting('app.request_id',true),''),
    v_old,v_new,v_changed);
  return coalesce(new,old);
end $$;
