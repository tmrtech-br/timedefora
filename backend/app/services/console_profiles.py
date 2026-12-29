"""Cadastro versionado do perfil do aparelho. Prova física pertence às próximas fases."""
import logging
from datetime import timedelta
from psycopg.errors import ExclusionViolation

from ..core import security, timeutil
from ..core.db import audit_event, one
from ..core.errors import conflict, not_found, unprocessable
from . import psn_link_gates
from .profile_policy import normalize_account, deadline, public_profile, require_testable, require_current_material, requirement_enforced, validate_profile_name, validate_rejection_reason

log = logging.getLogger('locaplay.profiles')


def device_for_console(conn, console_id, owner_id=None):
    row = one(conn, '''select d.*, c.owner_user_id,
                      coalesce(c.agent_id,c.owner_onboarding_agent_id,cfg.agent_id) agent_id from consoles c
                      join physical_console_devices d on d.id=c.physical_device_id
                      left join console_connection_configs cfg on cfg.console_id=c.id
                      where c.id=%s and c.deleted_at is null
                      and (%s::uuid is null or c.owner_user_id=%s::uuid)''', (console_id, owner_id, owner_id))
    if not row:
        raise not_found()
    # Um serial compartilhado entre titulares exige reconciliação pela equipe.
    if owner_id and one(conn, '''select 1 from consoles where physical_device_id=%s and deleted_at is null
                                and owner_user_id is distinct from %s::uuid''', (row['id'], owner_id)):
        raise conflict('profile_device_ownership', 'A equipe precisa conferir os cadastros deste aparelho.')
    return row


def lock_idle(conn, device_id):
    try:
        conn.execute('select public.lock_profile_device(%s,%s)', (device_id, timeutil.now()))
    except ExclusionViolation:
        raise conflict('profile_device_busy', 'Resolva as reservas e aguarde o fim da sessão, preparo ou teste do aparelho.') from None


def current(conn, console_id, owner_id=None):
    device = device_for_console(conn, console_id, owner_id)
    row = one(conn, "select * from console_profiles where physical_device_id=%s and profile_kind='padrao' and is_current",
              (device['id'],))
    return {'profile': public_profile(row) if row else None, 'version': device['profile_version'],
            'requirement_enabled': device['profile_requirement_enabled'],
            'initial_adequacy': device['profile_requirement_enabled'] and not requirement_enforced(device, timeutil.now()),
            'first_enabled_at': device['profile_first_enabled_at'],
            'required_since': device['profile_required_since'], 'deadline': device['profile_deadline'],
            'expired_at': device['profile_expired_at']}


def propose(conn, console_id, owner_id, name, account_id, expected_version, psn_online_id):
    name = validate_profile_name(name, 'display_name')
    psn_online_id = validate_profile_name(psn_online_id, 'psn_online_id')
    device = device_for_console(conn, console_id, owner_id)
    # Ordem única com o relogin: conta -> aparelho. A identidade é copiada, nunca lida por referência mutável.
    account = one(conn, '''select * from psn_accounts where id=%s and owner_user_id=%s
                          and (agent_id is null or agent_id=%s) for update''', (account_id, owner_id, device['agent_id']))
    if not account:
        raise not_found('Conta PSN não encontrada para este aparelho.')
    if account['status'] != 'linked' or account['agent_action']:
        raise conflict('profile_account_unavailable', 'Conclua o vínculo PSN antes de propor o perfil.')
    # Card 387: o perfil só é preenchido após o vínculo Sony testado e do PlayStation App (PS5 com o recurso ligado).
    if not account['sony_tested_at']:
        raise conflict('sony_not_tested', 'Teste o login Sony da conta antes de preencher o perfil do console.')
    if psn_link_gates.app_link_required(conn) and one(conn, '''select 1 from consoles c join platforms p on p.id=c.platform_id
                     where c.id=%s and p.code='PS5' ''', (console_id,)) and not psn_link_gates.app_active(conn, account_id):
        raise conflict('psapp_not_linked', 'Vincule o PlayStation App à conta antes de preencher o perfil do console.')
    normalized = normalize_account(account['account_id'])
    lock_idle(conn, device['id'])
    device = one(conn, 'select * from physical_console_devices where id=%s', (device['id'],))
    if device['profile_version'] != expected_version:
        raise conflict('stale_profile', 'O perfil mudou. Recarregue antes de enviar.')
    version = one(conn, 'select public.invalidate_profile_device(%s) version', (device['id'],))['version']
    row = one(conn, '''insert into console_profiles(physical_device_id,version,display_name,psn_online_id,psn_account_id,
                      expected_account_enc,expected_account_hash,proposed_by,proposed_at)
                      values(%s,%s,%s,%s,%s,%s,%s,%s,%s) returning *''',
              (device['id'], version, name, psn_online_id, account_id, security.encrypt(normalized),
               security.hmac_hex('console-profile-account', normalized), owner_id, timeutil.now()))
    audit_event(conn, 'profile.proposed', 'console_profiles', row['id'], details={'version': version})
    return public_profile(row)


