"""MEL-0074 P3: orquestração privada; NPSSO nunca é persistido."""
import hmac
import logging
from datetime import timedelta
from psycopg.errors import DeadlockDetected, SerializationFailure
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool

from ..core import security, timeutil
from ..core.db import one, tx, audit_event
from ..core.context import actor_ip_var
from ..core.errors import AppError, conflict, not_found
from . import ps_app_link as authorization, psapp_cleanup, psapp_link as data, psn_link_gates
from .profile_policy import normalize_account
from .settings_store import get_settings

log = logging.getLogger(__name__)


class ProofIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    authorization: SecretStr = Field(min_length=20, max_length=128)
    revision: int = Field(ge=1, strict=True)


class IdentifyIn(ProofIn):
    npsso: SecretStr = Field(min_length=1, max_length=4096)


class ConfirmIn(ProofIn):
    account_id: str = Field(pattern=r'^[0-9]{1,20}$')
    online_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{2,15}$')
    identity_confirmed: StrictBool
    identity_proof: str = Field(pattern=r'^[0-9a-f]{64}$')
    notice_version: str = Field(min_length=1, max_length=80)
    notice_hash: str = Field(pattern=r'^[0-9a-f]{64}$')
    accepted: StrictBool


def require_enabled(conn):
    if get_settings(conn).get('psapp_link_enabled') is not True:
        raise not_found()


def start(p, account_id, body, *, owner_scope=False):
    with tx(p.user_id) as conn:
        require_enabled(conn)
        _scope_consoles(conn, p, account_id, owner_scope)
        if owner_scope and body.action == 'link':
            require_sony_tested(conn, account_id, p.user_id)
    return authorization.start(p, account_id, body, owner_scope=owner_scope)


def notice_for(p, account_id, *, owner_scope=False):
    """Texto do aviso (público por natureza) para a tela mostrar ANTES da senha; só confere escopo."""
    with tx(p.user_id) as conn:
        require_enabled(conn)
        if not one(conn, 'select 1 from psn_accounts where id=%s' + (' and owner_user_id=%s' if owner_scope else ''),
                   (account_id, p.user_id) if owner_scope else (account_id,)):
            raise not_found()
        _scope_consoles(conn, p, account_id, owner_scope)
    return data.notice()


def _identity(identity, expected):
    try:
        account, online = data._identity(identity.get('account_id'), identity.get('online_id'))
    except (ValueError, AttributeError):
        raise conflict('psapp_identity', 'Confirme a identidade PlayStation correta.') from None
    if normalize_account(expected) != account:
        raise conflict('psapp_identity', 'Confirme a identidade PlayStation correta.')
    return account, online


def _limit(p, account_id):
    # Consultas não esgotam a cota curta das provas de senha/consumo do P1.
    for dimension, value, limit in (('user', p.user_id, 20),
            ('ip', actor_ip_var.get() or 'unknown', 60), ('account', str(account_id), 30)):
        security.rate_limit('psapp-flow:' + dimension + ':' + security.hmac_hex(str(value)), limit, 300)


def require_sony_tested(conn, account_id, owner_id=None):
    """Card 387: o PlayStation App só é vinculado depois do teste bem-sucedido do login Sony (imposto aqui, não na tela)."""
    if owner_id is not None and not one(conn, 'select 1 from psn_accounts where id=%s and owner_user_id=%s', (account_id, owner_id)):
        raise not_found()          # conta de outro dono: mesma resposta de sempre, sem revelar o estado
    psn_link_gates.require_not_disabled(conn, account_id)
    if not one(conn, "select 1 from psn_accounts where id=%s and status='linked' and sony_tested_at is not null", (account_id,)):
        raise conflict('sony_not_tested', 'Teste o login Sony da conta antes de vincular o PlayStation App.')


