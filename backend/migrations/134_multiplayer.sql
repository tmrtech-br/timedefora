set local lock_timeout = '2s';

-- Essas ações são novas: não existem entradas anteriores no índice de retenção.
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
        'owner.multiplayer_changed','owner.multiplayer_game_requested',
        'reservation.multiplayer_late_payment','reservation.multiplayer_resolution',
        'user.booking_blocked','user.booking_unblocked','user.deleted','user.permissions_changed',
        'user.reactivated','user.suspended','user.viewed_by_admin']) then 7
    else 3 end
$$;
alter table public.psn_accounts add column if not exists multiplayer_guest boolean not null default false;
alter table public.consoles add column if not exists multiplayer_sale_enabled boolean not null default false;
alter table public.consoles add column if not exists multiplayer_primary_suspended boolean not null default false;
alter table public.consoles add column if not exists multiplayer_primary_needs_review boolean not null default false;
alter table public.consoles add column if not exists guest_psn_account_id uuid references public.psn_accounts(id);
alter table public.consoles add constraint consoles_multiplayer_guest_required check (not multiplayer_sale_enabled or guest_psn_account_id is not null);
create unique index consoles_multiplayer_guest_uk on public.consoles(guest_psn_account_id) where guest_psn_account_id is not null;
alter table public.reservations add column if not exists player_count smallint not null default 1 check (player_count in (1, 2));
alter table public.reservations add column if not exists multiplayer_resolution_required boolean not null default false;
alter table public.game_sessions add column if not exists guest_joined_at timestamptz;
create table public.console_game_multiplayer (
 console_id uuid not null references public.consoles(id), game_id uuid not null references public.games(id),
 requested_by uuid not null references public.users(id), requested_at timestamptz not null default now(),
 decision text check (decision in ('approved','rejected')), decided_by uuid references public.users(id),
 decided_at timestamptz, notes text not null default '', primary key(console_id,game_id),
 check ((decision is null and decided_by is null and decided_at is null) or
        (decision is not null and decided_by is not null and decided_at is not null))
);
alter table public.console_game_multiplayer enable row level security;
revoke all on public.console_game_multiplayer from public;
do $$ declare role_name text; begin
 foreach role_name in array array['anon','authenticated'] loop
  if exists(select 1 from pg_roles where rolname=role_name) then
   execute format('revoke all on public.console_game_multiplayer from %I', role_name);
  end if;
 end loop;
end $$;

-- Todas as gravações relevantes serializam as verificações da identidade Sony.
create or replace function public.mel0049_account(value text) returns numeric
language plpgsql immutable set search_path = pg_catalog, public as $$
declare b bytea; n numeric := 0; i integer;
begin
 if value is null or value='' then return null; end if;
 if value ~ '^[0-9]{1,20}$' then n := value::numeric;
 else
  b := decode(value, 'base64');
  if length(b) <> 8 or encode(b,'base64') <> value then return null; end if;
  for i in 0..7 loop n := n + get_byte(b,i)::numeric * power(256::numeric,i); end loop;
 end if;
 if n <= 0 or n >= 18446744073709551616 then return null; end if;
 return n;
exception when others then return null;
end $$;

