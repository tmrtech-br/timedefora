"""Card 360: no provider, production database or physical hardware."""
import contextlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest
from app import turn
from app.routers import play
from app.services import spectator_authority, spectator_transport

NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)
SERVERS = [{'urls': 'turn:relay.invalid:3478?transport=udp', 'username': 'fake-user', 'credential': 'fake-password'}]

@pytest.fixture
def cloud(monkeypatch):
    for key, value in dict(turn_enabled=True, cloudflare_turn_key_id='fake-key', cloudflare_turn_api_token='fake-api', turn_monthly_limit_gb=800).items():
        monkeypatch.setattr(turn.settings, key, value)
    monkeypatch.setattr(turn.timeutil, 'now', lambda: NOW)
    monkeypatch.setattr(turn.security, 'rate_limit', Mock())
    monkeypatch.setattr(turn.security, 'encrypt', lambda value: value)
    monkeypatch.setattr(turn.security, 'decrypt', lambda value: value)
    return {'id': uuid.uuid4(), 'user_id': uuid.uuid4(), 'expires_at': NOW + timedelta(seconds=60)}


def test_ttl_and_separate_budget(cloud, monkeypatch):
    reserve = Mock(return_value=True)
    monkeypatch.setattr(turn, 'reserve_budget', reserve)
    conn = Mock(); conn.execute.return_value.fetchone.return_value = None
    # Card 418: a concessão renova, então a credencial usa o TTL do jogador (nunca abaixo de 60 s).
    assert turn.prepare_spectator_configuration(conn, cloud, NOW) == turn.settings.turn_credential_ttl_s >= 60
    assert reserve.call_args.args[1] == cloud['id']
    assert reserve.call_args.kwargs == {'spectator': True}
    turn.security.rate_limit.assert_any_call('turn-session:spectator:' + str(cloud['id']), turn.settings.turn_cred_rate_per_min, 60)


@pytest.mark.parametrize('revoked,remaining', [(None, 0), (NOW, 60), (None, 3)])
def test_invalid_grant_never_prepares(cloud, revoked, remaining):
    cloud.update(revoked_at=revoked, expires_at=NOW+timedelta(seconds=remaining))
    conn = Mock()
    assert turn.prepare_spectator_configuration(conn, cloud, NOW) == 0
    conn.execute.assert_not_called()


def test_disabled_identical_without_database_or_cloud(cloud, monkeypatch):
    monkeypatch.setattr(turn.settings, 'turn_enabled', False)
    conn = Mock()
    assert turn.prepare_spectator_configuration(conn, {}, NOW) == 0
    conn.execute.assert_not_called()
    assert turn.spectator_offer_servers({}, 'anything') is None


def test_monthly_ceiling_stops_emission(cloud):
    conn = Mock(); conn.execute.return_value.fetchone.return_value = {'bytes': 800*10**9}
    assert turn.prepare_spectator_configuration(conn, cloud, NOW) == 0
    turn.security.rate_limit.assert_not_called()


def test_spectator_reservation_is_one_gb_per_hour_and_idempotent(cloud, monkeypatch):
    monkeypatch.setattr(turn, '_lock_month', lambda *a: 0)
    row = {'reserved_until': None, 'reserved_bytes': 0, 'reported_bytes': 0}
    conn = Mock(); conn.execute.return_value.fetchone.side_effect = lambda: row
    end = NOW + timedelta(hours=1)
    assert turn.reserve_budget(conn, cloud['id'], NOW, end, spectator=True)
    update = next(c for c in conn.execute.call_args_list if c.args[0].startswith('update turn_spectator_usage'))
    assert update.args[1][0] == 10**9
    row.update(reserved_until=end, reserved_bytes=10**9)
    conn.reset_mock()
    assert turn.reserve_budget(conn, cloud['id'], NOW, end, spectator=True)
    total = next(c for c in conn.execute.call_args_list if c.args[0].startswith('update turn_usage'))
    assert total.args[1][0] == 0
    assert not any('turn_session_usage' in c.args[0] for c in conn.execute.call_args_list)


def test_budget_reservation_refuses_overflow(cloud, monkeypatch):
    monkeypatch.setattr(turn, '_lock_month', lambda *a: 800*10**9-1)
    conn = Mock(); conn.execute.return_value.fetchone.return_value = {'reserved_until': None, 'reserved_bytes': 0, 'reported_bytes': 0}
    assert not turn.reserve_budget(conn, cloud['id'], NOW, cloud['expires_at'], spectator=True)
    assert not any(c.args[0].startswith('update ') for c in conn.execute.call_args_list)


