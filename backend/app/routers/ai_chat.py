"""Chat do assistente de IA para usuários logados (MEL-0086 Fase 2)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..core.db import tx
from ..core.deps import Principal, current_user
from ..services import ai_chat
from .common import jsonable

router = APIRouter(prefix='/ai', tags=['ai'])


class ChatIn(BaseModel):
    message: str = Field(max_length=ai_chat.MAX_INPUT + 200)
    conversation_id: uuid.UUID | None = None


@router.get('/status')
def status(p: Principal = Depends(current_user)):
    with tx(p.user_id) as conn:
        return {**ai_chat.public_status(conn), 'remaining_today': None}


@router.post('/chat')
def chat(body: ChatIn, p: Principal = Depends(current_user)):
    with tx(p.user_id) as conn:
        return jsonable(ai_chat.chat(conn, p.user_id, body.message, body.conversation_id))


@router.get('/conversations/{cid}')
def get_conversation(cid: uuid.UUID, p: Principal = Depends(current_user)):
    with tx(p.user_id) as conn:
        return jsonable(ai_chat.conversation(conn, p.user_id, cid))
