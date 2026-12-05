"""Serviço de configuração do assistente de IA (MEL-0086 Fase 1)."""
from __future__ import annotations

from urllib.parse import urlparse

from ..core import security
from ..core.db import audit_event, one
from ..core.errors import unprocessable

PROVIDERS = ('openai', 'anthropic', 'codex', 'llama')
MAX_MODEL_LEN = 120
MAX_ENDPOINT_LEN = 500
MAX_SYSTEM_PROMPT_LEN = 8000
MAX_API_KEY_LEN = 500
DEFAULT_RETENTION_DAYS = 5
DEFAULT_DAILY_MESSAGE_LIMIT = 30


def validate_https_endpoint(endpoint: str) -> str:
    """Valida que o endpoint, quando informado, usa HTTPS com host válido e sem credenciais/query."""
    cleaned = endpoint.strip()
    if not cleaned:
        return ''
    if len(cleaned) > MAX_ENDPOINT_LEN:
        raise unprocessable('invalid_endpoint', f'O endpoint deve ter no máximo {MAX_ENDPOINT_LEN} caracteres.')
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != 'https' or not parsed.netloc:
        raise unprocessable('invalid_endpoint', 'O endpoint deve começar com https:// e conter um host válido.')
    if parsed.username is not None or parsed.password is not None:
        raise unprocessable('invalid_endpoint', 'O endpoint não pode conter usuário ou senha na URL.')
    if parsed.query or '?' in cleaned or parsed.fragment or '#' in cleaned:
        raise unprocessable('invalid_endpoint', 'O endpoint não pode conter query string ou fragmento.')
    return cleaned


def prepare_config_update(
    *,
    current: dict,
    provider: str,
    model: str,
    endpoint: str,
    system_prompt: str,
    enabled: bool,
    api_key: str | None,
    remove_api_key: bool,
    retention_days: int,
    daily_message_limit: int,
) -> dict:
    """Valida e calcula o próximo estado da configuração sem expor a chave."""
    if provider not in PROVIDERS:
        raise unprocessable('invalid_provider', 'Provedor inválido. Escolha entre openai, anthropic, codex ou llama.')
    clean_model = model.strip()
    if len(clean_model) > MAX_MODEL_LEN:
        raise unprocessable('invalid_model', f'O modelo deve ter no máximo {MAX_MODEL_LEN} caracteres.')
    clean_endpoint = validate_https_endpoint(endpoint)
    if provider == 'llama' and not clean_endpoint:
        raise unprocessable('endpoint_required', 'O endpoint HTTPS é obrigatório para o provedor Llama.')
    if len(system_prompt) > MAX_SYSTEM_PROMPT_LEN:
        raise unprocessable(
            'system_prompt_too_long',
            f'O prompt de sistema deve ter no máximo {MAX_SYSTEM_PROMPT_LEN} caracteres.',
        )
    if not isinstance(retention_days, int) or isinstance(retention_days, bool) or not 1 <= retention_days <= 365:
        raise unprocessable('validation_error', 'A retenção de conversas deve ser entre 1 e 365 dias.')
    if (
        not isinstance(daily_message_limit, int)
        or isinstance(daily_message_limit, bool)
        or not 1 <= daily_message_limit <= 1000
    ):
        raise unprocessable('validation_error', 'O limite diário deve ser entre 1 e 1000 mensagens.')

    raw_key = (api_key or '').strip()
    if remove_api_key and raw_key:
        raise unprocessable('validation_error', 'Não é possível informar e remover a chave de API ao mesmo tempo.')
    if raw_key and len(raw_key) > MAX_API_KEY_LEN:
        raise unprocessable('validation_error', f'A chave de API deve ter no máximo {MAX_API_KEY_LEN} caracteres.')

    has_existing_key = bool(current.get('api_key_enc'))
    provider_changed = provider != current.get('provider')
    endpoint_changed = clean_endpoint != (current.get('endpoint') or '')
    if has_existing_key and (provider_changed or endpoint_changed) and not remove_api_key and not raw_key:
        raise unprocessable(
            'api_key_required',
            'Ao trocar o provedor ou o endpoint, informe a chave de API novamente para evitar envio ao destino anterior.',
        )

    will_have_key = bool(raw_key) or (has_existing_key and not remove_api_key)
    if enabled:
        if not clean_model:
            raise unprocessable('model_required', 'Informe o modelo antes de ativar o assistente de IA.')
        if provider != 'llama' and not will_have_key:
            raise unprocessable('api_key_required', 'Informe a chave de API antes de ativar o assistente de IA.')

    return {
        'provider': provider,
        'model': clean_model,
        'endpoint': clean_endpoint,
        'system_prompt': system_prompt,
        'enabled': bool(enabled),
        'retention_days': retention_days,
        'daily_message_limit': daily_message_limit,
        'raw_key': raw_key,
        'remove_api_key': bool(remove_api_key),
        'api_key_changed': bool(raw_key),
        'api_key_removed': bool(remove_api_key and has_existing_key),
    }


