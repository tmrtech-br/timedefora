"""PSN accounts (metadata only). Secrets remain encrypted inside the Windows ConsoleAgent.

Admin endpoints use existing cookie auth, CSRF protection and audit trail.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import date, datetime, timezone
from typing import Annotated, Literal

import httpx
import psycopg
from ..core import endpoint_http
from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field, StrictBool

from ..config import settings
from ..core import security
from ..core.db import all_, audit_event, insert, one, tx, update
from ..core.deps import Principal, require_role
from ..services import profile_policy, multiplayer
from ..core.errors import AppError, conflict, forbidden, not_found, unprocessable
from ..services import owners as owner_program, psn_link_gates, psn_oauth, ps_app_link, psapp_cleanup, psapp_flow, psapp_inventory
from .common import DeleteIn, jsonable

router = APIRouter(prefix='/admin/psn-accounts', tags=['admin-psn'])
OPERATOR = require_role('operator')
ADMIN = require_role('admin')
log = logging.getLogger('locaplay.psn_accounts')

# Card 511: marca em last_error da conta reativada pelo proprietário. O agente ainda pode guardar o token antigo,
# por isso o teste só volta a valer depois de um novo login Sony (que limpa o campo).
RELOGIN_REQUIRED = 'Conta reativada: faça o login Sony de novo para voltar a usá-la.'
RECONCILE_GRACE_SECONDS = 30
RECONCILE_HTTP_TIMEOUT = 10
RECONCILE_BATCH_LIMIT = 5
RECONCILE_BATCH_BUDGET_SECONDS = 20.0
_AGENT_VALID_STATUSES = frozenset(('pending', 'linked', 'disabled', 'expired', 'error'))
_PUBLIC_ACCOUNT_FIELDS = (
    'id', 'agent_id', 'owner_user_id', 'label', 'online_id', 'account_id',
    'status', 'last_check_at', 'last_error', 'created_at', 'updated_at',
    'agent_action', 'agent_action_until',
)


def _public_account(row: dict | None) -> dict | None:
    """Devolve somente metadados públicos de psn_accounts, nunca credentials_enc."""
    if row is None:
        return None
    return jsonable({key: row[key] for key in _PUBLIC_ACCOUNT_FIELDS if key in row and
                     not (row.get('multiplayer_guest') and key in ('account_id', 'online_id'))})


class NewAccount(BaseModel):
    multiplayer_guest: StrictBool = False
    label: str = Field(min_length=2, max_length=80, pattern=r'^[a-zA-Z0-9_.\- ]+$')
    agent_id: uuid.UUID


class ChangeAccount(BaseModel):
    label: str | None = Field(default=None, min_length=2, max_length=80, pattern=r'^[a-zA-Z0-9_.\- ]+$')
    status: str | None = None


class FinishLogin(BaseModel):
    redirect_url: str = Field(min_length=10, max_length=8192)


def _account(conn, account_id, lock=False, owner_user_id: str | None = None, *, allow_operation=False, allow_guest_cleanup=False):
    row = one(conn, 'select * from psn_accounts where id=%s' + (' for update' if lock else ''), (account_id,))
    if not row or (owner_user_id is not None and str(row['owner_user_id']) != owner_user_id):
        raise not_found('Conta PSN não encontrada.')
    if owner_user_id is not None and row.get('multiplayer_guest') and not allow_guest_cleanup:
        multiplayer.require_access(conn, owner_user_id)
    if row['agent_action'] and not allow_operation:
        raise conflict('psn_operation_pending', 'Existe uma operação pendente para a conta PSN.')
    return row


def _agent(conn, agent_id):
    a = one(conn, 'select id, name, endpoint_url, outbound_token_enc, is_simulated from console_agents where id=%s', (agent_id,))
    if not a:
        raise not_found('Agente não encontrado.')
    if a['is_simulated']:
        raise unprocessable('invalid_agent', 'Não é possível vincular PSN a um agente simulado.')
    if not a['endpoint_url'] or not a['outbound_token_enc']:
        raise unprocessable('agent_not_ready', 'Configure o endpoint e os tokens do agente antes de vincular uma conta PSN.')
    return a


def _agent_target(conn, row) -> tuple[str, str]:
    """Endereço e credencial do agente da conta (lidos dentro da transação; a chamada HTTP fica fora dela)."""
    if row['agent_id'] is None:
        raise conflict('agent_required', 'Associe um console com agente autorizado antes de vincular o login Sony.')
    a = _agent(conn, row['agent_id'])
    return f"{a['endpoint_url'].rstrip('/')}/v1/psn/accounts/{row['id']}", security.decrypt(a['outbound_token_enc'])


def _claim_agent_action(conn, row, action):
    lease = one(conn, '''
        update psn_accounts
        set agent_action=%s,
            agent_action_until=case
                when agent_action_until is null then clock_timestamp() + interval '90 seconds'
                else greatest(clock_timestamp() + interval '90 seconds',
                              agent_action_until + interval '1 microsecond')
            end
        where id=%s and (agent_action is null or
            (agent_action=%s and agent_action_until <= clock_timestamp()))
        returning agent_action_until
    ''', (action, row['id'], action))
    if not lease:
        raise conflict('psn_operation_pending', 'Existe uma operação pendente para a conta PSN.')
    return lease['agent_action_until']


def _expire_agent_action_lease(account_id, lease):
    with tx() as conn:
        conn.execute('''update psn_accounts set agent_action_until=clock_timestamp()
                        where id=%s and agent_action_until=%s''', (account_id, lease))


def _check_action(conn, account_id, lease):
    row = _account(conn, account_id, lock=True, allow_operation=True)
    if row['agent_action_until'] != lease:
        raise conflict('psn_operation_changed', 'A operação da conta PSN mudou. Recarregue a página.')


def _execute_agent_action(account_id, target, suffix, lease, *, method='POST', best_effort=False):
    try:
        _send_agent(target, suffix, None, method)
    except AppError as error:
        if best_effort or (method == 'DELETE' and error.status == 404):
            return
        with tx() as conn:
            if error.status < 500:
                conn.execute('''update psn_accounts set agent_action=null, agent_action_until=null
                                where id=%s and agent_action_until=%s''', (account_id, lease))
            else:
                conn.execute('''update psn_accounts set agent_action_until=clock_timestamp()
                                where id=%s and agent_action_until=%s''', (account_id, lease))
        raise


def _verify_agent_account(target: tuple[str, str], account_id) -> tuple[bool, str | None]:
    """Consulta o ConsoleAgent para confirmar o estado real antes de recuperar uma trava PSN."""
    try:
        data = _send_agent(target, '', None, 'GET')
    except AppError as error:
        if error.status == 404 and error.code == 'not_found':
            return False, None
        raise
    agent_account_id = data.get('id')
    status = data.get('status')
    if (agent_account_id is not None and str(agent_account_id) != str(account_id)) or status not in _AGENT_VALID_STATUSES:
        raise AppError(502, 'agent_invalid_response', 'O agente devolveu um estado inválido para a conta PSN.')
    return True, status


def due_recovery_ids(conn, *, grace_seconds: int = RECONCILE_GRACE_SECONDS,
                     limit: int = RECONCILE_BATCH_LIMIT) -> list:
    rows = all_(conn, '''
        select id from psn_accounts
        where agent_action is not null
          and agent_action_until <= clock_timestamp() - make_interval(secs => %s)
        order by agent_action_until
        limit %s
    ''', (max(0, int(grace_seconds)), max(1, int(limit))))
    return [row['id'] for row in rows]


def reconcile_account_action(account_id, *, grace_seconds: int = RECONCILE_GRACE_SECONDS,
                             raise_on_error: bool = False) -> dict:
    """Recupera operação PSN presa verificando o estado real no agente com fencing por lease."""
    try:
        with tx() as conn:
            row = one(conn, 'select * from psn_accounts where id=%s for update', (account_id,))
            if not row:
                if raise_on_error:
                    raise not_found('Conta PSN não encontrada.')
                return {'outcome': 'missing', 'account': None}
            action = row['agent_action']
            if not action:
                return {'outcome': 'noop', 'account': _public_account(row)}
            claimed = one(conn, '''
                update psn_accounts
                set agent_action_until=case
                    when agent_action_until is null then clock_timestamp() + interval '90 seconds'
                    else greatest(clock_timestamp() + interval '90 seconds',
                                  agent_action_until + interval '1 microsecond')
                end
                where id=%s and agent_action=%s
                  and agent_action_until <= clock_timestamp() - make_interval(secs => %s)
                returning agent_action_until
            ''', (account_id, action, max(0, int(grace_seconds))))
            if not claimed:
                if raise_on_error:
                    raise conflict('psn_operation_pending',
                                   'Existe uma operação ativa para a conta PSN. Aguarde a janela expirar.')
                return {'outcome': 'active', 'account': None}
            lease = claimed['agent_action_until']
            target = _agent_target(conn, row)
    except AppError:
        if raise_on_error:
            raise
        log.warning('psn_action_recovery_unverified account_id=%s motivo=agent_unavailable', account_id)
        return {'outcome': 'unverified', 'account': None}

    try:
        agent_exists, agent_status = _verify_agent_account(target, account_id)
    except AppError:
        _expire_agent_action_lease(account_id, lease)
        log.warning('psn_action_recovery_unverified account_id=%s action=%s', account_id, action)
        if raise_on_error:
            raise
        return {'outcome': 'unverified', 'account': None}
    except Exception:
        _expire_agent_action_lease(account_id, lease)
        log.exception('Falha inesperada ao verificar operação PSN pendente')
        if raise_on_error:
            raise
        return {'outcome': 'unverified', 'account': None}

    diverged_error = None
    with tx() as conn:
        current = one(conn, 'select * from psn_accounts where id=%s for update', (account_id,))
        if not current or current['agent_action'] != action or current['agent_action_until'] != lease:
            if raise_on_error:
                raise conflict('psn_operation_changed', 'A operação da conta PSN mudou. Recarregue a página.')
            return {'outcome': 'changed', 'account': None}
        now = datetime.now(timezone.utc)
        if action == 'disabled':
            if not agent_exists or agent_status == 'disabled':
                updated = update(conn, 'psn_accounts', account_id, {
                    'status': 'disabled', 'updated_at': now, 'agent_action': None, 'agent_action_until': None,
                })
                audit_event(conn, 'psn.account_operation_recovered', 'psn_accounts', account_id,
                            details={'action': action, 'outcome': 'completed',
                                     'agent_status': agent_status if agent_exists else 'not_found'})
                return {'outcome': 'completed', 'account': _public_account(updated)}
            if current['status'] != 'disabled':
                updated = update(conn, 'psn_accounts', account_id, {
                    'updated_at': now, 'agent_action': None, 'agent_action_until': None,
                })
                audit_event(conn, 'psn.account_operation_recovered', 'psn_accounts', account_id,
                            details={'action': action, 'outcome': 'released', 'agent_status': agent_status})
                return {'outcome': 'released', 'account': _public_account(updated)}
            conn.execute('''update psn_accounts set agent_action_until=clock_timestamp()
                            where id=%s and agent_action_until=%s''', (account_id, lease))
            diverged_error = conflict(
                'psn_operation_diverged',
                'O agente ainda não confirmou a desativação. Retome a operação para sincronizar.',
            )
        elif action == 'pending':
            if agent_exists and agent_status == 'pending':
                updated = update(conn, 'psn_accounts', account_id, {
                    'status': 'pending', 'updated_at': now, 'agent_action': None, 'agent_action_until': None,
                })
                audit_event(conn, 'psn.account_operation_recovered', 'psn_accounts', account_id,
                            details={'action': action, 'outcome': 'completed', 'agent_status': agent_status})
                return {'outcome': 'completed', 'account': _public_account(updated)}
            if not agent_exists or current['status'] != 'pending':
                updated = update(conn, 'psn_accounts', account_id, {
                    'updated_at': now, 'agent_action': None, 'agent_action_until': None,
                })
                audit_event(conn, 'psn.account_operation_recovered', 'psn_accounts', account_id,
                            details={'action': action, 'outcome': 'released',
                                     'agent_status': agent_status if agent_exists else 'not_found'})
                return {'outcome': 'released', 'account': _public_account(updated)}
            conn.execute('''update psn_accounts set agent_action_until=clock_timestamp()
                            where id=%s and agent_action_until=%s''', (account_id, lease))
            diverged_error = conflict(
                'psn_operation_diverged',
                'O agente ainda não confirmou a reativação. Retome a operação para sincronizar.',
            )
        elif action == 'delete':
            if not agent_exists:
                used = all_(conn, '''select c.code from console_connection_configs cfg
                                     join consoles c on c.id=cfg.console_id
                                     where cfg.psn_account_id=%s and c.deleted_at is null order by c.code''',
                            (account_id,))
                if used:
                    conn.execute('''update psn_accounts set agent_action_until=clock_timestamp()
                                    where id=%s and agent_action_until=%s''', (account_id, lease))
                    codes = ', '.join(console['code'] for console in used)
                    diverged_error = conflict(
                        'account_in_use',
                        f'A conta foi removida no agente, mas ainda está vinculada aos consoles ({codes}).',
                    )
                else:
                    audit_event(conn, 'psn.account_operation_recovered', 'psn_accounts', account_id,
                                details={'action': action, 'outcome': 'completed', 'agent_status': 'not_found'})
                    _delete_account_record(
                        conn, account_id,
                        'Recuperação após confirmação de remoção no agente.',
                        None,
                        clear_owner_requests=current['owner_user_id'] is not None,
                    )
                    return {'outcome': 'completed', 'account': None}
            else:
                updated = update(conn, 'psn_accounts', account_id, {
                    'updated_at': now, 'agent_action': None, 'agent_action_until': None,
                })
                audit_event(conn, 'psn.account_operation_recovered', 'psn_accounts', account_id,
                            details={'action': action, 'outcome': 'released', 'agent_status': agent_status})
                return {'outcome': 'released', 'account': _public_account(updated)}
    if diverged_error is not None:
        if raise_on_error:
            raise diverged_error
        return {'outcome': 'diverged', 'account': None}
    return {'outcome': 'unverified', 'account': None}


def reconcile_pending_actions(*, account_ids=None, grace_seconds: int = RECONCILE_GRACE_SECONDS,
                              limit: int = RECONCILE_BATCH_LIMIT,
                              max_seconds: float | None = RECONCILE_BATCH_BUDGET_SECONDS) -> int:
    """Reconcilia operações PSN expiradas em lote com orçamento de tempo por ciclo."""
    if account_ids is None:
        with tx() as conn:
            account_ids = due_recovery_ids(conn, grace_seconds=grace_seconds, limit=limit)
    deadline = (time.monotonic() + max_seconds) if max_seconds is not None else None
    recovered = 0
    for processed, account_id in enumerate(account_ids):
        if deadline is not None and processed > 0 and time.monotonic() >= deadline:
            log.warning('psn_action_recovery_budget_exhausted processed=%d total=%d',
                        processed, len(account_ids))
            break
        try:
            result = reconcile_account_action(account_id, grace_seconds=grace_seconds, raise_on_error=False)
            if result.get('outcome') in ('completed', 'released'):
                recovered += 1
        except Exception:
            log.exception('Falha ao reconciliar operação pendente da conta PSN %s', account_id)
    return recovered


def _send_agent(target: tuple[str, str], suffix: str, payload: dict | None = None, method='POST') -> dict:
    base, token = target
    url = base + suffix
    linking = suffix.startswith(('/login/', '/app-link/'))
    request_timeout = RECONCILE_HTTP_TIMEOUT if method == 'GET' and suffix == '' else 65
    kwargs: dict = {'headers': {'Authorization': f'Bearer {token}'}}
    if method != 'GET':
        kwargs['json'] = payload if payload is not None else {}
    try:
        response = endpoint_http.request(method, url, agent=True, timeout=request_timeout, **kwargs)
    except httpx.HTTPError:
        if linking:
            raise psn_oauth.unavailable() from None
        raise AppError(502, 'agent_unreachable', 'O agente não respondeu. Confira se o programa está executando no PC.') from None
    if linking:
        if response.status_code == 429:
            raise psn_oauth.rate_limited(response)
        if not (response.is_success or 400 <= response.status_code < 500):
            raise psn_oauth.unavailable()
    data = psn_oauth.json_object(response)
    if data is None:
        if linking:
            raise psn_oauth.unavailable()
        raise AppError(502, 'agent_invalid_response', 'O agente devolveu uma resposta inválida.')
    if not response.is_success:
        if suffix.startswith('/login/'):
            code = data.get('code')
            if response.status_code == 409 and code == 'login_expired':
                raise conflict('login_expired', 'Inicie o login Sony novamente.')
            if response.status_code == 422 and code == 'psn_token_expired':
                raise unprocessable('psn_token_expired', 'A autorização expirou ou já foi usada. Inicie o login Sony novamente.')
            if response.status_code == 422 and code == 'psn_login_failed':
                raise unprocessable('psn_login_failed', 'Não foi possível concluir. Confira a URL de retorno da Sony e tente novamente.')
            if response.status_code == 422 and code == 'psn_account_error':
                message = data.get('message')
                if isinstance(message, str) and 0 < len(message) <= 500 and '<' not in message and '>' not in message:
                    raise unprocessable('psn_account_error', message)
                raise unprocessable('psn_account_error', 'Verifique a conta PSN no ConsoleAgent antes de refazer o vínculo.')
            raise unprocessable('psn_login_failed',
                                'O ConsoleAgent recusou o vínculo. Verifique a conta PSN e inicie o login novamente.')
        message = str(data.get('message') or 'Ocorreu uma falha no agente.')[0:500]
        raise AppError(response.status_code if 400 <= response.status_code < 500 else 502,
                       str(data.get('code') or 'agent_error')[:80], message)
    return data


def _deny_owner_account(account_id: uuid.UUID, p: Principal = Depends(ADMIN)) -> None:
    """Conta PSN de proprietário: a equipe só consulta. Quem escreve é o dono, pelas rotas /owner."""
    with tx() as conn:
        row = one(conn, 'select owner_user_id from psn_accounts where id=%s', (account_id,))
        if row and owner_program.is_active_owner(conn, row['owner_user_id']):
            raise forbidden('Esta conta PSN é do proprietário. A equipe só pode consultar.')


OWNER_ACCOUNT_READ_ONLY = [Depends(_deny_owner_account)]


def _moderate_owner_account(conn, account_id, owner_user_id, p: Principal, action: str | None) -> None:
    """Única exceção ao "só consulta": o superadministrador desativa, reativa ou recupera a conta do proprietário
    (conter incidente e destravar conta desativada). `action` None = qualquer outra escrita. Fica auditado."""
    if not owner_program.is_active_owner(conn, owner_user_id):
        return
    if action is None or not p.has('superadmin'):
        raise forbidden('Esta conta PSN é do proprietário. A equipe só pode consultar.')
    audit_event(conn, 'psn.account_owner_moderated', 'psn_accounts', account_id,
                details={'action': action, 'owner_user_id': str(owner_user_id)})


@router.get('')
def list_accounts(p: Principal = Depends(OPERATOR)):
    with tx() as conn:
        if not p.has('admin'):
            return jsonable(all_(conn, '''select a.id, a.status, a.last_check_at,
                coalesce(l.state,'incomplete') app_link_status from psn_accounts a
                left join psapp_links l on l.psn_account_id=a.id order by a.id'''))
        rows = all_(conn, '''select p.id, p.agent_id, p.owner_user_id, a.name agent_name, p.label, p.online_id, case when p.multiplayer_guest then null else p.account_id end account_id, p.status,
                                    p.last_check_at, p.last_error, p.created_at, p.updated_at, p.agent_action, p.agent_action_until,
                                    coalesce(l.state,'incomplete') app_link_status,
                                    coalesce(l.cleanup_pending,false) app_link_cleanup_pending,
                                    (p.sony_tested_at is not null) sony_tested,
                                    exists(select 1 from users u join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
                                           join roles r on r.id=ra.role_id and r.code='owner'
                                           where u.id=p.owner_user_id and u.deleted_at is null) owner_active,
                                    ''' + psn_link_gates.recorded_sql('p', 'l') + ''',
                                    array(select distinct pl.code from console_connection_configs cfg
                                          join consoles c on c.id=cfg.console_id and c.deleted_at is null
                                          join platforms pl on pl.id=c.platform_id
                                          where cfg.psn_account_id=p.id and pl.code in ('PS4', 'PS5')
                                          order by pl.code) platforms
                             from psn_accounts p left join console_agents a on a.id=p.agent_id
                             left join psapp_links l on l.psn_account_id=p.id
                             order by a.name, p.label''')
        return jsonable(psn_link_gates.finish_rows(conn, rows))


@router.get('/{account_id}/app-link/notice')
def app_link_notice(account_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    return psapp_flow.notice_for(p, account_id)


@router.post('/{account_id}/app-link/start', dependencies=OWNER_ACCOUNT_READ_ONLY)
def start_app_link(account_id: uuid.UUID, body: ps_app_link.StartIn, p: Principal = Depends(ADMIN)):
    return psapp_flow.start(p, account_id, body)


@router.get('/{account_id}/games')
def account_games(account_id: uuid.UUID, console_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    return jsonable(psapp_inventory.games(p, account_id, console_id))


@router.post('/{account_id}/games/refresh', dependencies=OWNER_ACCOUNT_READ_ONLY)
def refresh_account_games(account_id: uuid.UUID, console_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    return jsonable(psapp_inventory.games(p, account_id, console_id, refresh=True))


class RegisterGameIn(BaseModel):
    code: str = Field(min_length=9, max_length=14)
    game_id: uuid.UUID | None = None
    title: str = Field(default='', max_length=120)
    slug: str | None = Field(default=None, max_length=100)
    short_description: str = Field(default='', max_length=300)
    description: str = Field(default='', max_length=5000)
    cover_url: str | None = Field(default=None, max_length=500)
    banner_url: str | None = Field(default=None, max_length=500)
    trailer_url: str | None = Field(default=None, max_length=500)
    trailer_licensed: bool = False
    age_rating: str | None = None
    release_date: date | None = None
    requirements: str = Field(default='', max_length=500)
    min_minutes: int = Field(default=10, ge=10)
    max_minutes: int = Field(default=120, ge=1)
    featured_manual: bool = False
    featured_rank: int | None = Field(default=None, ge=1, le=10000)
    image_rights_notes: str = Field(default='', max_length=500)
    stream_rights_allowed: bool = False
    is_coming_soon: bool = False
    platform_codes: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(default_factory=list, max_length=10)
    genres: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(default_factory=list, max_length=30)


@router.post('/{account_id}/games/register', status_code=201, dependencies=OWNER_ACCOUNT_READ_ONLY)
def register_installed_game(account_id: uuid.UUID, console_id: uuid.UUID, body: RegisterGameIn,
                            p: Principal = Depends(ADMIN)):
    """Jogo instalado sem cadastro: cria o jogo completo (rascunho) ou usa um existente e grava o código no console."""
    with tx(p.user_id) as conn:
        psapp_inventory._authorize(conn, p, account_id, False)
        selected = psapp_inventory._console_context(conn, console_id)
        if not selected or str(selected['psn_account_id']) != str(account_id):
            raise not_found()
        return jsonable(psapp_inventory.register_installed_game(
            conn,
            p,
            console_id,
            body.code,
            game_id=body.game_id,
            title=body.title,
            slug=body.slug,
            short_description=body.short_description,
            description=body.description,
            cover_url=body.cover_url,
            banner_url=body.banner_url,
            trailer_url=body.trailer_url,
            trailer_licensed=body.trailer_licensed,
            age_rating=body.age_rating,
            release_date=body.release_date,
            requirements=body.requirements,
            min_minutes=body.min_minutes,
            max_minutes=body.max_minutes,
            featured_manual=body.featured_manual,
            featured_rank=body.featured_rank,
            image_rights_notes=body.image_rights_notes,
            stream_rights_allowed=body.stream_rights_allowed,
            is_coming_soon=body.is_coming_soon,
            platform_codes=body.platform_codes,
            genres=body.genres,
        ))


@router.post('/{account_id}/app-link/identify', dependencies=OWNER_ACCOUNT_READ_ONLY)
def identify_app_link(account_id: uuid.UUID, body: psapp_flow.IdentifyIn, p: Principal = Depends(ADMIN)):
    return jsonable(psapp_flow.identify(p, account_id, body))


@router.post('/{account_id}/app-link/confirm', dependencies=OWNER_ACCOUNT_READ_ONLY)
def confirm_app_link(account_id: uuid.UUID, body: psapp_flow.ConfirmIn, p: Principal = Depends(ADMIN)):
    return jsonable(psapp_flow.confirm(p, account_id, body))


@router.post('/{account_id}/app-link/revoke', dependencies=OWNER_ACCOUNT_READ_ONLY)
def revoke_app_link(account_id: uuid.UUID, body: psapp_flow.ProofIn, p: Principal = Depends(ADMIN)):
    return jsonable(psapp_flow.revoke(p, account_id, body))


@router.get('/{account_id}/app-link/state')
def state_app_link(account_id: uuid.UUID, action: Literal['link', 'revoke'] = 'link',
                   authorization: str = Header(alias='X-PSApp-Authorization', min_length=20, max_length=128),
                   p: Principal = Depends(ADMIN)):
    return jsonable(psapp_flow.status(p, account_id, authorization, action))


@router.post('', status_code=201)
def create_account(body: NewAccount, p: Principal = Depends(ADMIN)):
    label = body.label.strip()
    if len(label) < 2:
        raise unprocessable('invalid_label', 'Informe um rótulo com pelo menos dois caracteres.')
    with tx() as conn:
        if body.multiplayer_guest:
            if not p.has('superadmin') or not p.mfa_enabled or not p.mfa_verified:
                raise forbidden()
            multiplayer.require_access(conn, p.user_id)
        _agent(conn, body.agent_id)
        if one(conn, 'select 1 from psn_accounts where agent_id=%s and lower(label)=lower(%s)',
               (body.agent_id, label)):
            raise conflict('label_taken', 'Já existe uma conta PSN com esse rótulo neste agente.')
        row = insert(conn, 'psn_accounts', {'label': label, 'agent_id': body.agent_id,
                                           'created_by': p.user_id, 'multiplayer_guest': body.multiplayer_guest})
        audit_event(conn, 'psn.account_created', 'psn_accounts', row['id'])
        return _public_account(row)


@router.patch('/{account_id}')
def change_account(account_id: uuid.UUID, body: ChangeAccount, p: Principal = Depends(ADMIN)):
    values = body.model_dump(exclude_unset=True, exclude_none=True)
    if 'status' in values and values['status'] not in ('disabled', 'pending'):
        raise unprocessable('invalid_status', 'Somente desativar ou redefinir para pendente é permitido manualmente.')
    if 'label' in values:
        values['label'] = values['label'].strip()
        if len(values['label']) < 2:
            raise unprocessable('invalid_label', 'Informe um rótulo com pelo menos dois caracteres.')
    def prepare_change():
        with tx(getattr(p, 'user_id', None)) as conn:
            row = _account(conn, account_id, lock=True, allow_operation='status' in values)
            _moderate_owner_account(conn, account_id, row.get('owner_user_id'), p,
                                    values['status'] if set(values) == {'status'} else None)
            if 'label' in values and values['label'] != row['label']:
                if one(conn, 'select 1 from psn_accounts where agent_id=%s and lower(label)=lower(%s) and id<>%s',
                       (row['agent_id'], values['label'], account_id)):
                    raise conflict('label_taken', 'Já existe uma conta PSN com esse rótulo neste agente.')
            if values.get('status') == 'disabled' and row.get('owner_user_id'):
                by_owner = str(row['owner_user_id']) == str(getattr(p, 'user_id', None))
                audit_event(conn, 'psn.account_disable_requested', 'psn_accounts', account_id, details={'by': 'owner' if by_owner else 'team'})
            if row['agent_id'] is not None and 'status' in values and not row.get('multiplayer_guest'):
                target = _agent_target(conn, row)
                lease = _claim_agent_action(conn, row, values['status'])
                return target, lease, None
            return None, None, _save_account_change(conn, account_id, values)

    for attempt in range(3):
        try:
            target, lease, saved = prepare_change()
            break
        except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
            if attempt == 2:
                raise conflict('psn_operation_busy', 'A conta está em alteração. Tente novamente.') from None
            time.sleep(0.05)
    if target is None:
        return saved
    _execute_agent_action(account_id, target, '/disable' if values['status'] == 'disabled' else '/enable', lease)
    try:
        with tx() as conn:
            _check_action(conn, account_id, lease)
            return _save_account_change(conn, account_id, values)
    except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
        # O agente pode já ter executado: não repetir a chamada; a operação fica recuperável pela concessão.
        raise conflict('psn_operation_pending', 'Operação em recuperação. Aguarde e tente novamente.') from None


# Card 511: quem desativou fica na auditoria. Sem registro (contas antigas ou histórico expirado) vale como equipe.
TEAM_DISABLED_MESSAGE = 'Esta conta foi desativada pela equipe. Fale com a equipe para reativar.'


def disabled_by_team_sql(alias: str) -> str:
    """Coluna `disabled_by_team`: conta desativada cujo último pedido de desativação não foi do próprio dono."""
    return f"""({alias}.status='disabled' and coalesce((select d.details->>'by' from audit_logs d
                 where d.action='psn.account_disable_requested' and d.table_name='psn_accounts' and d.record_id={alias}.id::text
                 order by d.occurred_at desc, d.id desc limit 1), 'team') <> 'owner') disabled_by_team"""


def reactivate_owner_account(account_id, owner_user_id: str) -> dict:
    """Card 511: o proprietário reativa a própria conta desativada; ela volta a pedir o login Sony."""
    target = lease = None
    with tx(owner_user_id) as conn:
        row = _account(conn, account_id, lock=True, owner_user_id=owner_user_id, allow_operation=True)
        if row['agent_action'] not in (None, 'pending'):
            raise conflict('psn_operation_pending', 'Existe uma operação pendente para a conta PSN.')
        if row['status'] != 'disabled':
            raise conflict('account_not_disabled', 'Esta conta PSN não está desativada.')
        if one(conn, f'select {disabled_by_team_sql("a")} from psn_accounts a where a.id=%s', (account_id,))['disabled_by_team']:
            raise conflict('psn_disabled_by_team', TEAM_DISABLED_MESSAGE)
        audit_event(conn, 'psn.account_owner_reactivated', 'psn_accounts', account_id)
        # Invalida antes de falar com o agente: vale mesmo se a operação precisar ser recuperada depois.
        update(conn, 'psn_accounts', account_id, {'credentials_enc': None, 'sony_tested_at': None,
                                                  'login_started_at': None, 'last_error': RELOGIN_REQUIRED})
        if row['agent_id'] is None or row.get('multiplayer_guest'):
            return _save_account_change(conn, account_id, {'status': 'pending'})
        target = _agent_target(conn, row)
        lease = _claim_agent_action(conn, row, 'pending')
    _execute_agent_action(account_id, target, '/enable', lease)
    with tx(owner_user_id) as conn:
        _check_action(conn, account_id, lease)
        return _save_account_change(conn, account_id, {'status': 'pending'})


def _save_account_change(conn, account_id, values):
    updated = update(conn, 'psn_accounts', account_id, {
        **values, 'updated_at': datetime.now(timezone.utc), 'agent_action': None, 'agent_action_until': None,
    })
    audit_event(conn, 'psn.account_changed', 'psn_accounts', account_id, details={'fields': sorted(values)})
    return _public_account(updated)


@router.post('/{account_id}/recover')
def recover_account_operation(account_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        row = one(conn, 'select owner_user_id from psn_accounts where id=%s', (account_id,))
        if row:
            _moderate_owner_account(conn, account_id, row['owner_user_id'], p, 'recover')
    result = reconcile_account_action(account_id, grace_seconds=0, raise_on_error=True)
    return {'ok': True, **result}


@router.delete('/{account_id}', dependencies=OWNER_ACCOUNT_READ_ONLY)
def remove_account(account_id: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    return remove_account_record(account_id, body.reason)


def remove_account_record(account_id, reason, *, owner_id=None):
    target = lease = None
    with tx() as conn:
        row = _account(conn, account_id, lock=True, owner_user_id=owner_id, allow_operation=True, allow_guest_cleanup=True)
        used = all_(conn, '''select c.code, c.name from console_connection_configs cfg
                             join consoles c on c.id=cfg.console_id
                             where cfg.psn_account_id=%s and c.deleted_at is null order by c.code''', (account_id,))
        if used:
            codes = ', '.join(console['name' if owner_id else 'code'] for console in used)
            raise conflict('account_in_use', f'Desvincule a conta PSN dos consoles ({codes}) antes de excluir a conta.')
        if row['agent_id'] is not None and not row.get('multiplayer_guest'):
            try:
                target = _agent_target(conn, row)
            except AppError:
                if owner_id is None:
                    raise
        if target is None:
            _delete_account_record(conn, account_id, reason, owner_id)
            return {'ok': True}
        lease = _claim_agent_action(conn, row, 'delete')
    _execute_agent_action(account_id, target, '', lease, method='DELETE', best_effort=owner_id is not None)
    with tx() as conn:
        _check_action(conn, account_id, lease)
        _delete_account_record(conn, account_id, reason, owner_id)
    return {'ok': True}


def _delete_account_record(conn, account_id, reason, owner_id, *, clear_owner_requests: bool = False):
    if owner_id is not None or clear_owner_requests:
        conn.execute('update consoles set owner_requested_psn_account_id=null where owner_requested_psn_account_id=%s', (account_id,))
    clear_deleted_console_bindings(conn, account_id)
    psapp_cleanup.schedule(conn, account_id)  # antes do delete: o vínculo cai em cascata
    audit_event(conn, 'owner.psn_account_deleted' if owner_id else 'psn.account_deleted',
                'psn_accounts', account_id, reason=reason)
    conn.execute('delete from psn_accounts where id=%s', (account_id,))


def clear_deleted_console_bindings(conn, account_id):
    # O método Remote Play pela internet exige PSN mesmo em um cadastro já excluído.
    conn.execute('''update console_connection_configs cfg
                    set psn_account_id=null, psn_device_uid=null,
                        method='unconfigured', connection_status='unconfigured'
                    from consoles c
                    where cfg.console_id=c.id and c.deleted_at is not null and cfg.psn_account_id=%s''', (account_id,))


@router.post('/{account_id}/login/start', dependencies=OWNER_ACCOUNT_READ_ONLY)
def start_login(account_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    return start_account_login(account_id, actor_user_id=p.user_id if isinstance(p, Principal) and p.has('superadmin') and p.mfa_enabled and p.mfa_verified else None)


def _ready_account(account_id, owner_user_id, disabled_message):
    """Valida a conta e devolve (linha, agente) sem manter a transação aberta durante a chamada ao agente."""
    with tx() as conn:
        row = _account(conn, account_id, owner_user_id=owner_user_id)
        if row['status'] == 'disabled':
            raise conflict('account_disabled', disabled_message)
        return row, _agent_target(conn, row)


def _locked_account(conn, account_id, owner_user_id, disabled_message):
    """Relê com trava antes de gravar: a conta pode ter sido desativada/excluída durante a chamada ao agente."""
    row = _account(conn, account_id, lock=True, owner_user_id=owner_user_id)
    if row['status'] == 'disabled':
        raise conflict('account_disabled', disabled_message)
    return row


def start_account_login(account_id: uuid.UUID, owner_user_id: str | None = None, *, actor_user_id=None):
    if (server := _server_login_account(account_id, owner_user_id, psn_link_gates.DISABLED_MESSAGE, actor_user_id=actor_user_id)):
        with tx() as conn:
            conn.execute('update psn_accounts set login_started_at=now() where id=%s', (server['id'],))
            audit_event(conn, 'psn.login_started', 'psn_accounts', account_id, details={'via': 'server'})
        return {'login_url': psn_oauth.login_url(),
                'message': 'Abra a página Sony, entre na conta e cole a URL final aqui em até 10 minutos.'}
    row, target = _ready_account(account_id, owner_user_id, psn_link_gates.DISABLED_MESSAGE)
    if row.get('multiplayer_guest'):
        raise conflict('multiplayer_guest_owner_login', 'O proprietário deve iniciar o login da conta B.')
    response = _send_agent(target, '/login/start', {'label': row['label']})
    with tx() as conn:
        _account(conn, account_id, owner_user_id=owner_user_id)
        audit_event(conn, 'psn.login_started', 'psn_accounts', account_id)
    return {'login_url': response['login_url'], 'message': response.get('message', '')}


def _server_login_account(account_id, owner_user_id, disabled_message, *, actor_user_id=None):
    """O login do proprietário usa o servidor, independentemente do vínculo com o agente."""
    if owner_user_id is None and actor_user_id is None:
        return None
    with tx() as conn:
        row = _account(conn, account_id, owner_user_id=owner_user_id)
        if owner_user_id is None and not row.get('multiplayer_guest'):
            return None
        if row.get('multiplayer_guest'):
            multiplayer.require_access(conn, owner_user_id or actor_user_id)
        if row['status'] == 'disabled':
            raise conflict('account_disabled', disabled_message)
        return row


def _store_server_credentials(conn, account_id, credentials: dict, profile: dict, *, tested: bool = False):
    """tested=True só no teste do login Sony bem-sucedido; um novo login zera o aceite até novo teste."""
    updated = update(conn, 'psn_accounts', account_id, {
        'credentials_enc': security.encrypt(json.dumps({**credentials, **profile})),
        'online_id': profile.get('online_id'), 'account_id': profile.get('account_id'), 'status': 'linked',
        'last_error': '', 'last_check_at': datetime.now(timezone.utc), 'login_started_at': None,
        'sony_tested_at': datetime.now(timezone.utc) if tested else None})
    return _public_account(updated)


def push_server_credentials(account_id) -> bool:
    """Repassa ao cofre do agente o login Sony guardado no servidor e o apaga daqui.

    Chamado antes dos testes; falhas deixam o
    acesso cifrado no banco para nova tentativa."""
    with tx() as conn:
        row = one(conn, 'select * from psn_accounts where id=%s', (account_id,))
        if not row or row['agent_id'] is None or not row['credentials_enc']:
            return False
        target = _agent_target(conn, row)
        credentials = json.loads(security.decrypt(row['credentials_enc']))
    _send_agent(target, '/import/credentials', {'label': row['label'], **credentials})
    with tx() as conn:
        conn.execute('update psn_accounts set credentials_enc=null where id=%s and credentials_enc=%s',
                     (account_id, row['credentials_enc']))
        audit_event(conn, 'psn.credentials_pushed', 'psn_accounts', account_id, details={'agent_id': str(row['agent_id'])})
    return True


@router.post('/{account_id}/login/finish', dependencies=OWNER_ACCOUNT_READ_ONLY)
def finish_login(account_id: uuid.UUID, body: FinishLogin, p: Principal = Depends(ADMIN)):
    return finish_account_login(account_id, body, actor_user_id=p.user_id if isinstance(p, Principal) and p.has('superadmin') and p.mfa_enabled and p.mfa_verified else None)


def finish_account_login(account_id: uuid.UUID, body: FinishLogin, owner_user_id: str | None = None, *, actor_user_id=None):
    message = psn_link_gates.DISABLED_MESSAGE
    if (server := _server_login_account(account_id, owner_user_id, message, actor_user_id=actor_user_id)):
        started = server['login_started_at']
        if started is None or (datetime.now(timezone.utc) - started).total_seconds() > 600:
            raise conflict('login_expired', 'Clique em "Fazer login Sony" de novo (prazo: 10 minutos).')
        credentials, profile = psn_oauth.login(body.redirect_url)
        for attempt in range(3):
            try:
                with tx() as conn:
                    locked = _locked_account(conn, account_id, owner_user_id, message)
                    if locked.get('multiplayer_guest'):
                        multiplayer.require_access(conn, owner_user_id or actor_user_id)
                        if locked['login_started_at'] != started:
                            raise conflict('login_expired', 'Inicie o login novamente.')
                        normalized = profile_policy.normalize_account(profile.get('account_id'))
                        updated = update(conn, 'psn_accounts', account_id, {
                            'credentials_enc': None, 'online_id': None, 'account_id': normalized,
                            'status': 'linked', 'last_error': '', 'last_check_at': datetime.now(timezone.utc),
                            'login_started_at': None, 'sony_tested_at': datetime.now(timezone.utc)})
                    else:
                        updated = _store_server_credentials(conn, account_id, credentials, profile)
                    audit_event(conn, 'psn.login_linked', 'psn_accounts', account_id, details={'via': 'server'})
                return _public_account(updated)
            except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure):
                if attempt == 2:
                    raise conflict('psn_operation_busy', 'A conta está em alteração. Tente novamente.') from None
                time.sleep(0.05)
    row, target = _ready_account(account_id, owner_user_id, message)
    if row.get('multiplayer_guest'):
        raise conflict('multiplayer_guest_owner_login', 'O proprietário deve concluir o login da conta B.')
    response = _send_agent(target, '/login/finish', {'label': row['label'], 'redirect_url': body.redirect_url})
    with tx() as conn:
        _locked_account(conn, account_id, owner_user_id, message)
        profile = response['account']
        updated = update(conn, 'psn_accounts', account_id, {'online_id': profile.get('online_id'),
                         'account_id': profile.get('account_id'), 'status': 'linked', 'credentials_enc': None,
                         'last_error': '', 'last_check_at': datetime.now(timezone.utc), 'sony_tested_at': None})
        audit_event(conn, 'psn.login_linked', 'psn_accounts', account_id)
        return _public_account(updated)


@router.post('/{account_id}/test', dependencies=OWNER_ACCOUNT_READ_ONLY)
def test_account(account_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    return test_account_login(account_id)


def test_account_login(account_id: uuid.UUID, owner_user_id: str | None = None):
    message = psn_link_gates.DISABLED_MESSAGE
    with tx() as conn:
        account = _account(conn, account_id, owner_user_id=owner_user_id)
        if account.get('multiplayer_guest'):
            return {'ok': account['status'] == 'linked' and bool(account['account_id']),
                    'message': 'Login da conta B concluído.' if account['status'] == 'linked' and account['account_id'] else 'Conclua o login Sony da conta B.'}
        if account['last_error'] == RELOGIN_REQUIRED:
            return {'ok': False, 'message': RELOGIN_REQUIRED}
    if (server := _server_login_account(account_id, owner_user_id, message)) and server['agent_id'] is None:
        if not server['credentials_enc']:
            return {'ok': False, 'message': 'Faça o login Sony desta conta primeiro.'}
        saved = json.loads(security.decrypt(server['credentials_enc']))
        try:
            credentials, profile = psn_oauth.refresh(saved.get('refresh_token') or '')
        except AppError as e:
            if e.code != 'psn_token_expired':
                raise
            with tx() as conn:
                _locked_account(conn, account_id, owner_user_id, message)
                update(conn, 'psn_accounts', account_id, {'status': 'expired', 'credentials_enc': None, 'last_error': e.message, 'sony_tested_at': None})
            return {'ok': False, 'message': e.message}
        with tx() as conn:
            _locked_account(conn, account_id, owner_user_id, message)
            _store_server_credentials(conn, account_id, credentials, profile, tested=True)
            audit_event(conn, 'psn.token_validated', 'psn_accounts', account_id, details={'via': 'server'})
        return {'ok': True, 'message': 'Conta verificada na Sony.'}
    with tx() as conn:   # conta já no agente com acesso pendente de repasse
        pending = one(conn, 'select credentials_enc from psn_accounts where id=%s', (account_id,))
    if pending and pending['credentials_enc']:
        push_server_credentials(account_id)
    _, target = _ready_account(account_id, owner_user_id, message)
    try:
        response = _send_agent(target, '/test')
    except AppError as e:
        if e.code != 'psn_token_expired':
            raise
        with tx() as conn:
            _locked_account(conn, account_id, owner_user_id, message)
            update(conn, 'psn_accounts', account_id, {'status': 'expired', 'last_error': e.message, 'sony_tested_at': None})
            audit_event(conn, 'psn.token_expired', 'psn_accounts', account_id)
        return {'ok': False, 'message': e.message}
    with tx() as conn:
        _locked_account(conn, account_id, owner_user_id, message)
        profile = response['account']
        update(conn, 'psn_accounts', account_id, {'online_id': profile.get('online_id'),
               'account_id': profile.get('account_id'), 'status': 'linked', 'last_error': '',
               'last_check_at': datetime.now(timezone.utc), 'sony_tested_at': datetime.now(timezone.utc)})
        audit_event(conn, 'psn.token_validated', 'psn_accounts', account_id)
        return {'ok': True, 'message': response.get('message', 'Conta verificada na Sony.')}


@router.get('/options')
def import_options(p: Principal = Depends(ADMIN)):
    return {'chiaki_import_enabled': settings.psn_chiaki_import_enabled}


@router.post('/{account_id}/import/chiaki', dependencies=OWNER_ACCOUNT_READ_ONLY)
def import_chiaki(account_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    if not settings.psn_chiaki_import_enabled:
        raise forbidden('A importação do Chiaki está desabilitada.', code='chiaki_import_disabled')
    with tx() as conn:
        row = _account(conn, account_id, lock=True)
        target = _agent_target(conn, row)
    response = _send_agent(target, '/import/chiaki', {'label': row['label']})
    with tx() as conn:
        if response.get('ok') and isinstance(response.get('account'), dict):
            account = response['account']
            _locked_account(conn, account_id, None, psn_link_gates.DISABLED_MESSAGE)
            if account.get('account_id'):
                update(conn, 'psn_accounts', account_id, {'account_id': account['account_id']})
        audit_event(conn, 'psn.chiaki_credentials_imported', 'psn_accounts', account_id)
    return {'ok': response.get('ok', False), 'message': response.get('message', '')}


@router.post('/{account_id}/devices', dependencies=OWNER_ACCOUNT_READ_ONLY)
def list_devices(account_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        row = _account(conn, account_id)
        # Cards 386/387: a consulta é a 3ª etapa do vínculo e o servidor a recusa fora de ordem (sem bypass pela API).
        psn_link_gates.require_query_ready(conn, account_id)
        target = _agent_target(conn, row)
    # Consulta PS5 na PSN; NÃO garante conexão, vídeo, áudio ou holepunch.
    response = _send_agent(target, '/devices')
    devices = response.get('devices')
    if isinstance(devices, list) and any(isinstance(d, dict) and d.get('platform') == 'PS5'
                                         and d.get('remoteplay_enabled') is True for d in devices):
        with tx() as conn:
            _account(conn, account_id, lock=True)
            psn_link_gates.require_query_ready(conn, account_id)   # reteste Sony / novo vínculo durante a consulta
            psn_link_gates.record_ps5_query(conn, account_id)
    return response


def query_ps5_devices(account_id, owner_user_id: str, console_id=None) -> dict:
    """Consulta PS5 da conta do proprietário (etapa final do vínculo). Nunca devolve DUID nem credenciais."""
    from ..services import ps5_selection
    from ..services.ps5_discovery import _RefreshedDiscoveryFailure, _server_devices
    with tx() as conn:
        row = _account(conn, account_id, owner_user_id=owner_user_id)
        psn_link_gates.require_query_ready(conn, account_id)
        creds = row['credentials_enc']
        target = None if creds else _agent_target(conn, row)
    try:
        if creds:
            devices, refreshed = _server_devices(creds)
            if refreshed:   # CAS: um novo login concorrente nunca é sobrescrito
                with tx() as conn:
                    conn.execute('update psn_accounts set credentials_enc=%s where id=%s and credentials_enc=%s',
                                 (refreshed, account_id, creds))
        else:
            devices = _send_agent(target, '/devices').get('devices')
    except _RefreshedDiscoveryFailure as error:
        with tx() as conn:
            conn.execute('update psn_accounts set credentials_enc=%s where id=%s and credentials_enc=%s',
                         (error.credentials_enc, account_id, creds))
        raise AppError(502, 'ps5_query_failed', 'Não foi possível consultar o PS5 agora. Tente novamente.') from None
    except AppError as error:
        if error.code == 'ps5_discovery_failed':
            raise AppError(502, 'ps5_query_failed', 'Não foi possível consultar o PS5 agora. Tente novamente.') from None
        raise
    if not isinstance(devices, list) or len(devices) > 30:
        raise AppError(502, 'ps5_query_failed', 'Não foi possível consultar o PS5 agora. Tente novamente.')
    found = []
    with tx() as conn:
        for index, device in enumerate(d for d in devices if isinstance(d, dict) and d.get('platform') == 'PS5'):
            name = str(device.get('name') or f'PS5 {index + 1}')[:80]
            enabled = device.get('remoteplay_enabled') is True
            item = {'name': name, 'remoteplay_enabled': enabled, 'message': None}
            duid = device.get('duid')
            if enabled and console_id is not None and isinstance(duid, str):
                # Mesmas mensagens do cadastro (PR 515): o aparelho pode já ser da plataforma ou de outro titular.
                code = ps5_selection.diagnose_selection(conn, console_id, account_id, duid)
                item['message'] = ps5_selection.selection_message(code)
            elif not enabled:
                item['message'] = 'Ative o Remote Play (Uso Remoto) nas configurações deste PS5 e consulte de novo.'
            found.append(item)
        # Só vale como consulta se houver PS5 com Remote Play ligado; recheca os gates (reteste Sony concorrente).
        queried = any(item['remoteplay_enabled'] for item in found)
        if queried:
            _account(conn, account_id, owner_user_id=owner_user_id, lock=True)
            psn_link_gates.require_query_ready(conn, account_id)
            psn_link_gates.record_ps5_query(conn, account_id)
    return {'devices': found, 'queried': queried}


@router.post('/{account_id}/devices/ps4-lan', dependencies=OWNER_ACCOUNT_READ_ONLY)
def discover_ps4(account_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        row = _account(conn, account_id)
        target = _agent_target(conn, row)
    return _send_agent(target, '/devices/ps4-lan')


@router.post('/{account_id}/diagnose/ps4-psn', dependencies=OWNER_ACCOUNT_READ_ONLY)
def diagnose_ps4_psn(account_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        row = _account(conn, account_id)
        if row['status'] != 'linked':
            raise conflict('account_not_linked', 'Vincule e valide a conta PSN antes de iniciar o diagnóstico.')
        target = _agent_target(conn, row)
    return _send_agent(target, '/diagnose/ps4-psn')
