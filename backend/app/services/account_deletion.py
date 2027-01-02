"""Política única de exclusão LGPD. Nenhuma chamada externa na transação de exclusão.

Pedidos bloqueados preservam a conta e exigem nova prova do titular para avançar.
O resolver administrativo acompanha, mas nunca substitui essa prova.
"""
import os
from pathlib import Path
from uuid import UUID, uuid4

from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx
from ..core.deps import STAFF_ROLES
from ..core.errors import AppError, bad_request, conflict, not_found
from . import auth, consoles, deletion_email, payout_discounts, streamers, support_attachments, stripe_accounts
from .owner_payouts import TEST_ONLY_SETTLEMENT


RETENTION_NOTICE = (
    'Serão removidos os dados do perfil, credenciais, avatar e personalizações. '
    'Reservas, pagamentos, repasses, aceites, auditoria e provas imutáveis do PS App '
    'serão preservados com acesso restrito para obrigações legais e contratuais. '
    'Backups e registros de terceiros seguem a política de retenção. '
    'O e-mail ficará permanentemente impedido de novo cadastro ou login Google. '
    'Em parceria de streamer, chave Pix, contato e canal são apagados e o cupom é desativado; o nome '
    'do cadastro e o histórico financeiro, com a chave mascarada, são preservados. '
    'A exclusão não representa apagamento integral de todos os registros.'
)


def avatar_path(url: str, media_dir: Path) -> Path:
    prefix = '/api/media/avatars/'
    if not url.startswith(prefix):
        raise ValueError('Avatar fora do armazenamento local.')
    name = url[len(prefix):]
    root = (media_dir / 'avatars').resolve()
    target = (root / name).resolve()
    if not name or '/' in name or '\\' in name or target == root or not target.is_relative_to(root):
        raise ValueError('Caminho de avatar inválido.')
    return target


def verify_identity(user_id: str, password: str, code: str) -> tuple[str, str | None]:
    # Contadores persistem mesmo quando a transação seguinte faz rollback.
    security.rate_limit(f'account-deletion:{user_id}', 5, 900)
    with auth._mfa_attempt(user_id, 'account_deletion') as conn:
        u = one(conn, 'select password_hash,status,deleted_at from users where id=%s for update', (user_id,))
        if (not u or u['deleted_at'] is not None or u['status'] == 'deleted'
                or not password or not u['password_hash']
                or not security.verify_password(u['password_hash'], password)):
            raise AppError(401, 'invalid_credentials', 'Não foi possível confirmar sua identidade. Informe a senha atual; contas Google precisam definir uma senha antes.')
        f = one(conn, '''select * from mfa_factors where user_id=%s and confirmed_at is not null
                         and disabled_at is null for update''', (user_id,))
        if f and not auth._check_totp(conn, f, code):
            recovery = one(conn, '''update mfa_recovery_codes set used_at=%s
                where user_id=%s and code_hash=%s and used_at is null returning id''',
                (timeutil.now(), user_id, security.hmac_hex('recovery', user_id, (code or '').strip().upper())))
            if not recovery:
                raise AppError(401, 'invalid_code', 'Informe um código MFA novo ou um código de recuperação não utilizado.')
        # Prova só em memória, nunca retornada ao cliente/gravada no protocolo.
        return u['password_hash'], str(f['id']) if f else None


# Reserva do próprio usuário ou em console dele (mesmo anterior à posse: o console sai junto na exclusão).
RESERVATION_OF_USER = """(r.user_id=%s or r.owner_user_id=%s or r.console_id in
    (select id from consoles where owner_user_id=%s and deleted_at is null))"""


