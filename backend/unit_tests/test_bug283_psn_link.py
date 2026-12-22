from contextlib import nullcontext
from datetime import datetime, timezone
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from app.core.errors import AppError
from app.routers import psn_accounts
from app.services import psn_oauth, psapp_flow


@pytest.mark.parametrize('status', [200, 502, 503, 504])
def test_owner_link_discards_html_without_writing_credentials(monkeypatch, status):
    real_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(
        status, text='<html>Conta suspensa</html>', headers={'Content-Type': 'text/html'}))
    monkeypatch.setattr(psn_oauth.httpx, 'Client', lambda **kw: real_client(**{**kw, 'transport': transport}))
    monkeypatch.setattr(psn_accounts, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(psn_accounts, '_account', lambda *a, **kw: {
        'status': 'pending', 'login_started_at': datetime.now(timezone.utc),
    })
    store = Mock()
    monkeypatch.setattr(psn_accounts, '_store_server_credentials', store)

    with pytest.raises(AppError) as error:
        psn_accounts.finish_account_login(uuid4(), psn_accounts.FinishLogin(
            redirect_url=f'{psn_oauth.REDIRECT}?code=ficticio'), owner_user_id='owner')
    assert error.value.code == 'psn_unavailable'
    assert 'Falha temporária' in error.value.message
    store.assert_not_called()


@pytest.mark.parametrize('status, content_type', [(200, 'text/html'), (502, 'application/json')])
def test_psapp_transport_rejects_untrusted_receipt(monkeypatch, status, content_type):
    response = httpx.Response(status, headers={'Content-Type': content_type},
                              content=b'{"ok":true,"message":"Conta suspensa"}')
    transport = httpx.MockTransport(lambda request: response)
    real_client = httpx.Client
    monkeypatch.setattr(psn_accounts.httpx, 'Client', lambda **kw: real_client(**{**kw, 'transport': transport}))

    with pytest.raises(AppError) as error:
        psapp_flow._send(('https://agent.invalid', 'ficticio'), 'identify', {})
    assert error.value.code == 'psapp_unavailable'
    assert 'Falha temporária' in error.value.message


@pytest.mark.parametrize('response, code', [
    (httpx.Response(400, json={'error': 'invalid_grant'}), 'psn_token_expired'),
    (httpx.Response(502, json={'error': 'invalid_grant'}), 'psn_unavailable'),
    (httpx.Response(429, headers={'Retry-After': '120'}, text='<html>Limite</html>'), 'rate_limited'),
])
def test_only_trusted_oauth_errors_can_change_error_class(response, code):
    with httpx.Client(transport=httpx.MockTransport(lambda request: response)) as client:
        with pytest.raises(AppError) as error:
            psn_oauth.request_token(client, code='ficticio')
    assert error.value.code == code
    if code == 'rate_limited':
        assert error.value.extra['retry_after'] == 120


def test_oauth_profile_timeout_is_temporary_and_hides_upstream_details():
    def timeout(request):
        raise httpx.ReadTimeout('detalhe interno', request=request)

    with httpx.Client(transport=httpx.MockTransport(timeout)) as client:
        with pytest.raises(AppError) as error:
            psn_oauth.account_info(client, 'ficticio')
    assert error.value.code == 'psn_unavailable'
    assert 'detalhe interno' not in error.value.message


def test_retry_after_also_accepts_http_date(monkeypatch):
    monkeypatch.setattr(psn_oauth.time, 'time', lambda: 60)
    response = httpx.Response(429, headers={'Retry-After': 'Thu, 01 Jan 1970 00:03:00 GMT'})
    assert psn_oauth.rate_limited(response).extra['retry_after'] == 120


@pytest.mark.parametrize('contains_html', [False, True])
def test_login_transport_preserves_actionable_account_error(monkeypatch, contains_html):
    message = 'Conta PSN não encontrada no agente. Inicie o vínculo novamente.'
    agent_message = f'<html>{message}</html>' if contains_html else message
    transport = httpx.MockTransport(lambda request: httpx.Response(
        422, json={'code': 'psn_account_error', 'message': agent_message}))
    real_client = httpx.Client
    monkeypatch.setattr(psn_accounts.httpx, 'Client', lambda **kw: real_client(**{**kw, 'transport': transport}))
    with pytest.raises(AppError) as error:
        psn_accounts._send_agent(('https://agent.invalid', 'ficticio'), '/login/finish', {})
    expected = 'Verifique a conta PSN no ConsoleAgent antes de refazer o vínculo.' if contains_html else message
    assert (error.value.status, error.value.code, error.value.message) == (422, 'psn_account_error', expected)


@pytest.mark.parametrize('agent_status', [401, 403, 404])
@pytest.mark.parametrize('operation', ['start', 'finish'])
def test_login_agent_rejection_does_not_change_browser_session(monkeypatch, agent_status, operation):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.main import app_error

    app = FastAPI()
    app.include_router(psn_accounts.router)
    app.add_exception_handler(AppError, app_error)
    app.dependency_overrides[psn_accounts.ADMIN] = lambda: object()
    app.dependency_overrides[psn_accounts._deny_owner_account] = lambda: None   # sem banco: posse é testada na integração
    monkeypatch.setattr(psn_accounts, '_ready_account', lambda *args: (
        {'label': 'teste'}, ('https://agent.invalid', 'ficticio')))
    transport = httpx.MockTransport(lambda request: httpx.Response(
        agent_status, json={'code': 'agent_error', 'message': 'detalhe interno'}))
    real_client = httpx.Client
    client = TestClient(app)
    monkeypatch.setattr(psn_accounts.httpx, 'Client', lambda **kw: real_client(**{**kw, 'transport': transport}))
    body = {'redirect_url': f'{psn_oauth.REDIRECT}?code=ficticio'} if operation == 'finish' else {}

    with client:
        response = client.post(f'/admin/psn-accounts/{uuid4()}/login/{operation}', json=body)

    assert response.status_code == 422
    assert response.json()['code'] == 'psn_login_failed'
    assert 'detalhe interno' not in response.text
