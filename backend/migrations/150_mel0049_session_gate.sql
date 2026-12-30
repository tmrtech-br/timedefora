-- MEL-0049 P2: estado durável; nenhum console é inscrito ou liberado por esta migração.
set local lock_timeout = '3s';

create table if not exists public.multiplayer_session_gates (
    console_id uuid primary key references public.consoles(id),
    physical_device_id uuid not null unique references public.physical_console_devices(id),
    state text not null check (state in ('ready', 'opening', 'active', 'guest_active', 'waiting', 'retry_wait', 'blocked')),
    generation bigint not null default 0 check (generation >= 0),
    -- Snapshots como no ledger operacional: a limpeza não depende de FKs de posse.
    lease_generation bigint,
    agent_id uuid,
    agent_boot_id uuid,
    attempts smallint not null default 0 check (attempts between 0 and 2),
    interval_seconds integer not null default 10 check (interval_seconds between 1 and 600),
    retry_seconds integer not null default 30 check (retry_seconds between 1 and 3600 and retry_seconds > interval_seconds),
    closed_at timestamptz,
    opened_at timestamptz,
    retry_after timestamptz,
    updated_at timestamptz not null default clock_timestamp(),
    check (state <> 'retry_wait' or (retry_after is not null and attempts = 1)),
    check (state <> 'waiting' or closed_at is not null)
);

alter table public.multiplayer_session_gates enable row level security;
revoke all on public.multiplayer_session_gates from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on public.multiplayer_session_gates from anon;
  end if;
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    revoke all on public.multiplayer_session_gates from authenticated;
  end if;
end $$;

-- A troca de identidade física não pode contornar uma trava existente.
create or replace function public.multiplayer_gate_guard_device_change()
returns trigger language plpgsql set search_path = pg_catalog, public as $$
begin
  if new.physical_device_id is not distinct from old.physical_device_id then
    return new;
  end if;
  perform pg_advisory_xact_lock(680205);
  if exists (
    select 1 from public.multiplayer_session_gates
    where physical_device_id in (old.physical_device_id, new.physical_device_id)
  ) then
    raise exception 'alteração de aparelho com trava multiplayer requer procedimento administrativo';
  end if;
  return new;
end $$;
drop trigger if exists multiplayer_gate_guard_device_change on public.consoles;
create trigger multiplayer_gate_guard_device_change before update of physical_device_id on public.consoles
for each row execute function public.multiplayer_gate_guard_device_change();

-- Classificação explícita para os eventos novos; mantém as demais classes da migração 134.
create or replace function public.audit_retention_days(p_table text, p_action text, p_changed text[])
returns integer language sql immutable set search_path = pg_catalog as $$
  -- 0 é estado funcional: a rotina não seleciona esses registros para exclusão.
  select case
    when p_action = any (array['agent.prepare.discarded','agent.prepare.failed','agent.prepare.ready','agent.prepare.requested',
        'agent.stop.failed','agent.stop.finished','agent.stop.requested','game.title_catalog_sync',
        'psn.ps5_queried','spectator.preference']) then 0
    when p_table = any (array['payments','payment_events','webhook_events','refunds',
      'owner_settlements','owner_payouts','owner_payout_destinations','payment_simulations',
      'coupon_redemptions','payment_provider_config',
      'streamers','streamer_commissions','streamer_commission_decisions','streamer_payouts'])
      or p_action like 'payment.%' or p_action like 'payment_lab.%'
      or p_action like 'refund.%' or p_action like 'webhook.%'
      or p_action like 'owner.payout_%' or p_action like 'owner.settlement_%'
      or p_action like 'lgpd.%' or p_action like 'streamer.%'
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
        'console.multiplayer_gate_enrolled','console.multiplayer_gate_released',
        'console.multiplayer_gate_recovery_requested','console.multiplayer_gate_recovery_result',
        'console.multiplayer_gate_agent_restart','console.multiplayer_gate_signal',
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
        'owner.multiplayer_changed','owner.multiplayer_game_requested',
        'reservation.multiplayer_late_payment','reservation.multiplayer_resolution',
        'user.booking_blocked','user.booking_unblocked','user.deleted','user.permissions_changed',
        'user.reactivated','user.suspended','user.viewed_by_admin']) then 7
    else 3 end
$$;