# Preparo que o suporte já resolveu (card 580) continua 'pending', mas não impede a exclusão. A decisão só vale
# enquanto toda tentativa desde o corte tiver recibo ou resolução: tentativa posterior sem prova volta a bloquear.
# Preparo legado exige a resolução legada: só ela cobre as tentativas anteriores ao corte.
PREPARATION_RESOLVED = """(exists (select 1 from preparation_legacy_resolutions lr
        where lr.preparation_id=p.id and lr.reservation_id=p.reservation_id and lr.console_id=p.console_id)
      or exists (select 1 from preparation_unleased_resolutions ur
        where ur.preparation_id=p.id and ur.reservation_id=p.reservation_id and ur.console_id=p.console_id))
    and (cut.is_legacy is not true or exists (select 1 from preparation_legacy_resolutions lr
        where lr.preparation_id=p.id and lr.reservation_id=p.reservation_id and lr.console_id=p.console_id))
    and (select count(*) from preparation_cleanup_receipts c
         where c.preparation_id=p.id and c.reservation_id=p.reservation_id and c.console_id=p.console_id
           and c.attempt between coalesce(cut.required_from,1) and p.attempts
           and (c.confirmed_at is not null or c.not_dispatched_at is not null or c.unleased_confirmed_at is not null
                or exists (select 1 from preparation_unleased_resolutions ur
                    where ur.preparation_id=c.preparation_id and ur.attempt=c.attempt
                      and ur.reservation_id=c.reservation_id and ur.console_id=c.console_id)))
        = greatest(0, p.attempts-coalesce(cut.required_from,1)+1)"""


def _blocking_items(conn, code: str, user_id: str) -> list[dict]:
    """Console, código, data e situação do que está marcado ou em andamento (sem dados do jogador)."""
    if code == 'reservations':
        query = f"""select c.name console, r.code, r.starts_at, r.status from reservations r
            join consoles c on c.id=r.console_id
            where {RESERVATION_OF_USER} and r.status in ('pending_payment','confirmed','active','needs_resolution')"""
    else:
        query = f"""select c.name console, r.code, r.starts_at, s.status from game_sessions s
            join reservations r on r.id=s.reservation_id join consoles c on c.id=s.console_id
            where {RESERVATION_OF_USER} and (s.status in ('ready','active') or s.agent_cleanup_pending or exists(
                select 1 from session_connections sc where sc.session_id=s.id and sc.disconnected_at is null))"""
    rows = all_(conn, query + ' order by r.starts_at limit 20', (user_id,) * 3)
    return [{**row, 'starts_at': row['starts_at'].isoformat()} for row in rows]


