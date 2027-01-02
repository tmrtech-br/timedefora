"""Card 597 (S1): rotas do próprio streamer. A pessoa vem sempre da sessão; nenhuma rota recebe id de pessoa."""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from ..core import security, timeutil
from ..core.context import actor_ip_var
from ..core.db import audit_event, insert, one, tx
from ..core.deps import Principal, verified_user
from ..core.errors import AppError, forbidden, unprocessable
from ..services import notifications, refund_receipts, retained_values, streamer_dashboard, streamer_link, streamer_partnership, streamer_retention, streamer_terms, streamers
from .common import jsonable

router = APIRouter(prefix='/streamer', tags=['streamer'])


def _linked_streamer(p: Principal, *, allow_paused: bool = False) -> tuple[Principal, dict]:
    """Somente a própria pessoa vinculada, com aceite da versão vigente."""
    streamer_link._require_personal(p)
    with tx() as conn:
        streamer_terms.promote(conn)
        mine = streamer_link.linked(conn, p.user_id)
        if not mine:
            raise forbidden('Sua conta não está vinculada a um cadastro de streamer.', code='streamer_not_linked')
        if mine['status'] != 'active' and not (allow_paused and mine['status'] == 'paused') and not one(conn, '''select 1 where
            exists (select 1 from coupon_redemptions where streamer_id=%s)
            or exists (select 1 from streamer_commissions where streamer_id=%s)
            or exists (select 1 from streamer_payouts where streamer_id=%s)''', (mine['id'],) * 3):
            raise forbidden('Não há histórico disponível para este cadastro.', code='streamer_no_history')
        accepted = one(conn, '''select 1 from policy_acceptances a
            join policy_documents d on d.id=a.policy_id
            where a.user_id=%s and a.context=%s and d.kind=%s and d.is_current''',
            (p.user_id, streamer_link.TERMS_CONTEXT, streamer_link.TERMS_KIND))
        if not accepted:
            raise forbidden('Aceite os termos atuais do streamer para acessar o portal.',
                            code='streamer_terms_required')
    return p, mine


def linked_streamer(p: Principal = Depends(verified_user)) -> tuple[Principal, dict]:
    return _linked_streamer(p)


class RedeemIn(BaseModel):
    model_config = ConfigDict(extra='forbid')

    code: str = Field(min_length=1, max_length=40)


class TermsAcceptIn(BaseModel):
    model_config = ConfigDict(extra='forbid')

    policy_version_id: uuid.UUID
    accepted_sections: list[int] = Field(max_length=50)
    password: str = Field(min_length=1, max_length=128)
    text_hash: str = Field(pattern=r'^[0-9a-f]{64}$')


@router.get('/access')
def access(p: Principal = Depends(verified_user)):
    with tx() as conn:
        return jsonable(streamer_link.access(conn, p))


@router.post('/redeem')
def redeem(body: RedeemIn, p: Principal = Depends(verified_user)):
    return streamer_link.redeem(p, body.code, actor_ip_var.get() or '-')


@router.post('/terms/accept')
def accept_terms(body: TermsAcceptIn, p: Principal = Depends(verified_user)):
    with tx(p.user_id) as conn:
        return streamer_link.accept_terms(conn, p, body.policy_version_id, body.accepted_sections, body.password,
                                          actor_ip_var.get(), body.text_hash)


def _period(de: date | None, ate: date | None) -> None:
    if de and ate and de > ate:
        raise unprocessable('invalid_period', 'A data inicial deve ser anterior ou igual à data final.')


@router.get('/retained')
def retained(access: tuple[Principal, dict] = Depends(linked_streamer)):
    principal, _ = access
    security.rate_limit(f'streamer-read:{principal.user_id}', 30, 60)
    with tx() as conn:
        return jsonable(retained_values.view(conn, 'streamer', principal.user_id))


@router.get('/summary')
def summary(de: date | None = None, ate: date | None = None,
            access: tuple[Principal, dict] = Depends(linked_streamer)):
    _period(de, ate)
    principal, mine = access
    security.rate_limit(f'streamer-read:{principal.user_id}', 30, 60)
    with tx() as conn:
        return jsonable(streamer_dashboard.summary(conn, principal.user_id, mine['id'], de, ate,
                                                   'owner' in principal.roles))


@router.get('/sales')
def sales(de: date | None = None, ate: date | None = None, pagina: int = Query(1, ge=1, le=1000000),
          situacao: Literal['liberada', 'retida', 'enviada', 'cancelada'] | None = None,
          access: tuple[Principal, dict] = Depends(linked_streamer)):
    _period(de, ate)
    principal, mine = access
    security.rate_limit(f'streamer-read:{principal.user_id}', 30, 60)
    with tx() as conn:
        return jsonable(streamer_dashboard.sales(conn, principal.user_id, mine['id'], de, ate, pagina, situacao,
                                                 'owner' in principal.roles))