create or replace function public.mel0049_guard_console() returns trigger language plpgsql set search_path = pg_catalog, public as $$
declare g record; cfg_row record; guest_id numeric;
begin
 if tg_op='UPDATE' and (new.guest_psn_account_id,new.multiplayer_sale_enabled,new.owner_requested_psn_account_id,
    new.owner_onboarding_agent_id,new.platform_id,new.owner_user_id) is not distinct from
   (old.guest_psn_account_id,old.multiplayer_sale_enabled,old.owner_requested_psn_account_id,
    old.owner_onboarding_agent_id,old.platform_id,old.owner_user_id) then return new; end if;
 if new.guest_psn_account_id is null and new.owner_requested_psn_account_id is null then return new; end if;
 perform pg_advisory_xact_lock(hashtext('mel0049-multiplayer'));
 if new.owner_requested_psn_account_id is not null and exists (
   select 1 from public.psn_accounts a where a.id=new.owner_requested_psn_account_id and
    (a.multiplayer_guest or exists (select 1 from public.consoles c join public.psn_accounts ga on ga.id=c.guest_psn_account_id
     where public.mel0049_account(ga.account_id)=public.mel0049_account(a.account_id)))) then
  raise exception 'Conta B não pode ser titular' using errcode='23514';
 end if;
 if new.guest_psn_account_id is null then return new; end if;
 select * into g from public.psn_accounts where id=new.guest_psn_account_id for update;
 select cfg.psn_account_id, coalesce(new.owner_onboarding_agent_id,cfg.agent_id) agent_id
   into cfg_row from public.console_connection_configs cfg where cfg.console_id=new.id;
 -- A primeira associação de B aguarda eventual alteração concorrente da identidade A.
 if tg_op='INSERT' or new.guest_psn_account_id is distinct from old.guest_psn_account_id then
  perform p.id from public.psn_accounts p where p.id in (new.owner_requested_psn_account_id,cfg_row.psn_account_id)
   order by p.id for share;
 end if;
 guest_id := public.mel0049_account(g.account_id);
 if not coalesce(g.multiplayer_guest,false) or g.status <> 'linked' or guest_id is null
   or g.credentials_enc is not null or g.owner_user_id is distinct from new.owner_user_id
   or cfg_row.agent_id is null or g.agent_id is distinct from cfg_row.agent_id
   or not exists(select 1 from public.platforms where id=new.platform_id and code='PS5') then
  raise exception 'Conta B inválida para o console' using errcode='23514';
 end if;
 if exists(select 1 from public.psapp_links l join public.psn_accounts p on p.id=l.psn_account_id where public.mel0049_account(p.account_id)=guest_id and (l.state='active' or l.cleanup_pending)) then
  raise exception 'Conta B vinculada ao aplicativo' using errcode='23514';
 end if;
 if exists(select 1 from public.consoles c join public.psn_accounts p on p.id=c.guest_psn_account_id
     where c.id<>new.id and public.mel0049_account(p.account_id)=guest_id) then
  raise exception 'Conta B vinculada a outro console' using errcode='23505';
 end if;
 if exists(select 1 from public.consoles c left join public.console_connection_configs cfg on cfg.console_id=c.id
     join public.psn_accounts p on p.id in (c.owner_requested_psn_account_id,cfg.psn_account_id)
     where public.mel0049_account(p.account_id)=guest_id) then
  raise exception 'Conta B é titular de console' using errcode='23514';
 end if;
 if exists(select 1 from public.psn_accounts p where p.id=new.owner_requested_psn_account_id
    and public.mel0049_account(p.account_id)=guest_id) then
  raise exception 'Contas A e B iguais' using errcode='23514';
 end if;
 return new;
end $$;
create trigger mel0049_console_guard before insert or update of guest_psn_account_id, multiplayer_sale_enabled, owner_requested_psn_account_id, owner_onboarding_agent_id, platform_id, owner_user_id
 on public.consoles for each row execute function public.mel0049_guard_console();