def _grant(conn, p, account_id, token, action, owner_scope):
    require_enabled(conn)
    if owner_scope and action == 'link':
        require_sony_tested(conn, account_id, p.user_id)
    _, binding = authorization._context(conn, p, account_id, owner_scope, action, authorization.VERSION)
    grant = one(conn, '''select id from ps_app_link_authorizations where token_hash=%s
        and actor_user_id=%s and auth_session_id=%s and psn_account_id=%s and action=%s
        and version=%s and binding_hmac=%s and consumed_at is null
        and expires_at>clock_timestamp() for update''',
        (security.sha256(token), p.user_id, p.session_id, account_id, action, authorization.VERSION, binding))
    if not grant:
        raise conflict('app_link_invalid', 'Confirme a senha novamente.')
    return binding


def _scope_consoles(conn, p, account_id, owner_scope):
    if one(conn, 'select 1 from psn_accounts where id=%s and multiplayer_guest', (account_id,)):
        raise not_found()
    if owner_scope and one(conn, '''select 1 from consoles c where
        c.owner_user_id is distinct from %s and (
        c.owner_requested_psn_account_id=%s
        or exists(select 1 from console_connection_configs cfg where cfg.console_id=c.id and cfg.psn_account_id=%s)
        or exists(select 1 from ps5_console_selections s where s.console_id=c.id
            and s.psn_account_id=%s and s.invalidated_at is null)
        or exists(select 1 from console_profiles cp where cp.physical_device_id=c.physical_device_id
            and cp.psn_account_id=%s and cp.is_current))''',
        (p.user_id, account_id, account_id, account_id, account_id)):
        raise not_found()


def _attempt(p, account_id, token):
    return str(UUID(security.hmac_hex('psapp-attempt-v1', str(p.user_id), str(p.session_id),
                                      str(account_id), token)[:32]))


def _proof(p, account_id, token, revision, identity):
    return security.hmac_hex('psapp-identity-v1', _attempt(p, account_id, token), str(revision),
                             identity[0], identity[1])


def _transport(conn, account_id):
    # Reutiliza o transporte autenticado já utilizado pelas rotas Remote Play.
    from ..routers.psn_accounts import _agent_target, _account
    return _agent_target(conn, _account(conn, account_id))


def _send(target, action, payload):
    from ..routers.psn_accounts import _send_agent
    from .psn_oauth import UNAVAILABLE_MESSAGE

    try:
        return _send_agent(target, '/app-link/' + action, payload)
    except AppError as error:
        if error.status == 429:
            raise
        # Nunca propagar mensagem/código livre retornado pelo agente ou pela Sony.
        raise AppError(503, 'psapp_unavailable', UNAVAILABLE_MESSAGE) from None


def _locked(conn, p, account_id, revision, owner_scope):
    _scope_consoles(conn, p, account_id, owner_scope)
    try:
        data._lock_account(conn, account_id)
        row = one(conn, 'select * from psapp_links where psn_account_id=%s for update', (account_id,))
        if row['revision'] != revision:
            raise conflict('psapp_revision', 'O vínculo mudou. Recarregue os dados.')
        data._lock_idle(conn, account_id)
    except (DeadlockDetected, SerializationFailure):
        raise conflict('app_link_busy', 'O console está em alteração. Tente novamente.') from None
    return row


def identify(p, account_id, body, *, owner_scope=False):
    token = body.authorization.get_secret_value()
    _limit(p, account_id)
    with tx(p.user_id) as conn:
        binding = _grant(conn, p, account_id, token, 'link', owner_scope)
        row = _locked(conn, p, account_id, body.revision, owner_scope)
        if row['state'] == 'active' or row['cleanup_pending'] or psapp_cleanup.pending(conn, account_id):
            raise conflict('psapp_relink', 'Revogue o vínculo anterior e aguarde a limpeza.')
        expected = one(conn, 'select account_id from psn_accounts where id=%s', (account_id,))['account_id']
        target = _transport(conn, account_id)
    result = _send(target, 'identify', {'attempt_id': _attempt(p, account_id, token),
                                       'npsso': body.npsso.get_secret_value()})
    identity = _identity(result, expected)
    with tx(p.user_id) as conn:
        if _grant(conn, p, account_id, token, 'link', owner_scope) != binding:
            raise conflict('app_link_invalid', 'Confirme a senha novamente.')
        _locked(conn, p, account_id, body.revision, owner_scope)
    return {'account_id': identity[0], 'online_id': identity[1], 'revision': body.revision,
            'identity_proof': _proof(p, account_id, token, body.revision, identity), 'notice': data.notice()}