def impediments(conn, user_id: str) -> list[dict]:
    checks = [
        ('reservations', 'Há reservas em andamento ou aguardando resolução.', f'''select 1 from reservations r
            where {RESERVATION_OF_USER}
              and r.status in ('pending_payment','confirmed','active','needs_resolution')'''),
        ('sessions', 'Há sessão ou limpeza de sessão pendente.', f'''select 1 from game_sessions s
            join reservations r on r.id=s.reservation_id
            where {RESERVATION_OF_USER}
              and (s.status in ('ready','active') or s.agent_cleanup_pending or exists(
                  select 1 from session_connections c where c.session_id=s.id and c.disconnected_at is null))'''),
        ('preparations', 'Há preparação ou limpeza do console pendente.', f'''select 1 from console_preparations p
            join reservations r on r.id=p.reservation_id
            left join preparation_cleanup_cutovers cut on cut.preparation_id=p.id
            where {RESERVATION_OF_USER}
              and (p.attempt_until>clock_timestamp() or (p.status='pending' and not ({PREPARATION_RESOLVED})))'''),
        ('payments', 'Há cobrança em andamento ou contestação pendente.', '''select 1 from payments p
            join reservations r on r.id=p.reservation_id where (p.user_id=%s or r.owner_user_id=%s)
              and p.status in ('created','pending','charged_back')
              and not (p.provider in ('simulated','stripe') or (p.provider='mercadopago' and coalesce(p.provider_environment='test',false)))'''),
        ('refunds', 'Há estorno solicitado, em processamento ou com falha.', '''select 1 from refunds f
            join reservations r on r.id=f.reservation_id join payments p on p.id=f.payment_id
            where (r.user_id=%s or r.owner_user_id=%s) and f.status in ('requested','processing','failed')
              and not (p.provider in ('simulated','stripe') or (p.provider='mercadopago' and coalesce(p.provider_environment='test',false)))'''),
        ('holds', 'Há ocupação de reserva pendente.', f'''select 1 from reservation_holds h
            join reservations r on r.id=h.reservation_id where {RESERVATION_OF_USER}
              and h.released_at is null and h.expires_at>clock_timestamp()'''),
        ('leases', 'Há acesso operacional cuja limpeza ainda não foi confirmada.', '''select 1 from operational_leases
            where (owner_user_id=%s or requested_by=%s) and released_at is null'''),
        ('settlements', 'Há valores de repasse ainda não liquidados.', f'''select 1 from owner_settlements st
            where st.owner_user_id=%s and st.status in ('held','eligible') and %s::uuid is not null and not {TEST_ONLY_SETTLEMENT}'''),
        ('payouts', 'Há repasse ainda não pago.', f'''select 1 from owner_payouts po join owner_settlements st on st.id=po.settlement_id
            where po.owner_user_id=%s and po.status not in ('paid','cancelled') and %s::uuid is not null and not {TEST_ONLY_SETTLEMENT}'''),
        ('psn', 'Conclua o desligamento assistido das contas PSN e do cofre no agente.', '''select 1 from psn_accounts a
            left join psapp_links l on l.psn_account_id=a.id where a.owner_user_id=%s
            and (a.status<>'disabled' or a.agent_action is not null or l.state='active'
                 or l.cleanup_pending or l.vault_ref is not null) and %s::uuid is not null'''),
        ('pairings', 'Conclua a revogação assistida do pareamento Remote Play.', '''select 1 from remote_play_pairings p
            join consoles c on c.id=p.console_id where c.owner_user_id=%s
            and (p.status in ('pending','paired') or p.secret_reference is not null) and %s::uuid is not null'''),
        ('console_integrations', 'Conclua o desligamento assistido das conexões dos seus consoles.', '''select 1
            from console_connection_configs cfg join consoles c on c.id=cfg.console_id
            where c.owner_user_id=%s and c.deleted_at is null and cfg.method not in ('unconfigured','simulated')
              and %s::uuid is not null'''),
        ('shared_psn', 'Há conta PSN sob sua responsabilidade vinculada a console de outro titular. Solicite o desligamento assistido.', '''select 1
            from psn_accounts a join console_connection_configs cfg on cfg.psn_account_id=a.id
            join consoles c on c.id=cfg.console_id where a.owner_user_id=%s and c.owner_user_id is distinct from %s::uuid
            and c.deleted_at is null'''),
        ('email_sending', 'Aguarde a conclusão de uma entrega de e-mail em andamento.', '''select 1 from notification_deliveries
            where user_id=%s and status='sending' and %s::uuid is not null'''),
    ]
    out = [{'code': code, 'message': message} for code, message, query in checks
           if one(conn, query + ' limit 1', (user_id,) * query.count('%s'))]
    # Comissão de streamer ainda devida nos cadastros que a exclusão apagaria (origem só de teste não impede).
    mine = streamers.account_streamers(conn, user_id)
    due = one(conn, f'''select coalesce(sum(st.amount_cents) filter (where st.status='held'), 0) held,
            coalesce(sum(st.amount_cents) filter (where st.status='eligible'), 0) eligible
        from streamer_commissions st
        where st.streamer_id = any(%s) and st.status in ('held','eligible')
          and not {TEST_ONLY_SETTLEMENT}''', (mine,))
    if due['held'] or due['eligible']:
        out.append({'code': 'streamer_commissions', 'message':
                    f"Há comissão de streamer ainda não paga: {timeutil.money(due['eligible'])} a receber e "
                    f"{timeutil.money(due['held'])} retido para análise. Fale com o suporte."})
    if payout_discounts.pending_for_deletion(conn, user_id, mine):   # card 661
        out.append({'code': 'payout_discounts', 'message':
                    'Há desconto de repasse em contestação ou valor retido a devolver. Fale com o suporte.'})
    # Venda com o cupom ainda não jogada: a comissão só é apurada depois e nasceria para a conta excluída.
    if one(conn, f'''with recursive sale as (
            select cr.reservation_id root, cr.reservation_id id from coupon_redemptions cr
             where cr.streamer_id = any(%s) and cr.status<>'released' and cr.streamer_share_bps>0
               and not exists (select 1 from streamer_commissions st where st.reservation_id=cr.reservation_id)
          union
            select t.root, r.id from reservations r join sale t on r.rescheduled_from=t.id)
        select 1 from sale t join reservations r on r.id=t.id
         where r.status in ('pending_payment','confirmed','active','needs_resolution')
           and not exists (select 1 from payments p where p.reservation_id=t.root and p.status='approved'
               and (p.provider in ('simulated','stripe')
                    or (p.provider='mercadopago' and coalesce(p.provider_environment='test',false))))
        limit 1''', (mine,)):
        out.append({'code': 'streamer_pending_sales', 'message':
                    'Há reserva feita com o seu cupom de streamer que ainda não foi concluída. '
                    'Aguarde a sessão ou fale com o suporte.'})
    for block in out:
        if block['code'] in ('reservations', 'sessions'):
            block['items'] = _blocking_items(conn, block['code'], user_id)
    roles = {r['code'] for r in all_(conn, '''select r.code from role_assignments a join roles r on r.id=a.role_id
        where a.user_id=%s and a.revoked_at is null''', (user_id,))}
    if roles & STAFF_ROLES:
        levels = ['superadmin'] if 'superadmin' in roles else ['admin', 'superadmin']
        if not one(conn, '''select 1 from role_assignments a join roles r on r.id=a.role_id
            join users u on u.id=a.user_id where u.id<>%s and u.deleted_at is null and u.status='active'
            and a.revoked_at is null and r.code=any(%s) limit 1''', (user_id, levels)):
            out.append({'code': 'last_admin', 'message': 'É necessário outro administrador ativo com nível suficiente. Transfira as responsabilidades antes de sair.'})
        if one(conn, "select 1 from support_tickets where assigned_to=%s and status in ('open','in_progress') limit 1", (user_id,)):
            out.append({'code': 'staff_responsibilities', 'message': 'Transfira os chamados atribuídos a você antes de concluir o desligamento.'})
    # Responsabilidades e perfis físicos não podem ser apagados sem confirmação de limpeza.
    if one(conn, '''select 1 from console_profiles p where p.client_user_id=%s and p.is_current
                   and p.state<>'retirado' limit 1''', (user_id,)):
        out.append({'code': 'exclusive_profile', 'message': 'Solicite a retirada assistida do perfil exclusivo no console.'})
    return out


