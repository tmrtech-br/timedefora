"""TURN falso: nenhuma chamada externa ou chave real."""
import uuid
from datetime import timedelta
from unittest.mock import Mock
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest

from app import turn
from app.config import settings
from app.core.db import tx, one
from app.core import timeutil
from app.services import sessions
from app.gamebridge.contract import AdapterResult
from conftest import at
from test_console_reconnect import active


@pytest.fixture
def cloud(monkeypatch):
    for key, value in dict(turn_enabled=True, cloudflare_turn_key_id='fake-key',
                           cloudflare_turn_api_token='fake-token', turn_credential_ttl_s=300,
                           turn_monthly_limit_gb=800, turn_cred_rate_per_min=10, turn_reserve_gb_per_hour=6).items():
        monkeypatch.setattr(settings, key, value)
    post = Mock(return_value=Mock(status_code=201, json=lambda: {'iceServers': [
        {'urls': ['turn:example.invalid:3478?transport=udp', 'turn:example.invalid:3478?transport=tcp',
                  'turns:example.invalid:443', 'turns:example.invalid:5349'],
         'username': 'fake-user', 'credential': 'fake-password'}]}))
    monkeypatch.setattr(turn.httpx, 'post', post)
    return post


def config(api, sid):
    return api.get(f'/sessions/{sid}/webrtc-config', headers={'X-Input-Token': api.input_token})


def test_happy_and_bound_offer(world, freeze, cloud, caplog):
    api, _, sid = active(world, freeze)
    response = config(api, sid)
    assert response.status_code == 200
    body = response.json()
    assert response.headers['cache-control'] == 'no-store'
    assert body['ice_servers'][0] == settings.webrtc_ice_servers[0]
    assert body['ice_servers'][-1]['credential'] == 'fake-password'
    assert turn.offer_servers(sid, body['turn_ticket']) == body['ice_servers']
    assert turn.offer_servers(uuid.uuid4(), body['turn_ticket']) is None
    assert turn.offer_servers(sid, 'invalid') is None
    cloud.assert_called_once()
    assert cloud.call_args.kwargs['timeout'] <= 3
    assert cloud.call_args.kwargs['json'] == {'ttl': 300}
    assert 'fake-password' not in caplog.text and 'fake-user' not in caplog.text


def test_backend_forwards_exact_ice_and_ignores_client_injection(world, freeze, cloud, monkeypatch):
    api, _, sid = active(world, freeze)
    body = config(api, sid).json()
    adapter = Mock()
    adapter.webrtc_offer.return_value = AdapterResult(ok=True, simulated=True, data={'answer': {'type': 'answer', 'sdp': 'fake-answer'}})
    monkeypatch.setattr(sessions, 'get_adapter', lambda method: adapter)
    headers = {'X-Input-Token': api.input_token}
    offer = {'type': 'offer', 'sdp': 'fake-offer', 'turn_ticket': body['turn_ticket']}
    assert api.post(f'/sessions/{sid}/webrtc', json={'offer': offer}, headers=headers).status_code == 200
    assert adapter.webrtc_offer.call_args.args[2]['ice_servers'] == body['ice_servers']
    offer.pop('turn_ticket')
    offer['ice_servers'] = [{'urls': 'turn:untrusted.invalid:3478'}]
    assert api.post(f'/sessions/{sid}/webrtc', json={'offer': offer}, headers=headers).status_code == 200
    assert 'ice_servers' not in adapter.webrtc_offer.call_args.args[2]


@pytest.mark.parametrize('enabled,key', [(False, 'fake-key'), (True, '')])
def test_disabled_identical(world, freeze, cloud, monkeypatch, enabled, key):
    api, _, sid = active(world, freeze)
    monkeypatch.setattr(settings, 'turn_enabled', enabled)
    monkeypatch.setattr(settings, 'cloudflare_turn_key_id', key)
    assert config(api, sid).json() == {'ice_servers': settings.webrtc_ice_servers}
    cloud.assert_not_called()


