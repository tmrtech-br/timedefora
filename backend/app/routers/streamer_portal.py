"""Card 597 (S1): rotas do próprio streamer. A pessoa vem sempre da sessão; nenhuma rota recebe id de pessoa."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from ..core.context import actor_ip_var
from ..core.db import tx
from ..core.deps import Principal, verified_user
from ..services import streamer_link
from .common import jsonable

router = APIRouter(prefix='/streamer', tags=['streamer'])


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
