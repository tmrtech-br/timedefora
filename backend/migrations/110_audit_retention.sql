-- Card 421: preserva a versão 093 e ignora apenas observações puras.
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
    if tg_table_name = 'game_sessions' and v_changed <@ array['console_observed_at','agent_video_observed_at']::text[] then return new; end if;
    if tg_table_name = 'console_agents' and v_changed <@ array['last_heartbeat_at']::text[] then return new; end if;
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

-- A tabela de autorização é privada: um token por linha e transação só existe
-- durante a execução da rotina SECURITY DEFINER. Não use GUC controlável pelo cliente.
create table if not exists public.audit_retention_config (
  singleton boolean primary key default true check (singleton),
  enabled boolean not null default false
);
insert into public.audit_retention_config(singleton, enabled) values (true, false)
  on conflict (singleton) do nothing;
create table if not exists public.audit_retention_authorized (
  backend integer not null, xid bigint not null, audit_id bigint not null,
  primary key (backend, xid, audit_id)
);
alter table public.audit_retention_config enable row level security;
alter table public.audit_retention_authorized enable row level security;
revoke all on public.audit_retention_config, public.audit_retention_authorized from public;

create or replace function public.audit_logs_immutable() returns trigger
language plpgsql security definer set search_path = pg_catalog, public as $$
begin
  if tg_op = 'DELETE' and exists (
    select 1 from public.audit_retention_authorized
     where backend = pg_backend_pid() and xid = txid_current() and audit_id = old.id
  ) then return old; end if;
  raise exception 'audit_logs é somente-inserção';
end $$;
revoke execute on function public.audit_logs_immutable() from public;

-- Classificação conservadora para ações explícitas de administração. O prefixo
-- financeiro prevalece sobre as demais regras quando um evento pertence a ambas.
create or replace function public.audit_retention_days(p_table text, p_action text, p_changed text[])
returns integer language sql immutable set search_path = pg_catalog as $$
  -- 0 é estado funcional: a rotina não seleciona esses registros para exclusão.
  select case
    when p_action = any (array['agent.prepare.discarded','agent.prepare.failed','agent.prepare.ready','agent.prepare.requested',
        'agent.stop.failed','agent.stop.finished','agent.stop.requested','game.title_catalog_sync',
        'psn.inventory.unavailable','psn.ps5_queried','spectator.preference']) then 0
    when p_table = any (array['payments','payment_events','webhook_events','refunds',
      'owner_settlements','owner_payouts','owner_payout_destinations','payment_simulations',
      'coupon_redemptions'])
      or p_action like 'payment.%' or p_action like 'payment_lab.%'
      or p_action like 'refund.%' or p_action like 'webhook.%'
      or p_action like 'owner.payout_%' or p_action like 'owner.settlement_%'
      or p_action like 'lgpd.%'
      or p_action = any (array['lgpd.deletion_accepted','lgpd.deletion_blocked','lgpd.deletion_completed','lgpd.export',
        'owner.payout_adjusted','owner.payout_cancelled','owner.payout_destination_changed','owner.payout_destinations_viewed',
        'owner.payout_paid','owner.settlement_changed','owner.settlement_paid_refund_after','payment.amount_mismatch',
        'payment.duplicate_approved','payment.profile_resolution_required','payment.reversed_active_session','payment_lab.created',
        'refund.completed','refund.payment_reversed','refund.reconciliation_required']) then 90
    when p_table = any (array['reservations','users','global_settings','consoles'])
      or (p_table = 'game_sessions' and (p_changed @> array['status']::text[]
           or p_action like 'session.%'))
      or p_action like 'admin.%' or p_action like '%.admin_%' or p_action like '%_by_admin'
      or p_action like 'ai.%' or p_action like 'profile.%'
      or p_action like 'owner.game_edit_%' or p_action like 'psn.account_%'
      or p_action = any (array['agent.cloud_orphan_removed','agent.credentials_rotated','agent.deleted','ai.chat',
        'ai.config_updated','ai.conversation_viewed','ai.history_viewed','ai.suspicious_input',
        'assignment.cancelled','assignment.changed','blackout.cancelled','capture_device.deleted',
        'channel.deleted','channel.updated','console.cloud_binding_removed','console.cloud_binding_set',
        'console.cloud_orphan_removed','console.cloud_suspension_released','console.deleted','console.detection_approved',
        'console.detection_rejected','console.diagnostics_cancelled','console.diagnostics_finished','console.diagnostics_queued',
        'console.game_title_saved','console.launch_script_deleted','console.launch_script_saved','console.published',
        'console.recognition_failed','console.recognition_released','console.released','console.secondscreen_pair',
        'console.status_changed','console.tests_cleared','control_adapter.deleted','coupon.deleted',
        'db.connections_released','feedback.hidden','feedback.unhidden','game.deleted',
        'game.license_changed','game.title_catalog_sync_requested','incident.opened','incident.resolved',
        'incident_solution.approved','incident_solution.created','incident_solution.retired','maintenance.cancelled',
        'maintenance.changed','maintenance.created','maintenance.ended','owner.agent_assigned',
        'owner.agent_auto_assigned','owner.cloud_binding_approved','owner.cloud_binding_proposed','owner.connection_proposed',
        'owner.console_approved','owner.console_availability_deleted','owner.console_availability_paused','owner.console_availability_resumed',
        'owner.console_awaiting_capacity','owner.console_deleted','owner.console_edited','owner.console_hours_changed',
        'owner.console_psn_requested','owner.console_rate_change_requested','owner.console_rate_changed','owner.console_rejected',
        'owner.console_submitted','owner.console_unpublished','owner.detection_submitted','owner.diagnostics_queued',
        'owner.game_deleted','owner.game_draft_created','owner.game_edited','owner.game_window_deleted',
        'owner.interest','owner.network_tested','owner.psn_account_deleted','owner.terms_accepted',
        'owner.terms_reaccepted','package.deleted','permission_profile.changed','permission_profile.deleted',
        'profile.account_revoked','profile.deadline_activated','profile.deadline_expired','profile.deadline_failed',
        'profile.proposed','profile.requirement_disabled','profile.session_interrupted','psn.account_changed',
        'psn.account_created','psn.account_deleted','report.exported','reservation.admin_cancel',
        'reservation.cancellation_requested','reservation.cancelled_by_admin','reservation.hold_created','reservation.late_payment_reconfirmed',
        'reservation.needs_resolution','reservation.rescheduled','session.admin_terminated','settings.changed',
        'user.booking_blocked','user.booking_unblocked','user.deleted','user.permissions_changed',
        'user.reactivated','user.suspended','user.viewed_by_admin']) then 7
    else 3 end
