"""Teto global do corpo HTTP (middleware ASGI puro): sem banco e sem rede.

Cobre o middleware isolado (Content-Length, streaming, exceções por rota, sem eco do corpo) e a
fiação real em `app.main` (rotas públicas /auth/login e /auth/register com TestClient).
"""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import settings
from app.core import body_limit
from app.core.body_limit import (BODY_LIMIT_EXCEPTIONS, DEFAULT_MAX_BODY_BYTES, KIB, MIB, MULTIPART_OVERHEAD,
                                 BodyLimitMiddleware)

LIMIT = 1000
SECRET = 'SEGREDO-NAO-PODE-VOLTAR-NA-RESPOSTA'


class Harness:
    """Executa o middleware sobre um app ASGI mínimo e registra tudo o que aconteceu."""

    def __init__(self, downstream, *, limit=LIMIT, exceptions=()):
        self.app = BodyLimitMiddleware(downstream, max_body_bytes=limit, exceptions=exceptions)

    def run(self, *, method='POST', path='/x', headers=(), chunks=(b'',), more_after_last=False, scope_type='http'):
        out = {'sent': [], 'receive_calls': 0}
        queue = list(chunks)

        async def receive():
            out['receive_calls'] += 1
            if not queue:
                return {'type': 'http.disconnect'}
            body = queue.pop(0)
            return {'type': 'http.request', 'body': body, 'more_body': bool(queue)}

        async def send(message):
            out['sent'].append(message)

        scope = {'type': scope_type, 'method': method, 'path': path,
                 'headers': [(k.lower().encode(), str(v).encode()) for k, v in headers]}
        asyncio.run(self.app(scope, receive, send))
        out['remaining'] = len(queue)
        return out


def status_of(out):
    starts = [m for m in out['sent'] if m['type'] == 'http.response.start']
    return starts[0]['status'] if starts else None


def body_of(out):
    return b''.join(m.get('body', b'') for m in out['sent'] if m['type'] == 'http.response.body')


def reader(read_all=True):
    """App que lê o corpo inteiro e responde 200 com o total lido (como um endpoint JSON)."""
    state = {'called': 0, 'read': 0}

    async def app(scope, receive, send):
        state['called'] += 1
        while True:
            message = await receive()
            if message['type'] != 'http.request':
                break
            state['read'] += len(message['body'])
            if not message.get('more_body'):
                break
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': str(state['read']).encode()})

    app.state = state
    return app


def assert_controlled_413(out, limit=LIMIT):
    assert status_of(out) == 413
    payload = json.loads(body_of(out))
    assert set(payload) == {'detail', 'code'}
    assert payload['code'] == 'payload_too_large'
    assert SECRET not in body_of(out).decode()
    start = [m for m in out['sent'] if m['type'] == 'http.response.start'][0]
    assert (b'content-type', b'application/json') in start['headers']
    return payload


# ------------------------------------------------------------------ Content-Length
def test_content_length_above_limit_is_rejected_without_reading_or_calling_app():
    app = reader()
    out = Harness(app).run(headers=[('content-length', LIMIT + 1)], chunks=[b'x' * 10])
    payload = assert_controlled_413(out)
    assert 'limite' in payload['detail']
    assert app.state['called'] == 0
    assert out['receive_calls'] == 0


def test_content_length_at_limit_passes():
    app = reader()
    out = Harness(app).run(headers=[('content-length', LIMIT)], chunks=[b'x' * LIMIT])
    assert status_of(out) == 200 and body_of(out) == str(LIMIT).encode()


def test_invalid_content_length_falls_back_to_streaming_count():
    app = reader()
    out = Harness(app).run(headers=[('content-length', 'abc')], chunks=[b'x' * (LIMIT + 1)])
    assert_controlled_413(out)


def test_largest_of_duplicate_content_length_values_is_used():
    out = Harness(reader()).run(headers=[('content-length', 5), ('content-length', LIMIT + 1)], chunks=[b'x'])
    assert status_of(out) == 413


def test_arbitrarily_long_content_length_is_rejected_without_integer_conversion():
    out = Harness(reader()).run(headers=[('content-length', '9' * 5000)])
    assert_controlled_413(out)
    assert out['receive_calls'] == 0


def test_disconnect_from_request_stream_after_rejection_does_not_escape():
    from starlette.requests import Request

    async def downstream(scope, receive, send):
        async for _ in Request(scope, receive).stream():
            pass

    out = Harness(downstream).run(chunks=[b'x' * 600, b'x' * 600, b'unread'])
    assert_controlled_413(out)
    assert out['remaining'] == 1