def eligibility(user_id: str) -> dict:
    with tx(user_id) as conn:
        u = one(conn, 'select password_hash from users where id=%s', (user_id,))
        blocks = impediments(conn, user_id)
        mfa = bool(one(conn, '''select 1 from mfa_factors where user_id=%s
                               and confirmed_at is not null and disabled_at is null''', (user_id,)))
        request = one(conn, '''select id from data_subject_requests where user_id=%s and request_type='deletion'
                              and status in ('open','in_progress')''', (user_id,))
        owned = [c['name'] for c in all_(conn, '''select name from consoles where owner_user_id=%s
                                                  and deleted_at is null order by name''', (user_id,))]
    return {'owned_consoles': owned, 'eligible': not blocks, 'impediments': blocks, 'has_password': bool(u and u['password_hash']),
            'mfa_required': mfa, 'retention_notice': RETENTION_NOTICE,
            'protocol': str(request['id']) if request else None}


def _result(d: dict, blocks: list | None = None) -> dict:
    return {'protocol': str(d['id']), 'status': d['status'], 'execution_state': d['execution_state'],
            'impediments': blocks or [], 'retention_notice': RETENTION_NOTICE}


def _enqueue(conn, did, kind: str, resource: str):
    conn.execute('''insert into account_deletion_outbox(request_id,kind,resource,retry_at) values (%s,%s,%s,%s)
                    on conflict(request_id,kind,resource) do nothing''', (did, kind, resource, timeutil.now()))


