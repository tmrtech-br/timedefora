"""Card 661: rotas de Financeiro > descontos no repasse. Só superadministrador com MFA grava."""
from __future__ import annotations

import uuid
from typing import Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ..core.db import tx
from ..core.deps import Principal
from ..core.errors import forbidden
from ..core.permissions import is_allowed
from ..services import payout_discounts
from .admin import SUPER, router
from .common import jsonable


def _require_owner_of_money(p: Principal) -> None:
    if not p.has('superadmin') or not is_allowed(p.permissions, 'level:superadmin') or not p.mfa_enabled or not p.mfa_verified:
        raise forbidden('Somente superadministrador com MFA confirmado gerencia descontos no repasse.')


class DiscountIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    beneficiary_kind: Literal['owner', 'streamer']
    beneficiary_id: uuid.UUID
    reservation_id: uuid.UUID
    source_type: Literal['refund', 'payment_reversal', 'incident']
    source_id: uuid.UUID
    amount_cents: StrictInt = Field(gt=0, le=2_147_483_647)
    reason: str = Field(min_length=5, max_length=500,
                        description='Aparece para a pessoa: não inclua dados pessoais de terceiros.')


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    approved_cents: StrictInt = Field(ge=0, le=2_147_483_647)
    note: str = Field(min_length=5, max_length=500,
                      description='Aparece para a pessoa: não inclua dados pessoais de terceiros.')


@router.get('/payout-discounts')
def list_payout_discounts(p: Principal = Depends(SUPER)):
    _require_owner_of_money(p)
    with tx() as conn:
        return jsonable(payout_discounts.listing(conn))


@router.post('/payout-discounts', status_code=201)
def create_payout_discount(body: DiscountIn, p: Principal = Depends(SUPER)):
    _require_owner_of_money(p)
    with tx(p.user_id) as conn:
        item, _ = payout_discounts.create(conn, **body.model_dump(), by_user=p.user_id)
    return jsonable(item)


@router.post('/payout-discounts/{item_id}/decision')
def decide_payout_discount(item_id: uuid.UUID, body: DecisionIn, p: Principal = Depends(SUPER)):
    _require_owner_of_money(p)
    with tx(p.user_id) as conn:
        return jsonable(payout_discounts.decide(conn, item_id, approved_cents=body.approved_cents,
                                                note=body.note, by_user=p.user_id))


class PublicationIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    reason: str = Field(min_length=5, max_length=500)


class ManualReturnIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    amount_cents: StrictInt = Field(gt=0, le=2_147_483_647)
    reason: str = Field(min_length=5, max_length=500,
                        description='Não inclua e-mail, documento, telefone ou chave Pix.')
    proof: str = Field(min_length=5, max_length=200,
                       description='EndToEndId do Pix enviado. Antes de enviar, confira que não há repasse pendente '
                                   'da pessoa e registre logo em seguida.')


@router.post('/payout-discounts/publication')
def publish_payout_discounts(body: PublicationIn, p: Principal = Depends(SUPER)):
    _require_owner_of_money(p)
    with tx(p.user_id) as conn:
        return jsonable({'published_at': payout_discounts.publish(conn, reason=body.reason, by_user=p.user_id)})


@router.post('/payout-discounts/{item_id}/manual-return')
def return_payout_discount(item_id: uuid.UUID, body: ManualReturnIn, p: Principal = Depends(SUPER)):
    _require_owner_of_money(p)
    with tx(p.user_id) as conn:
        return jsonable(payout_discounts.return_manually(conn, item_id, **body.model_dump(), by_user=p.user_id))
