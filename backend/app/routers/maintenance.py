from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..core.db import tx
from ..core.deps import require_role
from ..services import maintenance

router = APIRouter()
superadmin = require_role('superadmin')


class MaintenanceIn(BaseModel):
    starts_at: datetime | None = None
    ends_at: datetime
    message: str = Field(default=maintenance.DEFAULT_MESSAGE, max_length=500)


class MaintenanceEndIn(BaseModel):
    ends_at: datetime
    message: str | None = Field(default=None, max_length=500)


@router.get('/maintenance')
def public_status():
    with tx() as conn:
        return maintenance.status(conn)


@router.put('/admin/maintenance', dependencies=[Depends(superadmin)])
def configure(body: MaintenanceIn):
    with tx() as conn:
        return maintenance.save(conn, body.starts_at, body.ends_at, body.message)


@router.patch('/admin/maintenance', dependencies=[Depends(superadmin)])
def extend(body: MaintenanceEndIn):
    with tx() as conn:
        maintenance.lock(conn)
        message = body.message if body.message is not None else maintenance.status(conn).get('message', '')
        return maintenance.save(conn, None, body.ends_at, message, extend=True)


@router.delete('/admin/maintenance', dependencies=[Depends(superadmin)])
def stop():
    with tx() as conn:
        return maintenance.stop(conn)