def request_deletion(user_id: str, password: str, code: str, confirmed: bool, key: UUID,
                     *, origin: str = 'profile') -> dict:
    if not confirmed:
        raise bad_request('confirmation_required', 'Confirme que deseja excluir sua conta e que leu o aviso de retenção.')
    # Retry de chamada já aceita só para o titular autenticado. Depois do logout,
    # a dependência HTTP devolve 401, mesmo que a chave de idempotência seja conhecida.
    with tx(user_id) as conn:
        old = one(conn, '''select d.* from deletion_idempotency k join data_subject_requests d on d.id=k.request_id
            where k.user_id=%s and k.key=%s''', (user_id, key))
        if old and old['execution_state'] in ('cleanup_pending','done'):
            return _result(old)
        if old and old['status'] not in ('open', 'in_progress'):
            raise conflict('deletion_request_closed', 'Este protocolo foi encerrado. Inicie uma nova solicitação.', **_result(old))
    proof = verify_identity(user_id, password, code)
    with tx(user_id, exclusive_lifecycle=True) as conn:
        conn.execute('select pg_advisory_xact_lock(8162026)')
        u = one(conn, 'select * from users where id=%s for update', (user_id,))
        old = one(conn, '''select d.* from deletion_idempotency k join data_subject_requests d on d.id=k.request_id
            where k.user_id=%s and k.key=%s''', (user_id, key))
        if old and old['execution_state'] in ('cleanup_pending','done'):
            return _result(old)
        if old and old['status'] not in ('open', 'in_progress'):
            raise conflict('deletion_request_closed', 'Este protocolo foi encerrado. Inicie uma nova solicitação.', **_result(old))
        current_factor = one(conn, '''select id from mfa_factors where user_id=%s and confirmed_at is not null
                                    and disabled_at is null''', (user_id,))
        if (not u or u['deleted_at'] is not None or u['status'] == 'deleted'
                or u['password_hash'] != proof[0]
                or (str(current_factor['id']) if current_factor else None) != proof[1]):
            raise AppError(401, 'invalid_credentials', 'Sua identidade mudou. Confirme novamente a operação.')
        d = old or one(conn, '''select * from data_subject_requests where user_id=%s and request_type='deletion'
            and status in ('open','in_progress') for update''', (user_id,))
        if not d:
            d = insert(conn, 'data_subject_requests', {'user_id': user_id, 'request_type': 'deletion',
                'origin': origin, 'requested_by': user_id, 'details': ''})
        else:
            conn.execute('update data_subject_requests set origin=%s,requested_by=%s where id=%s', (origin, user_id, d['id']))
        conn.execute('''insert into deletion_idempotency(user_id,key,request_id) values (%s,%s,%s)
                        on conflict(user_id,key) do nothing''', (user_id, key, d['id']))
        blocks = impediments(conn, user_id)
        if blocks:
            d = one(conn, '''update data_subject_requests set execution_state='blocked',details='',resolution=null
                where id=%s returning *''', (d['id'],))
            audit_event(conn, 'lgpd.deletion_blocked', 'data_subject_requests', d['id'],
                        details={'impediments': [b['code'] for b in blocks]})
            result = _result(d, blocks)
        else:
            # Falha fecha toda a operação: HMAC precisa existir ANTES da troca de e-mail.
            deletion_email.reserve(conn, u['email'])
            consoles.retire_owner_consoles(conn, user_id, 'Exclusão da conta pelo titular')
            _minimize(conn, u, d['id'])
            d = one(conn, '''update data_subject_requests set status='in_progress',execution_state='cleanup_pending',
                details='',resolution=null where id=%s returning *''', (d['id'],))
            _enqueue(conn, d['id'], 'finalize', str(user_id))
            audit_event(conn, 'lgpd.deletion_accepted', 'data_subject_requests', d['id'])
            result = _result(d)
    if blocks:
        # O protocolo é confirmado antes do 409; nenhuma anonimização parcial.
        raise conflict('deletion_blocked', 'Sua solicitação foi registrada para acompanhamento. Resolva os impedimentos e confirme novamente.', **result)
    return result