@pytest.mark.parametrize('failure', ['timeout', 'http', 'invalid'])
def test_failure_stun(world, freeze, cloud, failure, caplog):
    api, _, sid = active(world, freeze)
    if failure == 'timeout':
        cloud.side_effect = httpx.TimeoutException('fake-token fake-password')
    elif failure == 'http':
        cloud.return_value.status_code = 503
    else:
        cloud.return_value.json = lambda: {'iceServers': [{'urls': 'https://invalid'}]}
    assert config(api, sid).json() == {'ice_servers': settings.webrtc_ice_servers}
    assert cloud.call_count == 1
    assert 'fake-token' not in caplog.text and 'fake-password' not in caplog.text


def test_limit_and_month_rollover(world, freeze, cloud):
    api, _, sid = active(world, freeze)
    with tx() as conn:
        conn.execute('insert into turn_usage(month, bytes) values (%s,%s)', ('2026-12-01', 800 * 10**9))
    assert config(api, sid).json() == {'ice_servers': settings.webrtc_ice_servers}
    with tx() as conn:
        assert turn.reserve_budget(conn, sid, at(1, 8, month=1, year=2027),
                                   at(1, 9, month=1, year=2027))
        assert one(conn, "select bytes from turn_usage where month='2027-01-01'")['bytes'] > 0


def test_usage_idempotent_and_token_required(world, freeze, cloud):
    api, _, sid = active(world, freeze)
    path = f'/sessions/{sid}/turn-usage'
    body = {'via_relay': True, 'bytes': 123}
    assert config(api, sid).status_code == 200
    report = str(uuid.uuid4())
    assert api.post(path, json=body).status_code in (401, 403)
    assert api.post(path, json=body, headers={'X-Input-Token': 'bad', 'X-Turn-Report-ID': report}).status_code in (401, 403)
    headers = {'X-Input-Token': api.input_token, 'X-Turn-Report-ID': report}
    assert api.post(path, json=body, headers=headers).status_code == 200
    assert api.post(path, json=body, headers=headers).status_code == 200
    with tx() as conn:
        assert one(conn, 'select reported_bytes from turn_session_usage where session_id=%s', (sid,))['reported_bytes'] == 123
        assert one(conn, "select bytes from turn_usage where month='2026-12-01'")['bytes'] == 3_500_000_000
    assert api.post(path, json={'via_relay': False, 'bytes': -1}, headers=headers).status_code == 422


def test_rate_limit_does_not_revoke_token(world, freeze, cloud, monkeypatch):
    api, _, sid = active(world, freeze)
    monkeypatch.setattr(settings, 'turn_cred_rate_per_min', 1)
    assert config(api, sid).status_code == 200
    assert config(api, sid).status_code == 429
    monkeypatch.setattr(settings, 'turn_enabled', False)
    assert config(api, sid).status_code == 200


def test_estimate_covers_missing_reports_and_extension_once(world, freeze, cloud):
    api, _, sid = active(world, freeze)
    now = timeutil.now()
    end = now + timedelta(hours=1)
    with tx() as conn:
        assert turn.reserve_budget(conn, sid, now, end)
        total = one(conn, "select bytes from turn_usage where month='2026-12-01'")['bytes']
        assert total == turn.CONSERVATIVE_BYTES_PER_HOUR
        assert turn.reserve_budget(conn, sid, now + timedelta(minutes=30), end + timedelta(minutes=30))
        total2 = one(conn, "select bytes from turn_usage where month='2026-12-01'")['bytes']
        assert total2 == total * 3 // 2
        turn.report_usage(conn, sid, uuid.uuid4(), False, 999)
        turn.report_usage(conn, sid, uuid.uuid4(), True, 123)
        assert one(conn, "select bytes from turn_usage where month='2026-12-01'")['bytes'] == total2


def test_concurrent_reservations_are_not_counted_twice(world, freeze, cloud):
    api, _, sid = active(world, freeze)
    now = timeutil.now()
    barrier = Barrier(2)
    def issue():
        barrier.wait(timeout=5)
        with tx() as conn:
            return turn.reserve_budget(conn, sid, now, now + timedelta(hours=1))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: issue(), range(2)))
    assert results == [True, True]
    with tx() as conn:
        assert one(conn, "select bytes from turn_usage where month='2026-12-01'")['bytes'] == turn.CONSERVATIVE_BYTES_PER_HOUR