# ------------------------------------------------------------------ streaming
def test_streaming_without_content_length_is_cut_at_limit_and_rest_is_not_read():
    app = reader()
    chunks = [SECRET.encode() + b'x' * 300] + [b'y' * 300] * 9
    out = Harness(app).run(chunks=chunks)
    assert_controlled_413(out)
    # Leu 300+300+300+300 = 1200 > 1000 (4 pedaços); os outros 6 não foram consumidos.
    assert out['remaining'] == 6
    assert app.state['read'] < LIMIT + 300


def test_false_content_length_smaller_than_real_body_is_still_limited():
    out = Harness(reader()).run(headers=[('content-length', 10)], chunks=[b'x' * 600, b'x' * 600])
    assert_controlled_413(out)


def test_streaming_exactly_at_limit_passes_and_one_more_byte_fails():
    ok = Harness(reader()).run(chunks=[b'x' * 500, b'x' * 500])
    assert status_of(ok) == 200
    over = Harness(reader()).run(chunks=[b'x' * 500, b'x' * 501])
    assert_controlled_413(over)


def test_app_that_turns_read_errors_into_400_still_yields_single_413():
    """O FastAPI converte qualquer falha de leitura em 400; o 413 enviado antes deve prevalecer."""
    async def fastapi_like(scope, receive, send):
        try:
            while True:
                message = await receive()
                if message['type'] == 'http.disconnect':
                    raise RuntimeError('cliente desconectou')
                if not message.get('more_body'):
                    break
        except Exception:  # noqa: BLE001
            await send({'type': 'http.response.start', 'status': 400, 'headers': []})
            await send({'type': 'http.response.body', 'body': b'{"detail":"parse"}'})

    out = Harness(fastapi_like).run(chunks=[b'x' * 600, b'x' * 600, b'x' * 600])
    assert_controlled_413(out)
    assert [m['status'] for m in out['sent'] if m['type'] == 'http.response.start'] == [413]
    assert b'parse' not in body_of(out)


def test_overflow_after_response_started_does_not_send_a_second_response():
    async def early_responder(scope, receive, send):
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        while True:
            message = await receive()
            if message['type'] != 'http.request' or not message.get('more_body'):
                break
        await send({'type': 'http.response.body', 'body': b'ok'})

    out = Harness(early_responder).run(chunks=[b'x' * 600, b'x' * 600])
    assert [m['status'] for m in out['sent'] if m['type'] == 'http.response.start'] == [200]


def test_empty_and_get_requests_pass():
    app = reader()
    assert status_of(Harness(app).run(method='GET', chunks=[b''])) == 200
    assert status_of(Harness(app).run(method='POST', chunks=[b''], headers=[('content-length', 0)])) == 200


def test_non_http_scopes_are_not_limited():
    seen = []

    async def downstream(scope, receive, send):
        seen.append(scope['type'])

    for kind in ('websocket', 'lifespan'):
        Harness(downstream, limit=1).run(scope_type=kind, headers=[('content-length', 999)])
    assert seen == ['websocket', 'lifespan']


def test_limit_must_be_positive():
    with pytest.raises(ValueError):
        BodyLimitMiddleware(reader(), max_body_bytes=0)


# ------------------------------------------------------------------ exceções por rota
RULES = BODY_LIMIT_EXCEPTIONS


def limit_for(method, path, default=DEFAULT_MAX_BODY_BYTES):
    return BodyLimitMiddleware(reader(), max_body_bytes=default, exceptions=RULES).limit_for(method, path)


@pytest.mark.parametrize('method,path,expected', [
    ('POST', '/me/avatar', 2 * MIB + MULTIPART_OVERHEAD),
    ('POST', '/me/avatar/', 2 * MIB + MULTIPART_OVERHEAD),
    ('POST', '/support/tickets/9b2f6f0e-0000-0000-0000-000000000000/attachments', 1 * MIB + MULTIPART_OVERHEAD),
    ('PUT', '/owner/consoles/abc/launch-scripts/def', 4 * MIB),
    ('PUT', '/admin/consoles/abc/launch-scripts/def', 4 * MIB),
    ('POST', '/owner/consoles/abc/launch-scripts/def/test', 4 * MIB),
    ('POST', '/admin/consoles/abc/launch-scripts/def/test', 4 * MIB),
    ('PUT', '/admin/notification-templates/abc', 256 * KIB),
    ('POST', '/admin/policies', 256 * KIB),
    ('POST', '/webhooks/mercadopago', None),
])
def test_documented_exceptions(method, path, expected):
    assert limit_for(method, path) == expected


