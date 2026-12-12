from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import httpx
from app.core import endpoint_http
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core.deps import Principal, optional_user
from app.core.errors import AppError
from app.gamebridge import AdapterError, AdapterResult
from app.routers import admin
from app.services import cloud_suspension as service


CID = UUID('00000000-0000-0000-0000-000000000075')
PATH = f'/admin/consoles/{CID}/cloud-suspension'
ACTIVE = dict(active=True, blocked_until=4102444800, operation_id='operation')
_REAL_COMMAND = service._command


def test_service_uses_registered_adapter_without_http(monkeypatch):
    calls = []
    class Adapter:
        def cloud_suspension_status(self, ref):
            calls.append(('status', ref))
            return AdapterResult(ok=True, simulated=False, data=ACTIVE.copy())

        def release_cloud_suspension(self, ref, *, expected, request_id):
            calls.append(('release', ref, expected, request_id))
            return AdapterResult(ok=True, simulated=False, data={'released': True, 'request_id': request_id})

    monkeypatch.setattr(service, 'get_adapter', lambda method: Adapter() if method == 'registered' else pytest.fail(method))
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: pytest.fail('serviço fez HTTP'))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('serviço fez HTTP'))
    ref = SimpleNamespace(method='registered')
    assert service._command(ref, 'status') == ACTIVE
    assert service._command(ref, 'release', {'expected': ACTIVE, 'request_id': 'receipt'}) == {
        'released': True, 'request_id': 'receipt'}
    assert calls == [('status', ref), ('release', ref, ACTIVE, 'receipt')]


@pytest.mark.parametrize('code,status', [('suspension_changed', 409), ('agent_unavailable', 502)])
def test_adapter_errors_keep_api_status(monkeypatch, code, status):
    def fail(ref):
        raise AdapterError(code, 'Resposta do adaptador')
    monkeypatch.setattr(service, 'get_adapter', lambda method: SimpleNamespace(cloud_suspension_status=fail))
    with pytest.raises(AppError) as error:
        service._command(SimpleNamespace(method='registered'), 'status')
    assert error.value.code == code and error.value.status == status


def test_unsupported_adapter_cannot_fabricate_release(monkeypatch):
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('simulador enviou comando'))
    with pytest.raises(AppError) as error:
        service._command(SimpleNamespace(method='simulated'), 'release', {'expected': ACTIVE, 'request_id': 'r'})
    assert error.value.code == 'not_implemented'


@pytest.mark.parametrize('action', ['status', 'release'])
def test_registered_agent_adapter_uses_only_journal_channel(monkeypatch, action):
    from app.gamebridge import ConsoleRef, get_adapter
    ref = ConsoleRef(console_id=str(CID), platform_code='PS5', method='remote_play_native',
                     agent_endpoint='https://agent.invalid', agent_token='synthetic',
                     settings={'console_identifier': 'local-console', 'network_route': 'internet_psn'})
    calls = []
    payload = {'expected': ACTIVE, 'request_id': 'receipt'}
    data = ACTIVE if action == 'status' else {'released': True, 'request_id': 'receipt'}
    def probe(url, **kwargs):
        calls.append('probe')
        assert url == 'https://agent.invalid/'
        assert kwargs['headers'] == {'Authorization': 'Bearer synthetic'}
        return httpx.Response(200, json={'capabilities': ['cloud_suspension_v1']})
    def command(url, **kwargs):
        calls.append(action)
        assert url == f'https://agent.invalid/v1/cloud-suspensions/{CID}/{action}'
        assert kwargs['headers'] == {'Authorization': 'Bearer synthetic'}
        assert kwargs['json'] == {'target': {'console_identifier': 'local-console'},
                                  **(payload if action == 'release' else {})}
        return httpx.Response(200, json={'ok': True, 'simulated': False, 'data': data})
    monkeypatch.setattr(endpoint_http, 'get', probe)
    monkeypatch.setattr(endpoint_http, 'post', command)
    monkeypatch.setattr(get_adapter(ref.method), '_call', lambda *a, **kw: pytest.fail('despacho de transporte'))
    assert service._command(ref, action, payload if action == 'release' else None) == data
    assert calls == ['probe', action]