def test_duplicate_report_stays_duplicate_across_months(world, freeze, cloud):
    api, _, sid = active(world, freeze)
    report_id = uuid.uuid4()
    with tx() as conn:
        turn.report_usage(conn, sid, report_id, True, 456)
    freeze(at(1, 8, month=1, year=2027))
    with tx() as conn:
        turn.report_usage(conn, sid, report_id, True, 456)
        assert one(conn, "select bytes from turn_usage where month='2027-01-01'")['bytes'] == 0


def test_http_library_log_and_exception_are_sanitized(cloud, caplog):
    import logging
    def failure(*args, **kwargs):
        logging.getLogger('httpx').warning('fake-token fake-user fake-password')
        raise httpx.TimeoutException('fake-token fake-password')
    cloud.side_effect = failure
    assert turn.fetch_servers() is None
    assert not any(value in caplog.text for value in ('fake-token', 'fake-user', 'fake-password'))


@pytest.mark.parametrize('url', ['turn:example.invalid:3478?transport=bad', 'turns:example.invalid:443?transport=udp',
                                 'turn:bad host:3478', 'https://example.invalid', 'turn:user:pass@example.invalid:3478'])
def test_invalid_urls_are_rejected(url):
    assert turn._servers([{'urls': url, 'username': 'fake-user', 'credential': 'fake-password'}]) is None


@pytest.mark.parametrize('value,expected', [('1', 60), ('9999', 3600), ('', 300)])
def test_ttl_environment_is_bounded(monkeypatch, value, expected):
    from app.config import Settings
    monkeypatch.setenv('TURN_CREDENTIAL_TTL_S', value)
    assert Settings().turn_credential_ttl_s == expected


def test_browser_report_cannot_exhaust_the_month(world, freeze, cloud):
    api, _, sid = active(world, freeze)
    assert config(api, sid).status_code == 200
    with tx() as conn:
        before = one(conn, "select bytes from turn_usage where month='2026-12-01'")['bytes']
    headers = {'X-Input-Token': api.input_token, 'X-Turn-Report-ID': str(uuid.uuid4())}
    response = api.post(f'/sessions/{sid}/turn-usage', json={'via_relay': True, 'bytes': 10**12}, headers=headers)
    assert response.status_code == 200
    with tx() as conn:
        assert one(conn, "select bytes from turn_usage where month='2026-12-01'")['bytes'] == before
        # O número informado continua guardado, só para consulta, limitado à reserva.
        row = one(conn, 'select reported_bytes, reserved_bytes from turn_session_usage where session_id=%s', (sid,))
        assert row['reported_bytes'] == row['reserved_bytes']
    assert 'turn_ticket' in config(api, sid).json()


def test_accumulated_report_never_passes_the_session_reservation(world, freeze, cloud):
    api, _, sid = active(world, freeze)
    assert config(api, sid).status_code == 200
    with tx() as conn:
        reserved = one(conn, 'select reserved_bytes from turn_session_usage where session_id=%s', (sid,))['reserved_bytes']
        for _ in range(3):
            turn.report_usage(conn, sid, uuid.uuid4(), True, reserved - 1)
        row = one(conn, 'select reported_bytes, reserved_bytes from turn_session_usage where session_id=%s', (sid,))
        assert row['reported_bytes'] == row['reserved_bytes'] == reserved
        assert one(conn, "select bytes from turn_usage where month='2026-12-01'")['bytes'] == reserved


@pytest.mark.parametrize('data,code', [({'code': 'agent_restart_pending'}, 'agent_restart_pending'),
                                       ({'code': 'outro'}, 'video_unavailable'), ({}, 'video_unavailable')])
def test_video_503_repassa_apenas_o_reinicio_pendente(world, freeze, monkeypatch, data, code):
    api, _, sid = active(world, freeze)
    adapter = Mock()
    adapter.webrtc_offer.return_value = AdapterResult(ok=False, simulated=True, message='Aguardando.', data=data)
    monkeypatch.setattr(sessions, 'get_adapter', lambda method: adapter)
    response = api.post(f'/sessions/{sid}/webrtc', json={'offer': {'type': 'offer', 'sdp': 'fake'}},
                        headers={'X-Input-Token': api.input_token})
    assert response.status_code == 503
    assert response.json()['code'] == code