create or replace function public.mel0049_guard_primary() returns trigger language plpgsql set search_path = pg_catalog, public as $$
declare identity numeric;
begin
 if tg_op='UPDATE' and (new.psn_account_id,new.agent_id) is not distinct from (old.psn_account_id,old.agent_id) then return new; end if;
 if new.psn_account_id is null and not exists(select 1 from public.consoles where id=new.console_id and guest_psn_account_id is not null) then return new; end if;
 perform pg_advisory_xact_lock(hashtext('mel0049-multiplayer'));
 if exists(select 1 from public.consoles c join public.psn_accounts b on b.id=c.guest_psn_account_id
   where c.id=new.console_id and ((new.agent_id is not null and b.agent_id is distinct from new.agent_id) or (c.owner_onboarding_agent_id is not null and b.agent_id is distinct from c.owner_onboarding_agent_id))) then
  raise exception 'Agente da conta B não corresponde ao console' using errcode='23514';
 end if;
 if new.psn_account_id is null then return new; end if;
 select public.mel0049_account(account_id) into identity from public.psn_accounts where id=new.psn_account_id;
 if exists(select 1 from public.psn_accounts where id=new.psn_account_id and multiplayer_guest)
   or (identity is not null and exists(select 1 from public.consoles c join public.psn_accounts g on g.id=c.guest_psn_account_id
      where public.mel0049_account(g.account_id)=identity)) then
   raise exception 'Conta B não pode ser titular' using errcode='23514';
 end if;
 return new;
end $$;
create trigger mel0049_primary_guard before insert or update of psn_account_id,agent_id on public.console_connection_configs
 for each row execute function public.mel0049_guard_primary();

create or replace function public.mel0049_resolve_future_console(target_console uuid) returns void
language plpgsql set search_path = pg_catalog, public as $$
declare r record;
begin
 for r in select * from public.reservations where console_id=target_console and player_count=2
   and status in ('pending_payment','expired','confirmed','needs_resolution') and not multiplayer_resolution_required and ends_at>now()
   and not exists(select 1 from public.game_sessions s where s.reservation_id=reservations.id and s.status in ('ready','active'))
   order by id for update
 loop
  update public.reservations set multiplayer_resolution_required=true,
   status=case when r.status in ('pending_payment','expired') then 'expired' else 'needs_resolution' end,
   resolution_notes=concat_ws(' ', nullif(r.resolution_notes,''), 'Conta multiplayer indisponível. Reserva encaminhada para estorno integral mediante solicitação.')
   where id=r.id;
  if r.status='pending_payment' then
   update public.reservation_holds set released_at=now(),release_reason='expired' where reservation_id=r.id and released_at is null;
   update public.coupon_redemptions set status='released' where reservation_id=r.id and status='reserved';
  end if;
  insert into public.notifications(user_id,event_code,title,body,link,dedupe_key)
   values (r.user_id,'multiplayer_resolution','Reserva multiplayer indisponível',
    'A conta do segundo jogador está indisponível. Se houver pagamento, solicite o estorno integral ou fale com o suporte.',
    '/sessoes','multiplayer-resolution:' || r.id::text) on conflict (dedupe_key) do nothing;
  insert into public.notification_deliveries(user_id,channel,event_code,template_code,dedupe_key,to_address,payload)
   select u.id,'email','multiplayer_resolution','multiplayer_resolution',
    'multiplayer-resolution:' || r.id::text || ':email',u.email,
    jsonb_build_object('codigo',r.code,'nome_usuario',u.username)
   from public.users u where u.id=r.user_id and u.status<>'deleted' and u.email is not null
   on conflict (dedupe_key) do nothing;
  insert into public.audit_logs(source,action,table_name,record_id,details)
   values ('app','reservation.multiplayer_resolution','reservations',r.id::text,jsonb_build_object('previous_status',r.status));
 end loop;
end $$;