def _minimize(conn, u: dict, did):
    uid = str(u['id'])
    now = timeutil.now()
    if u['avatar_url'] and u['avatar_url'].startswith('/api/media/avatars/'):
        _enqueue(conn, did, 'avatar', u['avatar_url'])
    attachments = all_(conn, '''select a.id from support_attachments a join support_tickets t on t.id=a.ticket_id
        where (a.user_id=%s or t.user_id=%s) and (a.purged_at is null or a.storage_key<>'')
        for update of a''', (uid, uid))
    for a in attachments:
        _enqueue(conn, did, 'attachment', str(a['id']))
    auth.revoke_all_sessions(conn, uid, 'account_deleted')
    conn.execute('''update auth_sessions set ip=null,user_agent=null,token_hash=encode(sha256(
        convert_to(gen_random_uuid()::text,'UTF8')),'hex') where user_id=%s''', (uid,))
    # A existência de sessão/conexão viva é impedimento; revogação defensiva de tokens históricos.
    conn.execute("update session_input_tokens set revoked_at=%s,revoke_reason='account_deleted' where user_id=%s and revoked_at is null", (now, uid))
    conn.execute('''update session_connections set disconnected_at=coalesce(disconnected_at,%s),
        disconnect_reason='account_deleted',ip=null,user_agent=null
        where session_id in(select id from game_sessions where user_id=%s)''', (now, uid))
    for table in ('email_verification_codes', 'password_reset_tokens', 'oauth_states', 'mfa_recovery_codes',
                  'mfa_factors', 'linked_accounts', 'favorites', 'notification_preferences', 'owner_payout_destinations',
                  'retained_values'):
        conn.execute(f'delete from {table} where user_id=%s', (uid,))
    conn.execute('delete from ps_app_link_authorizations where actor_user_id=%s', (uid,))
    stripe_accounts.forget(conn, uid)   # card 597
    payout_discounts.scrub_user(conn, uid)   # card 661: antes de desvincular o streamer
    streamers.release_account(conn, uid, u['email'],   # card 597: antes de o e-mail da conta ser trocado
                              email_verified=u['email_verified_at'] is not None)
    conn.execute('update role_assignments set revoked_at=%s,revoked_by=%s where user_id=%s and revoked_at is null', (now, uid, uid))
    conn.execute("update user_permissions set overrides='{}'::jsonb,profile_id=null,version=version+1 where user_id=%s", (uid,))
    conn.execute('delete from dev_mailbox where lower(btrim(to_address))=%s', (deletion_email.normalize(u['email']),))
    conn.execute("update owner_payouts set destination_masked=null,notes='',last_error=null where owner_user_id=%s", (uid,))
    conn.execute("update notifications set title='Conta excluída',body='',link=null where user_id=%s", (uid,))
    conn.execute("""update notification_deliveries set status=case when status in ('pending','failed','sending')
        then 'skipped' else status end,to_address=null,payload='{}',last_error=null where user_id=%s""", (uid,))
    conn.execute("update session_feedback set comment='' where user_id=%s", (uid,))
    conn.execute("""update support_messages set body='[Conteúdo removido por exclusão da conta]'
        where author_user_id=%s or ticket_id in(select id from support_tickets where user_id=%s)""", (uid, uid))
    conn.execute("update support_tickets set subject='Conta excluída',technical_context=null where user_id=%s", (uid,))
    # Somente texto livre de operações concluídas. Valores, contratos e evidências permanecem.
    conn.execute("update reservations set resolution_notes=null where user_id=%s", (uid,))
    conn.execute("update reservations set cancel_reason=null where user_id=%s", (uid,))
    conn.execute("update cancellation_requests set reason='Conta excluída',decision_notes=null where user_id=%s", (uid,))
    conn.execute("update data_subject_requests set details='',resolution=null where user_id=%s", (uid,))
    # Integrações físicas só chegam aqui depois do desligamento assistido confirmado.
    conn.execute("""update psn_accounts set label='removido_'||replace(id::text,'-',''),
        online_id=null,account_id=null,last_error='' where owner_user_id=%s""", (uid,))
    conn.execute("""update psapp_links set state='revoked',revoked_at=coalesce(revoked_at,%s),
        confirmed_account_id=null,confirmed_online_id=null,revision=revision+1
        where psn_account_id in(select id from psn_accounts where owner_user_id=%s)""", (now, uid))
    conn.execute("""update consoles set name='Console desativado',description='',notes='',location='',
        owner_review_notes='',owner_pending='{}'::jsonb where owner_user_id=%s""", (uid,))
    conn.execute("""update console_profiles set display_name='Conta excluída',psn_online_id='removido',
        expected_account_enc='',expected_account_hash='',verification_reference=null,
        state='retirado',is_current=false where client_user_id=%s""", (uid,))
    # Marcador aleatório de 24 caracteres, sem truncar UUID do titular.
    marker = 'removido_' + uuid4().hex[:15]
    while one(conn, 'select 1 from users where lower(username)=%s or lower(email)=%s', (marker, marker + '@removido.invalid')):
        marker = 'removido_' + uuid4().hex[:15]
    conn.execute("""update users set full_name='Usuário removido',username=%s,email=%s,password_hash=null,
        avatar_url=null,input_bindings=null,marketing_opt_in=false,owner_interest_at=null,owner_interest_source=null,
        locale='pt-BR',timezone='America/Fortaleza',suspended_reason=null,locked_until=null,failed_login_count=0,
        status='deleted',deleted_at=%s where id=%s""", (marker, marker + '@removido.invalid', now, uid))


