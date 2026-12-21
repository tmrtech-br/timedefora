import base64
import io
import json

import pytest
from PIL import Image

from app.services import ps5_screen_ai
from app.core.errors import AppError


def sample():
    out = io.BytesIO()
    Image.new('RGB', (320, 180), 'red').save(out, format='PNG')
    return base64.b64encode(out.getvalue()).decode()


@pytest.mark.parametrize('answer', [
    '', 'texto livre', '{}', '{"screen":"menu","confidence":"high"}',
    '{"screen":"game","confidence":"high","extra":1}',
    '{"screen":"game","screen":"other","confidence":"high"}',
])
def test_untrusted_or_ambiguous_ai_response_is_inconclusive(answer):
    assert ps5_screen_ai.parse_answer(answer) == {'screen': 'uncertain', 'confidence': 'low'}


def test_valid_image_and_no_image_persistence(monkeypatch):
    sent = []
    def request(*args, **kw):
        sent.append(kw['json'])
        return type('Response', (), {'raise_for_status': lambda self: None,
            'json': lambda self: {'content': [{'type': 'text', 'text': json.dumps({'screen':'game','confidence':'high'})}]}})()
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', request)
    monkeypatch.setattr(ps5_screen_ai.security, 'decrypt', lambda _: 'secret')
    cfg = {'enabled': True, 'provider': 'anthropic', 'model': 'claude-haiku-5-5', 'api_key_enc': 'sealed', 'endpoint': ''}
    assert ps5_screen_ai.classify(cfg, sample()) == {'screen': 'game', 'confidence': 'high'}
    assert sent[0]['max_tokens'] == 700


def test_disallowed_model_and_invalid_image_never_call_provider(monkeypatch):
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', lambda *a, **k: pytest.fail('external call'))
    cfg = {'enabled': True, 'provider': 'unsupported', 'model': 'expensive', 'api_key_enc': 'sealed', 'endpoint': ''}
    with pytest.raises(AppError):
        ps5_screen_ai.classify(cfg, sample())
    cfg['provider'] = 'anthropic'
    with pytest.raises(AppError):
        ps5_screen_ai.classify(cfg, 'not-base64')


def test_agent_endpoint_requires_recorded_outage_and_enforces_budget(monkeypatch):
    from contextlib import nullcontext
    from uuid import uuid4
    from app.routers import play
    from app.services import settings_store
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    calls = []
    def row(conn, sql, args=None):
        if 'console_agents' in sql:
            return {'id': 'agent'}
        if 'session_console_outages' in sql:
            return {'id': 34} if args[2] == 12 else None
        return {'enabled': True}
    monkeypatch.setattr(play, 'one', row)
    monkeypatch.setattr(play, 'get_settings', lambda conn: {'ps5_disconnect_ai_enabled': True})
    monkeypatch.setattr(play.security, 'rate_limit', lambda *args: calls.append(args))
    monkeypatch.setattr(ps5_screen_ai, 'prepare', lambda cfg, image: image)
    monkeypatch.setattr(ps5_screen_ai, 'classify_prepared', lambda cfg, image: {'screen': 'game', 'confidence': 'high'})
    body = play.Ps5DisconnectScreenIn(session_id=uuid4(), agent_sequence=12, image_base64=sample())
    with pytest.raises(AppError) as error:
        play.agent_ps5_disconnect_screen(body, authorization='')
    assert error.value.status == 401 and not calls
    result = play.agent_ps5_disconnect_screen(body, authorization='Bearer agent-token')
    assert result['screen'] == 'game'
    assert calls[0] == ('ps5-screen-event:34', 4, 86400)
    assert calls[1][0].startswith('ps5-screen-day:') and calls[1][1:] == (60, 86400)
    calls.clear()
    body.agent_sequence = 13
    with pytest.raises(AppError) as error:
        play.agent_ps5_disconnect_screen(body, authorization='Bearer agent-token')
    assert error.value.status == 403 and not calls
    monkeypatch.setattr(play, 'get_settings', lambda conn: {'ps5_disconnect_ai_enabled': False})
    with pytest.raises(AppError) as error:
        play.agent_ps5_disconnect_screen(body, authorization='Bearer agent-token')
    assert error.value.code == 'screen_ai_disabled' and not calls


def test_provider_failure_is_generic_and_unavailable(monkeypatch):
    monkeypatch.setattr(ps5_screen_ai.security, 'decrypt', lambda _: 'secret')
    def fail(*args, **kwargs):
        raise RuntimeError('potentially sensitive provider message')
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', fail)
    cfg = {'enabled': True, 'provider': 'anthropic', 'model': 'claude-haiku-5-5', 'api_key_enc': 'sealed', 'endpoint': ''}
    with pytest.raises(AppError) as error:
        ps5_screen_ai.classify(cfg, sample())
    assert error.value.status == 503
    assert 'sensitive' not in str(error.value)