def review(conn, console_id, profile_id, version, actor_id, action, reason=None, *, name_unique_attested=False):
    if type(name_unique_attested) is not bool or (name_unique_attested and action != 'aprovar'):
        raise unprocessable('profile_attestation', 'O atestado de nome exclusivo exige aprovação explícita.')
    reason = validate_rejection_reason(reason) if action == 'recusar' else None
    device = device_for_console(conn, console_id)
    # Não trava conta depois do aparelho: o snapshot é conferido sem FOR UPDATE;
    # relogin posterior é serializado no mesmo aparelho e revoga a aprovação.
    lock_idle(conn, device['id'])
    row = one(conn, '''select p.*, d.profile_version, a.account_id actual_account, a.status account_status
                      from console_profiles p join physical_console_devices d on d.id=p.physical_device_id
                      left join psn_accounts a on a.id=p.psn_account_id
                      where p.id=%s and p.physical_device_id=%s for update of p''', (profile_id, device['id']))
    if not row:
        raise not_found()
    if not row['is_current'] or row['version'] != version or row['profile_version'] != version:
        raise conflict('stale_profile', 'Esta versão do perfil foi substituída.')
    if action == 'aprovar':
        if row['state'] != 'proposto':
            raise conflict('profile_reviewed', 'Esta proposta já foi analisada.')
        if row['account_status'] != 'linked' or normalize_account(row['actual_account']) != security.decrypt(row['expected_account_enc']):
            raise conflict('profile_account_changed', 'A conta mudou. Solicite uma nova proposta.')
        moment = timeutil.now()
        conn.execute("""update console_profiles set state='aprovado_para_teste',approved_by=%s,approved_at=%s,
                        name_unique_attested_by=%s,name_unique_attested_at=%s,name_unique_attested_version=%s where id=%s""",
                     (actor_id, moment, actor_id if name_unique_attested else None,
                      moment if name_unique_attested else None, version if name_unique_attested else None, profile_id))
    elif action == 'recusar':
        if row['state'] != 'proposto':
            raise conflict('profile_reviewed', 'Esta proposta já foi analisada.')
        # A proposta já invalidou o necessário. Recusar não troca a versão nem o material.
        conn.execute("""update console_profiles set state='recusado',rejection_reason=%s,
                        rejected_by=%s,rejected_at=%s where id=%s""",
                     (reason, actor_id, timeutil.now(), profile_id))
        from . import notifications
        notifications.notify(conn, str(device['owner_user_id']), 'profile_rejected',
                             {'motivo': reason, 'versao': version},
                             dedupe=f'profile-rejected:{profile_id}:{version}', link='/proprietario#cadastro')
    elif action in ('suspender', 'retirar'):
        conn.execute('select public.invalidate_profile_device(%s)', (device['id'],))
        conn.execute('update console_profiles set state=%s where id=%s',
                     ('suspenso' if action == 'suspender' else 'retirado', profile_id))
    else:
        raise unprocessable('profile_action', 'Ação de perfil inválida.')
    audit_event(conn, 'profile.' + action, 'console_profiles', profile_id, reason=reason,
                details={'version': version, 'name_unique_attested': name_unique_attested})
    return public_profile(one(conn, 'select * from console_profiles where id=%s', (profile_id,)))


def activate_deadline(conn, console_id):
    device = device_for_console(conn, console_id)
    start = timeutil.now()
    changed = conn.execute('''update physical_console_devices set profile_requirement_enabled=true,
                    profile_required_since=%s,profile_deadline=%s,profile_expired_at=null,revision=revision+1
                    where id=%s and not profile_requirement_enabled returning id''', (start, deadline(start), device['id'])).fetchone()
    if changed:
        owners = conn.execute('''select distinct owner_user_id from consoles
                                where physical_device_id=%s and deleted_at is null and owner_user_id is not null''', (device['id'],)).fetchall()
        for owner in owners:
            conn.execute('''insert into notifications(user_id,event_code,title,body,link,dedupe_key)
                            values(%s,'profile_adequacy','Adequação do perfil PlayStation',%s,'/proprietario',%s)
                            on conflict(dedupe_key) do nothing''',
                         (owner['owner_user_id'], 'A equipe ativou o prazo de sete dias para cadastrar e validar o perfil. '
                          + 'Prazo: ' + deadline(start).isoformat(), f"profile-adequacy:{device['id']}:{owner['owner_user_id']}:{start.isoformat()}"))
        audit_event(conn, 'profile.deadline_activated', 'physical_console_devices', device['id'])
    return current(conn, console_id)


