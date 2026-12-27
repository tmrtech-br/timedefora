from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.routers import play


@pytest.mark.parametrize('payload,expected', [
    ({'ok': True, 'data': {'stage': 'console_join', 'secret': 'private'}}, 'console_join'),
    ({'ok': True, 'data': {'stage': 'private'}}, None),
    ({'ok': True, 'data': {}}, None),
    ({'ok': False, 'data': {'stage': 'console_join'}}, None),
    ({'ok': True, 'data': {'stage': ['console_join']}}, None),
])
def test_agent_response_is_allowlisted(monkeypatch, payload, expected):
    adapter = NativePsnOrLanRemotePlayAdapter()
    monkeypatch.setattr(adapter, '_announces', lambda *_: True)
    monkeypatch.setattr(adapter, '_call', lambda *a, **k: payload)
    assert adapter.preparation_stage(object(), 'reservation') == expected


def test_old_agent_does_not_receive_new_request(monkeypatch):
    adapter = NativePsnOrLanRemotePlayAdapter()
    monkeypatch.setattr(adapter, '_announces', lambda *_: False)
    monkeypatch.setattr(adapter, '_call', lambda *a, **k: pytest.fail('chamada a agente antigo'))
    assert adapter.preparation_stage(object(), 'reservation') is None


@pytest.mark.parametrize('current,expected', [(True, 'console_join'), (False, None)])
def test_revalidates_attempt_after_agent_response(monkeypatch, current, expected):
    from app.gamebridge import registry
    adapter = SimpleNamespace(preparation_stage=lambda ref, rid: 'console_join')
    monkeypatch.setattr(registry, 'get_adapter', lambda method: adapter)
    @contextmanager
    def tx():
        yield object()
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(play, 'one', lambda conn, sql, args: current)
    ref = SimpleNamespace(method='remote_play_native', console_id='console')
    assert play._waiting_room_stage(ref, 'reservation', 3) == expected


def test_unavailable_agent_does_not_change_waiting_room(monkeypatch):
    from app.gamebridge import registry
    def fail(*args):
        raise RuntimeError('indisponível')
    monkeypatch.setattr(registry, 'get_adapter', fail)
    assert play._waiting_room_stage(SimpleNamespace(method='x'), 'a', 1) is None


def test_waiting_room_rejects_other_owner_before_querying_agent(monkeypatch):
    @contextmanager
    def tx():
        yield object()
    monkeypatch.setattr(play, 'tx', tx)
    monkeypatch.setattr(play, 'one', lambda *args: {'user_id': 'owner'})
    monkeypatch.setattr(play, '_waiting_room_stage', lambda *args: pytest.fail('consulta não autorizada'))
    with pytest.raises(Exception) as error:
        play.waiting_room('reservation', None, SimpleNamespace(user_id='other'))
    assert getattr(error.value, 'status', None) == 404


def test_ps5_status_requires_existing_operational_lease(monkeypatch):
    from app.core import endpoint_http
    from app.gamebridge.contract import AdapterError, ConsoleRef
    from app.services import operational_leases
    ref = ConsoleRef('qa', 'PS5', 'remote_play_native', agent_endpoint='https://agent.invalid',
                     agent_token='synthetic', settings={'network_route': 'internet_psn',
                                                       'central_exclusion_enabled': True})
    adapter = NativePsnOrLanRemotePlayAdapter()
    monkeypatch.setattr(adapter, '_announces', lambda *_: True)
    monkeypatch.setattr(operational_leases, 'for_dispatch', lambda *args: None)
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('envio sem concessão'))
    with pytest.raises(AdapterError) as error:
        adapter.preparation_stage(ref, 'reservation')
    assert error.value.code == 'operation_lease_required'