create or replace function public.mel0049_account_change() returns trigger language plpgsql set search_path = pg_catalog, public as $$
declare target record;
begin
 if tg_op='UPDATE' and new.multiplayer_guest is distinct from old.multiplayer_guest then
  raise exception 'Finalidade da conta não pode mudar' using errcode='23514'; end if;
 if tg_op='UPDATE' and new.multiplayer_guest and (new.credentials_enc is not null or new.online_id is not null) then
  raise exception 'Conta B não deve guardar credenciais' using errcode='23514'; end if;
 if not exists(select 1 from public.consoles c left join public.console_connection_configs cfg on cfg.console_id=c.id
   where c.guest_psn_account_id=old.id or (c.guest_psn_account_id is not null and
    (c.owner_requested_psn_account_id=old.id or cfg.psn_account_id=old.id))) and not (
   tg_op='UPDATE' and public.mel0049_account(new.account_id) is distinct from public.mel0049_account(old.account_id)
   and exists(select 1 from public.consoles c left join public.console_connection_configs cfg on cfg.console_id=c.id
      where c.owner_requested_psn_account_id=old.id or cfg.psn_account_id=old.id)
   and exists(select 1 from public.consoles c join public.psn_accounts g on g.id=c.guest_psn_account_id
      where public.mel0049_account(g.account_id)=public.mel0049_account(new.account_id))) then
  if tg_op='DELETE' then return old; end if; return new;
 end if;
 perform pg_advisory_xact_lock(hashtext('mel0049-multiplayer'));
 if tg_op='UPDATE' and new.multiplayer_guest is distinct from old.multiplayer_guest then
  raise exception 'Finalidade da conta não pode mudar' using errcode='23514';
 end if;
 if not old.multiplayer_guest then
  if tg_op='DELETE' then
   update public.consoles c set multiplayer_sale_enabled=false, multiplayer_primary_suspended=true
    where c.multiplayer_sale_enabled and c.guest_psn_account_id is not null and
     (c.owner_requested_psn_account_id=old.id or exists(select 1 from public.console_connection_configs cfg
       where cfg.console_id=c.id and cfg.psn_account_id=old.id));
   return old;
  end if;
  if public.mel0049_account(new.account_id) is not distinct from public.mel0049_account(old.account_id)
     and new.owner_user_id is not distinct from old.owner_user_id and new.agent_id is not distinct from old.agent_id then
   if new.status <> 'linked' and old.status = 'linked' then
    update public.consoles c set multiplayer_sale_enabled=false, multiplayer_primary_suspended=true
     where c.multiplayer_sale_enabled and c.guest_psn_account_id is not null and
      (c.owner_requested_psn_account_id=old.id or exists(select 1 from public.console_connection_configs cfg
        where cfg.console_id=c.id and cfg.psn_account_id=old.id));
   elsif new.status = 'linked' and old.status <> 'linked' then
    update public.consoles c set multiplayer_sale_enabled=true, multiplayer_primary_suspended=false
     where c.multiplayer_primary_suspended and c.guest_psn_account_id is not null
      and not c.multiplayer_primary_needs_review
      and exists(select 1 from public.console_connection_configs cfg join public.psn_accounts b on b.id=c.guest_psn_account_id
        where cfg.console_id=c.id and cfg.agent_id is not null and b.agent_id=cfg.agent_id
        and (c.owner_onboarding_agent_id is null or b.agent_id=c.owner_onboarding_agent_id)
        and b.multiplayer_guest and b.owner_user_id is not distinct from c.owner_user_id
        and b.status='linked' and b.credentials_enc is null and public.mel0049_account(b.account_id) is not null
        and public.mel0049_account(b.account_id) is distinct from public.mel0049_account(new.account_id)
        and not exists(select 1 from public.psapp_links l where l.psn_account_id=b.id and (l.state='active' or l.cleanup_pending))
        and cfg.psn_account_id=old.id)
      and (c.owner_requested_psn_account_id=old.id or exists(select 1 from public.console_connection_configs cfg
        where cfg.console_id=c.id and cfg.psn_account_id=old.id));
   end if;
   return new;
  end if;
  update public.consoles c set multiplayer_sale_enabled=false, multiplayer_primary_suspended=true, multiplayer_primary_needs_review=true,
   owner_review_status=case when c.owner_approved_at is not null then 'changes_pending' else c.owner_review_status end
   where c.guest_psn_account_id is not null and
    (c.owner_requested_psn_account_id=old.id or exists(select 1 from public.console_connection_configs cfg
      where cfg.console_id=c.id and cfg.psn_account_id=old.id));
  if public.mel0049_account(new.account_id) is not null and exists (
    select 1 from public.consoles c left join public.console_connection_configs cfg on cfg.console_id=c.id
     where c.owner_requested_psn_account_id=old.id or cfg.psn_account_id=old.id) then
   insert into public.notifications(user_id,event_code,title,body,link,dedupe_key)
    select c.owner_user_id,'multiplayer_account_changed','Venda multiplayer desativada',
      'As contas PlayStation associadas não são distintas. Revise o cadastro antes de voltar a vender para dois jogadores.',
      '/proprietario','multiplayer-collision:' || c.id::text || ':' || txid_current()::text
    from public.consoles c join public.psn_accounts g on g.id=c.guest_psn_account_id
    where c.owner_user_id is not null and public.mel0049_account(g.account_id)=public.mel0049_account(new.account_id)
    on conflict (dedupe_key) do nothing;
   for target in select c.id from public.consoles c join public.psn_accounts g on g.id=c.guest_psn_account_id
    where public.mel0049_account(g.account_id)=public.mel0049_account(new.account_id) order by c.id loop
    perform public.mel0049_resolve_future_console(target.id);
   end loop;
   update public.consoles c set multiplayer_sale_enabled=false, guest_psn_account_id=null,
    multiplayer_primary_suspended=false,
    owner_review_status=case when c.owner_approved_at is not null then 'changes_pending' else c.owner_review_status end
    from public.psn_accounts g where c.guest_psn_account_id=g.id and
     public.mel0049_account(g.account_id)=public.mel0049_account(new.account_id);
  end if;
  return new;
 end if;
 if tg_op='DELETE' or public.mel0049_account(new.account_id) is distinct from public.mel0049_account(old.account_id) or (new.status<>'linked' and old.status='linked') or new.owner_user_id is distinct from old.owner_user_id or new.agent_id is distinct from old.agent_id then
  insert into public.notifications(user_id,event_code,title,body,link,dedupe_key)
   select c.owner_user_id,'multiplayer_account_changed','Venda multiplayer desativada',
    'A conta PlayStation associada mudou ou foi desativada. Revise o cadastro antes de voltar a vender para dois jogadores.',
    '/proprietario','multiplayer-account:' || c.id::text || ':' || txid_current()::text
   from public.consoles c where c.owner_user_id is not null and c.multiplayer_sale_enabled and
    (c.guest_psn_account_id=old.id or (c.guest_psn_account_id is not null and
     (c.owner_requested_psn_account_id=old.id or exists(select 1 from public.console_connection_configs cfg
      where cfg.console_id=c.id and cfg.psn_account_id=old.id))))
   on conflict (dedupe_key) do nothing;
  insert into public.service_incidents(console_id,reservation_id,kind,description)
   select c.id,r.id,'other','Conta multiplayer alterada: reserva futura requer resolução.'
   from public.consoles c join public.reservations r on r.console_id=c.id
   where r.player_count=2 and r.status in ('pending_payment','confirmed') and r.ends_at>now()
    and (c.guest_psn_account_id=old.id or (c.guest_psn_account_id is not null and
      (c.owner_requested_psn_account_id=old.id or exists(select 1 from public.console_connection_configs cfg
       where cfg.console_id=c.id and cfg.psn_account_id=old.id))))
    and not exists(select 1 from public.service_incidents i where i.reservation_id=r.id
      and i.resolved_at is null and i.description='Conta multiplayer alterada: reserva futura requer resolução.');
  for target in select c.id from public.consoles c where c.guest_psn_account_id=old.id or
   (c.guest_psn_account_id is not null and (c.owner_requested_psn_account_id=old.id or exists
    (select 1 from public.console_connection_configs cfg where cfg.console_id=c.id and cfg.psn_account_id=old.id)))
   order by c.id loop
   perform public.mel0049_resolve_future_console(target.id);
  end loop;
  update public.consoles c set multiplayer_sale_enabled=false, guest_psn_account_id=null,
   owner_review_status=case when c.owner_approved_at is not null then 'changes_pending' else c.owner_review_status end
   where c.guest_psn_account_id=old.id or (c.guest_psn_account_id is not null and
      (c.owner_requested_psn_account_id=old.id or exists(select 1 from public.console_connection_configs cfg
       where cfg.console_id=c.id and cfg.psn_account_id=old.id)));
 end if;
 if tg_op='UPDATE' and new.account_id is distinct from old.account_id and exists (
   select 1 from public.consoles c left join public.console_connection_configs cfg on cfg.console_id=c.id
   where c.owner_requested_psn_account_id=old.id or cfg.psn_account_id=old.id) then
  for target in select c.id from public.consoles c join public.psn_accounts g on g.id=c.guest_psn_account_id
   where public.mel0049_account(g.account_id)=public.mel0049_account(new.account_id) order by c.id loop
   perform public.mel0049_resolve_future_console(target.id);
  end loop;
  update public.consoles c set multiplayer_sale_enabled=false, guest_psn_account_id=null,
   owner_review_status=case when c.owner_approved_at is not null then 'changes_pending' else c.owner_review_status end
   from public.psn_accounts g where c.guest_psn_account_id=g.id and
   public.mel0049_account(g.account_id)=public.mel0049_account(new.account_id);
 end if;
 if tg_op='DELETE' then return old; end if;
 if new.multiplayer_guest and (new.credentials_enc is not null or new.online_id is not null) then
  raise exception 'Conta B não deve guardar credenciais' using errcode='23514';
 end if;
 return new;