def test_rejects_oversized_image_before_provider(monkeypatch):
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', lambda *a, **k: pytest.fail('external call'))
    out = io.BytesIO()
    Image.new('RGB', (641, 2), 'red').save(out, format='PNG')
    cfg = {'enabled': True, 'provider': 'anthropic', 'model': 'claude-haiku-5-5', 'api_key_enc': 'sealed', 'endpoint': ''}
    with pytest.raises(AppError) as error:
        ps5_screen_ai.classify(cfg, base64.b64encode(out.getvalue()).decode())
    assert error.value.code == 'invalid_screen_image'


def test_budget_rejection_never_calls_provider(monkeypatch):
    from contextlib import nullcontext
    from uuid import uuid4
    from app.routers import play
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    def row(conn, sql, args=None):
        if 'console_agents' in sql:
            return {'id': 'agent'}
        if 'session_console_outages' in sql:
            return {'id': 34}
        return {'enabled': True}
    monkeypatch.setattr(play, 'one', row)
    monkeypatch.setattr(play, 'get_settings', lambda conn: {'ps5_disconnect_ai_enabled': True})
    def over_budget(*args):
        raise AppError(429, 'rate_limited', 'limite')
    monkeypatch.setattr(play.security, 'rate_limit', over_budget)
    monkeypatch.setattr(ps5_screen_ai, 'prepare', lambda cfg, image: image)
    monkeypatch.setattr(ps5_screen_ai, 'classify_prepared', lambda *a: pytest.fail('external call'))
    body = play.Ps5DisconnectScreenIn(session_id=uuid4(), agent_sequence=12, image_base64=sample())
    with pytest.raises(AppError) as error:
        play.agent_ps5_disconnect_screen(body, authorization='Bearer agent-token')
    assert error.value.status == 429


def test_screen_endpoint_large_body_reaches_route_through_real_middleware(monkeypatch):
    from contextlib import nullcontext
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from app import main
    from app.routers import play
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play, 'get_settings', lambda conn: {'ps5_disconnect_ai_enabled': True})
    def row(conn, sql, args=None):
        if 'console_agents' in sql:
            return {'id': 'agent'}
        if 'session_console_outages' in sql:
            return {'id': 34}
        return {'enabled': True, 'provider': 'anthropic', 'model': 'claude-haiku-5-5',
                'api_key_enc': 'sealed', 'endpoint': ''}
    monkeypatch.setattr(play, 'one', row)
    monkeypatch.setattr(play.security, 'rate_limit', lambda *args: None)
    client = TestClient(main.app)
    response = client.post('/agents/ps5-disconnect-screen', headers={'Authorization': 'Bearer test'},
        json={'session_id': str(uuid4()), 'agent_sequence': 1, 'image_base64': 'a' * 100000})
    assert response.status_code == 422 and response.json()['code'] == 'invalid_screen_image'


def test_invalid_configuration_or_image_does_not_consume_budget(monkeypatch):
    from contextlib import nullcontext
    from uuid import uuid4
    from app.routers import play
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play, 'get_settings', lambda conn: {'ps5_disconnect_ai_enabled': True})
    cfg = {'enabled': True, 'provider': 'unsupported', 'model': 'bad', 'api_key_enc': 'sealed', 'endpoint': ''}
    def row(conn, sql, args=None):
        if 'console_agents' in sql:
            return {'id': 'agent'}
        if 'session_console_outages' in sql:
            return {'id': 34}
        return cfg
    monkeypatch.setattr(play, 'one', row)
    calls = []
    monkeypatch.setattr(play.security, 'rate_limit', lambda *args: calls.append(args))
    body = play.Ps5DisconnectScreenIn(session_id=uuid4(), agent_sequence=1, image_base64='bad')
    with pytest.raises(AppError) as error:
        play.agent_ps5_disconnect_screen(body, authorization='Bearer agent-token')
    assert error.value.code == 'screen_ai_unavailable' and not calls
    cfg['provider'] = 'anthropic'
    with pytest.raises(AppError) as error:
        play.agent_ps5_disconnect_screen(body, authorization='Bearer agent-token')
    assert error.value.code == 'invalid_screen_image' and not calls


def test_screen_endpoint_keeps_own_body_limit_and_other_routes_global(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)
    client = TestClient(main.app)
    body = b'x' * (300 * 1024 + 1)
    for path in ('/agents/ps5-disconnect-screen', '/auth/login'):
        response = client.post(path, content=body, headers={'content-type': 'application/json'})
        assert response.status_code == 413 and response.json()['code'] == 'payload_too_large'


