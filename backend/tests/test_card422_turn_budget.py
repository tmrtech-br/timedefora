"""Card 422: uso medido pela Cloudflare, avisos ao admin e painel do teto TURN. Sem rede externa."""
import uuid
from datetime import timedelta
from unittest.mock import Mock

import httpx
import pytest

from app import turn, worker
from app.config import settings
from app.core import timeutil
from app.core.db import all_, one, tx
from conftest import admin_api, at, login, make_user
from test_turn import cloud, config  # noqa: F401 (fixture)
from test_console_reconnect import active

GB = 10**9
MONTH = '2026-12-01'


@pytest.fixture(autouse=True)
def fresh_measure():
    turn.reset_measurement_state()
    yield
    turn.reset_measurement_state()


def graphql(value, status=200, payload=None):
    body = payload if payload is not None else {'data': {'viewer': {'accounts': [
        {'callsTurnUsageAdaptiveGroups': [] if value is None else [{'sum': {'egressBytes': value}}]}]}}, 'errors': None}
    return Mock(status_code=status, json=lambda: body)


@pytest.fixture
def analytics(monkeypatch, cloud):
    monkeypatch.setattr(settings, 'cloudflare_account_id', 'fake-account')
    monkeypatch.setattr(settings, 'cloudflare_analytics_api_token', 'fake-analytics-token')
    credentials = cloud.return_value
    query = Mock(return_value=graphql(10 * GB))
    cloud.side_effect = lambda url, **kw: query(url, **kw) if url.endswith('/graphql') else credentials
    return query


def month_total():
    with tx() as conn:
        stored = one(conn, 'select bytes from turn_usage where month=%s', (MONTH,))
        stored = stored['bytes'] if stored else 0
        return turn.used_bytes(conn, timeutil.now().date().replace(day=1), timeutil.now(), stored)


def seed_usage(stored):
    with tx() as conn:
        conn.execute('insert into turn_usage(month, bytes) values (%s,%s) '
                     'on conflict (month) do update set bytes=excluded.bytes', (MONTH, stored))


def test_without_analytics_key_keeps_old_calculation(world, freeze, cloud, monkeypatch):
    monkeypatch.setattr(settings, 'cloudflare_account_id', '')
    monkeypatch.setattr(settings, 'cloudflare_analytics_api_token', '')
    freeze(at(2, 8))
    seed_usage(295 * GB)
    assert turn.refresh_measurement() is False
    cloud.assert_not_called()
    assert month_total() == 295 * GB


def test_measured_usage_replaces_closed_reservations(world, freeze, analytics, caplog):
    api, _, sid = active(world, freeze)
    with tx() as conn:
        assert turn.reserve_budget(conn, sid, timeutil.now(), timeutil.now() + timedelta(hours=1))
    assert turn.refresh_measurement() is True
    url, = analytics.call_args.args
    assert url == 'https://api.cloudflare.com/client/v4/graphql'
    assert analytics.call_args.kwargs['headers'] == {'Authorization': 'Bearer fake-analytics-token'}
    variables = analytics.call_args.kwargs['json']['variables']
    assert variables == {'accountTag': 'fake-account', 'start': '2026-12-01', 'end': '2026-12-02'}
    # Sessão ainda aberta: medido (+10%) mais a reserva inteira.
    assert month_total() == 11 * GB + 6 * GB
    # Encerrada há mais de 2 h: vale só o medido.
    freeze(at(2, 11, 30))
    assert month_total() == 11 * GB
    assert 'fake-analytics-token' not in caplog.text


def test_measured_usage_frees_an_exhausted_month(world, freeze, analytics):
    api, _, sid = active(world, freeze)
    seed_usage(800 * GB)
    assert 'turn_ticket' not in config(api, sid).json()
    turn.refresh_measurement()
    assert 'turn_ticket' in config(api, sid).json()


def test_measurement_is_queried_every_15_minutes(world, freeze, analytics):
    freeze(at(2, 8))
    seed_usage(0)
    assert turn.refresh_measurement() is True
    freeze(at(2, 8, 14))
    assert turn.refresh_measurement() is False
    freeze(at(2, 8, 15))
    assert turn.refresh_measurement() is True
    assert analytics.call_count == 2


@pytest.mark.parametrize('response', [
    graphql(None, status=500), graphql(None),
    graphql(None, payload={'data': None, 'errors': [{'message': 'fake'}]}),
    graphql(None, payload={'data': {'viewer': {'accounts': []}}}),
    graphql(-1), graphql('10'), graphql(True),
    httpx.TimeoutException('fake-analytics-token'),
])
def test_bad_answer_keeps_old_calculation(world, freeze, analytics, caplog, response):
    freeze(at(2, 8))
    seed_usage(295 * GB)
    if isinstance(response, Exception):
        analytics.side_effect = response
    else:
        analytics.return_value = response
    assert turn.refresh_measurement() is False
    assert month_total() == 295 * GB
    assert 'fake-analytics-token' not in caplog.text