end $$;
create trigger mel0049_account_guard before update of account_id,status,credentials_enc,online_id,multiplayer_guest,owner_user_id,agent_id or delete on public.psn_accounts
 for each row execute function public.mel0049_account_change();

create or replace function public.mel0049_app_guard() returns trigger language plpgsql set search_path = pg_catalog, public as $$
begin
 if new.state<>'active' and not new.cleanup_pending then return new; end if;
 if tg_op='UPDATE' and (new.psn_account_id,new.state,new.cleanup_pending) is not distinct from
    (old.psn_account_id,old.state,old.cleanup_pending) then return new; end if;
 perform pg_advisory_xact_lock(hashtext('mel0049-multiplayer'));
 if (new.state='active' or new.cleanup_pending) and exists(select 1 from public.psn_accounts p left join public.consoles c on c.guest_psn_account_id=p.id join public.psn_accounts x on x.id=new.psn_account_id where p.multiplayer_guest and (p.id=x.id or (c.id is not null and public.mel0049_account(p.account_id)=public.mel0049_account(x.account_id)))) then
  raise exception 'Conta B não pode usar aplicativo' using errcode='23514';
 end if;
 return new;
end $$;
create trigger mel0049_app_guard before insert or update on public.psapp_links
 for each row execute function public.mel0049_app_guard();

create or replace function public.mel0049_guest_insert_guard() returns trigger language plpgsql set search_path = pg_catalog, public as $$
begin
 if new.multiplayer_guest and (new.credentials_enc is not null or new.online_id is not null) then
  raise exception 'Conta B não deve guardar credenciais' using errcode='23514';
 end if;
 return new;
end $$;
create trigger mel0049_guest_insert_guard before insert on public.psn_accounts
 for each row execute function public.mel0049_guest_insert_guard();

-- Os auxiliares não são uma API SQL pública; somente o papel de banco confiável os usa.
revoke all on function public.mel0049_resolve_future_console(uuid),
 public.mel0049_account_change(), public.mel0049_guard_console(),
 public.mel0049_guard_primary(), public.mel0049_app_guard(),
 public.mel0049_guest_insert_guard() from public;
do $$ declare role_name text; begin
 foreach role_name in array array['anon','authenticated'] loop
  if exists(select 1 from pg_roles where rolname=role_name) then
   execute format('revoke all on function public.mel0049_resolve_future_console(uuid) from %I', role_name);
  end if;
 end loop;
end $$;
