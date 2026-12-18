"""Etapa 1 MEL-0068: liberação estrita, sem banco nem agente reais."""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.core.errors import AppError
from app.services import settings_store


@pytest.fixture(autouse=True)
def _guard_de_console_de_proprietario_fora_do_escopo(monkeypatch):
    """Estes testes exercitam serviços/rotas de conexão em consoles com dono; o guard do card 396 tem testes próprios."""
    from app.routers import admin as admin_routes
    monkeypatch.setattr(admin_routes, '_deny_owner_console', lambda *a, **k: None)


def connection(rows):
    return SimpleNamespace(execute=lambda sql: SimpleNamespace(fetchall=lambda: rows))


def require(conn, announcement):
    from app.services.ps5_psn import require_ps5_psn
    return require_ps5_psn(conn, announcement)


def test_product_flag_defaults_to_false():
    assert settings_store.DEFAULTS['ps5_psn_enabled'] is False
    assert settings_store.get_settings(connection([]))['ps5_psn_enabled'] is False


@pytest.mark.parametrize('rows', [[], *[
    [{'key': 'ps5_psn_enabled', 'value': value}]
    for value in (False, None, 'true', 'false', 1, 0, [], {}, 1.0)
]])
def test_release_requires_literal_true(rows):
    with pytest.raises(AppError) as exc:
        require(connection(rows), {'capabilities': ['ps5_psn_v1']})
    assert (exc.value.status, exc.value.code, exc.value.message) == (
        409, 'ps5_psn_disabled', 'O uso de PS5 pela PSN está desativado.')


@pytest.mark.parametrize('announcement', [
    None, {}, [], 'ps5_psn_v1', {'version': '999.0'},
    {'capabilities': ['strict_pairing_v1', 'screen_guard']},
    {'capabilities': None}, {'capabilities': 'ps5_psn_v1'},
    {'capabilities': {'ps5_psn_v1': True}},
    {'capabilities': ['ps5_psn']}, {'capabilities': ['ps5_psn_v0']},
    {'capabilities': ['ps5_psn_v2']}, {'capabilities': ['ps5_psn_v1-extra']},
    {'capabilities': [True, 1, {'ps5_psn_v1': True}]},
])
def test_old_malformed_or_incompatible_agent_is_rejected(announcement):
    with pytest.raises(AppError) as exc:
        require(connection([{'key': 'ps5_psn_enabled', 'value': True}]), announcement)
    assert (exc.value.status, exc.value.code, exc.value.message) == (
        409, 'ps5_psn_agent_incompatible',
        'O agente não é compatível com o contrato PS5 PSN exigido.')


def test_disabled_has_priority_over_incompatible_agent():
    with pytest.raises(AppError) as exc:
        require(connection([]), None)
    assert exc.value.code == 'ps5_psn_disabled'


def test_release_accepts_exact_version_and_literal_true():
    assert require(connection([{'key': 'ps5_psn_enabled', 'value': True}]), {
        'capabilities': ['strict_pairing_v1', 'ps5_psn_v1', 'screen_guard'],
    }) is None


@pytest.fixture
def released_connection():
    conn = connection([{'key': 'ps5_psn_enabled', 'value': True}])
    require(conn, {'capabilities': ['ps5_psn_v1']})
    return conn