def test_zero_while_sessions_used_the_relay_is_distrusted(world, freeze, analytics):
    api, _, sid = active(world, freeze)
    seed_usage(295 * GB)
    with tx() as conn:
        assert turn.reserve_budget(conn, sid, timeutil.now(), timeutil.now() + timedelta(hours=1))
        turn.report_usage(conn, sid, uuid.uuid4(), True, 123)
    analytics.return_value = graphql(0)
    assert turn.refresh_measurement() is False
    assert month_total() == 295 * GB + 6 * GB  # a reserva da sessão entra no cálculo antigo


def test_last_good_measurement_lasts_at_most_6_hours(world, freeze, analytics):
    freeze(at(2, 8))
    seed_usage(295 * GB)
    assert turn.refresh_measurement() is True
    analytics.return_value = graphql(None, status=500)
    freeze(at(2, 13, 59))
    assert turn.refresh_measurement() is False
    assert month_total() == 11 * GB
    freeze(at(2, 14, 1))
    assert month_total() == 295 * GB


def alerts():
    with tx() as conn:
        return all_(conn, """select u.username, n.title, n.body from notifications n join users u on u.id=n.user_id
                             where n.event_code='turn_budget_alert' order by n.created_at, u.username""")


def test_alerts_once_per_month_for_admins_only(world, freeze, cloud):
    freeze(at(2, 8))
    make_user('chefe', roles=('client', 'admin'))
    make_user('operador', roles=('client', 'operator'))
    seed_usage(559 * GB)
    worker.tick()
    assert alerts() == []
    seed_usage(560 * GB)
    worker.tick()
    worker.tick()
    assert [a['username'] for a in alerts()] == ['chefe']
    assert '70%' in alerts()[0]['title']
    # "Esgotado" vem antes dos 100%: já não cabe mais 1 hora de sessão.
    seed_usage(795 * GB)
    worker.tick()
    worker.tick()
    rows = alerts()
    assert [a['username'] for a in rows] == ['chefe', 'chefe']
    assert 'esgotad' in rows[1]['title']
    with tx() as conn:
        mails = all_(conn, "select 1 from notification_deliveries where event_code='turn_budget_alert'")
    assert len(mails) == 2


def test_no_alert_when_relay_is_off(world, freeze, cloud, monkeypatch):
    freeze(at(2, 8))
    make_user('chefe', roles=('client', 'admin'))
    seed_usage(800 * GB)
    monkeypatch.setattr(settings, 'turn_enabled', False)
    worker.tick()
    assert alerts() == []


def test_worker_measures_and_warns_when_measurement_is_unavailable(world, freeze, analytics):
    freeze(at(2, 8))
    make_user('chefe', roles=('client', 'admin'))
    seed_usage(10 * GB)
    analytics.return_value = graphql(None, status=403)
    worker.tick()
    worker.tick()
    analytics.assert_called_once()
    rows = alerts()
    assert len(rows) == 1 and 'medição' in rows[0]['title']


def test_admin_panel_status(world, freeze, analytics):
    api, _, sid = active(world, freeze)
    with tx() as conn:
        assert turn.reserve_budget(conn, sid, timeutil.now(), timeutil.now() + timedelta(hours=1))
        turn.report_usage(conn, sid, uuid.uuid4(), True, 3 * GB)
    admin, _ = admin_api()
    body = admin.get('/admin/turn-budget').json()
    assert body['enabled'] is True and body['measurement'] == 'unavailable'
    assert body['used_bytes'] == body['reserved_bytes'] == 6 * GB
    assert body['reported_bytes'] == 3 * GB and body['measured_bytes'] is None
    assert body['limit_bytes'] == 800 * GB and body['free_bytes'] == 794 * GB
    assert body['hours_left'] == pytest.approx(794 / 6, abs=0.1)
    assert body['resets_at'].startswith('2027-01-01T00:00:00')
    turn.refresh_measurement()
    body = admin.get('/admin/turn-budget').json()
    assert body['measurement'] == 'ok' and body['measured_bytes'] == 10 * GB
    assert body['used_bytes'] == 17 * GB


def test_admin_panel_requires_admin(world, freeze, cloud):
    freeze(at(2, 8))
    operator, _ = admin_api('operador', role='operator')
    assert operator.get('/admin/turn-budget').status_code == 403
    assert login(make_user('cliente')).get('/admin/turn-budget').status_code == 403
