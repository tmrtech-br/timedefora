from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from ..core.db import tx
from ..core.deps import require_role
from ..services import db_connections

router = APIRouter()
superadmin = require_role('superadmin')


class ReleaseIn(BaseModel):
    minutes: int = Field(default=db_connections.DEFAULT_MINUTES, ge=db_connections.MIN_MINUTES,
                         le=db_connections.MAX_MINUTES)


# Usam a reserva do agente (heartbeat) para continuar respondendo quando o pool principal estiver esgotado.
@router.get('/admin/db/connections', dependencies=[Depends(superadmin)])
def status():
    with tx(heartbeat=True) as conn:
        return db_connections.snapshot(conn)


@router.post('/admin/db/connections/release', dependencies=[Depends(superadmin)])
def release(body: ReleaseIn):
    with tx(heartbeat=True) as conn:
        result = db_connections.release_idle(conn, body.minutes)
    db_connections.refresh_pools()
    return result
