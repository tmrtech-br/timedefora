"""Testes de integração da configuração do assistente de IA (MEL-0086 Fase 1)."""
import json
import re

import psycopg
import pytest
from conftest import Api, admin_api, login, make_user

from app.core import security
from app.core import endpoint_http
from app.core.db import get_pool, one, tx
from app.migrate import MIGRATIONS_DIR


@pytest.fixture(autouse=True)
def public_endpoint_dns(monkeypatch):
    import socket
    monkeypatch.setattr(endpoint_http, '_lookup_dns', lambda *a, **kw: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))])


def _payload(**overrides):
    return {
        'provider': 'openai',
        'model': 'gpt-4o-mini',
        'endpoint': '',
        'system_prompt': 'Responda apenas dúvidas públicas.',
        'enabled': False,
        'api_key': None,
        'remove_api_key': False,
        'retention_days': 5,
        'daily_message_limit': 30,
        'reason': 'Ajuste de teste',
        **overrides,
    }


def test_requires_superadmin_and_mfa():
    anon = Api()
    assert anon.get('/admin/ai/config').status_code == 401
    assert anon.put('/admin/ai/config', json=_payload()).status_code == 401

    client_api = login(make_user('cli_ai', roles=('client',)))
    assert client_api.get('/admin/ai/config').status_code == 403
    assert client_api.put('/admin/ai/config', json=_payload()).status_code == 403

    op_api, _ = admin_api('op_ai', role='operator')
    assert op_api.get('/admin/ai/config').status_code == 403
    assert op_api.put('/admin/ai/config', json=_payload()).status_code == 403

    adm_api, _ = admin_api('adm_ai', role='admin')
    assert adm_api.get('/admin/ai/config').status_code == 403
    assert adm_api.put('/admin/ai/config', json=_payload()).status_code == 403

    # Superadmin sem MFA configurado também é bloqueado.
    sup_no_mfa = login(make_user('sup_nomfa', roles=('client', 'superadmin')))
    r_nomfa = sup_no_mfa.get('/admin/ai/config')
    assert r_nomfa.status_code == 403
    assert r_nomfa.json()['code'] == 'mfa_setup_required'

    sup_api, _ = admin_api('sup_ai', role='superadmin')
    r = sup_api.get('/admin/ai/config')
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['provider'] == 'openai'
    assert data['enabled'] is False
    assert data['api_key_configured'] is False
    assert data['retention_days'] == 5
    assert data['daily_message_limit'] == 30
    assert 'api_key' not in data
    assert 'api_key_enc' not in data


def test_key_encrypted_and_never_exposed_in_response_or_audit():
    sup_api, _ = admin_api('sup_enc', role='superadmin')
    secret = 'sk-super-secret-value-987654'

    r = sup_api.put('/admin/ai/config', json=_payload(
        model='gpt-4o-mini',
        enabled=True,
        api_key=secret,
        reason='Ativação inicial',
    ))
    assert r.status_code == 200, r.text
    assert secret not in r.text
    body = r.json()
    assert body['api_key_configured'] is True
    assert body['enabled'] is True
    assert 'api_key' not in body
    assert 'api_key_enc' not in body

    r_get = sup_api.get('/admin/ai/config')
    assert r_get.status_code == 200
    assert secret not in r_get.text
    assert r_get.json()['api_key_configured'] is True

    with tx() as conn:
        row = one(conn, 'select * from ai_provider_config where id=1')
        assert row['api_key_enc'] is not None
        assert row['api_key_enc'] != secret
        assert security.decrypt(row['api_key_enc']) == secret

        logs = conn.execute(
            "select source, action, old_data, new_data, details from audit_logs where table_name='ai_provider_config' order by id"
        ).fetchall()
        assert len(logs) >= 2
        serialized = json.dumps(logs, default=str)
        assert secret not in serialized
        assert row['api_key_enc'] not in serialized
        trigger_logs = [l for l in logs if l['source'] == 'db_trigger']
        assert trigger_logs
        assert trigger_logs[-1]['new_data']['api_key_enc'] == '[REDACTED]'


def test_empty_key_keeps_existing_and_remove_clears():
    sup_api, _ = admin_api('sup_keep', role='superadmin')
    secret = 'sk-keep-me-123456'

    assert sup_api.put('/admin/ai/config', json=_payload(model='gpt-4o-mini', enabled=True, api_key=secret)).status_code == 200

    # Campo vazio mantém a chave existente.
    r_keep = sup_api.put('/admin/ai/config', json=_payload(
        model='gpt-4o',
        enabled=True,
        api_key=None,
    ))
    assert r_keep.status_code == 200, r_keep.text
    assert r_keep.json()['api_key_configured'] is True
    with tx() as conn:
        row = one(conn, 'select api_key_enc from ai_provider_config where id=1')
        assert security.decrypt(row['api_key_enc']) == secret

    # Remover chave desabilitado.
    r_rm = sup_api.put('/admin/ai/config', json=_payload(
        model='gpt-4o',
        enabled=False,
        api_key=None,
        remove_api_key=True,
    ))
    assert r_rm.status_code == 200, r_rm.text
    assert r_rm.json()['api_key_configured'] is False
    with tx() as conn:
        row = one(conn, 'select api_key_enc from ai_provider_config where id=1')
        assert row['api_key_enc'] is None