def deactivate_requirement(conn, console_id, stripe_tokens=None):
    from ..routers.owner import NETWORK_MIN_DOWNLOAD_MBPS, NETWORK_MIN_UPLOAD_MBPS, OWNER_NETWORK_TEST_MAX_AGE_DAYS
    from . import owner_terms
    owner_terms.lock(conn)

    device = device_for_console(conn, console_id)
    conn.execute('update physical_console_devices set revision=revision+1 where id=%s', (device['id'],))
    if one(conn, '''select 1 from physical_console_devices d where d.id=%s and
                   (d.profile_first_enabled_at is not null or exists(select 1 from console_profiles p
                    where p.physical_device_id=d.id and p.verified_at is not null))''', (device['id'],)):
        raise conflict('profile_already_verified', 'A exigência com prova física precisa de um procedimento de reversão próprio.')
    changed = conn.execute('''update physical_console_devices set profile_requirement_enabled=false,
                             profile_required_since=null,profile_deadline=null,profile_expired_at=null
                             where id=%s and profile_requirement_enabled returning id''', (device['id'],)).fetchone()
    if changed:
        from . import stripe_readiness, owner_payouts
        candidates = conn.execute('''select id, owner_user_id from consoles where physical_device_id=%s
                                  and not is_published and deleted_at is null
                                  and profile_unpublished_revision=publication_revision order by id for update''',
                                  (device['id'],)).fetchall()
        tokens = stripe_tokens or {}
        allowed = [row['id'] for row in candidates if (not row['owner_user_id'] or
                   owner_payouts.has_pix_key(conn, row['owner_user_id'])) and stripe_readiness.ready(
                   conn, row['owner_user_id'], tokens.get(str(row['owner_user_id'])))]
        skipped = [row for row in candidates if row['id'] not in allowed]
        if skipped:
            from . import notifications
            from .preparation import notify_staff
            for row in skipped:
                steps = 'Pix e Stripe' if stripe_readiness.required(conn, row['owner_user_id']) else 'Pix'
                if row['owner_user_id']:
                    notifications.notify(conn, str(row['owner_user_id']), 'stripe_account_status',
                                         {'aviso': f'Seu console não foi republicado. Confira {steps} em Recebimentos e publique o console manualmente.'},
                                         dedupe=f"profile-republish:{row['id']}:{device['revision']}", link='/recebimentos')
                notify_staff(conn, 'staff_incident', {'incidente': 'Republicação pendente',
                             'detalhe': f"Confira {steps} do console {row['id']}; a publicação será manual."},
                             dedupe=f"profile-republish:{row['id']}:{device['revision']}", link='/admin/repasses')
        from .catalog import invalidate_after_commit  # import tardio: evita ciclo
        invalidate_after_commit(conn)  # cache do catálogo (card 340 C)
        conn.execute('''update consoles c set is_published=true from console_connection_configs cfg
                        where c.physical_device_id=%s and c.id=any(%s::uuid[]) and not c.is_published
                        and c.profile_unpublished_revision=c.publication_revision and c.deleted_at is null
                        and c.status<>'disabled' and cfg.console_id=c.id and cfg.method<>'unconfigured'
                        and cfg.validated_at is not null and cfg.video_validated_at is not null
                        and cfg.audio_validated_at is not null and cfg.control_validated_at is not null
                        and cfg.heartbeat_validated_at is not null
                        and (c.owner_user_id is null or (
                            c.network_tested_at >= %s
                            and c.network_download_mbps >= %s and c.network_upload_mbps >= %s
                            and exists(select 1 from owner_console_rates rate where rate.console_id=c.id)
                            and exists(select 1 from owner_payout_destinations d
                                       where d.user_id=c.owner_user_id and d.kind='pix')
                            and exists(select 1 from console_game_assignments a join games g on g.id=a.game_id
                                       where a.console_id=c.id and a.status='active' and a.ends_at>%s
                                       and g.deleted_at is null and g.status='published')))''',
                     (device['id'], allowed, timeutil.now() - timedelta(days=OWNER_NETWORK_TEST_MAX_AGE_DAYS),
                      NETWORK_MIN_DOWNLOAD_MBPS, NETWORK_MIN_UPLOAD_MBPS, timeutil.now()))
        conn.execute('update consoles set profile_unpublished_revision=null where physical_device_id=%s and id=any(%s::uuid[])', (device['id'], allowed))
        audit_event(conn, 'profile.requirement_disabled', 'physical_console_devices', device['id'])
    return current(conn, console_id)