def _ensure_row(conn) -> None:
    conn.execute('insert into ai_provider_config (id) values (1) on conflict (id) do nothing')


def public_view(row: dict) -> dict:
    """Projeção segura da configuração: nunca expõe api_key_enc."""
    return {
        'provider': row['provider'],
        'model': row['model'],
        'endpoint': row['endpoint'],
        'system_prompt': row['system_prompt'],
        'enabled': bool(row['enabled']),
        'api_key_configured': bool(row.get('api_key_enc')),
        'retention_days': int(row['retention_days']),
        'daily_message_limit': int(row['daily_message_limit']),
        'updated_at': row['updated_at'],
        'updated_by': row['updated_by'],
    }


def get_config(conn) -> dict:
    _ensure_row(conn)
    row = one(conn, 'select * from ai_provider_config where id=1')
    return public_view(row)


def update_config(
    conn,
    actor_user_id: str,
    *,
    provider: str,
    model: str,
    endpoint: str,
    system_prompt: str,
    enabled: bool,
    api_key: str | None,
    remove_api_key: bool,
    retention_days: int,
    daily_message_limit: int,
    reason: str = '',
) -> dict:
    _ensure_row(conn)
    current = one(conn, 'select * from ai_provider_config where id=1 for update')
    prepared = prepare_config_update(
        current=current,
        provider=provider,
        model=model,
        endpoint=endpoint,
        system_prompt=system_prompt,
        enabled=enabled,
        api_key=api_key,
        remove_api_key=remove_api_key,
        retention_days=retention_days,
        daily_message_limit=daily_message_limit,
    )

    if prepared['remove_api_key']:
        next_key_enc = None
    elif prepared['raw_key']:
        next_key_enc = security.encrypt(prepared['raw_key'])
    else:
        next_key_enc = current['api_key_enc']

    updated = one(
        conn,
        """update ai_provider_config
              set provider=%s,
                  model=%s,
                  endpoint=%s,
                  system_prompt=%s,
                  enabled=%s,
                  api_key_enc=%s,
                  retention_days=%s,
                  daily_message_limit=%s,
                  updated_by=%s
            where id=1
        returning *""",
        (
            prepared['provider'],
            prepared['model'],
            prepared['endpoint'],
            prepared['system_prompt'],
            prepared['enabled'],
            next_key_enc,
            prepared['retention_days'],
            prepared['daily_message_limit'],
            actor_user_id,
        ),
    )

    audit_event(
        conn,
        'ai.config_updated',
        'ai_provider_config',
        '1',
        reason=reason.strip() or None,
        details={
            'provider': prepared['provider'],
            'model': prepared['model'],
            'endpoint': prepared['endpoint'],
            'enabled': prepared['enabled'],
            'retention_days': prepared['retention_days'],
            'daily_message_limit': prepared['daily_message_limit'],
            'system_prompt_length': len(prepared['system_prompt']),
            'api_key_configured': bool(next_key_enc),
            'api_key_changed': prepared['api_key_changed'],
            'api_key_removed': prepared['api_key_removed'],
        },
    )
    return public_view(updated)
