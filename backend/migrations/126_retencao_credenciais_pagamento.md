# Card 481 — retenção da troca de credenciais de pagamento

`audit_retention_days` passa a devolver 90 para `table_name = 'payment_provider_config'`
(antes: 3, regra geral). As demais classes não mudam. O evento
`payment.credentials_updated` já durava 90 dias. Tokens e segredo do webhook
continuam `[REDACTED]` (gatilho da 121, não alterado).

Linhas antigas dessa tabela que ainda não foram apagadas também passam a valer 90 dias.
A migration não apaga dados, não liga a rotina de retenção e não cria o índice.

## Aplicação

Depende de autorização do owner; o PR só cria o arquivo. Se
`audit_logs_retention_idx` existir, a migration o reconstrói (`REINDEX`, dentro da
transação): novas linhas de auditoria esperam até terminar. Aplique sem sessão
ativa. `lock_timeout` de 3 s: se a trava não vier, a migration falha inteira e
pode ser repetida. O usuário da migration precisa ser dono do índice e da função.

## Rollback

Execute o bloco abaixo em **uma transação** (`psql -1`), com autorização do owner.
Volta a função da 110 e reconstrói o índice. Atenção: com a rotina ligada, linhas
dessa tabela com mais de 3 dias serão apagadas no ciclo seguinte; exporte antes ou
desligue com `update public.audit_retention_config set enabled=false`. O registro
em `schema_migrations` permanece (o executor não reaplica a 126); para aplicar de
novo, crie uma migration nova.

```sql
set local lock_timeout = '3s';
create or replace function public.audit_retention_days(p_table text, p_action text, p_changed text[])
returns integer language sql immutable set search_path = pg_catalog as $$
  -- 0 é estado funcional: a rotina não seleciona esses registros para exclusão.
  select case
    when p_action = any (array['agent.prepare.discarded','agent.prepare.failed','agent.prepare.ready','agent.prepare.requested',
        'agent.stop.failed','agent.stop.finished','agent.stop.requested','game.title_catalog_sync',
        'psn.ps5_queried','spectator.preference']) then 0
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
do $$ begin
  if to_regclass('public.audit_logs_retention_idx') is not null then
    reindex index public.audit_logs_retention_idx;
  end if;
end $$;
```