@pytest.mark.parametrize('method,path', [
    ('POST', '/auth/login'), ('POST', '/auth/register'), ('POST', '/auth/password/forgot'),
    ('POST', '/auth/password/reset'), ('POST', '/me/password'),
    ('GET', '/me/avatar'), ('PUT', '/me/avatar'), ('DELETE', '/me/avatar'),
    ('POST', '/me/avatar/extra'), ('POST', '/support/tickets'), ('POST', '/support/tickets/abc/messages'),
    ('PUT', '/owner/consoles/abc/launch-scripts/def/title'), ('POST', '/owner/consoles/abc/launch-scripts/def'),
    ('POST', '/agents/heartbeat'), ('GET', '/webhooks/mercadopago'), ('PUT', '/webhooks/mercadopago'),
    ('POST', '/webhooks/mercadopago/x'),
])
def test_everything_else_keeps_default_limit(method, path):
    assert limit_for(method, path) == DEFAULT_MAX_BODY_BYTES


def test_avatar_sized_upload_passes_but_default_route_with_same_size_is_rejected():
    big = b'x' * (100 * KIB)
    rules = BODY_LIMIT_EXCEPTIONS
    avatar = Harness(reader(), limit=DEFAULT_MAX_BODY_BYTES, exceptions=rules).run(
        path='/me/avatar', headers=[('content-length', len(big))], chunks=[big])
    assert status_of(avatar) == 200
    login = Harness(reader(), limit=DEFAULT_MAX_BODY_BYTES, exceptions=rules).run(
        path='/auth/login', headers=[('content-length', len(big))], chunks=[big])
    assert status_of(login) == 413


def test_avatar_above_its_own_ceiling_is_rejected():
    out = Harness(reader(), limit=DEFAULT_MAX_BODY_BYTES, exceptions=RULES).run(
        path='/me/avatar', headers=[('content-length', 2 * MIB + MULTIPART_OVERHEAD + 1)], chunks=[b'x'])
    assert status_of(out) == 413


def test_exempt_route_is_not_limited_by_the_middleware():
    out = Harness(reader(), limit=10, exceptions=RULES).run(
        path='/webhooks/mercadopago', headers=[('content-length', 5000)], chunks=[b'x' * 5000])
    assert status_of(out) == 200


def test_exceptions_are_consistent_with_the_services_limits():
    from app.services import launch_scripts as ls, support_attachments as sa

    assert limit_for('POST', '/support/tickets/t/attachments') >= sa.MAX_ATTACHMENT_BYTES + MULTIPART_OVERHEAD
    base64_images = ls.MAX_IMAGES * -(-ls.MAX_IMAGE_BYTES // 3) * 4
    assert limit_for('PUT', '/owner/consoles/c/launch-scripts/g') >= base64_images + 64 * KIB
    avatar_limit = 2 * MIB  # me.upload_avatar lê 2 MiB + 1
    assert limit_for('POST', '/me/avatar') >= avatar_limit + MULTIPART_OVERHEAD
    # Toda exceção tem motivo documentado.
    assert all(rule.reason for rule in RULES)
    # Nenhuma exceção pode afrouxar rotas públicas de autenticação.
    for path in ('/auth/login', '/auth/register', '/auth/password/forgot', '/auth/password/reset'):
        assert limit_for('POST', path) == DEFAULT_MAX_BODY_BYTES


def test_settings_default_and_wiring():
    assert settings.max_request_body_bytes == DEFAULT_MAX_BODY_BYTES == 64 * KIB
    assert any(m.cls is BodyLimitMiddleware for m in main.app.user_middleware)


def test_error_payload_format_matches_api_errors():
    payload = json.loads(body_limit.too_large_payload(64 * KIB))
    assert payload == {'detail': 'O corpo da requisição excede o limite de 64 KiB.', 'code': 'payload_too_large'}


# ------------------------------------------------------------------ app real (sem banco)
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)
    return TestClient(main.app)


def _json_body(size):
    return json.dumps({'email': 'a@example.test', 'password': 'x', 'pad': SECRET + 'p' * size})


@pytest.mark.parametrize('route', ['/auth/login', '/auth/register'])
def test_real_app_rejects_oversized_content_length(client, route):
    body = _json_body(DEFAULT_MAX_BODY_BYTES)
    response = client.post(route, content=body, headers={'content-type': 'application/json'})
    assert response.status_code == 413
    assert response.json() == {'detail': 'O corpo da requisição excede o limite de 64 KiB.', 'code': 'payload_too_large'}
    assert SECRET not in response.text
    assert response.headers['x-content-type-options'] == 'nosniff'


@pytest.mark.parametrize('route', ['/auth/login', '/auth/register'])
def test_real_app_rejects_oversized_streaming_body(client, route):
    produced = []

    def chunks():
        yield SECRET.encode() + b'{' + b'p' * 30000
        for _ in range(20):
            produced.append(1)
            yield b'p' * 30000

    response = client.post(route, content=chunks(), headers={'content-type': 'application/json'})
    assert response.status_code == 413
    assert response.json()['code'] == 'payload_too_large'
    assert SECRET not in response.text