def _expire_device(conn, device_id, moment):
    device = one(conn, """select id from physical_console_devices where id=%s and profile_requirement_enabled
                         and profile_deadline<=%s and profile_expired_at is null for update skip locked""", (device_id, moment))
    if not device:
        return False
    if one(conn, '''select 1 from console_profiles p join physical_console_devices d on d.id=p.physical_device_id
                   where d.id=%s and p.version=d.profile_version and p.is_current and p.state='habilitado' ''', (device['id'],)):
        return False
    conn.execute('select public.unpublish_profile_device(%s)', (device['id'],))
    # Reserva comprometida segue para resolução explícita, sem estorno/cancelamento automático.
    affected = conn.execute('''update reservations r set
                    status=case when r.status='pending_payment' then 'expired' else 'needs_resolution' end,
                    profile_resolution_required=true,
                    resolution_notes='Prazo de adequação do perfil encerrado. A equipe deve resolver a reserva.'
                    where r.console_id in(select id from consoles where physical_device_id=%s)
                    and r.status in ('confirmed','pending_payment') and r.blocked_until>%s
                    and not exists(select 1 from game_sessions s where s.reservation_id=r.id and s.status in ('ready','active'))
                    and not exists(select 1 from console_preparations p where p.reservation_id=r.id
                                   and (p.attempt_until>%s or p.status='ready'))
                    returning r.id,r.user_id,r.code,r.console_id,r.status''', (device['id'], moment, moment)).fetchall()
    from . import notifications
    from .preparation import notify_staff
    for reservation in affected:
        if reservation['status'] == 'expired':
            conn.execute("update reservation_holds set released_at=%s,release_reason='expired' where reservation_id=%s and released_at is null",
                         (moment, reservation['id']))
            conn.execute("update coupon_redemptions set status='released' where reservation_id=%s and status='reserved'", (reservation['id'],))
        notifications.notify(conn, str(reservation['user_id']), 'profile_adequacy_expired', {'codigo': reservation['code']},
                             dedupe=f"profile-resolution:{reservation['id']}", link='/sessoes')
    from . import scheduling
    for console_id in {r['console_id'] for r in affected}:
        scheduling.recompute_queue(conn, console_id)
    notify_staff(conn, 'staff_incident', {'incidente': 'Adequação do perfil vencida',
                 'detalhe': 'Aparelho retirado da oferta. Confira as reservas que exigem resolução.'},
                 dedupe=f"profile-expired:{device['id']}", link='/admin/aprovacoes')
    conn.execute('update physical_console_devices set profile_expired_at=%s where id=%s', (moment, device['id']))
    audit_event(conn, 'profile.deadline_expired', 'physical_console_devices', device['id'],
                details={'reason_code': 'profile_not_enabled'})
    return True


def expire_deadlines(conn, moment, *, strict=False):
    rows = conn.execute("""select id from physical_console_devices where profile_requirement_enabled and profile_deadline<=%s
                           and profile_expired_at is null order by id""", (moment,)).fetchall()
    expired = failed = 0
    for device in rows:
        try:
            with conn.transaction():
                completed = _expire_device(conn, device['id'], moment)
            expired += bool(completed)
        except Exception as error:
            if strict:
                raise
            failed += 1
            log.exception('Falha ao processar prazo de adequação de um aparelho')
            audit_event(conn, 'profile.deadline_failed', 'physical_console_devices', device['id'],
                        details={'error_type': type(error).__name__, 'sqlstate': getattr(error, 'sqlstate', None)})
    return {'expired': expired, 'failed': failed}


def guard_profile(conn, console_id):
    row = one(conn, '''select d.profile_version,d.profile_requirement_enabled,d.profile_first_enabled_at,
                      d.profile_deadline,p.version,p.state,p.is_current from consoles c
                      join physical_console_devices d on d.id=c.physical_device_id
                      left join console_profiles p on p.physical_device_id=d.id and p.is_current and p.profile_kind='padrao'
                      where c.id=%s''', (console_id,))
    if not row:
        raise not_found()
    require_testable(row, timeutil.now())
    return row['profile_version'] if requirement_enforced(row, timeutil.now()) else 0


def guard_material(conn, console_id, material=None):
    version = guard_profile(conn, console_id)
    require_current_material(version, material)


def lock_material_version(conn, console_id, expected_version):
    device = device_for_console(conn, console_id)
    # Mesma trava de escrita da troca; mantém a versão estável até COMMIT.
    conn.execute('update physical_console_devices set revision=revision+1 where id=%s', (device['id'],))
    locked = one(conn, 'select profile_version,profile_requirement_enabled,profile_first_enabled_at,profile_deadline from physical_console_devices where id=%s', (device['id'],))
    version = locked['profile_version']
    if requirement_enforced(locked, timeutil.now()) and version and version != expected_version:
        raise conflict('stale_profile_material', 'Recarregue o perfil antes de salvar ou aprovar material.')
    return version if requirement_enforced(locked, timeutil.now()) else 0
