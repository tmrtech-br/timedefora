"""Dados privados PS App (P2), sem rotas, Sony ou acesso ao cofre.

API interna: chamador autoriza o destino antes de consultar/mudar estado. Passar
a conexão da ação protegida mantém aceite, consumo e estado na mesma transação.
P3 deverá integrar identidade Sony, cofre e autorização também na revogação.
"""
import hashlib
import re
from uuid import UUID

from psycopg.errors import DeadlockDetected, SerializationFailure

from ..core import security
from ..core.db import all_, one
from ..core.errors import conflict, not_found
from . import ps_app_link as authorization
from .profile_policy import normalize_account

NOTICE_VERSION = 'ps-app-notice-v1'
NOTICE_TEXT = (
    'Autorizar esta integração permite acesso à sua conta PlayStation por credenciais derivadas do NPSSO. '
    'Há risco de acesso indevido e de restrições ou suspensão pela Sony. '
    'O NPSSO não será armazenado; credenciais derivadas ficarão cifradas até a revogação. '
    'Não coletaremos PS Plus, histórico ou troféus. '
    'Em caso de dúvidas, consulte os Termos de Serviço da PlayStation: '
    'https://www.playstation.com/pt-br/legal/terms-of-service/'
)
PUBLIC_FIELDS = 'psn_account_id, state, revision, confirmed_at, revoked_at, cleanup_pending'


def notice():
    """Hash SHA-256 dos bytes UTF-8 exatos exibidos; não renderizar variáveis."""
    return {'version': NOTICE_VERSION, 'text': NOTICE_TEXT,
            'hash': hashlib.sha256(NOTICE_TEXT.encode('utf-8')).hexdigest()}


def _validate_notice(version, text_hash):
    current = notice()
    if version != current['version'] or text_hash != current['hash']:
        raise conflict('psapp_notice_outdated', 'Recarregue e aceite o aviso vigente.')