@pytest.mark.parametrize('platform,route,accepted', [
    ('PS4', 'internet_psn', True), ('PS5', 'lan', True),
    ('PS5', 'internet_psn', False),
])
def test_admin_behavior_is_preserved(monkeypatch, released_connection, platform, route, accepted):
    from app.routers import admin

    agent, account, cid = UUID(int=1), UUID(int=2), UUID(int=3)
    body = admin.ConnectionIn(method='remote_play_native', network_route=route,
                              agent_id=agent, psn_account_id=account,
                              psn_device_uid='ab' * 32, internal_host='192.0.2.1',
                              console_identifier='synthetic')
    config = body.model_dump(exclude={'reason'}) | {'id': 'config', 'version': 1}
    @contextmanager
    def tx(*args):
        yield released_connection
    def one(conn, sql, args):
        if 'from psn_accounts' in sql:
            return {'agent_id': agent, 'status': 'linked', 'owner_user_id': 'owner'}
        if 'from console_connection_configs' in sql:
            return None if 'select 1' in sql else config
        if 'from console_agents' in sql:
            return {'is_simulated': False}
        if 'from consoles' in sql:
            return {'platform_code': platform, 'owner_user_id': 'owner'}
        return None
    saved = []
    # A leitura da chave usa o store real; demais operações são isoladas.
    released_connection.execute = lambda *args: SimpleNamespace(fetchall=lambda: [
        {'key': 'ps5_psn_enabled', 'value': True}])
    monkeypatch.setattr(admin, 'tx', tx)
    monkeypatch.setattr(admin, 'one', one)
    monkeypatch.setattr(admin, 'update', lambda conn, table, id, data: saved.append(data))
    from app.services import connection_config
    monkeypatch.setattr(connection_config, 'tx', tx)
    monkeypatch.setattr(connection_config, 'one', one)
    monkeypatch.setattr(connection_config, 'update', lambda conn, table, id, data: saved.append(data))
    monkeypatch.setattr(connection_config, 'console_ref', lambda *a: None)
    monkeypatch.setattr(connection_config, 'release_connection', lambda *a: None)
    monkeypatch.setattr(admin, '_console_view', lambda *a: {})
    monkeypatch.setattr(admin, 'console_ref', lambda *a: None)
    monkeypatch.setattr(admin, '_release_agent_connection', lambda *a: None)
    if accepted:
        admin.set_connection(cid, body, SimpleNamespace(user_id='admin'))
        assert saved[0]['psn_account_id'] == account
        assert saved[0]['psn_device_uid'] is None
    else:
        with pytest.raises(AppError) as exc:
            admin.set_connection(cid, body, SimpleNamespace(user_id='admin'))
        assert exc.value.status == 422
        assert exc.value.code == 'validation_error'
        assert exc.value.message == 'Selecione agente, conta e uma opção privada PS5.'
        assert saved == []


def test_owner_still_rejects_ps5_psn(monkeypatch, released_connection):
    from app.routers import owner

    @contextmanager
    def tx(*args):
        yield released_connection
    monkeypatch.setattr(owner, 'tx', tx)
    monkeypatch.setattr(owner, 'owned_console', lambda *a, **kw: {'platform_code': 'PS5'})
    with pytest.raises(AppError) as exc:
        owner.put_connection_settings(UUID(int=3), owner.ConnectionSettingsIn(),
                                      SimpleNamespace(user_id='owner'))
    assert (exc.value.status, exc.value.code, exc.value.message) == (
        422, 'ps5_selection_required',
        'Vincule a conta e escolha o console PS5.')


@pytest.mark.parametrize('platform,route,accepted', [
    ('PS4', 'internet_psn', True), ('PS5', 'lan', True),
    ('PS5', 'internet_psn', False),
])
def test_adapter_behavior_is_preserved(monkeypatch, released_connection, platform, route, accepted):
    monkeypatch.setenv('AGENT_ENDPOINT_ALLOWLIST', '{"http://127.0.0.1:8765":["127.0.0.1/32"]}')
    import httpx
    from app.core import endpoint_http
    from app.gamebridge import agent_client
    from app.gamebridge.contract import AdapterError, ConsoleRef

    calls = []
    def post(url, **kwargs):
        calls.append(kwargs['json'])
        return httpx.Response(200, json={'ok': True})
    monkeypatch.setattr(endpoint_http, 'post', post)
    ref = ConsoleRef('synthetic', platform, 'remote_play_native',
                     agent_endpoint='http://127.0.0.1:8765', agent_token='synthetic',
                     settings={'network_route': route, 'ps5_psn_enabled': True})
    adapter = agent_client.NativePsnOrLanRemotePlayAdapter()
    if accepted:
        assert adapter._call(ref, 'connect')['ok'] is True
        assert calls[0]['target']['route'] == route
        assert calls[0]['target']['platform_code'] == platform
    else:
        with pytest.raises(AdapterError) as exc:
            adapter._call(ref, 'connect')
        assert (exc.value.code, exc.value.message) == (
            'not_implemented', 'O transporte nativo via PSN está disponível para PS4.')
        assert calls == []
