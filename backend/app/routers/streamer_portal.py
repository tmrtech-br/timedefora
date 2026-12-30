"""Card 597 (S1): rotas do próprio streamer. A pessoa vem sempre da sessão; nenhuma rota recebe id de pessoa."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from ..core import security
from ..core.context import actor_ip_var
from ..core.db import one, tx
from ..core.deps import Principal, verified_user
from ..core.errors import forbidden, unprocessable
from ..services import streamer_dashboard, streamer_link
from .common import jsonable

router = APIRouter(prefix='/streamer', tags=['streamer'])


def linked_streamer(p: Principal = Depends(verified_user)) -> tuple[Principal, dict]:
    """Somente a própria pessoa vinculada, com aceite da versão vigente."""
    streamer_link._require_personal(p)
    with tx() as conn:
        mine = streamer_link.linked(conn, p.user_id)
        if not mine:
            raise forbidden('Sua conta não está vinculada a um cadastro de streamer.', code='streamer_not_linked')
        if mine['status'] != 'active' and not one(conn, '''select 1 where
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


@router.get('/payouts')
def payouts(pagina: int = Query(1, ge=1, le=1000000),
            access: tuple[Principal, dict] = Depends(linked_streamer)):
    principal, mine = access
    security.rate_limit(f'streamer-read:{principal.user_id}', 30, 60)
    with tx() as conn:
        return jsonable(streamer_dashboard.payouts(conn, principal.user_id, mine['id'], pagina,
                                                  'owner' in principal.roles))