def _identity(account_id, online_id):
    if (not isinstance(account_id, str) or not re.fullmatch(r'[0-9]{1,20}', account_id)
            or not 0 < int(account_id) < 2**64
            or not isinstance(online_id, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{2,15}', online_id)):
        raise ValueError('Identidade confirmada inválida.')
    return str(int(account_id)), online_id


def _lock_account(conn, account_id):
    row = one(conn, 'select id, account_id from psn_accounts where id=%s for update', (account_id,))
    if not row:
        raise not_found()
    conn.execute('insert into psapp_links(psn_account_id) values (%s) on conflict do nothing', (account_id,))
    return row


def state(conn, account_id):
    """Projeção segura; conta sem registro também é incompleta. Não retorna identidade."""
    with conn.transaction():
        row = one(conn, '''select a.id psn_account_id, coalesce(l.state,'incomplete') state,
            coalesce(l.revision,1) revision, l.confirmed_at, l.revoked_at,
            coalesce(l.cleanup_pending,false) cleanup_pending from psn_accounts a
            left join psapp_links l on l.psn_account_id=a.id where a.id=%s''', (account_id,))
        if not row:
            raise not_found()
        return row


def register_acceptance(conn, p, account_id, token, *, notice_version, notice_hash,
                        accepted, owner_scope=False):
    """Consome a prova P1 e registra uma vez; retry não cria novo aceite.

    A validade de segurança é reavaliada até no retry, sem reutilizar uma
    autorização consumida para outro efeito. Não recebe senha/NPSSO/evidências.
    """
    _validate_notice(notice_version, notice_hash)
    if accepted is not True:
        raise conflict('acceptance_required', 'Leia e aceite o aviso para continuar.')
    if not isinstance(token, str) or not 20 <= len(token) <= 128:
        raise conflict('app_link_invalid', 'Confirme a senha novamente.')
    with conn.transaction():
        authorization._context(conn, p, account_id, owner_scope, 'link', authorization.VERSION)
        doc = one(conn, 'select version from psapp_notices where version=%s and text_hash=%s',
                  (notice_version, notice_hash))
        if not doc:
            raise conflict('psapp_notice_outdated', 'Aviso indisponível. Tente novamente.')
        previous = one(conn, '''select a.id, a.notice_version, a.notice_hash, a.accepted_at
            from psapp_acceptances a join ps_app_link_authorizations g on g.id=a.authorization_id
            where g.token_hash=%s and a.actor_user_id=%s and a.auth_session_id=%s
                and a.psn_account_id=%s''',
                       (security.sha256(token), p.user_id, p.session_id, account_id))
        if previous:
            if previous['notice_version'] != notice_version or previous['notice_hash'] != notice_hash:
                raise conflict('psapp_notice_outdated', 'Confirme novamente o aviso vigente.')
            return previous
        grant = authorization.consume(conn, p, account_id, token, 'link', authorization.VERSION,
                                      owner_scope=owner_scope)
        # Trigger deriva as três datas. As colunas NOT NULL são preenchidas antes do INSERT.
        return one(conn, '''insert into psapp_acceptances(actor_user_id,auth_session_id,
            psn_account_id,authorization_id,notice_version,notice_hash)
            values (%s,%s,%s,%s,%s,%s) returning id,notice_version,notice_hash,accepted_at''',
                   (p.user_id, p.session_id, account_id, grant, notice_version, notice_hash))


def _lock_idle(conn, account_id):
    conn.execute('select pg_advisory_xact_lock(680205)')
    # Mesmas linhas de hardware escritas pelos guards de runtime da migração 062.
    # Não usar lock_profile_device: ele dispensa o guard quando o requisito está desligado.
    devices = all_(conn, '''select distinct c.physical_device_id id from consoles c
        left join console_connection_configs cfg on cfg.console_id=c.id
        where cfg.psn_account_id=%s or c.owner_requested_psn_account_id=%s
          or exists(select 1 from ps5_console_selections s where s.console_id=c.id
              and s.psn_account_id=%s and s.invalidated_at is null)
          or exists(select 1 from console_profiles p where p.physical_device_id=c.physical_device_id
              and p.psn_account_id=%s and p.is_current)
        order by c.physical_device_id''', (account_id, account_id, account_id, account_id))
    for device in devices:
        conn.execute('update physical_console_devices set revision=revision+1 where id=%s', (device['id'],))
        busy = one(conn, '''select 1 where
            exists(select 1 from game_sessions s join consoles c on c.id=s.console_id
                where c.physical_device_id=%s and (s.status in ('ready','active') or s.agent_cleanup_pending))
            or exists(select 1 from console_preparations p join consoles c on c.id=p.console_id
                join reservations r on r.id=p.reservation_id where c.physical_device_id=%s
                and (p.attempt_until>clock_timestamp() or
                    (p.status in ('pending','ready') and r.status in ('confirmed','active'))))''',
                   (device['id'], device['id']))
        if busy:
            raise conflict('app_link_busy', 'Aguarde o fim da sessão ou preparação.')
        # Inclui diagnóstico/limpeza/reservas de hardware da exclusão central.
        if one(conn, '''select 1 from operational_lease_resources
            where resource='physical:'||%s::text''', (device['id'],)):
            raise conflict('app_link_busy', 'Aguarde a liberação do console.')


def mark_state(conn, account_id, target, *, expected_revision, acceptance_id=None,
               confirmed_account_id=None, confirmed_online_id=None, vault_ref=None, staged_vault_ref=None):
    """CAS interno idempotente. Referência ao cofre é UUID opaco, nunca segredo.

    Revogar/incompletar invalida inventário por revisão e autorizações pendentes.
    cleanup_pending agenda a remoção física pelo P3; uso local bloqueia de imediato.
    Não há exceção de emergência: seu encerramento autorizado pertence ao P3.
    """
    if target not in ('incomplete', 'active', 'revoked'):
        raise ValueError('Estado inválido.')
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValueError('Revisão inválida.')
    if target == 'active':
        confirmed_account_id, confirmed_online_id = _identity(confirmed_account_id, confirmed_online_id)
        try:
            vault_ref = UUID(str(vault_ref))
            acceptance_id = UUID(str(acceptance_id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError('Referências inválidas.') from None
    elif any(v is not None for v in (acceptance_id, confirmed_account_id, confirmed_online_id, vault_ref)):
        raise ValueError('Estado sem vínculo não aceita identidade ou cofre.')
    try:
        with conn.transaction():
            account = _lock_account(conn, account_id)
            old = one(conn, 'select * from psapp_links where psn_account_id=%s for update', (account_id,))
            if target == 'active' and normalize_account(account['account_id']) != confirmed_account_id:
                raise conflict('psapp_identity', 'Confirme a conta PlayStation correta.')
            same = old['state'] == target
            if target == 'active':
                same = same and all(str(old[key]) == str(value) for key, value in (
                    ('acceptance_id', acceptance_id), ('vault_ref', vault_ref),
                    ('confirmed_account_id', confirmed_account_id), ('confirmed_online_id', confirmed_online_id)))
            # Retry só aceita revisão original da operação ou a revisão atual.
            if same and expected_revision in (old['revision'], old['revision'] - 1):
                return {key: old[key] for key in PUBLIC_FIELDS.split(', ')}
            if old['revision'] != expected_revision:
                raise conflict('psapp_revision', 'O vínculo mudou. Recarregue os dados.')
            if target == 'active':
                if old['cleanup_pending'] and (staged_vault_ref is None
                        or str(old['cleanup_vault_ref']) != str(staged_vault_ref)
                        or str(vault_ref) != str(staged_vault_ref)):
                    raise conflict('psapp_cleanup_pending', 'Aguarde a remoção das credenciais anteriores.')
                if not one(conn, '''select id from psapp_acceptances where id=%s
                    and psn_account_id=%s and notice_version=%s and notice_hash=%s''',
                           (acceptance_id, account_id, NOTICE_VERSION, notice()['hash'])):
                    raise conflict('psapp_acceptance', 'Confirme o aceite desta conta.')
                if old['state'] == 'active':
                    raise conflict('psapp_relink', 'Revogue o vínculo anterior antes de substituí-lo.')
            _lock_idle(conn, account_id)
            row = one(conn, '''update psapp_links set state=%s, revision=revision+1,
                confirmed_account_id=case when %s='active' then %s else confirmed_account_id end,
                confirmed_online_id=case when %s='active' then %s else confirmed_online_id end,
                acceptance_id=case when %s='active' then %s else acceptance_id end,
                vault_ref=%s, confirmed_at=case when %s='active' then clock_timestamp() else confirmed_at end,
                revoked_at=case when %s='revoked' then clock_timestamp() else null end,
                cleanup_vault_ref=case when %s='active' then null else coalesce(cleanup_vault_ref,vault_ref) end,
                cleanup_pending=(cleanup_pending or vault_ref is not null) and %s<>'active',
                updated_at=clock_timestamp() where psn_account_id=%s returning ''' + PUBLIC_FIELDS,
                      (target, target, confirmed_account_id, target, confirmed_online_id,
                       target, acceptance_id, vault_ref, target, target, target, target, account_id))
            conn.execute('''update ps_app_link_authorizations set consumed_at=clock_timestamp()
                where psn_account_id=%s and consumed_at is null''', (account_id,))
            return row
    except (DeadlockDetected, SerializationFailure):
        raise conflict('app_link_busy', 'O vínculo está em alteração. Tente novamente.') from None
