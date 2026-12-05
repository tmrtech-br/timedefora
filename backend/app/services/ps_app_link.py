"""Autorizações PS App. Não recebe NPSSO nem altera o login Remote Play.

O consumidor deve chamar consume dentro da MESMA transação da ação protegida,
antes de qualquer efeito. Nenhuma chamada Sony é implementada nesta etapa.
"""
from dataclasses import replace
from datetime import timedelta
import json
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from psycopg.errors import LockNotAvailable

from ..core import security
from ..core.context import actor_ip_var
from ..core.db import all_, audit_event, insert, one, tx
from ..core.deps import Principal, authorize_staff
from ..core.errors import AppError, conflict, forbidden, not_found
from ..core.permissions import effective_permissions_sql

VERSION = 'ps-app-link-security-v1'
TTL_SECONDS = 120


class StartIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    password: SecretStr = Field(min_length=1, max_length=128)
    action: Literal['link', 'revoke']
    version: str = Field(min_length=1, max_length=80)


def require_mfa(p: Principal) -> Principal:
    if not p.mfa_enabled:
        raise AppError(403, 'mfa_setup_required', 'Ative a autenticação em dois fatores.')
    if not p.mfa_verified:
        raise AppError(403, 'mfa_required', 'Confirme a autenticação em dois fatores nesta sessão.')
    return p


def _audit(conn, p, account_id, outcome, action=None):
    # Lista fechada de códigos; nunca dados fornecidos pelo cliente/exceções externas.
    safe = {'issued', 'consumed', 'wrong_password', 'password_required', 'mfa_setup_required',
            'mfa_required', 'auth_required', 'forbidden', 'not_found', 'app_link_version',
            'app_link_invalid', 'rate_limited', 'account_disabled', 'psn_operation_pending', 'app_link_busy'}
    audit_event(conn, 'psn.app_link.' + (outcome if outcome in safe else 'denied'),
                'psn_accounts', account_id,
                details={'auth_session_id': p.session_id, 'version': VERSION,
                         'action': action if action in ('link', 'revoke') else None})


def _denied(p, account_id, error, action):
    # Transação independente: a falha não pode desfazer a auditoria.
    with tx(p.user_id) as conn:
        _audit(conn, p, account_id, error.code, action)


def _limit(p, account_id):
    for dimension, value, limit in (
        ('user', p.user_id, 5), ('ip', actor_ip_var.get() or 'unknown', 20),
        ('account', str(account_id), 10),
    ):
        security.rate_limit('ps-app-link:' + dimension + ':' + security.hmac_hex(str(value)), limit, 300)


def _context(conn, p, account_id, owner_scope, action, version):
    try:
        return _locked_context(conn, p, account_id, owner_scope, action, version)
    except LockNotAvailable:
        raise conflict('app_link_busy', 'Os dados de segurança estão em alteração. Tente novamente.') from None