def resolve_request(did: UUID, status: str, resolution: str, actor_id: str) -> dict:
    with tx(actor_id, exclusive_lifecycle=True) as conn:
        conn.execute('select pg_advisory_xact_lock(8162026)')
        d = one(conn, 'select * from data_subject_requests where id=%s for update', (did,))
        if not d:
            raise not_found()
        if d['request_type'] == 'deletion':
            if d['execution_state'] in ('cleanup_pending','done'):
                # Só a outbox pode concluir. Admin não altera um protocolo aceito.
                return _result(d)
            if status in ('completed','excluido'):
                blocks = impediments(conn, str(d['user_id']))
                raise conflict('deletion_requires_subject', 'O titular precisa confirmar senha e MFA na própria conta. A equipe não pode concluir a exclusão.',
                               **_result(d, blocks))
            resolution = 'Acompanhamento pela equipe.' if status == 'in_progress' else 'Pedido encerrado pela equipe; o titular pode solicitar novamente.'
        one(conn, '''update data_subject_requests set status=%s,resolution=%s,resolved_by=%s,resolved_at=%s
            where id=%s returning id''', (status, resolution, actor_id, timeutil.now() if status != 'in_progress' else None, did))
    return {'ok': True}


def _finish(conn, task_id) -> None:
    conn.execute("update account_deletion_outbox set done_at=%s,resource=null,attempts=attempts+1 where id=%s and done_at is null",
                 (timeutil.now(), task_id))


def process_cleanup(limit: int = 25) -> int:
    """Worker durável. Falha conserva o recurso e agenda retry sem guardar erros livres/PII.

    FOR UPDATE SKIP LOCKED fornece um único consumidor; chamadas externas só apagam
    identificadores imutáveis (arquivo/anexo), nunca o console que outro jogador reutilizou.
    """
    done = 0
    for _ in range(limit):
        task_id = None
        pending = None  # objeto de anexo a apagar depois do commit
        try:
            with tx() as conn:
                task = one(conn, '''select * from account_deletion_outbox where done_at is null
                    and retry_at<=clock_timestamp() order by (kind='finalize'),retry_at,id
                    limit 1 for update skip locked''')
                if not task:
                    break
                task_id = task['id']
                if task['kind'] == 'avatar':
                    default_dir = Path(__file__).resolve().parents[2] / 'media'
                    avatar_path(task['resource'], Path(os.getenv('MEDIA_DIR', default_dir))).unlink(missing_ok=True)
                elif task['kind'] == 'attachment':
                    a = one(conn, 'select * from support_attachments where id=%s for update', (task['resource'],))
                    if a and a['storage_key']:
                        support_attachments.mark_purged(conn, a['id'], timeutil.now())
                        # Reserva a tarefa; queda antes de concluir faz o worker repetir.
                        conn.execute("update account_deletion_outbox set retry_at=clock_timestamp()+interval '1 minute' where id=%s", (task_id,))
                        pending = (a['id'], a['storage_key'])
                    elif a:
                        conn.execute("update support_attachments set sha256='' where id=%s", (a['id'],))
                else:
                    if one(conn, '''select 1 from account_deletion_outbox where request_id=%s
                        and kind<>'finalize' and done_at is null''', (task['request_id'],)):
                        conn.execute("update account_deletion_outbox set retry_at=clock_timestamp()+interval '30 seconds' where id=%s", (task_id,))
                        continue
                    conn.execute("""update data_subject_requests set status='excluido',execution_state='done',
                        completed_at=%s,resolved_at=%s,resolution='Dados minimizados conforme política de retenção.'
                        where id=%s and execution_state='cleanup_pending'""", (timeutil.now(), timeutil.now(), task['request_id']))
                    audit_event(conn, 'lgpd.deletion_completed', 'data_subject_requests', task['request_id'])
                if not pending:
                    _finish(conn, task_id)
            if pending:
                support_attachments.delete_marked_object(*pending)
                with tx() as conn:
                    conn.execute("update support_attachments set sha256='' where id=%s", (pending[0],))
                    _finish(conn, task_id)
            done += 1
        except Exception:
            if task_id is None:
                raise
            with tx() as conn:
                conn.execute("""update account_deletion_outbox set attempts=attempts+1,
                    retry_at=clock_timestamp()+interval '1 minute' where id=%s and done_at is null""", (task_id,))
    return done