@router.get('/refund-sales')
def refund_sales(access: tuple[Principal, dict] = Depends(linked_streamer)):
    principal, mine = access
    security.rate_limit(f'streamer-read:{principal.user_id}', 30, 60)
    with tx() as conn:
        return jsonable(refund_receipts.for_streamer(conn, mine['id']))


@router.get('/payouts')
def payouts(pagina: int = Query(1, ge=1, le=1000000),
            access: tuple[Principal, dict] = Depends(linked_streamer)):
    principal, mine = access
    security.rate_limit(f'streamer-read:{principal.user_id}', 30, 60)
    with tx() as conn:
        return jsonable(streamer_dashboard.payouts(conn, principal.user_id, mine['id'], pagina,
                                                  'owner' in principal.roles))


_PIX_TOKEN_PREFIX = 'streamer-pix:'


def _pix_code_hash(user_id, email, code):
    return _PIX_TOKEN_PREFIX + security.hmac_hex('streamer-pix', str(user_id), email, code)


def _pix_state(conn, user_id, mine):
    return {'has_pix': streamer_retention.has_pix(mine), 'pix_masked': mine['destination_masked'],
            'pix_key_type': mine['pix_key_type'], 'updated_at': mine['pix_updated_at'],
            'same_as_owner_pix': streamers.same_as_owner_pix(conn, user_id, mine['destination_enc'])}


def _pix_mfa(p):
    if not p.mfa_enabled or not p.mfa_verified:
        raise forbidden('Confirme a autenticação em dois fatores.', code='mfa_required')


def _pix_locked(conn, p, streamer_id):
    streamer_terms.promote(conn)
    # Mesma ordem de bloqueio usada na edição administrativa e na compra com cupom.
    mine = streamers._lock(conn, streamer_id)
    if str(mine['user_id']) != str(p.user_id) or mine['status'] == 'archived':
        raise forbidden('Cadastro indisponível.', code='streamer_not_linked')
    if not one(conn, '''select 1 from policy_acceptances a join policy_documents d on d.id=a.policy_id
                    where a.user_id=%s and a.context=%s and d.kind=%s and d.is_current''',
               (p.user_id, streamer_link.TERMS_CONTEXT, streamer_link.TERMS_KIND)):
        raise forbidden('Aceite os termos atuais do streamer.', code='terms_required')
    return mine


def pix_access(p: Principal = Depends(verified_user)):
    try:
        return _linked_streamer(p, allow_paused=True)
    except AppError as error:
        if error.code == 'streamer_terms_required':
            raise forbidden('Aceite os termos atuais do streamer.', code='terms_required') from error
        raise


class StreamerPixIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    pix_key_type: str = Field(max_length=16)
    pix_key: str = Field(min_length=1, max_length=140)
    current_password: str = Field(default='', max_length=128)
    confirmation_code: str = Field(default='', max_length=128)


@router.get('/pix')
def get_pix(access: tuple[Principal, dict] = Depends(pix_access)):
    p, mine = access
    with tx() as conn:
        current = one(conn, 'select destination_enc, destination_masked, pix_key_type, pix_updated_at from streamers where id=%s and user_id=%s and status<>%s',
                      (mine['id'], p.user_id, 'archived'))
        if not current:
            raise forbidden('Cadastro indisponível.', code='streamer_not_linked')
        return jsonable(_pix_state(conn, p.user_id, current))


@router.post('/pix/confirmation')
def pix_confirmation(access: tuple[Principal, dict] = Depends(pix_access)):
    p, mine = access
    _pix_mfa(p)
    security.rate_limit(f'streamer-pix-code:{p.user_id}', 3, 900)
    with tx(p.user_id) as conn:
        _pix_locked(conn, p, mine['id'])
        user = one(conn, 'select password_hash, email from users where id=%s for update', (p.user_id,))
        if not user or user['password_hash']:
            raise forbidden('Confirme sua senha atual.', code='password_required')
        now = timeutil.now()
        conn.execute('''update password_reset_tokens set invalidated_at=%s where user_id=%s
                        and token_hash like %s and used_at is null and invalidated_at is null''',
                     (now, p.user_id, _PIX_TOKEN_PREFIX + '%'))
        code = security.new_numeric_code(8)
        token = insert(conn, 'password_reset_tokens', {'user_id': p.user_id,
            'token_hash': _pix_code_hash(p.user_id, user['email'], code), 'expires_at': now + timedelta(minutes=5)})
        notifications.notify(conn, str(p.user_id), 'payout_destination_confirmation',
                             {'codigo': code, 'validade': '5 minutos'},
                             dedupe=f"streamer-pix-code:{token['id']}", in_app=False)
    notifications.process_deliveries(limit=5)
    return {'message': 'Enviamos um código de confirmação para seu e-mail.'}