def _cleanup(p, account_id, target, vault_ref):
    try:
        result = _send(target, 'revoke', {'vault_ref': str(vault_ref)})
        if result.get('ok') is not True:
            return
    except AppError:
        return
    with tx(p.user_id) as conn:
        conn.execute('''update psapp_links set cleanup_pending=false, cleanup_vault_ref=null,
            revision=revision+1, updated_at=clock_timestamp()
            where psn_account_id=%s and cleanup_vault_ref=%s and state<>'active' ''', (account_id, vault_ref))


def confirm(p, account_id, body, *, owner_scope=False):
    token = body.authorization.get_secret_value()
    _limit(p, account_id)
    identity = (body.account_id, body.online_id)
    ref = _attempt(p, account_id, token)
    with tx(p.user_id) as conn:
        binding = _grant(conn, p, account_id, token, 'link', owner_scope)
        old = _locked(conn, p, account_id, body.revision, owner_scope)
        if body.identity_confirmed is not True:
            raise conflict('psapp_identity', 'Confirme visualmente a identidade PlayStation.')
        if not hmac.compare_digest(body.identity_proof, _proof(p, account_id, token, body.revision, identity)):
            raise conflict('psapp_identity', 'Consulte novamente a identidade PlayStation.')
        if old['state'] == 'active' or old['cleanup_pending'] or psapp_cleanup.pending(conn, account_id):
            raise conflict('psapp_relink', 'Revogue o vínculo anterior e aguarde a limpeza.')
        expected = one(conn, 'select account_id from psn_accounts where id=%s', (account_id,))['account_id']
        _identity({'account_id': body.account_id, 'online_id': body.online_id}, expected)
        target = _transport(conn, account_id)
        acceptance = data.register_acceptance(conn, p, account_id, token, notice_version=body.notice_version,
            notice_hash=body.notice_hash, accepted=body.accepted, owner_scope=owner_scope)
        # Reserva durável ANTES da rede: crash/timeout deixa somente estado inutilizável
        # e referência para limpeza posterior, nunca credenciais órfãs sem rastreio.
        staged = one(conn, '''update psapp_links set state='incomplete', revoked_at=null,
            revision=revision+1, cleanup_pending=true, cleanup_vault_ref=%s,
            updated_at=clock_timestamp() where psn_account_id=%s returning revision''', (ref, account_id))
    try:
        result = _send(target, 'confirm', {'attempt_id': ref, 'account_id': body.account_id,
                       'online_id': body.online_id, 'identity_confirmed': True})
        if (result.get('ok') is not True or result.get('vault_ref') != ref
                or _identity(result, expected) != identity):
            raise conflict('psapp_identity', 'Identidade PlayStation não confirmada.')
        with tx(p.user_id) as conn:
            require_enabled(conn)
            _, fresh_binding = authorization._context(conn, p, account_id, owner_scope, 'link', authorization.VERSION)
            if fresh_binding != binding or _transport(conn, account_id) != target:
                raise conflict('app_link_invalid', 'A autorização mudou. Confirme a senha novamente.')
            if not one(conn, '''select 1 from psapp_acceptances a
                join ps_app_link_authorizations g on g.id=a.authorization_id
                where a.id=%s and g.expires_at>clock_timestamp()''', (acceptance['id'],)):
                raise conflict('app_link_invalid', 'A autorização venceu. Confirme a senha novamente.')
            _locked(conn, p, account_id, staged['revision'], owner_scope)
            row = data.mark_state(conn, account_id, 'active', expected_revision=staged['revision'],
                acceptance_id=acceptance['id'], confirmed_account_id=body.account_id,
                confirmed_online_id=body.online_id, vault_ref=ref, staged_vault_ref=ref)
            audit_event(conn, 'psn.app_link.active', 'psn_accounts', account_id)
            from .psapp_inventory import schedule_refresh
            schedule_refresh(conn, account_id)
            return row
    except Exception as error:
        # Causa real só no log do servidor (sem dados da requisição); o cliente recebe código genérico.
        log.warning('psapp_confirm_falhou tipo=%s codigo=%s', type(error).__name__, getattr(error, 'code', None))
        _cleanup(p, account_id, target, ref)
        with tx(p.user_id) as conn:
            audit_event(conn, 'psn.app_link.incomplete', 'psn_accounts', account_id)
        if isinstance(error, AppError) and error.code in ('psapp_unavailable', 'rate_limited'):
            raise
        raise AppError(409, 'psapp_incomplete', 'Cadastro incompleto. Consulte o estado e refaça o vínculo.') from None


