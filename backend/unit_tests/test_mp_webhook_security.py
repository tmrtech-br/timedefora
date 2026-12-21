"""BUG-0087: entrada do webhook isolada, sem banco ou chamadas ao provedor."""
import asyncio
from contextlib import contextmanager
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.errors import AppError, too_many
from app.routers import play
from app.services.payment_config import EffectivePaymentConfig


@pytest.fixture
def webhook(monkeypatch):
    conn = Mock()
    record = Mock(return_value={'id': 'event'})
    process = Mock(return_value='approved')
    rates = []
    hits = {}

    @contextmanager
    def tx():
        yield conn

    def rate_limit(key, limit, window):
        rates.append((key, limit, window))
        hits[key] = hits.get(key, 0) + 1
        if hits[key] > limit:
            raise too_many()

    mp_config = EffectivePaymentConfig('test', '', 'isolated-webhook-secret', 'nenhuma', 'env')
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(play.settings, 'mp_webhook_secret', 'isolated-webhook-secret')
    monkeypatch.setattr(play, 'get_effective_mp_config', lambda conn: mp_config)
    monkeypatch.setattr(play.payments, 'record_webhook', record)
    monkeypatch.setattr(play.payments, 'process_mp_notification', process)
    monkeypatch.setattr(play.security, 'rate_limit', rate_limit)

    def send(raw=None, *, signed=False, expired=False, wrong_hmac=False, query=True, ip='192.0.2.1',
             chunks=None, length=None):
        raw = raw if raw is not None else json.dumps({
            'action': 'payment.updated', 'type': 'payment', 'data': {'id': '999001'},
        }).encode()
        messages = iter(chunks if chunks is not None else [raw])

        async def receive():
            chunk = next(messages, None)
            return {'type': 'http.request', 'body': chunk or b'', 'more_body': chunk is not None}

        headers = [] if length is None else [(b'content-length', str(length).encode())]
        # Não confiar no X-Forwarded-For arbitrário (BUG-0043).
        headers.append((b'x-forwarded-for', b'198.51.100.2'))
        request = Request({'type': 'http', 'method': 'POST', 'path': '/webhooks/mercadopago',
                           'headers': headers, 'client': (ip, 1234),
                           'query_string': b'data.id=999001&type=payment' if query else b''}, receive)
        ts = int(time.time()) - (3600 if expired else 0)
        manifest = f'id:999001;request-id:req;ts:{ts};'
        sig = hmac.new(play.settings.mp_webhook_secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
        signature = f'ts={ts},v1={sig}' if signed else ''
        if wrong_hmac:
            signature = f'ts={ts},v1={"0" * 64}'
        return asyncio.run(play.mp_webhook(request, signature, 'req'))

    return SimpleNamespace(send=send, record=record, process=process, rates=rates, conn=conn, mp_config=mp_config)


@pytest.mark.parametrize('signed,expired,wrong_hmac', [(False, False, False), (True, True, False), (True, False, True)])
def test_invalid_signature_never_persists(webhook, signed, expired, wrong_hmac):
    with pytest.raises(AppError) as error:
        webhook.send(signed=signed, expired=expired, wrong_hmac=wrong_hmac)
    assert (error.value.status, error.value.code) == (401, 'invalid_signature')
    webhook.record.assert_not_called()
    webhook.process.assert_not_called()
    assert webhook.rates == [('mp-webhook:192.0.2.1', 60, 60)]


@pytest.mark.parametrize('length', [None, 1, 65537])
def test_oversized_body_rejected_even_with_valid_signature(webhook, length):
    with pytest.raises(AppError) as error:
        webhook.send(b' ' * 65537, signed=True, length=length)
    assert error.value.status == 413
    webhook.record.assert_not_called()
    webhook.process.assert_not_called()
    assert len(webhook.rates) == 1


def test_chunked_limit_stops_reading_at_overflow(webhook):
    def chunks():
        yield b' ' * 32768
        yield b' ' * 32769
        raise AssertionError('O corpo continuou sendo lido após ultrapassar 64 KiB')

    with pytest.raises(AppError) as error:
        webhook.send(chunks=chunks())
    assert error.value.status == 413
    webhook.record.assert_not_called()


@pytest.mark.parametrize('query', [True, False])
def test_valid_webhook_at_exact_limit_and_duplicate(webhook, query):
    raw = json.dumps({'type': 'payment', 'data': {'id': '999001'}}).encode()
    raw += b' ' * (65536 - len(raw))
    assert webhook.send(raw, signed=True, query=query) == {'status': 'approved'}
    args = webhook.record.call_args.args
    assert args[1:3] == ('mercadopago', 'req:999001:')
    assert args[4:7] == (True, 'payment', '999001')
    webhook.process.assert_called_once_with('999001', 'event', mp_config=webhook.mp_config)
    webhook.record.return_value = None
    assert webhook.send(raw, signed=True, query=query) == {'status': 'duplicate'}
    webhook.process.assert_called_once()
    assert webhook.rates == []


def test_invalid_flood_limited_per_ip_but_valid_provider_bypasses(webhook):
    for _ in range(60):
        with pytest.raises(AppError) as error:
            webhook.send()
        assert error.value.status == 401
    with pytest.raises(AppError) as error:
        webhook.send()
    assert error.value.status == 429
    with pytest.raises(AppError) as error:
        webhook.send(ip='192.0.2.2')
    assert error.value.status == 401
    webhook.record.assert_not_called()
    assert webhook.send(signed=True) == {'status': 'approved'}


@pytest.mark.parametrize('raw', [b'{', b'[]', b'null', b'42', b'{"data": []}', b'{"data": "x"}'])
def test_invalid_json_shape_is_bounded_and_never_persisted(webhook, raw):
    with pytest.raises(AppError) as error:
        webhook.send(raw)
    assert (error.value.status, error.value.code) == (400, 'invalid_json')
    webhook.record.assert_not_called()
    assert len(webhook.rates) == 1


def test_valid_webhook_failure_preserves_retry_behavior(webhook):
    webhook.process.side_effect = AppError(502, 'provider_unavailable', 'Indisponível')
    with pytest.raises(AppError) as error:
        webhook.send(signed=True)
    assert (error.value.status, error.value.code) == (503, 'retry_later')
    assert "processing_status='failed'" in webhook.conn.execute.call_args.args[0]
    assert webhook.rates == []


def test_valid_nonpayment_webhook_remains_ignored(webhook):
    assert webhook.send(b'{"type":"other","data":{"id":"999001"}}', signed=True, query=False) == {'status': 'ignored'}
    webhook.record.assert_called_once()
    webhook.process.assert_not_called()
    assert "processing_status='ignored'" in webhook.conn.execute.call_args.args[0]
    assert webhook.rates == []


def test_http_rejection_statuses_and_no_persistence(webhook):
    app = FastAPI()
    app.include_router(play.router)

    @app.exception_handler(AppError)
    async def handle_error(request, error):
        return JSONResponse({'code': error.code}, status_code=error.status)

    with TestClient(app) as client:
        response = client.post('/webhooks/mercadopago', json={'data': {'id': '999001'}})
        assert response.status_code == 401
        assert response.json()['code'] == 'invalid_signature'
        response = client.post('/webhooks/mercadopago', content=b' ' * 65537)
        assert response.status_code == 413
    webhook.record.assert_not_called()
    webhook.process.assert_not_called()