@router.put('/pix')
def save_pix(body: StreamerPixIn, access: tuple[Principal, dict] = Depends(pix_access)):
    p, mine = access
    _pix_mfa(p)
    security.rate_limit(f'streamer-pix-identity:{p.user_id}', 5, 900)
    from .owner import _pix_key_ok
    key = _pix_key_ok(body.pix_key, body.pix_key_type) if body.pix_key_type in ('cpf', 'cnpj', 'email', 'phone', 'evp') else None
    if not key:
        raise unprocessable('invalid_pix_key', 'Informe uma chave Pix válida para o tipo escolhido.')
    with tx(p.user_id) as conn:
        before = _pix_locked(conn, p, mine['id'])
        from ..services.settings_store import get_settings
        factor = one(conn, 'select confirmed_at from mfa_factors where user_id=%s and confirmed_at is not null and disabled_at is null for share', (p.user_id,))
        hours = get_settings(conn).get('streamer_pix_mfa_cooldown_hours', 24)
        if type(hours) is not int or not 1 <= hours <= 720:
            hours = 24
        if not factor or factor['confirmed_at'] > timeutil.now() - timedelta(hours=hours):
            raise forbidden('Aguarde o prazo de segurança após ativar o MFA para alterar o Pix.', code='mfa_cooldown')
        user = one(conn, 'select password_hash, email from users where id=%s for update', (p.user_id,))
        if not user:
            raise forbidden()
        if user['password_hash']:
            if not body.current_password or not security.verify_password(user['password_hash'], body.current_password):
                raise forbidden('Confirme sua senha atual.', code='invalid_password')
        else:
            token = one(conn, '''select id from password_reset_tokens where user_id=%s and token_hash=%s
                        and used_at is null and invalidated_at is null and expires_at>%s for update''',
                        (p.user_id, _pix_code_hash(p.user_id, user['email'], body.confirmation_code), timeutil.now()))
            if not body.confirmation_code or not token:
                raise forbidden('Confirme o código enviado por e-mail.', code='invalid_confirmation')
            conn.execute('update password_reset_tokens set used_at=%s where id=%s', (timeutil.now(), token['id']))
        matches_before = streamers.owner_match_reasons(conn, before)
        streamers.edit(conn, before['id'], {}, (body.pix_key_type, key), False, include_owner_match=False, pix_only_self_service=True)
        current = one(conn, 'select * from streamers where id=%s', (before['id'],))
        matches_after = streamers.owner_match_reasons(conn, current)
        details = {'pix_key_type': body.pix_key_type, 'pix_masked': current['destination_masked'],
                   'changed_at': current['pix_updated_at'].isoformat()}
        if matches_before != matches_after:
            details.update(owner_match_before=matches_before, owner_match_after=matches_after)
        audit_event(conn, 'streamer.pix_changed', 'streamers', before['id'], details=details)
        description = f"tipo {body.pix_key_type}, destino {current['destination_masked']}, em {timeutil.fmt(current['pix_updated_at'])}"
        admin_message = f'chave Pix alterada: {description}.'
        if matches_before != matches_after:
            admin_message += f' Coincidências antes: {matches_before}; depois: {matches_after}.'
        streamer_link._tell(conn, p.user_id, before['name'],
            f'Sua chave Pix de streamer foi alterada: {description}. Se não reconhece esta alteração, contate o suporte.',
            admin_message)
        return jsonable(_pix_state(conn, p.user_id, current))


# Card 666: sem exigir o aceite dos termos vigentes, para quem quer sair não ficar preso a uma versão nova.
def _own_streamer(p: Principal = Depends(verified_user)) -> tuple[Principal, dict]:
    streamer_link._require_personal(p)
    with tx() as conn:
        mine = streamer_link.linked(conn, p.user_id)
    if not mine:
        raise forbidden('Sua conta não está vinculada a um cadastro de streamer.', code='streamer_not_linked')
    return p, mine


class ExitIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    reason: str = Field(default='', max_length=300)
    idempotency_key: str = Field(min_length=8, max_length=128)


class ExitCancelIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    idempotency_key: str = Field(min_length=8, max_length=128)


@router.get('/partnership')
def partnership(access: tuple[Principal, dict] = Depends(_own_streamer)):
    principal, mine = access
    security.rate_limit(f'streamer-read:{principal.user_id}', 30, 60)
    with tx() as conn:
        return jsonable(streamer_partnership.state(conn, mine['id']))


@router.post('/partnership/exit')
def request_exit(body: ExitIn, access: tuple[Principal, dict] = Depends(_own_streamer)):
    principal, mine = access
    security.rate_limit(f'streamer-exit:{principal.user_id}', 5, 900)
    with tx(principal.user_id) as conn:
        return jsonable(streamer_partnership.request_exit(conn, mine['id'], actor=principal.user_id,
                                                          reason=body.reason, key=body.idempotency_key))


@router.post('/partnership/exit/cancel')
def cancel_exit(body: ExitCancelIn, access: tuple[Principal, dict] = Depends(_own_streamer)):
    principal, mine = access
    security.rate_limit(f'streamer-exit:{principal.user_id}', 5, 900)
    with tx(principal.user_id) as conn:
        return jsonable(streamer_partnership.cancel_exit(conn, mine['id'], actor=principal.user_id,
                                                         key=body.idempotency_key))
