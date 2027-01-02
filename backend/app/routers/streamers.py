"""Card 499: rotas de Financeiro > Streamers. Registradas no router do painel admin."""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta
from typing import Literal

import psycopg
from fastapi import Depends, Query, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from ..core import security, timeutil
from ..core.db import audit_event, tx
from ..core.deps import Principal
from ..core.errors import AppError, conflict, unprocessable
from ..core.money import scrub_money
from ..core.permissions import money_visible, owner_match_visible
from ..services import (streamer_arts, streamer_commissions, streamer_email, streamer_fraud, streamer_partnership,
                        streamer_retention, streamer_sales, streamers)
from ..services.email_quota import ADDRESS
from .admin import ADMIN, SUPER, _check_range, _report_payment_scope, router
from .common import DeleteIn, Number, jsonable

Platform = Literal['twitch', 'youtube', 'kick', 'instagram', 'tiktok', 'facebook', 'other']
PixType = Literal['cpf', 'cnpj', 'email', 'phone', 'evp']
_PIX_ERRORS = {
    'cpf': 'CPF inválido: informe os 11 números e confira os dígitos verificadores.',
    'cnpj': 'CNPJ inválido: informe os 14 números e confira os dígitos verificadores.',
    'email': 'Chave Pix de e-mail inválida: informe um e-mail completo.',
    'phone': 'Telefone inválido: informe +55, DDD e número.',
    'evp': 'Chave aleatória inválida: cole os 36 caracteres, com os hífens.',
}


