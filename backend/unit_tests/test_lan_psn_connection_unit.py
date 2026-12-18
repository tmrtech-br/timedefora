"""Contrato da configuração LAN sem banco ou agente real."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.routers import admin
from app.core.errors import AppError

AGENT = UUID('11111111-1111-4111-8111-111111111111')
ACCOUNT = UUID('22222222-2222-4222-8222-222222222222')


@pytest.fixture(autouse=True)
def _guard_de_console_de_proprietario_fora_do_escopo(monkeypatch):
    """Estes testes exercitam serviços/rotas de conexão em consoles com dono; o guard do card 396 tem testes próprios."""
    from app.routers import admin as admin_routes
    monkeypatch.setattr(admin_routes, '_deny_owner_console', lambda *a, **k: None)


@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
@pytest.mark.parametrize('case', ['valid', 'none', 'other_agent', 'other_owner', 'unlinked', 'missing'])
def test_lan_account_save_and_scope(monkeypatch, platform, case):
    body = admin.ConnectionIn(method='remote_play_native', network_route='lan', agent_id=AGENT,
                              internal_host='192.0.2.1', console_identifier='teste',
                              psn_account_id=None if case == 'none' else ACCOUNT)
    config = body.model_dump(exclude={'reason'}) | {'id': 'config', 'version': 1}
    account = dict(agent_id=AGENT, status='linked', owner_user_id='owner')
    if case == 'other_agent': account['agent_id'] = UUID(int=3)
    if case == 'other_owner': account['owner_user_id'] = 'outro'
    if case == 'unlinked': account['status'] = 'pending'
    @contextmanager
    def tx(*args): yield SimpleNamespace(execute=lambda *a: None)
    def one(conn, sql, args):
        if 'from psn_accounts' in sql: return None if case == 'missing' else account
        if 'from console_connection_configs' in sql: return config
        if 'from console_agents' in sql: return {'is_simulated': False}
        if 'from consoles' in sql: return {'platform_code': platform, 'owner_user_id': 'owner'}
        return None
    saved = []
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
    if case in ('valid', 'none'):
        admin.set_connection(UUID(int=4), body, SimpleNamespace(user_id='admin'))
        assert saved[0]['psn_account_id'] == (None if case == 'none' else ACCOUNT)
    else:
        with pytest.raises(AppError) as exc:
            admin.set_connection(UUID(int=4), body, SimpleNamespace(user_id='admin'))
        assert exc.value.status == 422
        assert 'psn_account_id' in exc.value.extra['fields']
        assert saved == []