@pytest.mark.parametrize('route', ['/auth/login', '/auth/register'])
def test_real_app_streaming_without_content_length_direct_asgi(monkeypatch, route):
    """Chunked de verdade: sem Content-Length e com o corpo entregue em partes; o resto não é lido."""
    monkeypatch.setattr(main, '_maintenance_status', lambda: None)
    pulled = []
    parts = [b'{"p":"' + SECRET.encode() + b'x' * 40000] + [b'y' * 40000] * 8
    queue = list(parts)
    sent = []

    async def receive():
        if not queue:
            return {'type': 'http.disconnect'}
        pulled.append(1)
        body = queue.pop(0)
        return {'type': 'http.request', 'body': body, 'more_body': bool(queue)}

    async def send(message):
        sent.append(message)

    scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1', 'method': 'POST', 'path': route,
             'raw_path': route.encode(), 'query_string': b'', 'root_path': '', 'scheme': 'http',
             'headers': [(b'content-type', b'application/json'), (b'transfer-encoding', b'chunked')],
             'client': ('127.0.0.1', 5000), 'server': ('testserver', 80)}
    asyncio.run(main.app(scope, receive, send))
    statuses = [m['status'] for m in sent if m['type'] == 'http.response.start']
    assert statuses == [413]
    body = b''.join(m.get('body', b'') for m in sent if m['type'] == 'http.response.body')
    assert json.loads(body)['code'] == 'payload_too_large'
    assert SECRET.encode() not in body
    assert len(pulled) == 2 and len(queue) == 7  # 40 KB + 40 KB > 64 KiB; os demais 7 não foram lidos


def test_real_app_normal_body_reaches_validation(client):
    response = client.post('/auth/login', json={'email': 'a@example.test', 'password': 'x' * 129})
    assert response.status_code == 422  # passou pelo teto e foi barrado pelo max_length da senha
    assert response.json()['code'] == 'validation_error'


def test_real_app_error_413_carries_cors_for_allowed_origin(client):
    origin = settings.cors_origins[0]
    response = client.post('/auth/login', content=b'x' * (DEFAULT_MAX_BODY_BYTES + 1),
                           headers={'content-type': 'application/json', 'origin': origin})
    assert response.status_code == 413
    assert response.headers['access-control-allow-origin'] == origin


def test_real_avatar_multipart_above_default_limit_without_database(tmp_path, monkeypatch):
    """Parser multipart e sanitização reais; somente a persistência do perfil é substituída."""
    import io
    import random
    from contextlib import contextmanager
    from types import SimpleNamespace

    from fastapi import FastAPI
    from PIL import Image
    from app.routers import me

    @contextmanager
    def fake_tx():
        yield SimpleNamespace(execute=lambda *args: None)

    monkeypatch.setattr(me, 'tx', fake_tx)
    monkeypatch.setattr(me, 'one', lambda *args: None)
    monkeypatch.setattr(me, 'MEDIA_DIR', tmp_path)
    app = FastAPI()
    app.include_router(me.router)
    app.add_middleware(BodyLimitMiddleware)
    app.dependency_overrides[me.current_user] = lambda: SimpleNamespace(user_id='test-user')
    png = io.BytesIO()
    Image.frombytes('RGB', (160, 160), random.Random(308).randbytes(160 * 160 * 3)).save(png, format='PNG')
    assert len(png.getvalue()) > DEFAULT_MAX_BODY_BYTES
    response = TestClient(app).post('/me/avatar', files={'file': ('avatar.png', png.getvalue(), 'image/png')})
    assert response.status_code == 200
    assert response.json()['avatar_url'].startswith('/api/media/avatars/')
    assert len(list((tmp_path / 'avatars').iterdir())) == 1


def test_real_app_normal_register_body_reaches_validation(client):
    response = client.post('/auth/register', json={'email': 'a@example.test', 'password': 'x' * 129})
    assert response.status_code == 422
    assert response.json()['code'] == 'validation_error'


def test_leading_zeroes_in_content_length_do_not_make_a_small_body_oversized():
    out = Harness(reader()).run(headers=[('content-length', '0' * 5000 + '1')], chunks=[b'x'])
    assert status_of(out) == 200


def test_real_webhook_keeps_its_own_limit_and_rejection_accounting(client, monkeypatch):
    from app.routers import play

    rejections = []
    monkeypatch.setattr(play.security, 'rate_limit', lambda *args: rejections.append(args))
    response = client.post('/webhooks/mercadopago', content=b'x' * (64 * KIB + 1))
    assert response.status_code == 413
    assert response.json() == {'detail': 'Payload excede o limite de 64 KiB.', 'code': 'payload_too_large'}
    assert len(rejections) == 1
