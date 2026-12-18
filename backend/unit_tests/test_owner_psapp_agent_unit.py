import ast
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def load_prepare(row, account_agent=None, linked=True, candidates=()):
    from app.core.errors import conflict, not_found
    source = (Path(__file__).resolve().parents[1] / 'app/routers/owner.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'prepare_owner_agent']
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = {'id': 'account'}
    @contextmanager
    def tx(_):
        yield conn
    @contextmanager
    def transaction():
        yield
    conn.transaction = transaction
    def one(_conn, sql, params):
        if 'select c.id from consoles' in sql:
            return {'id': 'console'} if linked else None
        if 'select c.id, c.name' in sql:
            return row
        if 'select agent_id from psn_accounts' in sql:
            return {'agent_id': account_agent}
        raise AssertionError(sql)
    ns = {'tx': tx, 'one': one, 'conflict': conflict, 'not_found': not_found,
          '_owner_psn_agent_ready': lambda *args: True, 'audit_event': Mock(), 'all_': lambda *args: list(candidates), '_released_agents': lambda conn: [],
          'psycopg': SimpleNamespace(errors=SimpleNamespace(UniqueViolation=type('UniqueViolation', (Exception,), {})))}
    exec(compile(tree, 'owner.py', 'exec'), ns)
    return ns['prepare_owner_agent'], conn


def test_agente_do_console_aprovado_e_herdado():
    # O banco avalia COALESCE; verifique que a consulta inclui a coluna legada.
    row = {'id': 'console', 'name': 'Console', 'status': 'online', 'owner_approved_at': 'approved', 'owner_review_status': 'approved', 'agent_id': 'agent'}
    prepare, conn = load_prepare(row)
    prepare(None, 'owner', account_id='account')
    source = (Path(__file__).resolve().parents[1] / 'app/routers/owner.py').read_text(encoding='utf-8')
    query = source[source.index('def prepare_owner_agent'):source.index('class ConsoleEditIn')]
    assert 'c.agent_id' in query
    assert any('update psn_accounts set agent_id' in str(c) for c in conn.execute.call_args_list)


def test_conta_sem_console_vinculado_informa_proximo_passo():
    from app.core.errors import AppError
    prepare, _ = load_prepare(None, linked=False)
    with pytest.raises(AppError) as error:
        prepare(None, 'owner', account_id='account')
    assert error.value.code == 'owner_agent_required'


def test_console_aprovado_sem_agente_informa_proximo_passo():
    from app.core.errors import AppError
    row = {'id': 'console', 'name': 'Console', 'status': 'online', 'owner_approved_at': 'approved', 'owner_review_status': 'approved', 'agent_id': None}
    prepare, _ = load_prepare(row)
    with pytest.raises(AppError) as error:
        prepare(None, 'owner', account_id='account')
    assert error.value.code == 'owner_agent_required'


def test_mfa_seguido_de_nova_tentativa_preserva_autorizacao(monkeypatch):
    from app.core.errors import AppError
    from app.routers import owner

    state = {'agent': None, 'version': 0, 'verified': False}
    conn = Mock()
    @contextmanager
    def tx(_):
        yield conn
    @contextmanager
    def transaction():
        yield
    conn.transaction = transaction
    def execute(sql, params):
        if 'update psn_accounts set agent_id' in sql:
            state['agent'] = params[0]
            state['version'] += 1
            return Mock(fetchone=Mock(return_value={'id': 'account'}))
        raise AssertionError(sql)
    conn.execute.side_effect = execute
    def one(_conn, sql, params):
        if 'select agent_id from psn_accounts' in sql:
            return {'agent_id': state['agent']}
        if 'select c.id from consoles' in sql:
            return {'id': 'console'}
        if 'select c.id, c.name' in sql:
            return {'id': 'console', 'name': 'Console', 'status': 'online', 'owner_approved_at': 'approved', 'owner_review_status': 'approved', 'agent_id': 'agent'}
        raise AssertionError(sql)
    def start(_p, _account, _body, **_kwargs):
        if not state['verified']:
            raise AppError(403, 'mfa_required', 'Confirme o MFA.')
        return {'binding_version': state['version']}
    def identify(_p, _account, body, **_kwargs):
        assert body['binding_version'] == state['version']
        return {'ok': True}
    monkeypatch.setattr(owner, 'tx', tx)
    monkeypatch.setattr(owner, 'one', one)
    monkeypatch.setattr(owner, 'audit_event', Mock())
    monkeypatch.setattr(owner, '_owner_psn_agent_ready', lambda *args: True)
    monkeypatch.setattr(owner.psapp_flow, 'start', start)
    monkeypatch.setattr(owner.psapp_flow, 'identify', identify)
    principal = SimpleNamespace(user_id='owner')
    with pytest.raises(AppError, match='MFA'):
        owner.start_app_link('account', object(), principal)
    state['verified'] = True
    grant = owner.start_app_link('account', object(), principal)
    assert owner.identify_app_link('account', grant, principal) == {'ok': True}
    assert state['version'] == 1
    assert conn.execute.call_count == 1


def test_console_aprovado_unico_do_mesmo_dono_sem_vinculo_herda_agente():
    row = {'id': 'console', 'name': 'Console', 'status': 'online', 'owner_approved_at': 'approved', 'owner_review_status': 'approved', 'agent_id': 'agent'}
    prepare, conn = load_prepare(row, linked=False, candidates=[{'id': 'console'}])
    assert prepare(None, 'owner', account_id='account') == 'agent'
    assert conn.execute.call_count == 1


def test_dois_consoles_aprovados_nao_sao_escolhidos_automaticamente():
    from app.core.errors import AppError
    prepare, conn = load_prepare(None, linked=False, candidates=[{'id': 'a'}, {'id': 'b'}])
    with pytest.raises(AppError) as error:
        prepare(None, 'owner', account_id='account')
    assert error.value.code == 'owner_agent_required'
    conn.execute.assert_not_called()