def revoke(p, account_id, body, *, owner_scope=False):
    token = body.authorization.get_secret_value()
    _limit(p, account_id)
    with tx(p.user_id) as conn:
        _grant(conn, p, account_id, token, 'revoke', owner_scope)
        row = _locked(conn, p, account_id, body.revision, owner_scope)
        # Falha do agente não impede o bloqueio local imediato.
        try:
            target = _transport(conn, account_id)
        except AppError:
            target = None
        authorization.consume(conn, p, account_id, token, 'revoke', authorization.VERSION, owner_scope=owner_scope)
        data.mark_state(conn, account_id, 'revoked', expected_revision=body.revision)
        ref = row['vault_ref'] or row['cleanup_vault_ref']
        if ref is None:
            # Cofre legado/confirm perdido pode existir mesmo sem referência ativa.
            # A referência de limpeza também permite repetir com o agente offline.
            ref = _attempt(p, account_id, token)
            conn.execute('''update psapp_links set cleanup_pending=true, cleanup_vault_ref=%s,
                revision=revision+1, updated_at=clock_timestamp() where psn_account_id=%s''', (ref, account_id))
        audit_event(conn, 'psn.app_link.revoked', 'psn_accounts', account_id)
    if ref and target:
        _cleanup(p, account_id, target, ref)
    with tx(p.user_id) as conn:
        return data.state(conn, account_id)


def status(p, account_id, token, action='link', *, owner_scope=False):
    _limit(p, account_id)
    with tx(p.user_id) as conn:
        _grant(conn, p, account_id, token, action, owner_scope)
        _scope_consoles(conn, p, account_id, owner_scope)
        result = data.state(conn, account_id)
        if result['state'] == 'active' and not _current_identity(conn, account_id):
            result = {**result, 'state': 'incomplete'}
        return {**result, 'notice': data.notice()}


def _current_identity(conn, account_id):
    row = one(conn, '''select a.account_id, l.confirmed_account_id from psapp_links l
        join psn_accounts a on a.id=l.psn_account_id where l.psn_account_id=%s
        and l.state='active' and not l.cleanup_pending and a.status='linked'
        and a.agent_action is null''', (account_id,))
    return bool(row and normalize_account(row['account_id']) == row['confirmed_account_id'])


def require_console_link(conn, console_id, *, existing_session=False):
    if existing_session or get_settings(conn).get('psapp_link_enabled') is not True:
        return
    console = one(conn, '''select c.physical_device_id, p.code, cfg.psn_account_id
        from consoles c join platforms p on p.id=c.platform_id
        left join console_connection_configs cfg on cfg.console_id=c.id where c.id=%s''', (console_id,))
    if not console or console['code'] != 'PS5':
        return
    # Mesmo hardware que os triggers de início/preparo e mark_state bloqueiam.
    conn.execute('update physical_console_devices set revision=revision+1 where id=%s',
                 (console['physical_device_id'],))
    if not _current_identity(conn, console['psn_account_id']):
        raise conflict('psapp_incomplete', 'Conclua o vínculo PlayStation App antes de usar este PS5.')


