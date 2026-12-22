-- Card 499: parcerias com streamers (cupom por streamer, comissão e repasse manual por Pix).
set local lock_timeout = '3s';

create table public.streamers (
  id uuid primary key default gen_random_uuid(),
  name text not null check (length(btrim(name)) between 2 and 60),
  platforms text[] not null check (cardinality(platforms) >= 1
    and platforms <@ array['twitch','youtube','kick','instagram','tiktok','facebook','other']::text[]),
  commission_bps integer not null check (commission_bps between 0 and 10000),
  pix_key_type text check (pix_key_type in ('cpf','cnpj','email','phone','evp')),
  destination_enc text,
  destination_masked text,
  contact text not null default '' check (length(contact) <= 120),
  channel_url text not null default '' check (length(channel_url) <= 200),
  notes text not null default '' check (length(notes) <= 500),
  started_on date,
  status text not null default 'active' check (status in ('active','paused','archived')),
  created_by uuid references public.users(id),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  check ((destination_enc is null) = (pix_key_type is null))
);
create unique index streamers_name_uidx on public.streamers (lower(btrim(name)));

-- Um cupom ativo por streamer. Coluna nula = cupom comum.
alter table public.coupons add column streamer_id uuid references public.streamers(id) on delete restrict;
create unique index coupons_streamer_active_uidx on public.coupons(streamer_id) where active and streamer_id is not null;
create index coupons_streamer_idx on public.coupons(streamer_id) where streamer_id is not null;

-- Percentual congelado no momento da compra: editar o cadastro não muda vendas já feitas.
alter table public.coupon_redemptions
  add column streamer_id uuid references public.streamers(id) on delete restrict,
  add column streamer_share_bps integer check (streamer_share_bps between 0 and 10000);
alter table public.coupon_redemptions add constraint coupon_redemptions_streamer_ck
  check ((streamer_id is null) = (streamer_share_bps is null));
create index coupon_redemptions_streamer_idx on public.coupon_redemptions(streamer_id, created_at desc)
  where streamer_id is not null;

create table public.streamer_payouts (
  id uuid primary key default gen_random_uuid(),
  streamer_id uuid not null references public.streamers(id) on delete restrict,
  amount_cents integer not null check (amount_cents > 0),
  destination_masked text not null,
  paid_on date not null,
  proof_url text check (length(proof_url) <= 500),
  notes text not null default '' check (length(notes) <= 500),
  paid_by uuid not null references public.users(id),
  idempotency_key text not null check (length(btrim(idempotency_key)) between 8 and 128),
  created_at timestamptz not null default now(),
  unique (streamer_id, idempotency_key)
);
create index streamer_payouts_streamer_idx on public.streamer_payouts(streamer_id, created_at desc);

create table public.streamer_commissions (
  id uuid primary key default gen_random_uuid(),
  streamer_id uuid not null references public.streamers(id) on delete restrict,
  reservation_id uuid not null unique references public.reservations(id) on delete restrict,
  session_id uuid not null unique references public.game_sessions(id) on delete restrict,
  base_cents integer not null check (base_cents >= 0),
  share_bps integer not null check (share_bps between 0 and 10000),
  amount_cents integer not null check (amount_cents between 0 and base_cents),
  status text not null check (status in ('held','eligible','cancelled','paid','rejected')),
  hold_reason text,
  released_causes text[] not null default '{}'::text[],
  version integer not null default 1 check (version >= 1),
  payout_id uuid references public.streamer_payouts(id) on delete restrict,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  check ((status = 'paid') = (payout_id is not null))
);
create index streamer_commissions_streamer_idx on public.streamer_commissions(streamer_id, status);
create index streamer_commissions_held_idx on public.streamer_commissions(updated_at desc) where status = 'held';

create table public.streamer_commission_decisions (
  id uuid primary key default gen_random_uuid(),
  commission_id uuid not null references public.streamer_commissions(id) on delete restrict,
  action text not null check (action in ('release','reject')),
  reason text not null check (length(btrim(reason)) > 0 and length(reason) <= 500),
  actor_user_id uuid not null references public.users(id) on delete restrict,
  idempotency_key text not null check (length(btrim(idempotency_key)) between 8 and 128),
  expected_version integer not null check (expected_version >= 1),
  decided_cause text not null,
  amount_cents integer not null check (amount_cents >= 0),
  status_after text not null,
  created_at timestamptz not null default now(),
  unique (commission_id, idempotency_key)
);

create or replace function public.streamer_commission_decisions_immutable() returns trigger
language plpgsql as $$
begin
  raise exception 'streamer_commission_decisions é somente-inserção' using errcode = '23514';
end $$;
create trigger streamer_commission_decisions_immutable
  before update or delete on public.streamer_commission_decisions
  for each row execute function public.streamer_commission_decisions_immutable();

-- Auditoria, updated_at, RLS e nenhum acesso direto do navegador.
do $$
declare t text; r text;
begin
  foreach t in array array['streamers','streamer_payouts','streamer_commissions','streamer_commission_decisions'] loop
    execute format('create trigger %I after insert or update or delete on public.%I
                    for each row execute function public.audit_row_change()', t || '_audit', t);
    execute format('alter table public.%I enable row level security', t);
    execute format('revoke all on table public.%I from public', t);
    foreach r in array array['anon','authenticated'] loop
      if exists (select 1 from pg_roles where rolname=r) then
        execute format('revoke all on table public.%I from %I', t, r);
      end if;
    end loop;
  end loop;
  foreach t in array array['streamers','streamer_commissions'] loop
    execute format('create trigger %I before update on public.%I
                    for each row execute function public.set_updated_at()', t || '_updated_at', t);
  end loop;
end $$;

-- Retenção de auditoria: dados financeiros de streamer ficam 90 dias, como os de repasse.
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

do $$ begin
  if to_regclass('public.audit_logs_retention_idx') is not null then
    reindex index public.audit_logs_retention_idx;
  end if;
end $$;
