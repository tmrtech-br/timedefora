"""Card 601: envio público da candidatura e a fila em Financeiro > Streamers."""
from __future__ import annotations

import re
import unicodedata
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, field_validator

from ..core import security
from ..core.context import actor_ip_var, client_signed_var
from ..core.db import tx
from ..core.deps import Principal
from ..core.errors import AppError
from ..core.permissions import owner_match_visible
from ..services import streamer_applications as applications
from ..services.email_quota import ADDRESS
from ..services.settings_store import require_enabled
from .admin import ADMIN
from .common import DeleteIn, jsonable

public = APIRouter(prefix='/streamer-applications', tags=['streamer'])
# Sob /admin/streamers: herda a permissão do menu Financeiro (admin) e o superadmin.
admin = APIRouter(prefix='/admin/streamers/applications', tags=['admin'])
reasons = APIRouter(prefix='/admin/streamers/rejection-reasons', tags=['admin'])


def _one_line(value: str) -> str:
    return ' '.join(value.split())


class ApplicationIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=60)
    email: str = Field(min_length=5, max_length=254)
    channel_url: str = Field(min_length=4, max_length=200)
    platforms: list[Literal['twitch', 'youtube', 'kick', 'tiktok', 'instagram', 'other']] = Field(min_length=1, max_length=4)
    audience: Literal['upto_500', '500_2k', '2k_10k', '10k_50k', 'over_50k']
    whatsapp: str = Field(default='', max_length=20)
    message: str = Field(default='', max_length=500)
    accept_terms: StrictBool
    adult: StrictBool                                      # declara ter 18 anos ou mais
    policy_version_id: uuid.UUID
    website: str = Field(default='', max_length=200)       # isca: pessoas não veem este campo
    challenge: str = Field(default='', max_length=200)     # desafio anti-robô e a solução do navegador
    solution: str = Field(default='', max_length=32)

    @field_validator('name')
    @classmethod
    def _name(cls, v):
        v = _one_line(unicodedata.normalize('NFC', v))
        # Só letras (com acento), espaço, apóstrofo e hífen.
        if len(v) < 2 or not v[0].isalpha() or not all(c.isalpha() or c in " '’-" for c in v):
            raise ValueError('nome')
        return v

    @field_validator('platforms')
    @classmethod
    def _platforms(cls, v):
        return list(dict.fromkeys(v))       # sem repetição, na ordem escolhida

    @field_validator('email')
    @classmethod
    def _email(cls, v):
        if not ADDRESS.fullmatch(v):
            raise ValueError('email')
        return v.lower()

    @field_validator('channel_url')
    @classmethod
    def _channel(cls, v):
        url = applications.channel_url(v)
        if not url:
            raise ValueError('link')
        return url

    @field_validator('whatsapp')
    @classmethod
    def _whatsapp(cls, v):
        if v and not re.fullmatch(r'[\d ()+-]+', v):
            raise ValueError('whatsapp')
        digits = re.sub(r'\D', '', v)
        if digits and len(digits) not in (10, 11):
            raise ValueError('whatsapp')
        return digits

    @field_validator('accept_terms', 'adult')
    @classmethod
    def _accepted(cls, v):
        if not v:
            raise ValueError('termos')
        return v


@public.post('')
def apply(body: ApplicationIn, background: BackgroundTasks):
    with tx() as conn:
        require_enabled(conn, 'streamer_applications_enabled', 'Candidaturas fechadas no momento.')
    # Sem o IP do visitante assinado pelo site (segredo ausente ou diferente), todos pareceriam o mesmo IP.
    if not client_signed_var.get():
        raise AppError(503, 'applications_unavailable', 'Candidaturas indisponíveis no momento. Tente mais tarde.')
    # Robô que preenche a isca recebe a mesma resposta e nada é gravado.
    if not body.website:
        challenge, application_id = applications.submit(
            body.model_dump(exclude={'website', 'accept_terms', 'adult', 'challenge', 'solution'}), actor_ip_var.get() or '-',
            body.challenge, body.solution)
        if challenge:
            return {'ok': False, 'challenge': challenge}
        if application_id:
            # Depois da resposta: o tempo dela não revela se o e-mail saiu.
            background.add_task(applications.send_confirmation, application_id)
    return {'ok': True}


class TokenIn(BaseModel):
    model_config = ConfigDict(extra='forbid')

    token: str = Field(min_length=20, max_length=100)


def _confirm_limit() -> None:
    security.rate_limit(f'streamer-apply-confirm:{security.hmac_hex("streamer-apply-ip", applications.ip_group(actor_ip_var.get() or "-"))}', 30, 3600)


@public.post('/confirm/preview')
def confirm_preview(body: TokenIn):
    _confirm_limit()
    return applications.preview(body.token)


@public.post('/confirm')
def confirm(body: TokenIn):
    _confirm_limit()
    applications.confirm(body.token)
    return {'ok': True}


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=2, max_length=60)
    confirm_owner_match: StrictBool = False


class DuplicateIn(BaseModel):
    model_config = ConfigDict(extra='forbid')

    original_id: uuid.UUID


class RejectIn(BaseModel):
    model_config = ConfigDict(extra='forbid')

    reason_id: uuid.UUID


Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=80)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)]
Position = Annotated[int, Field(ge=0, le=9999)]


class ReasonIn(BaseModel):
    model_config = ConfigDict(extra='forbid')

    title: Title
    text: Text
    active: StrictBool = True
    position: Position | None = None


class ReasonPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')

    title: Title | None = None
    text: Text | None = None
    active: StrictBool | None = None
    position: Position | None = None


@reasons.get('')
def list_reasons(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(applications.rejection_reasons(conn))


@reasons.post('')
def create_reason(body: ReasonIn, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(applications.save_reason(conn, None, body.model_dump()))


@reasons.patch('/{reason_id}')
def update_reason(reason_id: uuid.UUID, body: ReasonPatch, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(applications.save_reason(conn, reason_id, body.model_dump()))


@admin.get('')
def list_applications(p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(applications.listing(conn, include_owner_match=owner_match_visible(p)))


@admin.get('/{application_id}')
def get_application(application_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(applications.detail(conn, application_id, include_owner_match=owner_match_visible(p)))


@admin.post('/{application_id}/review')
def review_application(application_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        applications.start_review(conn, application_id, p.user_id)
    return {'ok': True}


@admin.post('/{application_id}/approve')
def approve_application(application_id: uuid.UUID, body: ApproveIn, p: Principal = Depends(ADMIN)):
    return jsonable(applications.approve(application_id, name=body.name,
                                         confirm_owner_match=body.confirm_owner_match, by_user=p.user_id))


@admin.post('/{application_id}/reject')
def reject_application(application_id: uuid.UUID, body: RejectIn, p: Principal = Depends(ADMIN)):
    return applications.reject(application_id, body.reason_id, p.user_id)


@admin.post('/{application_id}/rejection-email')
def resend_rejection(application_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    return {'ok': True, 'email_sent': applications.send_rejection(application_id, p.user_id)}


@admin.post('/{application_id}/duplicate')
def duplicate_application(application_id: uuid.UUID, body: DuplicateIn, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        applications.mark_duplicate(conn, application_id, body.original_id, p.user_id)
    return {'ok': True}


@admin.post('/{application_id}/restore')
def restore_application(application_id: uuid.UUID, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        applications.restore(conn, application_id, p.user_id)
    return {'ok': True}


@admin.delete('/{application_id}')
def delete_application(application_id: uuid.UUID, body: DeleteIn, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        applications.remove(conn, application_id, body.reason)
    return {'ok': True}