def console_link_ready(conn, console_id) -> bool:
    """Sem efeitos colaterais: o PS5 pode receber reservas? (BUG-0105; vale só com psapp_link_enabled ligado)."""
    if get_settings(conn).get('psapp_link_enabled') is not True:
        return True
    return _has_link(conn, console_id)


def unlinked_ps5_count(conn) -> int:
    """MEL-0123: quantos PS5 publicados deixam de receber reservas se a exigência for ligada."""
    rows = conn.execute('''select c.id from consoles c join platforms p on p.id=c.platform_id
        where p.code='PS5' and c.deleted_at is null and c.is_published''').fetchall()
    return sum(not _has_link(conn, row['id']) for row in rows)


def unlinked_ps5_reservations(conn) -> int:
    """MEL-0123: reservas já feitas, ainda sem sessão, em PS5 sem vínculo. Falham no horário com a exigência ligada."""
    rows = conn.execute("""select r.console_id, count(*) n from reservations r
        join consoles c on c.id=r.console_id join platforms p on p.id=c.platform_id
        where p.code='PS5' and r.status in ('pending_payment','confirmed') and r.ends_at > %s
          and not exists (select 1 from game_sessions s where s.reservation_id=r.id)
        group by r.console_id""", (timeutil.now(),)).fetchall()
    return sum(row['n'] for row in rows if not _has_link(conn, row['console_id']))


def _has_link(conn, console_id) -> bool:
    console = one(conn, '''select p.code, cfg.psn_account_id from consoles c join platforms p on p.id=c.platform_id
        left join console_connection_configs cfg on cfg.console_id=c.id where c.id=%s''', (console_id,))
    if not console or console['code'] != 'PS5':
        return True
    return bool(console['psn_account_id']) and _current_identity(conn, console['psn_account_id'])


def _cleanup_blocks_console_change(session, now):
    """Não confirma limpeza nem libera leases: limita apenas este guard de configuração.

    Preserva tentativas em voo; uma pendência terminal sem tentativa ativa deixa
    de impedir configuração após 15 minutos contados do encerramento real.
    """
    attempt = session.get('agent_cleanup_attempt_until')
    if attempt is not None and attempt > now:
        return True
    ended = session.get('ended_at')
    return (session['status'] not in ('ended', 'expired', 'failed')
            or ended is None or ended > now - timedelta(minutes=15))


def guard_console_change(conn, console_id):
    if get_settings(conn).get('psapp_link_enabled') is not True:
        return
    row = one(conn, '''select c.physical_device_id, p.code from consoles c
        join platforms p on p.id=c.platform_id where c.id=%s''', (console_id,))
    if row and row['code'] == 'PS5':
        conn.execute('select pg_advisory_xact_lock(680205)')
        conn.execute('update physical_console_devices set revision=revision+1 where id=%s',
                     (row['physical_device_id'],))
        from .connection_config import _ensure_idle
        _ensure_idle(conn, console_id)
        if one(conn, '''select 1 where exists(select 1 from console_preparations p
            join reservations r on r.id=p.reservation_id join consoles c on c.id=p.console_id
            where c.physical_device_id=%s and p.status in ('pending','ready')
            and r.status in ('confirmed','active'))''', (row['physical_device_id'],)):
            raise conflict('app_link_busy', 'Aguarde o fim do preparo do console e tente novamente.')
        pending = conn.execute('''select s.status, s.ended_at, s.agent_cleanup_attempt_until
            from game_sessions s join consoles c on c.id=s.console_id
            where c.physical_device_id=%s and s.agent_cleanup_pending''',
            (row['physical_device_id'],)).fetchall()
        if any(_cleanup_blocks_console_change(s, timeutil.now()) for s in pending):
            raise conflict('app_link_busy', 'A limpeza do console ainda está pendente ou em andamento. '
                           'Tente novamente após a tentativa atual (até 60 segundos). '
                           'Se persistir, peça à equipe para verificar a conexão do agente; '
                           'pendências de sessões encerradas deixam de bloquear esta configuração após 15 minutos, '
                           'quando não há limpeza em andamento.')