class _StreamerFields(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    pix_key_type: PixType | None = None
    pix_key: str | None = Field(default=None, max_length=140)
    owner_user_id: uuid.UUID | None = None

    @field_validator('email', check_fields=False)
    @classmethod
    def _email(cls, v):
        if not v:
            return None
        if not ADDRESS.fullmatch(v):
            raise ValueError('Informe um e-mail válido.')
        return v.lower()

    @field_validator('platforms', check_fields=False)
    @classmethod
    def _unique(cls, v):
        return sorted(set(v)) if v is not None else v

    @field_validator('channel_url', check_fields=False)
    @classmethod
    def _https(cls, v):
        if v and not v.lower().startswith('https://'):
            raise ValueError('Informe o link do canal com https://')
        return v

    def pix(self) -> tuple[str, str] | None:
        if not self.pix_key:
            if self.pix_key_type:       # trocar só o tipo era ignorado em silêncio
                raise unprocessable('invalid_pix_key', 'Informe a chave Pix do tipo escolhido.')
            return None
        if not self.pix_key_type:
            raise unprocessable('invalid_pix_key', 'Escolha o tipo da chave Pix.')
        # A rota de proprietário importa admin, que registra esta rota; só importar
        # o validador depois que os módulos estiverem inicializados.
        from .owner import _pix_key_ok
        key = _pix_key_ok(self.pix_key, self.pix_key_type)
        if not key:
            raise unprocessable('invalid_pix_key', _PIX_ERRORS[self.pix_key_type])
        return self.pix_key_type, key


class StreamerIn(_StreamerFields):
    name: str = Field(min_length=2, max_length=60)
    platforms: list[Platform] = Field(min_length=1, max_length=7)
    commission_bps: Number = Field(ge=0, le=10000)
    contact: str = Field(default='', max_length=120)
    channel_url: str = Field(default='', max_length=200)
    notes: str = Field(default='', max_length=500)
    started_on: date | None = None
    status: Literal['active', 'paused'] = 'active'
    email: str | None = Field(default=None, max_length=254)
    owner_authorized: StrictBool = False


class StreamerPatch(_StreamerFields):
    """Campo ausente não muda; `pix_key` vazio apaga a chave."""
    name: str = Field(default=None, min_length=2, max_length=60)
    platforms: list[Platform] = Field(default=None, min_length=1, max_length=7)
    commission_bps: Number = Field(default=None, ge=0, le=10000)
    contact: str = Field(default=None, max_length=120)
    channel_url: str = Field(default=None, max_length=200)
    notes: str = Field(default=None, max_length=500)
    started_on: date | None = None
    status: Literal['active', 'paused'] = None
    email: str | None = Field(default=None, max_length=254)
    owner_authorized: StrictBool = None


class StreamerPayoutIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    expected_amount_cents: Number = Field(ge=0, le=2_147_483_647)   # zero: desconto consome tudo (card 661)
    expected_pix_updated_at: datetime | None
    paid_on: date | None = None
    proof_url: str | None = Field(default=None, max_length=500)
    notes: str = Field(default='', max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=128)

    @model_validator(mode='after')
    def _checks(self):
        if self.expected_pix_updated_at is not None and self.expected_pix_updated_at.utcoffset() is None:
            raise ValueError('Informe a data da chave com fuso horário.')
        if self.proof_url and not self.proof_url.lower().startswith('https://'):
            raise ValueError('Informe o link do comprovante (https).')
        if self.paid_on and self.paid_on > timeutil.now().astimezone(timeutil.TZ).date():
            raise ValueError('A data do pagamento não pode ser futura.')
        return self


class CommissionDecisionIn(BaseModel):
    model_config = ConfigDict(extra='forbid')

    reason: str = Field(min_length=1, max_length=500)
    expected_version: int = Field(ge=1)
    idempotency_key: str = Field(min_length=8, max_length=128)


@router.get('/streamers')
def list_streamers(streamer_id: uuid.UUID | None = None,
                   status: Literal['active', 'paused', 'archived'] | None = Query(None),
                   p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(streamers.listing(conn, streamer_id, status))


@router.post('/streamers', status_code=201)
def create_streamer(body: StreamerIn, p: Principal = Depends(ADMIN)):
    security.rate_limit(f'streamer-write:{p.user_id}', 15, 60)
    pix = body.pix()
    try:
        with tx(p.user_id) as conn:
            data = body.model_dump(exclude={'pix_key', 'pix_key_type'})
            return jsonable(streamers.create(conn, data, pix, p.user_id, include_owner_match=owner_match_visible(p)))
    except psycopg.errors.UniqueViolation:
        raise conflict('name_taken', 'Já existe um streamer com este nome.')


@router.get('/streamers/sales-summary')
def streamer_sales_summary(date_from: AwareDatetime, date_to: AwareDatetime, view: Literal['real', 'test'] = 'real',
                           p: Principal = Depends(ADMIN)):
    """Card 603: somente leitura. Sem permissão de dinheiro, saem só as contagens."""
    _check_range(date_from, date_to)
    if date_to - date_from > timedelta(days=366):
        raise unprocessable('range_too_long', 'Escolha um período de no máximo 366 dias.')
    with tx() as conn:
        out = jsonable(streamer_sales.summary(conn, date_from, date_to, _report_payment_scope('pm', view)))
    return out if money_visible(p) else scrub_money(out)


@router.get('/streamers/commissions/expired')
def expired_streamer_commissions(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable({**streamer_retention.expired_report(conn), 'can_restore': p.has('superadmin')})


@router.post('/streamers/commissions/{commission_id}/restore')
def restore_streamer_commission(commission_id: uuid.UUID, body: DeleteIn, p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        return jsonable(streamer_retention.restore(conn, commission_id, body.reason))


@router.get('/streamers/commissions/review')
def streamer_commission_reviews(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(streamer_commissions.review_queue(conn))


class PlatformDelayIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    reason: str = Field(min_length=5, max_length=200, description='Descreva o atraso sem nomes, contatos ou outros dados pessoais.')
    idempotency_key: str = Field(min_length=8, max_length=128)


class ReviewCalendarIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    holidays: list[str] = Field(min_length=1, max_length=1000)
    reason: str = Field(min_length=5, max_length=200)


class ReviewCalendarBatchIn(ReviewCalendarIn):
    commission_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


@router.post('/streamers/commissions/review-calendars')
def correct_streamer_review_calendars(body: ReviewCalendarBatchIn, p: Principal = Depends(SUPER)):
    if len(set(body.commission_ids)) != len(body.commission_ids):
        raise unprocessable('validation_error', 'Não repita comissões.')
    with tx(p.user_id) as conn:
        results = [streamer_commissions.correct_review_calendar(conn, item, holidays=body.holidays,
                   reason=body.reason, actor_user_id=p.user_id) for item in sorted(body.commission_ids)]
    return jsonable({'ok': True, 'corrections': results})


@router.post('/streamers/commissions/{commission_id}/review-calendar')
def correct_streamer_review_calendar(commission_id: uuid.UUID, body: ReviewCalendarIn, p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        return jsonable(streamer_commissions.correct_review_calendar(
            conn, commission_id, holidays=body.holidays, reason=body.reason, actor_user_id=p.user_id))


@router.post('/streamers/commissions/{commission_id}/platform-delay')
def record_streamer_platform_delay(commission_id: uuid.UUID, body: PlatformDelayIn, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(streamer_commissions.record_platform_delay(
            conn, commission_id, actor_user_id=p.user_id, reason=body.reason, idempotency_key=body.idempotency_key))


@router.post('/streamers/commissions/{commission_id}/platform-delay/{event_id}/revoke')
def revoke_streamer_platform_delay(commission_id: uuid.UUID, event_id: uuid.UUID, body: PlatformDelayIn,
                                   p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(streamer_commissions.revoke_platform_delay(
            conn, commission_id, event_id, actor_user_id=p.user_id, reason=body.reason, idempotency_key=body.idempotency_key))


def _decide(commission_id, action: str, body: CommissionDecisionIn, p: Principal):
    with tx(p.user_id) as conn:
        return jsonable(streamer_commissions.decide(
            conn, commission_id, action=action, actor_user_id=p.user_id, reason=body.reason,
            expected_version=body.expected_version, idempotency_key=body.idempotency_key))


@router.post('/streamers/commissions/{commission_id}/release')
def release_streamer_commission(commission_id: uuid.UUID, body: CommissionDecisionIn, p: Principal = Depends(ADMIN)):
    return _decide(commission_id, 'release', body, p)


@router.post('/streamers/commissions/{commission_id}/reject')
def reject_streamer_commission(commission_id: uuid.UUID, body: CommissionDecisionIn, p: Principal = Depends(ADMIN)):
    return _decide(commission_id, 'reject', body, p)


@router.get('/streamers/owner-accounts')
def streamer_owner_accounts(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(streamers.owner_accounts(conn))


@router.post('/streamers/{sid}/email')
def send_streamer_email(sid: uuid.UUID, p: Principal = Depends(ADMIN)):
    security.rate_limit(f'streamer-email:{sid}', 3, 3600)
    return jsonable(streamer_email.send(sid, p.user_id))


@router.post('/streamers/{sid}/invite')
def invite_streamer(sid: uuid.UUID, p: Principal = Depends(ADMIN)):
    security.rate_limit(f'streamer-email:{sid}', 3, 3600)
    return jsonable(streamer_email.invite(sid, p.user_id))


@router.post('/streamers/{sid}/unlink')
def unlink_streamer(sid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return streamers.unlink(conn, sid, body.reason)


@router.get('/streamers/{sid}/arts/{kind}')
def download_streamer_art(sid: uuid.UUID, kind: Literal['rodape', 'tela-cheia', 'banner-canal', 'vertical', 'quadrado', 'pacote'],
                          p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        code, discount, valid = streamer_email.art_texts(conn, sid)
        audit_event(conn, 'streamer.art_downloaded', 'streamers', sid, details={'kind': kind})
    if kind == 'pacote':
        name, media, content = f'artes-{code.lower()}.zip', 'application/zip', streamer_arts.pack(code, discount, valid)
    else:
        name, media = streamer_arts.filename(kind, code), 'image/png'
        content = streamer_arts.render(kind, code, discount, valid)
    return Response(content, media_type=media, headers={'Content-Disposition': f'attachment; filename="{name}"',
                                                        'Cache-Control': 'no-store'})


class _PartnershipIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    reason: str = Field(min_length=5, max_length=300, description='Texto curto que o streamer vai ler.')
    note: str = Field(default='', max_length=2000, description='Anotação interna, só para a equipe.')
    idempotency_key: str = Field(min_length=8, max_length=128)


class TerminateIn(_PartnershipIn):
    immediate: StrictBool = False


class FraudHoldIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    reservation_id: uuid.UUID
    reason: str = Field(min_length=5, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=128)


class FraudDecisionIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    decision: Literal['release', 'confirm']
    reason: str = Field(min_length=5, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=128)


def _is_owner_level(p: Principal) -> bool:
    try:
        streamer_partnership.require_owner_level(p)
    except AppError:
        return False
    return True


def _owner_action(p: Principal) -> None:
    streamer_partnership.require_owner_level(p)
    security.rate_limit(f'streamer-write:{p.user_id}', 15, 60)


@router.get('/streamers/{sid}/partnership')
def streamer_partnership_state(sid: uuid.UUID, p: Principal = Depends(SUPER)):
    streamer_partnership.require_owner_level(p)      # traz anotações internas
    with tx() as conn:
        return jsonable(streamer_partnership.state(conn, sid, staff=True))


@router.post('/streamers/{sid}/partnership/pause')
def pause_streamer(sid: uuid.UUID, body: _PartnershipIn, p: Principal = Depends(SUPER)):
    _owner_action(p)
    with tx(p.user_id) as conn:
        return jsonable(streamer_partnership.pause(conn, sid, actor=p.user_id, reason=body.reason, note=body.note,
                                                   key=body.idempotency_key))


@router.post('/streamers/{sid}/partnership/resume')
def resume_streamer(sid: uuid.UUID, body: _PartnershipIn, p: Principal = Depends(SUPER)):
    _owner_action(p)
    token = streamer_partnership.receiving_token(sid)
    with tx(p.user_id) as conn:
        return jsonable(streamer_partnership.resume(conn, sid, actor=p.user_id, reason=body.reason, note=body.note,
                                                    key=body.idempotency_key, stripe_token=token))


@router.post('/streamers/{sid}/partnership/terminate')
def terminate_streamer(sid: uuid.UUID, body: TerminateIn, p: Principal = Depends(SUPER)):
    _owner_action(p)
    with tx(p.user_id) as conn:
        return jsonable(streamer_partnership.terminate(conn, sid, actor=p.user_id, reason=body.reason, note=body.note,
                                                       immediate=body.immediate, key=body.idempotency_key))


@router.post('/streamers/{sid}/partnership/terminate/cancel')
def cancel_streamer_termination(sid: uuid.UUID, body: _PartnershipIn, p: Principal = Depends(SUPER)):
    _owner_action(p)
    with tx(p.user_id) as conn:
        return jsonable(streamer_partnership.cancel_termination(conn, sid, actor=p.user_id, reason=body.reason,
                                                                note=body.note, key=body.idempotency_key))


@router.get('/streamers/{sid}/fraud-holds')
def streamer_fraud_holds(sid: uuid.UUID, p: Principal = Depends(SUPER)):
    streamer_partnership.require_owner_level(p)
    with tx() as conn:
        return jsonable(streamer_fraud.listing(conn, sid))


@router.post('/streamers/{sid}/fraud-holds', status_code=201)
def open_streamer_fraud_hold(sid: uuid.UUID, body: FraudHoldIn, p: Principal = Depends(SUPER)):
    _owner_action(p)
    with tx(p.user_id) as conn:
        return jsonable(streamer_fraud.open_hold(conn, sid, body.reservation_id, actor=p.user_id,
                                                 reason=body.reason, key=body.idempotency_key))


@router.post('/streamers/fraud-holds/{hold_id}/decision')
def decide_streamer_fraud_hold(hold_id: uuid.UUID, body: FraudDecisionIn, p: Principal = Depends(SUPER)):
    _owner_action(p)
    with tx(p.user_id) as conn:
        return jsonable(streamer_fraud.decide(conn, hold_id, actor=p.user_id, decision=body.decision,
                                              reason=body.reason, key=body.idempotency_key))


@router.get('/streamers/{sid}')
def get_streamer(sid: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(streamers.detail(conn, sid, include_owner_match=owner_match_visible(p)))


@router.get('/streamers/{sid}/console-check')
def check_streamer_console(sid: uuid.UUID, console_id: uuid.UUID = Query(...), p: Principal = Depends(ADMIN)):
    security.rate_limit(f'console-check:{p.user_id}', 15, 60)
    include_reasons = owner_match_visible(p)
    with tx(p.user_id) as conn:
        result = streamers.check_streamer_console(conn, sid, console_id, include_reasons=include_reasons)
        audit_event(conn, 'streamer.console_checked', 'streamers', sid, details={
            'route': '/admin/streamers/{sid}/console-check',
            'streamer_id': str(sid),
            'console_id': str(console_id),
            'blocked': result['blocked'],
            'reasons_exposed': include_reasons,
        })
        return jsonable(result)


@router.patch('/streamers/{sid}')
def patch_streamer(sid: uuid.UUID, body: StreamerPatch, p: Principal = Depends(ADMIN)):
    security.rate_limit(f'streamer-write:{p.user_id}', 15, 60)
    pix = body.pix()
    data = body.model_dump(exclude_unset=True, exclude={'pix_key', 'pix_key_type'})
    clear_pix = 'pix_key' in body.model_fields_set and not body.pix_key
    from ..services import stripe_readiness, owner_terms
    from ..core.db import one
    with tx() as conn:
        before = one(conn, 'select email from streamers where id=%s', (sid,))
        # Recebedor é só a conta vinculada; trocar o e-mail desfaz o vínculo.
        receiver = (stripe_readiness.streamer_user(conn, sid)
                    if before and data.get('email', before['email']) == before['email'] else None)
    token = stripe_readiness.prepare(receiver)
    try:
        with tx(p.user_id) as conn:
            owner_terms.lock(conn)
            return jsonable(streamers.edit(conn, sid, data, pix, clear_pix, include_owner_match=owner_match_visible(p),
                                           stripe_token=token, actor=p.user_id, owner_level=_is_owner_level(p)))
    except psycopg.errors.UniqueViolation:
        raise conflict('name_taken', 'Já existe um streamer com este nome.')


@router.delete('/streamers/{sid}')
def delete_streamer(sid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    try:
        with tx(p.user_id) as conn:
            return streamers.remove(conn, sid, body.reason, owner_level=_is_owner_level(p), actor=p.user_id)
    except psycopg.errors.ForeignKeyViolation:
        raise conflict('streamer_in_use', 'O streamer acabou de ter movimento. Atualize e exclua novamente para arquivar.')


@router.post('/streamers/{sid}/payouts', status_code=201)
def pay_streamer(sid: uuid.UUID, body: StreamerPayoutIn, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(streamers.pay(
            conn, sid, expected_amount_cents=body.expected_amount_cents, expected_pix_updated_at=body.expected_pix_updated_at,
            paid_on=body.paid_on or timeutil.now().astimezone(timeutil.TZ).date(),
            proof_url=body.proof_url or None, notes=body.notes, idempotency_key=body.idempotency_key, by_user=p.user_id))