def _locked_context(conn, p, account_id, owner_scope, action, version):
    if version != VERSION or action not in ('link', 'revoke'):
        raise conflict('app_link_version', 'Recarregue a versão vigente da autorização.')
    # As travas duram até a gravação da ação. Senha, logout e remoção de MFA
    # precisam atualizar estas mesmas linhas; não usar só o Principal do middleware.
    # NOWAIT evita inversão com a ordem sessão/fator dos fluxos MFA existentes.
    user = one(conn, '''select u.id, u.password_hash, u.status, u.email_verified_at, u.deleted_at,
                        coalesce((select array_agg(r.code) from role_assignments ra
                          join roles r on r.id=ra.role_id where ra.user_id=u.id
                          and ra.revoked_at is null), '{}') roles
                        from users u where u.id=%s for share of u nowait''', (p.user_id,))
    session = one(conn, '''select id, mfa_verified_at from auth_sessions
                          where id=%s and user_id=%s and revoked_at is null
                          and expires_at>clock_timestamp() for share nowait''', (p.session_id, p.user_id))
    if not user or user['deleted_at'] or user['status'] != 'active' or not user['email_verified_at'] or not session:
        raise AppError(401, 'auth_required', 'Faça login para continuar.')
    factor = one(conn, '''select id, confirmed_at from mfa_factors where user_id=%s
                         and confirmed_at is not null and disabled_at is null for share nowait''', (p.user_id,))
    fresh = replace(p, roles=set(user['roles']), mfa_enabled=bool(factor),
                    mfa_verified=bool(factor and session['mfa_verified_at'] is not None
                                      and session['mfa_verified_at'] >= factor['confirmed_at']))
    require_mfa(fresh)
    permission_state = one(conn, '''select version, profile_id from user_permissions
                                   where user_id=%s for share nowait''', (p.user_id,))
    profiles = all_(conn, '''select pr.id, pr.version from permission_profiles pr
                            where pr.role_code=any(%s) or pr.id=(select profile_id from user_permissions where user_id=%s)
                            order by pr.id for share of pr nowait''', (list(fresh.roles), p.user_id))
    # Releitura após as travas: não autorizar com snapshot anterior à alteração de perfil.
    fresh.permissions = one(conn, 'select ' + effective_permissions_sql('u.id') +
                            ' permissions from users u where u.id=%s', (p.user_id,))['permissions']
    if owner_scope:
        if 'owner' not in fresh.roles or fresh.is_staff:
            raise forbidden()
        # Mesmo contrato do portal; revalidar também no consumo.
        if not one(conn, '''select 1 from policy_acceptances a join policy_documents d on d.id=a.policy_id
                           where a.user_id=%s and a.context='owner_enrollment'
                           and d.kind='owner_terms' and d.is_current''', (p.user_id,)):
            raise forbidden()
    else:
        prefix = '/admin/psn-accounts/{account_id}/app-link/'
        authorize_staff(fresh, 'admin', 'POST', prefix + 'start', require_mfa=True)
        authorize_staff(fresh, 'admin', 'POST', prefix + ('confirm' if action == 'link' else 'revoke'), require_mfa=True)
    account = one(conn, 'select id, owner_user_id, status, updated_at, agent_action from psn_accounts where id=%s for update nowait', (account_id,))
    if not account or (owner_scope and str(account['owner_user_id']) != p.user_id):
        raise not_found()
    if account['agent_action']:
        raise conflict('psn_operation_pending', 'Existe uma operação pendente para a conta PSN.')
    if account['status'] == 'disabled' and action == 'link':
        raise conflict('account_disabled', 'Ative a conta antes de autorizar o vínculo.')
    binding = security.hmac_hex('ps-app-link', json.dumps({
        'actor': p.user_id, 'session': p.session_id, 'account': str(account_id),
        'action': action, 'version': version, 'owner_scope': owner_scope,
        'password': user['password_hash'], 'factor': str(factor['id']),
        'factor_confirmed': str(factor['confirmed_at']), 'mfa': str(session['mfa_verified_at']),
        'roles': sorted(fresh.roles), 'permissions': fresh.permissions,
        'permission_state': None if permission_state is None else {
            'version': permission_state['version'], 'profile_id': str(permission_state['profile_id'])},
        'profiles': [(str(pr['id']), pr['version']) for pr in profiles],
        'owner': str(account['owner_user_id']), 'revision': str(account['updated_at']),
        'status': account['status'],
    }, sort_keys=True))
    return user, binding


def start(p: Principal, account_id: UUID, body: StartIn, *, owner_scope=False):
    try:
        _limit(p, account_id)  # Persistente, antes do Argon2.
        with tx(p.user_id) as conn:
            user, binding = _context(conn, p, account_id, owner_scope, body.action, body.version)
            if not user['password_hash']:
                raise forbidden('Defina sua senha pelo fluxo atual antes de continuar.', code='password_required')
            if not security.verify_password(user['password_hash'], body.password.get_secret_value()):
                raise forbidden('Senha incorreta.', code='wrong_password')
            token = security.new_token()
            # Relógio do banco para emissão e consumo, inclusive entre instâncias.
            issued_at = one(conn, 'select clock_timestamp() issued_at')['issued_at']
            expires = issued_at + timedelta(seconds=TTL_SECONDS)
            insert(conn, 'ps_app_link_authorizations', {
                'token_hash': security.sha256(token), 'actor_user_id': p.user_id,
                'auth_session_id': p.session_id, 'psn_account_id': account_id,
                'action': body.action, 'version': VERSION, 'binding_hmac': binding,
                'created_at': issued_at, 'expires_at': expires,
            }, returning='id')
            _audit(conn, p, account_id, 'issued', body.action)
        return {'authorization': token, 'expires_at': expires.isoformat(), 'version': VERSION}
    except AppError as error:
        _denied(p, account_id, error, body.action)
        raise


def consume(conn, p: Principal, account_id: UUID, token: str, action: str, version: str, *, owner_scope=False):
    """Uso interno: consumo atômico com a ação, sem endpoint de consumo isolado.

    Revalidar novamente depois de chamadas externas nos PRs de vínculo/revogação.
    Travas de preparação/sessão e consentimento pertencem às próximas etapas.
    """
    try:
        _limit(p, account_id)
        _, binding = _context(conn, p, account_id, owner_scope, action, version)
        if not isinstance(token, str) or not 20 <= len(token) <= 128:
            raise conflict('app_link_invalid', 'Autorização inválida ou vencida. Confirme a senha novamente.')
        row = one(conn, '''update ps_app_link_authorizations set consumed_at=clock_timestamp()
                           where token_hash=%s and actor_user_id=%s and auth_session_id=%s
                           and psn_account_id=%s and action=%s and version=%s and binding_hmac=%s
                           and consumed_at is null and expires_at>clock_timestamp() returning id''',
                  (security.sha256(token), p.user_id, p.session_id, account_id, action, version, binding))
        if not row:
            raise conflict('app_link_invalid', 'Autorização inválida ou vencida. Confirme a senha novamente.')
        _audit(conn, p, account_id, 'consumed', action)
        return row['id']
    except AppError as error:
        _denied(p, account_id, error, action)
        raise