@pytest.fixture
def rig(monkeypatch):
    state = dict(busy=False, status=ACTIVE.copy(), calls=[], writes=[], audits=[], fail=None)

    class Conn:
        def execute(self, sql, args=None):
            if sql.startswith('update console_preparations'):
                state['writes'].append((sql, args))
            if 'from game_sessions' in sql:
                return SimpleNamespace(fetchone=lambda: {'id': 'session'} if state['busy'] else None)
            return SimpleNamespace(fetchone=lambda: {'id': CID}, fetchall=lambda: [{'id': CID}])

    @contextmanager
    def tx(*args):
        yield Conn()

    def command(ref, action, payload=None):
        state['calls'].append(action)
        if state['fail']:
            raise state['fail']
        if action == 'status':
            return state['status']
        assert not state['writes'], 'preparo limpo antes do recibo'
        return {'released': True, 'request_id': payload['request_id']}

    monkeypatch.setattr(service, 'tx', tx)
    monkeypatch.setattr(service, 'console_ref', lambda *a: SimpleNamespace(console_id=str(CID)))
    monkeypatch.setattr(service, '_command', command)
    monkeypatch.setattr(service, 'audit_event', lambda *a, **kw: state['audits'].append(kw))
    monkeypatch.setattr('app.core.deps.settings.require_admin_mfa', False)
    app = FastAPI()
    app.include_router(admin.router)
    principal = Principal('actor', 'session', 'super', 'Super', 'fake@example.test', 'active', True,
                          roles={'superadmin'})
    app.dependency_overrides[optional_user] = lambda: principal

    @app.exception_handler(AppError)
    async def error(request, exc):
        return JSONResponse(status_code=exc.status, content={'code': exc.code})

    with TestClient(app) as client:
        yield client, state, principal


def release(client, **payload):
    return client.post(PATH + '/release', json=payload or {'reason': 'Console conferido pela equipe'})


def test_success_receipt_before_cleanup_and_audit(rig):
    client, state, principal = rig
    assert client.get(PATH).json() == {'active': True, 'blocked_until': '2100-01-01T00:00:00+00:00'}
    assert release(client).status_code == 200
    assert state['calls'] == ['status', 'status', 'release']
    assert len(state['writes']) == 1
    assert state['audits'][-1]['details']['actor_user_id'] == principal.user_id
    assert state['audits'][-1]['details']['result'] == 'ok'
    assert state['audits'][-1]['reason'] == 'Console conferido pela equipe'


@pytest.mark.parametrize('role', ['admin', 'operator', 'owner', 'client'])
def test_only_superadmin_even_with_permission_override(rig, role):
    client, state, p = rig
    p.roles = {role}
    p.permissions = {'level:superadmin': True, 'menu:consoles': True}
    assert client.get(PATH).status_code == 403
    assert release(client).status_code == 403
    assert not state['calls'] and not state['writes']


def test_active_session_and_no_suspension_conflict(rig):
    client, state, _ = rig
    state['busy'] = True
    assert release(client).status_code == 409
    assert not state['calls']
    state['busy'] = False
    state['status'] = dict(active=False, blocked_until=None, operation_id=None)
    assert release(client).status_code == 409
    assert not state['writes']


@pytest.mark.parametrize('code', ['agent_unavailable', 'not_implemented', 'journal_invalid'])
def test_failure_preserves_preparation_and_audits(rig, code):
    client, state, _ = rig
    state['fail'] = AppError(502, code, 'Falha simulada')
    assert release(client).status_code == 502
    assert not state['writes']
    assert state['audits'][-1]['details']['result'] == 'failed'
    assert state['audits'][-1]['details']['error_code'] == code


@pytest.mark.parametrize('payload', [{}, {'reason': ''}, {'reason': ' '*10}, {'reason': 'x'*501}])
def test_reason_required(rig, payload):
    client, state, _ = rig
    assert client.post(PATH + '/release', json=payload).status_code == 422
    assert not state['calls']


@pytest.mark.parametrize('receipt', [{}, {'released': False}, {'released': True, 'request_id': 'wrong'}])
def test_invalid_receipt_preserves_preparation(rig, monkeypatch, receipt):
    client, state, _ = rig
    original = service._command
    monkeypatch.setattr(service, '_command', lambda ref, action, payload=None:
                        original(ref, action, payload) if action == 'status' else receipt)
    assert release(client).status_code == 502
    assert not state['writes']


def test_old_agent_is_probed_before_post(monkeypatch):
    from app.gamebridge.contract import ConsoleRef
    ref = ConsoleRef(console_id=str(CID), platform_code='PS5', method='remote_play_native',
                     agent_endpoint='https://agent.invalid', agent_token='synthetic')
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: httpx.Response(200, json={'capabilities': []}))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('agente antigo recebeu comando'))
    with pytest.raises(AppError) as error:
        service._command(ref, 'release', {'expected': ACTIVE, 'request_id': 'receipt'})
    assert error.value.code == 'not_implemented'