def test_provider_or_endpoint_change_requires_new_key():
    sup_api, _ = admin_api('sup_swap', role='superadmin')
    assert sup_api.put('/admin/ai/config', json=_payload(model='gpt-4o-mini', enabled=True, api_key='sk-openai-1')).status_code == 200

    r_swap = sup_api.put('/admin/ai/config', json=_payload(
        provider='anthropic',
        model='claude-3-5-sonnet',
        enabled=True,
        api_key='',
    ))
    assert r_swap.status_code == 422
    assert r_swap.json()['code'] == 'api_key_required'

    r_ep = sup_api.put('/admin/ai/config', json=_payload(
        provider='openai',
        model='gpt-4o-mini',
        endpoint='https://gateway.exemplo.com/v1',
        enabled=True,
        api_key=None,
    ))
    assert r_ep.status_code == 422
    assert r_ep.json()['code'] == 'api_key_required'

    # Informando nova chave, a troca é aceita.
    r_ok = sup_api.put('/admin/ai/config', json=_payload(
        provider='anthropic',
        model='claude-3-5-sonnet',
        enabled=True,
        api_key='sk-ant-2',
    ))
    assert r_ok.status_code == 200, r_ok.text
    with tx() as conn:
        row = one(conn, 'select provider, api_key_enc from ai_provider_config where id=1')
        assert row['provider'] == 'anthropic'
        assert security.decrypt(row['api_key_enc']) == 'sk-ant-2'


def test_validations_llama_https_and_prompt_limit():
    sup_api, _ = admin_api('sup_val', role='superadmin')

    r_http = sup_api.put('/admin/ai/config', json=_payload(endpoint='http://inseguro.exemplo.com/v1'))
    assert r_http.status_code == 422
    assert r_http.json()['code'] == 'invalid_endpoint'

    for unsafe in (
        'https://user:pass@api.exemplo.com/v1',
        'https://api.exemplo.com/v1?key=123',
        'https://api.exemplo.com/v1#frag',
    ):
        r_unsafe = sup_api.put('/admin/ai/config', json=_payload(endpoint=unsafe))
        assert r_unsafe.status_code == 422
        assert r_unsafe.json()['code'] == 'invalid_endpoint'

    r_llama_no_ep = sup_api.put('/admin/ai/config', json=_payload(provider='llama', model='llama3.1', endpoint=''))
    assert r_llama_no_ep.status_code == 422
    assert r_llama_no_ep.json()['code'] == 'endpoint_required'

    r_llama_ok = sup_api.put('/admin/ai/config', json=_payload(
        provider='llama',
        model='llama3.1',
        endpoint='https://llama.exemplo.com/v1',
        enabled=True,
    ))
    assert r_llama_ok.status_code == 200, r_llama_ok.text

    r_long = sup_api.put('/admin/ai/config', json=_payload(
        provider='llama',
        model='llama3.1',
        endpoint='https://llama.exemplo.com/v1',
        system_prompt='x' * 8001,
    ))
    assert r_long.status_code == 422


def test_rls_and_singleton_enforced():
    with get_pool().connection() as conn:
        rls = conn.execute(
            "select relrowsecurity from pg_class where relnamespace='public'::regnamespace and relname='ai_provider_config'"
        ).fetchone()
        assert rls and rls['relrowsecurity'] is True
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute('insert into ai_provider_config (id) values (2)')


def test_audit_row_change_preserves_all_previously_redacted_columns():
    """Garante que a última definição de audit_row_change mascara todas as colunas das migrations anteriores + api_key_enc."""
    prior_cols: set[str] = set()
    redact_re = re.compile(r'v_redact\s+text\[\]\s*:=\s*array\[(.*?)\];', re.IGNORECASE | re.DOTALL)
    for mig in sorted(MIGRATIONS_DIR.glob('[0-9][0-9][0-9]_*.sql')):
        if mig.name.startswith('080_'):
            continue
        sql = mig.read_text(encoding='utf-8')
        for m in redact_re.finditer(sql):
            prior_cols.update(re.findall(r"'([a-z0-9_]+)'", m.group(1)))

    assert 'credentials_enc' in prior_cols
    assert 'outbound_token_enc' in prior_cols

    with get_pool().connection() as conn:
        fn_def = conn.execute(
            "select pg_get_functiondef('public.audit_row_change()'::regprocedure) as def"
        ).fetchone()['def']

    m_live = redact_re.search(fn_def)
    assert m_live is not None
    live_cols = set(re.findall(r"'([a-z0-9_]+)'", m_live.group(1)))
    assert prior_cols <= live_cols
    assert 'api_key_enc' in live_cols
