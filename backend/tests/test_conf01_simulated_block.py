"""CONF-01: com pagamentos reais ligados, o provedor simulado não sobe nem libera reserva."""
import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import PoolTimeout

from app.config import Settings, settings
from app.core.db import one, tx
from app.services import payments
from conftest import admin_api, at, login, make_user, reserve


def _go_live():
    with tx() as conn:
        conn.execute("insert into global_settings(key, value) values ('payments_live', %s)", (Jsonb(True),))


def _checkout(world, freeze, name):
    freeze(at(2, 8))
    player = login(make_user(name))
    rid = reserve(player, world, 10, 'scheduled', at(2, 9)).json()['id']
    response = player.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert response.status_code == 200, response.text
    return player, rid, response.json()['payment_id']


def _state(rid, pid):
    with tx() as conn:
        return (one(conn, 'select status from reservations where id=%s', (rid,))['status'],
                one(conn, 'select status from payments where id=%s', (pid,))['status'])


def test_startup_keeps_test_environment_and_refuses_simulated_when_live(world, monkeypatch):
    monkeypatch.setattr(settings, 'env', 'staging')
    payments.validate_payment_environment()          # ambiente atual: sobe normalmente
    _go_live()
    with pytest.raises(RuntimeError, match='PAYMENT_PROVIDER=mercadopago'):
        payments.validate_payment_environment()


@pytest.mark.parametrize('error', [PoolTimeout('sem conexão'), psycopg.OperationalError('banco fora')])
def test_startup_stays_up_degraded_when_database_is_down(monkeypatch, caplog, error):
    def unavailable():
        raise error
    monkeypatch.setattr(payments, 'tx', unavailable)
    payments.validate_payment_environment()
    assert 'a API sobe degradada' in caplog.text


def test_startup_with_real_provider_and_incomplete_credentials_stays_up_and_logs(world, monkeypatch, caplog):
    _go_live()
    monkeypatch.setattr(settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(settings, 'mp_access_token', '')
    payments.validate_payment_environment()
    assert 'configuração incompleta' in caplog.text


@pytest.mark.parametrize('name,value', [('APP_ENV', 'prod'), ('PAYMENT_PROVIDER', 'mercado_pago')])
def test_typo_in_environment_fails_closed(monkeypatch, name, value):
    monkeypatch.setenv('APP_SECRET_KEY', 'x' * 40)
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        Settings().validate()


def test_app_env_is_normalized_before_production_rules(monkeypatch):
    monkeypatch.setenv('APP_SECRET_KEY', 'x' * 40)
    monkeypatch.setenv('APP_ENV', ' Production ')
    with pytest.raises(RuntimeError, match='simulated'):
        Settings().validate()


def test_simulated_route_is_closed_when_live_even_authenticated(world, freeze):
    player, rid, pid = _checkout(world, freeze, 'conf01_route')
    admin, _ = admin_api('conf01_route_admin')
    _go_live()
    for api in (player, admin):
        response = api.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'})
        assert response.status_code == 403, response.text
    assert _state(rid, pid) == ('pending_payment', 'pending')


@pytest.mark.parametrize('provider,environment', [('simulated', None), ('mercadopago', 'test')])
def test_live_mode_ignores_approval_that_is_not_real(world, freeze, provider, environment):
    _, rid, pid = _checkout(world, freeze, f'conf01_{provider}')
    with tx() as conn:
        conn.execute('update payments set provider=%s, provider_environment=%s where id=%s', (provider, environment, pid))
    _go_live()
    with tx() as conn:
        assert payments.apply_status(conn, pid, 'approved', 'webhook') == 'pending'
    assert _state(rid, pid) == ('pending_payment', 'pending')


def test_live_mode_releases_with_real_confirmation_once(world, freeze):
    _, rid, pid = _checkout(world, freeze, 'conf01_real')
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago', provider_environment='live' where id=%s", (pid,))
    _go_live()
    for _ in range(2):
        with tx() as conn:
            assert payments.apply_status(conn, pid, 'approved', 'webhook') == 'approved'
    assert _state(rid, pid) == ('confirmed', 'approved')


def test_test_credit_cannot_be_rescheduled_after_go_live(world, freeze):
    player, rid, pid = _checkout(world, freeze, 'conf01_credit')
    assert player.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'}).status_code == 200
    with tx() as conn:
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
    admin, _ = admin_api('conf01_credit_admin')
    _go_live()
    response = admin.post(f'/admin/reservations/{rid}/reschedule',
                          json={'start_at': at(2, 9, 30).isoformat(), 'reason': 'remarcar teste'})
    assert response.status_code == 409 and response.json()['code'] == 'test_payment_credit', response.text
    response = player.post(f'/reservations/{rid}/reschedule', json={})
    assert response.status_code == 409 and response.json()['code'] == 'test_payment_credit', response.text


def test_activation_requires_webhook_secret(world, freeze, monkeypatch):
    freeze(at(2, 8))
    admin, _ = admin_api('conf01_activation')
    monkeypatch.setattr(settings, 'payment_provider', 'mercadopago')
    monkeypatch.setattr(settings, 'mp_env', 'live')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    monkeypatch.setattr(settings, 'mp_webhook_secret', '')
    response = admin.put('/admin/settings/payments_live', json={'value': True, 'reason': 'ativação autorizada'})
    assert response.status_code == 409 and response.json()['code'] == 'payments_not_ready'