def test_ticket_bound_to_grant_and_expiry(cloud, monkeypatch):
    result = turn.build_spectator_configuration(cloud, SERVERS, 56, NOW)
    assert turn.spectator_offer_servers(cloud, result['turn_ticket']) == result['ice_servers']
    assert turn.spectator_offer_servers({**cloud, 'id': uuid.uuid4()}, result['turn_ticket']) is None
    assert turn.offer_servers(cloud['id'], result['turn_ticket']) is None
    monkeypatch.setattr(turn.timeutil, 'now', lambda: NOW+timedelta(seconds=57))
    assert turn.spectator_offer_servers(cloud, result['turn_ticket']) is None


def test_provider_failure_never_logs_secrets(cloud, monkeypatch, caplog):
    monkeypatch.setattr(turn.httpx, 'post', Mock(side_effect=RuntimeError('fake-api fake-user fake-password')))
    assert turn.fetch_servers(ttl=56) is None
    assert not any(secret in caplog.text for secret in ('fake-api', 'fake-user', 'fake-password'))


def endpoint(monkeypatch, cloud):
    monkeypatch.setattr(spectator_transport, 'turn_supported', lambda *a: True)
    monkeypatch.setattr(play, 'tx', lambda: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(play, '_own_reservation', lambda *a: {})
    monkeypatch.setattr(play, '_spectator_review_gate', lambda: None)
    monkeypatch.setattr(spectator_authority, 'issue', lambda *a: ('fake-token', cloud))
    monkeypatch.setattr(spectator_authority, 'validate', lambda *a: cloud)
    return lambda: play.spectator_token(uuid.uuid4(), play.SpectatorAttemptIn(attempt_id=uuid.uuid4()), SimpleNamespace(headers={}), SimpleNamespace(user_id=cloud['user_id']))


def test_invalid_authority_never_calls_provider(cloud, monkeypatch):
    call = endpoint(monkeypatch, cloud)
    def deny(*a):
        raise spectator_authority.Denied('denied')
    monkeypatch.setattr(spectator_authority, 'issue', deny)
    provider = Mock(); monkeypatch.setattr(turn, 'fetch_servers', provider)
    with pytest.raises(Exception):
        call()
    provider.assert_not_called()


@pytest.mark.parametrize('ready,servers', [(0, SERVERS), (56, None)])
def test_endpoint_falls_back_to_original_stun(cloud, monkeypatch, ready, servers):
    call = endpoint(monkeypatch, cloud)
    monkeypatch.setattr(turn, 'prepare_spectator_configuration', lambda *a: ready)
    provider = Mock(return_value=servers); monkeypatch.setattr(turn, 'fetch_servers', provider)
    assert call() == {'token': 'fake-token', 'expires_at': cloud['expires_at'].isoformat(), 'ice_servers': turn.settings.webrtc_ice_servers}
    if not ready:
        provider.assert_not_called()


def test_endpoint_returns_ticket_and_revalidates(cloud, monkeypatch):
    call = endpoint(monkeypatch, cloud)
    monkeypatch.setattr(turn, 'prepare_spectator_configuration', lambda *a: 56)
    monkeypatch.setattr(turn, 'fetch_servers', lambda **kw: SERVERS)
    validate = Mock(return_value=cloud); monkeypatch.setattr(spectator_authority, 'validate', validate)
    result = call()
    assert validate.call_count == 2
    assert turn.spectator_offer_servers(cloud, result['turn_ticket']) == result['ice_servers']


@pytest.mark.parametrize('ticket_kind', ['valid', 'other', 'expired', 'missing'])
def test_transport_only_forwards_bound_servers(cloud, monkeypatch, ticket_kind):
    from app.core import db
    from app import gamebridge
    from app.services import consoles
    cloud.update(console_id=uuid.uuid4(), session_id=uuid.uuid4(), media_generation=1)
    monkeypatch.setattr(db, 'tx', lambda: contextlib.nullcontext(Mock()))
    monkeypatch.setattr(spectator_transport, '_validate', lambda *a: cloud)
    monkeypatch.setattr(consoles, 'console_ref', lambda *a: SimpleNamespace(method='fake'))
    adapter = Mock(); monkeypatch.setattr(gamebridge, 'get_adapter', lambda *a: adapter)
    bound = cloud if ticket_kind != 'other' else {**cloud, 'id': uuid.uuid4()}
    issued = NOW if ticket_kind != 'expired' else NOW-timedelta(seconds=60)
    ticket = turn.build_spectator_configuration(bound, SERVERS, 56, issued)['turn_ticket']
    description = {'type': 'offer', 'sdp': 'synthetic', 'ice_servers': SERVERS,
                   'turn_ticket': ticket if ticket_kind != 'missing' else None}
    spectator_transport.offer(cloud['user_id'], uuid.uuid4(), 'fake-token', description)
    forwarded = adapter.spectator_call.call_args.args[2]['offer']
    assert 'turn_ticket' not in forwarded
    assert ('ice_servers' in forwarded) == (ticket_kind == 'valid')
    if ticket_kind == 'valid':
        assert forwarded['ice_servers'] == turn.settings.webrtc_ice_servers + SERVERS



def test_turn_rate_limit_keeps_stun_available(cloud, monkeypatch):
    from app.core.errors import too_many
    conn = Mock(); conn.execute.return_value.fetchone.return_value = None
    monkeypatch.setattr(turn.security, 'rate_limit', Mock(side_effect=too_many()))
    assert turn.prepare_spectator_configuration(conn, cloud, NOW) == 0


def test_revoked_during_provider_call_never_returns_ticket(cloud, monkeypatch):
    call = endpoint(monkeypatch, cloud)
    monkeypatch.setattr(turn, 'prepare_spectator_configuration', lambda *a: 56)
    monkeypatch.setattr(turn, 'fetch_servers', lambda **kw: SERVERS)
    def deny(*a):
        raise spectator_authority.Denied('revoked')
    monkeypatch.setattr(spectator_authority, 'validate', deny)
    with pytest.raises(Exception) as error:
        call()
    assert error.value.status == 403



def test_grant_reservation_spanning_months_is_atomic_at_ceiling(cloud, monkeypatch):
    start = datetime(2030, 1, 31, 23, 59, 30, tzinfo=timezone.utc)
    lock = Mock(side_effect=[0, 800*10**9]); monkeypatch.setattr(turn, '_lock_month', lock)
    conn = Mock(); conn.execute.return_value.fetchone.return_value = {'reserved_until': None, 'reserved_bytes': 0, 'reported_bytes': 0}
    assert not turn.reserve_budget(conn, cloud['id'], start, start+timedelta(seconds=60), spectator=True)
    assert lock.call_count == 2
    assert not any(c.args[0].startswith('update ') for c in conn.execute.call_args_list)


def test_provider_receives_grant_ttl(cloud, monkeypatch, caplog):
    post = Mock(return_value=Mock(status_code=201, json=lambda: {'iceServers': SERVERS}))
    monkeypatch.setattr(turn.httpx, 'post', post)
    assert turn.fetch_servers(ttl=56) == [{'urls': [SERVERS[0]['urls']], 'username': 'fake-user', 'credential': 'fake-password'}]
    assert post.call_args.kwargs['json'] == {'ttl': 56}
    assert 'fake-password' not in caplog.text


@pytest.mark.parametrize('failure_stage', ['prepare', 'fetch', 'build'])
def test_turn_exception_preserves_committed_grant(cloud, monkeypatch, caplog, failure_stage):
    from psycopg.errors import UndefinedTable
    call = endpoint(monkeypatch, cloud)
    events = []
    @contextlib.contextmanager
    def transaction():
        number = len([event for event in events if event[0] == 'begin'])
        events.append(('begin', number))
        try:
            yield Mock()
        except Exception:
            events.append(('rollback', number))
            raise
        else:
            events.append(('commit', number))
    monkeypatch.setattr(play, 'tx', transaction)
    monkeypatch.setattr(turn, 'prepare_spectator_configuration', Mock(return_value=56))
    monkeypatch.setattr(turn, 'fetch_servers', Mock(return_value=SERVERS))
    def broken(*a, **kw):
        assert ('commit', 1) in events, 'grant must commit before optional TURN work'
        raise UndefinedTable('fake-password fake-ticket table missing')
    monkeypatch.setattr(turn, {'prepare': 'prepare_spectator_configuration', 'fetch': 'fetch_servers', 'build': 'build_spectator_configuration'}[failure_stage], broken)
    result = call()
    assert result == {'token': 'fake-token', 'expires_at': cloud['expires_at'].isoformat(), 'ice_servers': turn.settings.webrtc_ice_servers}
    assert ('commit', 1) in events and ('rollback', 1) not in events
    if failure_stage == 'prepare':
        assert ('rollback', 2) in events
        turn.fetch_servers.assert_not_called()
    assert 'fake-password' not in caplog.text and 'fake-ticket' not in caplog.text


@pytest.mark.parametrize('capabilities', [None, [], ['media_readiness_v1'], ['spectator_turn_v1']])
def test_agent_capability_controls_turn_metadata(monkeypatch, capabilities):
    from app.gamebridge.agent_client import AgentDelegatingAdapter
    from app.core import endpoint_http
    from aiortc import RTCSessionDescription
    import app.gamebridge.agent_client as module
    adapter = AgentDelegatingAdapter()
    monkeypatch.setattr(adapter, '_check', lambda *a: None)
    monkeypatch.setattr(adapter, '_target', lambda *a: {})
    ref = SimpleNamespace(agent_endpoint='http://agent.invalid', agent_token='fake-agent-token', console_id='c')
    probe = Mock(return_value=Mock(status_code=200, json=lambda: {'capabilities': capabilities}))
    monkeypatch.setattr(endpoint_http, 'get', probe)
    received = []
    def post(*a, **kw):
        offer = kw['json']['offer']
        received.append(offer)
        if capabilities != ['spectator_turn_v1']:
            # Exact constructor used by the old agent must keep accepting this offer.
            assert RTCSessionDescription(**offer).type == 'offer'
        return Mock(status_code=200, json=lambda: {'ok': True, 'data': {'answer': 'synthetic'}})
    monkeypatch.setattr(module.httpx, 'post', post)
    payload = {'offer': {'type': 'offer', 'sdp': 'synthetic', 'ice_servers': SERVERS, 'turn_ticket': 'fake-ticket'}}
    adapter.spectator_call(ref, 'offer', payload)
    assert ('ice_servers' in received[0]) == (capabilities == ['spectator_turn_v1'])
    assert 'turn_ticket' not in received[0]
    assert payload['offer']['turn_ticket'] == 'fake-ticket'  # No caller mutation.
    assert probe.call_args.kwargs['headers'] == {'Authorization': 'Bearer fake-agent-token'}


@pytest.mark.parametrize('response', [None, 'bad', {'capabilities': 'spectator_turn_v1'}])
def test_malformed_capability_response_disables_turn(monkeypatch, response):
    from app.gamebridge.agent_client import AgentDelegatingAdapter
    from app.core import endpoint_http
    adapter = AgentDelegatingAdapter()
    monkeypatch.setattr(adapter, '_check', lambda *a: None)
    monkeypatch.setattr(endpoint_http, 'get', Mock(return_value=Mock(status_code=200, json=lambda: response)))
    assert adapter.spectator_turn_supported(SimpleNamespace(agent_endpoint='http://agent.invalid', agent_token='fake')) is False


def test_agent_probe_failure_disables_turn_without_logging_secrets(monkeypatch, caplog):
    from app.gamebridge.agent_client import AgentDelegatingAdapter
    from app.core import endpoint_http
    adapter = AgentDelegatingAdapter()
    monkeypatch.setattr(adapter, '_check', lambda *a: None)
    monkeypatch.setattr(endpoint_http, 'get', Mock(side_effect=RuntimeError('fake-agent-token')))
    assert adapter.spectator_turn_supported(SimpleNamespace(agent_endpoint='http://agent.invalid', agent_token='fake-agent-token')) is False
    assert 'fake-agent-token' not in caplog.text


def test_legacy_agent_does_not_receive_turn_ticket_or_reserve_budget(cloud, monkeypatch):
    call = endpoint(monkeypatch, cloud)
    monkeypatch.setattr(spectator_transport, 'turn_supported', lambda *a: False)
    prepare = Mock(); monkeypatch.setattr(turn, 'prepare_spectator_configuration', prepare)
    fetch = Mock(); monkeypatch.setattr(turn, 'fetch_servers', fetch)
    result = call()
    assert result['ice_servers'] == turn.settings.webrtc_ice_servers and 'turn_ticket' not in result
    prepare.assert_not_called()
    fetch.assert_not_called()



def test_capability_probe_releases_database_connection_first(cloud, monkeypatch):
    from app.core import db
    from app import gamebridge
    from app.services import consoles
    active = [False]
    @contextlib.contextmanager
    def transaction():
        active[0] = True
        try:
            yield Mock()
        finally:
            active[0] = False
    ref = SimpleNamespace(method='fake')
    monkeypatch.setattr(db, 'tx', transaction)
    monkeypatch.setattr(consoles, 'console_ref', lambda *a: ref)
    def probe(received):
        assert received is ref and active[0] is False
        return True
    monkeypatch.setattr(gamebridge, 'get_adapter', lambda *a: SimpleNamespace(spectator_turn_supported=probe))
    assert spectator_transport.turn_supported({**cloud, 'console_id': uuid.uuid4()}) is True


def test_card418_endpoint_requests_full_ttl_and_keeps_ticket_inside_grant(cloud, monkeypatch):
    call = endpoint(monkeypatch, cloud)
    monkeypatch.setattr(turn, 'reserve_budget', Mock(return_value=True))
    monkeypatch.setattr(turn, 'prepare_configuration', Mock(return_value=True))
    provider = Mock(return_value=SERVERS); monkeypatch.setattr(turn, 'fetch_servers', provider)
    result = call()
    assert provider.call_args.kwargs['ttl'] == turn.settings.turn_credential_ttl_s >= 60
    # O ticket da oferta continua limitado pela concessão.
    assert f'"expires": {cloud["expires_at"].timestamp()}' in result['turn_ticket']
