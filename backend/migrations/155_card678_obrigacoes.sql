-- Card 678: obrigações e vínculos explícitos, sem atribuir identidade ao legado.
set local lock_timeout='3s';

create table public.refund_obligations (
  id uuid primary key default gen_random_uuid(),
  payment_id uuid not null references public.payments(id) on delete restrict,
  reservation_id uuid not null references public.reservations(id) on delete restrict,
  incident_id uuid references public.service_incidents(id) on delete restrict,
  amount_due_cents integer not null check (amount_due_cents > 0),
  created_at timestamptz not null default now(),
  unique (id, payment_id)
);
create unique index refund_obligations_incident_unique on public.refund_obligations(incident_id)
  where incident_id is not null;

create function public.refund_obligation_immutable() returns trigger
language plpgsql set search_path=pg_catalog,public as $$
begin
  raise exception 'refund obligation is immutable';
end $$;
create trigger refund_obligation_immutable before update or delete on public.refund_obligations
  for each row execute function public.refund_obligation_immutable();

alter table public.refunds add column obligation_id uuid references public.refund_obligations(id) on delete restrict;
alter table public.refunds add column legacy_uncertain boolean not null default true;
create index refunds_obligation_idx on public.refunds(obligation_id) where obligation_id is not null;

create table public.refund_obligation_resolutions (
  id uuid primary key default gen_random_uuid(),
  obligation_id uuid not null references public.refund_obligations(id) on delete restrict,
  payment_id uuid not null references public.payments(id) on delete restrict,
  resolved_by uuid not null references public.users(id) on delete restrict,
  reason text not null check (length(btrim(reason)) >= 5),
  provider_evidence text not null check (length(btrim(provider_evidence)) >= 3),
  provider_evidence_at timestamptz not null,
  provider_amount_cents integer not null check (provider_amount_cents > 0),
  created_at timestamptz not null default now(),
  unique (obligation_id),
  unique (payment_id, provider_evidence),
  foreign key (obligation_id, payment_id) references public.refund_obligations(id, payment_id) on delete restrict
);
create unique index refund_resolution_evidence_unique on public.refund_obligation_resolutions(lower(provider_evidence));
create trigger refund_obligation_resolution_immutable before update or delete on public.refund_obligation_resolutions
  for each row execute function public.refund_obligation_immutable();

create table public.refund_external_uncertainties (
  payment_id uuid primary key references public.payments(id) on delete restrict,
  kind text not null default 'estorno_divergente' check (kind in ('estorno_divergente','contestacao_incerta','mp_mediacao')),
  revision integer not null default 1 check (revision > 0),
  detected_at timestamptz not null default now(),
  cleared_at timestamptz,
  check (cleared_at is null or cleared_at >= detected_at)
);

-- Uma tentativa em trânsito por obrigação; várias parciais concluídas são permitidas.
create unique index refunds_obligation_pending_unique on public.refunds(obligation_id)
  where obligation_id is not null and status in ('requested','processing');
-- Uma confirmação do provedor não pode cobrir duas obrigações do mesmo pagamento.
create unique index refunds_obligation_provider_unique on public.refunds(payment_id, provider_refund_id)
  where obligation_id is not null and provider_refund_id is not null and status='completed';

create function public.refund_validate_obligation() returns trigger
language plpgsql set search_path=pg_catalog,public as $$
declare obligation public.refund_obligations%rowtype;
begin
  if tg_op='UPDATE' and old.obligation_id is not null and
      new.obligation_id is distinct from old.obligation_id then
    raise exception 'refund obligation link is immutable';
  end if;
  if new.obligation_id is null then return new; end if;
  select * into obligation from public.refund_obligations where id=new.obligation_id;
  if not found or obligation.payment_id is distinct from new.payment_id or
      (new.incident_id is not null and obligation.incident_id is distinct from new.incident_id) then
    raise exception 'refund obligation link is invalid';
  end if;
  return new;
end $$;
create trigger refund_validate_obligation before insert or update on public.refunds
  for each row execute function public.refund_validate_obligation();

do $$
declare t text; r text;
begin
  foreach t in array array['refund_obligations','refund_obligation_resolutions','refund_external_uncertainties'] loop
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on table public.%I from public', t);
    foreach r in array array['anon','authenticated'] loop
      if exists(select 1 from pg_roles where rolname=r) then
        execute format('revoke all on table public.%I from %I', t, r);
      end if;
    end loop;
  end loop;
end $$;

-- Preserva a política existente e classifica a recusa de entrada por sete dias.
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
        'reservation.needs_resolution','reservation.rescheduled','reservation.replacement_entry_blocked',
        'session.admin_terminated','settings.changed',
        'owner.multiplayer_changed','owner.multiplayer_game_requested',
        'reservation.multiplayer_late_payment','reservation.multiplayer_resolution',
        'user.booking_blocked','user.booking_unblocked','user.deleted','user.permissions_changed',
        'user.reactivated','user.suspended','user.viewed_by_admin']) then 7
    else 3 end
$$;

do $$ begin
  if to_regclass('public.audit_logs_retention_idx') is not null then
    reindex index public.audit_logs_retention_idx;
  end if;
end $$;