$$;

-- Cada chamada processa no máximo 500 linhas e exige commit ao final do lote.
create or replace function public.audit_retention_batch() returns integer
language plpgsql security definer
set search_path = pg_catalog, public
set row_security = off
set enable_seqscan = off as $$
declare v_count integer := 0; v_total integer := 0; v_days integer;
begin
  if not coalesce((select enabled from public.audit_retention_config where singleton), false) then
    return 0;
  end if;
  -- A criação CONCURRENTLY ocorre fora da migration transacional. Sem o índice
  -- exato, falha fechado: não varrer repetidamente as classes ainda retidas.
  if not exists (
    select 1 from pg_index i
    where i.indexrelid = to_regclass('public.audit_logs_retention_idx')
      and i.indrelid = 'public.audit_logs'::regclass and i.indisvalid and i.indisready
      and i.indnkeyatts = 3 and i.indpred is null
      and pg_get_indexdef(i.indexrelid, 1, true) = 'audit_retention_days(table_name, action, changed_fields)'
      and pg_get_indexdef(i.indexrelid, 2, true) = 'occurred_at'
      and pg_get_indexdef(i.indexrelid, 3, true) = 'id'
  ) then
    raise exception 'índice de retenção ausente, inválido ou incompatível';
  end if;
  -- A igualdade na primeira coluna do índice permite buscar diretamente os
  -- vencidos de cada classe, sem percorrer registros de outras retenções.
  foreach v_days in array array[90, 7, 3] loop
    exit when v_total >= 500;
    insert into public.audit_retention_authorized (backend, xid, audit_id)
      select pg_backend_pid(), txid_current(), a.id
        from public.audit_logs a
       where public.audit_retention_days(a.table_name, a.action, a.changed_fields) = v_days
         and a.occurred_at < statement_timestamp() - make_interval(days => v_days)
       order by a.occurred_at, a.id
       limit (500 - v_total) for update skip locked;
    get diagnostics v_count = row_count;
    v_total := v_total + v_count;
  end loop;
  delete from public.audit_logs a using public.audit_retention_authorized permit
   where permit.backend = pg_backend_pid() and permit.xid = txid_current() and permit.audit_id = a.id;
  get diagnostics v_count = row_count;
  delete from public.audit_retention_authorized where backend = pg_backend_pid() and xid = txid_current();
  return v_count;
end $$;
revoke execute on function public.audit_retention_batch() from public;

-- Em ambientes com ALTER DEFAULT PRIVILEGES, remover também grants explícitos
-- herdados dos padrões do owner (REVOKE FROM PUBLIC sozinho não os remove).
do $$
declare r record;
begin
  for r in
    select c.relname, x.grantee::regrole as role_name
    from pg_class c join pg_namespace n on n.oid=c.relnamespace
    cross join lateral aclexplode(c.relacl) x
    where n.nspname='public' and c.relname in ('audit_retention_config','audit_retention_authorized')
      and x.grantee <> 0 and x.grantee <> c.relowner
    group by c.relname,x.grantee
  loop
    execute format('revoke all on table public.%I from %s',r.relname,r.role_name);
  end loop;
  for r in
    select x.grantee::regrole as role_name from pg_proc p
    cross join lateral aclexplode(p.proacl) x
    where p.oid='public.audit_retention_batch()'::regprocedure
      and x.grantee <> 0 and x.grantee <> p.proowner
    group by x.grantee
  loop
    execute format('revoke all on function public.audit_retention_batch() from %s',r.role_name);
  end loop;
end $$;
