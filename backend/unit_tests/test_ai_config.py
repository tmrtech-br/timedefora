"""Testes unitários das validações e regras de troca de provedor da configuração de IA."""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.errors import AppError  # noqa: E402
from app.services import ai_config  # noqa: E402
from app.core import endpoint_http  # noqa: E402


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    import socket
    monkeypatch.setattr(endpoint_http, '_lookup_dns', lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))])


def _base_current(**overrides):
    return {
        'provider': 'openai',
        'model': 'gpt-4o-mini',
        'endpoint': '',
        'system_prompt': '',
        'enabled': False,
        'api_key_enc': None,
        'retention_days': 5,
        'daily_message_limit': 30,
        **overrides,
    }


def test_rejects_invalid_provider():
    with pytest.raises(AppError) as exc:
        ai_config.prepare_config_update(
            current=_base_current(),
            provider='gemini',
            model='m',
            endpoint='',
            system_prompt='',
            enabled=False,
            api_key=None,
            remove_api_key=False,
            retention_days=5,
            daily_message_limit=30,
        )
    assert exc.value.status == 422
    assert exc.value.code == 'invalid_provider'


def test_rejects_non_https_and_unsafe_endpoints():
    for bad in (
        'http://api.exemplo.com/v1',
        'ftp://api.exemplo.com',
        'https://',
        'sem-esquema',
        'https://user:pass@api.exemplo.com/v1',
        'https://user@api.exemplo.com/v1',
        'https://api.exemplo.com/v1?token=abc',
        'https://api.exemplo.com/v1?',
        'https://api.exemplo.com/v1#frag',
    ):
        with pytest.raises(AppError) as exc:
            ai_config.prepare_config_update(
                current=_base_current(),
                provider='openai',
                model='gpt-4o-mini',
                endpoint=bad,
                system_prompt='',
                enabled=False,
                api_key=None,
                remove_api_key=False,
                retention_days=5,
                daily_message_limit=30,
            )
        assert exc.value.status == 422
        assert exc.value.code == 'invalid_endpoint'


def test_llama_requires_https_endpoint():
    with pytest.raises(AppError) as exc:
        ai_config.prepare_config_update(
            current=_base_current(),
            provider='llama',
            model='llama3.1',
            endpoint='',
            system_prompt='',
            enabled=False,
            api_key=None,
            remove_api_key=False,
            retention_days=5,
            daily_message_limit=30,
        )
    assert exc.value.status == 422
    assert exc.value.code == 'endpoint_required'

    ok = ai_config.prepare_config_update(
        current=_base_current(),
        provider='llama',
        model='llama3.1',
        endpoint='https://llama.exemplo.com/v1',
        system_prompt='Ajude o jogador.',
        enabled=True,
        api_key=None,
        remove_api_key=False,
        retention_days=5,
        daily_message_limit=30,
    )
    assert ok['endpoint'] == 'https://llama.exemplo.com/v1'
    assert ok['enabled'] is True


def test_system_prompt_and_limits_validation():
    with pytest.raises(AppError) as exc:
        ai_config.prepare_config_update(
            current=_base_current(),
            provider='openai',
            model='gpt-4o-mini',
            endpoint='',
            system_prompt='a' * (ai_config.MAX_SYSTEM_PROMPT_LEN + 1),
            enabled=False,
            api_key=None,
            remove_api_key=False,
            retention_days=5,
            daily_message_limit=30,
        )
    assert exc.value.code == 'system_prompt_too_long'

    with pytest.raises(AppError):
        ai_config.prepare_config_update(
            current=_base_current(),
            provider='openai',
            model='gpt-4o-mini',
            endpoint='',
            system_prompt='',
            enabled=False,
            api_key=None,
            remove_api_key=False,
            retention_days=0,
            daily_message_limit=30,
        )

    with pytest.raises(AppError):
        ai_config.prepare_config_update(
            current=_base_current(),
            provider='openai',
            model='gpt-4o-mini',
            endpoint='',
            system_prompt='',
            enabled=False,
            api_key=None,
            remove_api_key=False,
            retention_days=5,
            daily_message_limit=1001,
        )


def test_changing_provider_or_endpoint_with_existing_key_requires_new_key():
    current = _base_current(api_key_enc='enc-blob')
    with pytest.raises(AppError) as exc:
        ai_config.prepare_config_update(
            current=current,
            provider='anthropic',
            model='claude-3-5-sonnet',
            endpoint='',
            system_prompt='',
            enabled=False,
            api_key='',
            remove_api_key=False,
            retention_days=5,
            daily_message_limit=30,
        )
    assert exc.value.code == 'api_key_required'

    with pytest.raises(AppError) as exc2:
        ai_config.prepare_config_update(
            current=current,
            provider='openai',
            model='gpt-4o-mini',
            endpoint='https://outro.exemplo.com/v1',
            system_prompt='',
            enabled=False,
            api_key=None,
            remove_api_key=False,
            retention_days=5,
            daily_message_limit=30,
        )
    assert exc2.value.code == 'api_key_required'

    # Informando nova chave ou removendo a atual deve permitir.
    ok_new = ai_config.prepare_config_update(
        current=current,
        provider='anthropic',
        model='claude-3-5-sonnet',
        endpoint='',
        system_prompt='',
        enabled=True,
        api_key='sk-ant-123',
        remove_api_key=False,
        retention_days=5,
        daily_message_limit=30,
    )
    assert ok_new['api_key_changed'] is True

    ok_rm = ai_config.prepare_config_update(
        current=current,
        provider='anthropic',
        model='claude-3-5-sonnet',
        endpoint='',
        system_prompt='',
        enabled=False,
        api_key=None,
        remove_api_key=True,
        retention_days=5,
        daily_message_limit=30,
    )
    assert ok_rm['api_key_removed'] is True


def test_public_view_never_exposes_encrypted_key():
    view = ai_config.public_view({
        'provider': 'openai',
        'model': 'gpt-4o-mini',
        'endpoint': '',
        'system_prompt': 'oi',
        'enabled': False,
        'api_key_enc': 'segredo-cifrado',
        'retention_days': 5,
        'daily_message_limit': 30,
        'updated_at': None,
        'updated_by': None,
    })
    assert view['api_key_configured'] is True
    assert 'api_key_enc' not in view
    assert 'api_key' not in view