@pytest.mark.parametrize('response', [
    httpx.Response(200, json={'capabilities': ['cloud_suspension_v1']}),
])
def test_transport_unavailable_is_error(monkeypatch, response):
    from app.gamebridge.contract import ConsoleRef
    ref = ConsoleRef(console_id=str(CID), platform_code='PS5', method='remote_play_native',
                     agent_endpoint='https://agent.invalid', agent_token='synthetic')
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: response)
    def fail(*a, **kw):
        raise httpx.ConnectError('offline')
    monkeypatch.setattr(endpoint_http, 'post', fail)
    with pytest.raises(AppError) as error:
        service._command(ref, 'release', {'expected': ACTIVE, 'request_id': 'receipt'})
    assert error.value.status == 502


@pytest.mark.parametrize('body', [None, [], {}, {'active': 'true'},
    {'active': True, 'blocked_until': 'tomorrow'},
    {'active': True, 'blocked_until': 10**30, 'operation_id': 'o'}])
def test_invalid_agent_status_rejected(monkeypatch, body):
    from app.gamebridge.contract import ConsoleRef
    ref = ConsoleRef(console_id=str(CID), platform_code='PS5', method='remote_play_native',
                     agent_endpoint='https://agent.invalid', agent_token='synthetic')
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: httpx.Response(200, json={'capabilities': ['cloud_suspension_v1']}))
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: httpx.Response(200,
        json={'ok': True, 'simulated': False, 'data': body}))
    with pytest.raises(AppError) as error:
        service._command(ref, 'status')
    assert error.value.status == 502


@pytest.mark.parametrize('ref_kwargs', [
    {'method': 'unconfigured', 'platform_code': 'PS5', 'agent_endpoint': None, 'agent_token': None},
    {'method': 'remote_play_native', 'platform_code': 'PS5', 'agent_endpoint': None, 'agent_token': None},
    {'method': 'remote_play_native', 'platform_code': 'XBOX_SERIES', 'agent_endpoint': 'https://agent.invalid', 'agent_token': 'synthetic'},
])
def test_unconfigured_or_unsupported_console_status_returns_inactive(rig, monkeypatch, ref_kwargs):
    from app.gamebridge import ConsoleRef
    client, _, _ = rig
    ref = ConsoleRef(console_id=str(CID), **ref_kwargs)
    monkeypatch.setattr(service, 'console_ref', lambda *a: ref)
    monkeypatch.setattr(service, '_command', _REAL_COMMAND)
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: pytest.fail('console sem agente não deve chamar HTTP'))
    monkeypatch.setattr(httpx, 'post', lambda *a, **kw: pytest.fail('console sem agente não deve chamar HTTP'))

    res = client.get(PATH)
    assert res.status_code == 200
    assert res.json() == {'active': False, 'blocked_until': None}


@pytest.mark.parametrize('code,expected_status', [
    ('agent_unavailable', 502),
    ('suspension_agent_error', 502),
    ('suspension_invalid_receipt', 502),
    ('suspension_changed', 409),
])
def test_configured_console_real_status_errors_preserved(rig, monkeypatch, code, expected_status):
    from app.gamebridge import ConsoleRef
    client, _, _ = rig
    ref = ConsoleRef(console_id=str(CID), platform_code='PS5', method='remote_play_native',
                     agent_endpoint='https://agent.invalid', agent_token='synthetic')
    def fail(r):
        raise AdapterError(code, 'Falha real do agente')
    monkeypatch.setattr(service, 'console_ref', lambda *a: ref)
    monkeypatch.setattr(service, '_command', _REAL_COMMAND)
    monkeypatch.setattr(service, 'get_adapter', lambda method: SimpleNamespace(cloud_suspension_status=fail))

    res = client.get(PATH)
    assert res.status_code == expected_status
    assert res.json() == {'code': code}


def test_release_still_requires_configured_agent(rig, monkeypatch):
    from app.gamebridge import ConsoleRef
    client, state, _ = rig
    ref = ConsoleRef(console_id=str(CID), platform_code='PS5', method='unconfigured',
                     agent_endpoint=None, agent_token=None)
    monkeypatch.setattr(service, 'console_ref', lambda *a: ref)
    monkeypatch.setattr(service, '_command', _REAL_COMMAND)

    res = release(client)
    assert res.status_code == 502
    assert res.json() == {'code': 'not_configured'}
    assert not state['writes']