def test_openai_configured_endpoint_and_model(monkeypatch):
    calls = []
    def request(method, url, **kwargs):
        calls.append((url, kwargs))
        return type('Response', (), {'status_code': 200, 'raise_for_status': lambda self: None,
            'json': lambda self: {'choices': [{'message': {'content': '{"screen":"game","confidence":"high"}'}}]}})()
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', request)
    monkeypatch.setattr(ps5_screen_ai.security, 'decrypt', lambda _: 'secret')
    cfg = {'enabled': True, 'provider': 'openai', 'model': 'custom-model', 'endpoint': 'https://example.com/v1', 'api_key_enc': 'sealed'}
    assert ps5_screen_ai.classify(cfg, sample()) == {'screen': 'game', 'confidence': 'high'}
    assert calls[0][0] == 'https://example.com/v1/chat/completions'
    assert calls[0][1]['json']['model'] == 'custom-model'
    assert calls[0][1]['json']['messages'][1]['content'][0]['image_url']['url'].startswith('data:image/jpeg;base64,')


def test_anthropic_thinking_and_configured_endpoint(monkeypatch):
    calls = []
    def request(method, url, **kwargs):
        calls.append((url, kwargs))
        return type('Response', (), {'raise_for_status': lambda self: None,
            'json': lambda self: {'content': [{'type': 'thinking', 'thinking': 'private'},
                {'type': 'text', 'text': '{"screen":"game","confidence":"high"}'}]}})()
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', request)
    monkeypatch.setattr(ps5_screen_ai.security, 'decrypt', lambda _: 'secret')
    cfg = {'enabled': True, 'provider': 'anthropic', 'model': 'custom', 'endpoint': 'https://example.com', 'api_key_enc': 'sealed'}
    assert ps5_screen_ai.classify(cfg, sample()) == {'screen': 'game', 'confidence': 'high'}
    assert calls[0][0] == 'https://example.com/v1/messages'
    assert calls[0][1]['json']['max_tokens'] == 700


def test_openai_retry_shares_deadline_and_budget(monkeypatch):
    calls = []
    times = iter([100.0, 100.0, 104.0])
    monkeypatch.setattr(ps5_screen_ai, 'monotonic', lambda: next(times))
    def request(method, url, **kwargs):
        calls.append((kwargs['timeout'], dict(kwargs['json'])))
        if len(calls) == 1:
            return type('Response', (), {'status_code': 400, 'text': 'max_tokens'})()
        return type('Response', (), {'status_code': 200, 'raise_for_status': lambda self: None,
            'json': lambda self: {'choices': [{'message': {'content': '{"screen":"other","confidence":"high"}'}}]}})()
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', request)
    monkeypatch.setattr(ps5_screen_ai.security, 'decrypt', lambda _: 'secret')
    cfg = {'enabled': True, 'provider': 'openai', 'model': 'custom', 'endpoint': '', 'api_key_enc': 'sealed'}
    assert ps5_screen_ai.classify(cfg, sample()) == {'screen': 'other', 'confidence': 'high'}
    assert calls[0][1]['max_tokens'] == 700
    assert calls[1][1]['max_completion_tokens'] == 700
    assert calls[1][0] < calls[0][0] < 12


def test_markdown_json_response():
    assert ps5_screen_ai.parse_answer('```json\n{"screen":"game","confidence":"high"}\n```') == {'screen': 'game', 'confidence': 'high'}


def test_retry_is_not_sent_after_deadline(monkeypatch):
    times = iter([100.0, 100.0, 109.1])
    monkeypatch.setattr(ps5_screen_ai, 'monotonic', lambda: next(times))
    calls = []
    def request(*args, **kwargs):
        calls.append(1)
        return type('Response', (), {'status_code': 400, 'text': 'max_tokens'})()
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', request)
    monkeypatch.setattr(ps5_screen_ai.security, 'decrypt', lambda _: 'secret')
    cfg = {'enabled': True, 'provider': 'openai', 'model': 'custom', 'endpoint': '', 'api_key_enc': 'sealed'}
    with pytest.raises(AppError) as error:
        ps5_screen_ai.classify(cfg, sample())
    assert error.value.code == 'screen_ai_unavailable'
    assert len(calls) == 1


@pytest.mark.parametrize('answer', [None, ''])
def test_empty_provider_response_is_inconclusive(monkeypatch, answer):
    def request(*args, **kwargs):
        return type('Response', (), {'status_code': 200, 'raise_for_status': lambda self: None,
            'json': lambda self: {'choices': [{'message': {'content': answer}}]}})()
    monkeypatch.setattr(ps5_screen_ai.endpoint_http, 'request', request)
    monkeypatch.setattr(ps5_screen_ai.security, 'decrypt', lambda _: 'secret')
    cfg = {'enabled': True, 'provider': 'openai', 'model': 'custom', 'endpoint': '', 'api_key_enc': 'sealed'}
    assert ps5_screen_ai.classify(cfg, sample()) == {'screen': 'uncertain', 'confidence': 'low'}


def test_prompt_classifies_console_home_menu_as_other():
    """Teste real de 21/12: menu inicial com arte do jogo foi lido como game/high."""
    text = ps5_screen_ai.SYSTEM.lower()
    other = text[text.index('other:'):text.index('uncertain:')]
    for marker in ('menu inicial', 'arte', 'jogos', 'mídia'):
        assert marker in other
