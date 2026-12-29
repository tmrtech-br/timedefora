"""F2A: proposta e revisão, com atestado humano de nome exclusivo; sem prova de mídia."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ..core.db import tx, one
from ..core.deps import Principal, require_role
from ..services import console_profiles as profiles
from .common import jsonable
from .owner import enrolled_owner

owner_router = APIRouter(prefix='/owner/consoles/{console_id}/profile', tags=['owner'])
admin_router = APIRouter(prefix='/admin/consoles/{console_id}/profile', tags=['admin'])
ADMIN = require_role('admin')


class ProposalIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    display_name: str
    psn_online_id: str
    psn_account_id: UUID
    expected_version: int = Field(ge=0)


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    profile_id: UUID
    version: int = Field(ge=1)
    action: Literal['aprovar', 'recusar', 'suspender', 'retirar']
    reason: str | None = None
    name_unique_attested: StrictBool = False


@owner_router.get('')
def owner_get(console_id: UUID, p: Principal = Depends(enrolled_owner)):
    with tx() as conn:
        return jsonable(profiles.current(conn, console_id, p.user_id))


@owner_router.post('', status_code=201)
def owner_propose(console_id: UUID, body: ProposalIn, p: Principal = Depends(enrolled_owner)):
    with tx(p.user_id) as conn:
        return jsonable(profiles.propose(conn, console_id, p.user_id, body.display_name,
                                        body.psn_account_id, body.expected_version, body.psn_online_id))


@admin_router.get('')
def admin_get(console_id: UUID, p: Principal = Depends(ADMIN)):
    with tx() as conn:
        return jsonable(profiles.current(conn, console_id))


@admin_router.post('/review')
def admin_review(console_id: UUID, body: ReviewIn, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(profiles.review(conn, console_id, body.profile_id, body.version, p.user_id, body.action, body.reason,
                                       name_unique_attested=body.name_unique_attested))


@admin_router.post('/adequacy')
def admin_activate(console_id: UUID, p: Principal = Depends(ADMIN)):
    with tx(p.user_id) as conn:
        return jsonable(profiles.activate_deadline(conn, console_id))


@admin_router.delete('/adequacy')
def admin_deactivate(console_id: UUID, p: Principal = Depends(ADMIN)):
    from ..services import stripe_readiness
    with tx() as read_conn:
        device = profiles.device_for_console(read_conn, console_id)
        rows = read_conn.execute('select distinct owner_user_id from consoles where physical_device_id=%s and owner_user_id is not null',
                                 (device['id'],)).fetchall()
    tokens = {str(row['owner_user_id']): stripe_readiness.prepare(row['owner_user_id']) for row in rows}
    with tx(p.user_id) as conn:
        return jsonable(profiles.deactivate_requirement(conn, console_id, stripe_tokens=tokens))
