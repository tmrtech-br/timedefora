"""Card 499: rotas de Financeiro > Streamers. Registradas no router do painel admin."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Literal

import psycopg
from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..core import timeutil
from ..core.db import tx
from ..core.deps import Principal
from ..core.errors import conflict, unprocessable
from ..services import streamer_commissions, streamers
from .admin import ADMIN, router
from .common import DeleteIn, jsonable
from .owner import _pix_key_ok

Platform = Literal['twitch', 'youtube', 'kick', 'instagram', 'tiktok', 'facebook', 'other']
PixType = Literal['cpf', 'cnpj', 'email', 'phone', 'evp']


class _StreamerFields(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    pix_key_type: PixType | None = None
    pix_key: str | None = Field(default=None, max_length=140)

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
            return None
        key = _pix_key_ok(self.pix_key, self.pix_key_type) if self.pix_key_type else None
        if not key:
            raise unprocessable('invalid_pix_key', 'Informe o tipo e uma chave Pix válida.')
        return self.pix_key_type, key


class StreamerIn(_StreamerFields):
    name: str = Field(min_length=2, max_length=60)
    platforms: list[Platform] = Field(min_length=1, max_length=7)
    commission_bps: int = Field(ge=0, le=10000)
    contact: str = Field(default='', max_length=120)
    channel_url: str = Field(default='', max_length=200)
    notes: str = Field(default='', max_length=500)
    started_on: date | None = None
    status: Literal['active', 'paused'] = 'active'


class StreamerPatch(_StreamerFields):
    """Campo ausente não muda; `pix_key` vazio apaga a chave."""
    name: str = Field(default=None, min_length=2, max_length=60)
    platforms: list[Platform] = Field(default=None, min_length=1, max_length=7)
    commission_bps: int = Field(default=None, ge=0, le=10000)
    contact: str = Field(default=None, max_length=120)
    channel_url: str = Field(default=None, max_length=200)
    notes: str = Field(default=None, max_length=500)
    started_on: date | None = None
    status: Literal['active', 'paused'] = None


class StreamerPayoutIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    expected_amount_cents: int = Field(gt=0, le=2_147_483_647)
    paid_on: date | None = None
    proof_url: str | None = Field(default=None, max_length=500)
    notes: str = Field(default='', max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=128)

    @model_validator(mode='after')
    def _checks(self):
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
    pix = body.pix()
    try:
        with tx(p.user_id) as conn:
            data = body.model_dump(exclude={'pix_key', 'pix_key_type'})
            return jsonable(streamers.create(conn, data, pix, p.user_id))
    except psycopg.errors.UniqueViolation:
        raise conflict('name_taken', 'Já existe um streamer com este nome.')


@router.get('/streamers/commissions/review')
def streamer_commission_reviews(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(streamer_commissions.review_queue(conn))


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


@router.get('/streamers/{sid}')
def get_streamer(sid: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(streamers.detail(conn, sid))


@router.patch('/streamers/{sid}')
def patch_streamer(sid: uuid.UUID, body: StreamerPatch, p: Principal = Depends(ADMIN)):
    pix = body.pix()
    data = body.model_dump(exclude_unset=True, exclude={'pix_key', 'pix_key_type'})
    clear_pix = 'pix_key' in body.model_fields_set and not body.pix_key
    try:
        with tx(p.user_id) as conn:
            return jsonable(streamers.edit(conn, sid, data, pix, clear_pix))
    except psycopg.errors.UniqueViolation:
        raise conflict('name_taken', 'Já existe um streamer com este nome.')


@router.delete('/streamers/{sid}')
def delete_streamer(sid: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    try:
        with tx(p.user_id) as conn:
            return streamers.remove(conn, sid, body.reason)
    except psycopg.errors.ForeignKeyViolation:
        raise conflict('streamer_in_use', 'O streamer acabou de ter movimento. Atualize e exclua novamente para arquivar.')


@router.post('/streamers/{sid}/payouts', status_code=201)
def pay_streamer(sid: uuid.UUID, body: StreamerPayoutIn, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(streamers.pay(
            conn, sid, expected_amount_cents=body.expected_amount_cents,
            paid_on=body.paid_on or timeutil.now().astimezone(timeutil.TZ).date(),
            proof_url=body.proof_url or None, notes=body.notes, idempotency_key=body.idempotency_key, by_user=p.user_id))
