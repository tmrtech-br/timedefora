"""Rotas administrativas para configuração do assistente de IA (somente superadmin + MFA)."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, SecretStr, StrictBool

from ..core.db import tx
from ..core.deps import Principal, require_role
from ..services import ai_config
from .common import jsonable

router = APIRouter(prefix='/admin/ai', tags=['admin-ai'])
SUPER = require_role('superadmin')


class AiConfigIn(BaseModel):
    provider: Literal['openai', 'anthropic', 'codex', 'llama']
    model: str = Field(default='', max_length=ai_config.MAX_MODEL_LEN)
    endpoint: str = Field(default='', max_length=ai_config.MAX_ENDPOINT_LEN)
    system_prompt: str = Field(default='', max_length=ai_config.MAX_SYSTEM_PROMPT_LEN)
    enabled: StrictBool = False
    api_key: SecretStr | None = None
    remove_api_key: StrictBool = False
    retention_days: int = Field(default=ai_config.DEFAULT_RETENTION_DAYS, ge=1, le=365)
    daily_message_limit: int = Field(default=ai_config.DEFAULT_DAILY_MESSAGE_LIMIT, ge=1, le=1000)
    reason: str = Field(default='', max_length=500)


@router.get('/config')
def get_ai_config(p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        return jsonable(ai_config.get_config(conn))


@router.put('/config')
def put_ai_config(body: AiConfigIn, p: Principal = Depends(SUPER)):
    with tx(p.user_id) as conn:
        updated = ai_config.update_config(
            conn,
            p.user_id,
            provider=body.provider,
            model=body.model,
            endpoint=body.endpoint,
            system_prompt=body.system_prompt,
            enabled=body.enabled,
            api_key=body.api_key.get_secret_value() if body.api_key is not None else None,
            remove_api_key=body.remove_api_key,
            retention_days=body.retention_days,
            daily_message_limit=body.daily_message_limit,
            reason=body.reason,
        )
    return jsonable(updated)
