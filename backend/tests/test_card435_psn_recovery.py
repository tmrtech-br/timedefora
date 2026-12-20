"""Card 435 (AUD-018): recuperação verificada e com fencing de operações PSN presas."""
import uuid

import httpx
import pytest

from app import worker
from app.core.db import one, tx
from app.core.errors import AppError
from app.routers import psn_accounts
from conftest import Api, admin_api, login, make_user


@pytest.fixture(autouse=True)
def local_agent_exception(monkeypatch):
    monkeypatch.setenv('AGENT_ENDPOINT_ALLOWLIST', '{"http://127.0.0.1:18765":["127.0.0.1/32"]}')


def _make_agent_and_account(admin, label='Conta PSN'):
    agent = admin.post('/admin/agents', json={
        'name': f'pc-{uuid.uuid4().hex[:8]}', 'host_name': 'pc', 'endpoint_url': 'http://127.0.0.1:18765',
    })
    assert agent.status_code == 201, agent.text
    created = admin.post('/admin/psn-accounts', json={'label': label, 'agent_id': agent.json()['id']})
    assert created.status_code == 201, created.text
    account = created.json()
    with tx() as conn:
        conn.execute("update psn_accounts set status='linked' where id=%s", (account['id'],))
    return agent.json(), account


def _stick_action(account_id, action, *, expired_seconds_ago=60):
    with tx() as conn:
        row = one(conn, '''
            update psn_accounts
            set agent_action=%s,
                agent_action_until=clock_timestamp() - make_interval(secs => %s)
            where id=%s
            returning agent_action_until
        ''', (action, expired_seconds_ago, account_id))
    return row['agent_action_until']


def test_psn_recovery_requires_agent_verification_never_unlocks_blindly(monkeypatch):
    admin, _ = admin_api()
    user_api = login(make_user())
    _, account = _make_agent_and_account(admin, 'Conta Blind')
    aid = account['id']
    recover_url = f'/admin/psn-accounts/{aid}/recover'

    assert Api().post(recover_url).status_code == 401
    assert user_api.post(recover_url).status_code == 403
    with tx() as conn:
        conn.execute("update psn_accounts set credentials_enc='blob-cifrado-teste' where id=%s", (aid,))
    noop = admin.post(recover_url)
    assert noop.status_code == 200 and noop.json()['outcome'] == 'noop'
    assert 'credentials_enc' not in noop.json()['account']
    assert 'blob-cifrado-teste' not in noop.text

    # Operação ainda dentro da janela ativa não pode ser recuperada nem interrompida.
    with tx() as conn:
        conn.execute(
            "update psn_accounts set agent_action='disabled', "
            "agent_action_until=clock_timestamp() + interval '60 seconds' where id=%s",
            (aid,),
        )
    assert admin.post(recover_url).status_code == 409
    assert psn_accounts.reconcile_account_action(aid, grace_seconds=0)['outcome'] == 'active'

    # Operação expirada + agente indisponível (502): trava NUNCA é limpa às cegas.
    _stick_action(aid, 'disabled', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: (_ for _ in ()).throw(
        AppError(502, 'agent_unreachable', 'Agente offline')))
    assert admin.post(recover_url).status_code == 502
    with tx() as conn:
        row = one(conn, 'select status, agent_action, agent_action_until from psn_accounts where id=%s', (aid,))
    assert row['status'] == 'linked'
    assert row['agent_action'] == 'disabled'

    # Resposta inválida do agente (status desconhecido ou id divergente) também não destrava.
    _stick_action(aid, 'disabled', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': aid, 'status': 'desconhecido'})
    assert psn_accounts.reconcile_account_action(aid, grace_seconds=0)['outcome'] == 'unverified'
    with tx() as conn:
        row = one(conn, 'select agent_action from psn_accounts where id=%s', (aid,))
    assert row['agent_action'] == 'disabled'

    _stick_action(aid, 'disabled', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': str(uuid.uuid4()), 'status': 'disabled'})
    assert psn_accounts.reconcile_account_action(aid, grace_seconds=0)['outcome'] == 'unverified'
    with tx() as conn:
        row = one(conn, 'select agent_action from psn_accounts where id=%s', (aid,))
    assert row['agent_action'] == 'disabled'


def test_psn_recovery_converges_and_releases_verified_states(monkeypatch):
    admin, _ = admin_api()
    _, account = _make_agent_and_account(admin, 'Conta Reconcile')
    aid = account['id']
    recover_url = f'/admin/psn-accounts/{aid}/recover'

    # 1. disabled presa, agente confirma status='disabled' -> conclui desativação sem vazar credentials_enc.
    with tx() as conn:
        conn.execute("update psn_accounts set credentials_enc='blob-cifrado-reconcile' where id=%s", (aid,))
    _stick_action(aid, 'disabled', expired_seconds_ago=60)
    calls = []
    def fake_get(target, suffix, payload=None, method='POST'):
        calls.append((suffix, payload, method))
        return {'id': aid, 'status': 'disabled'}
    monkeypatch.setattr(psn_accounts, '_send_agent', fake_get)
    res = admin.post(recover_url)
    assert res.status_code == 200 and res.json()['outcome'] == 'completed'
    assert 'credentials_enc' not in res.json()['account']
    assert 'blob-cifrado-reconcile' not in res.text
    assert calls == [('', None, 'GET')]
    with tx() as conn:
        row = one(conn, 'select status, agent_action, agent_action_until from psn_accounts where id=%s', (aid,))
    assert row == {'status': 'disabled', 'agent_action': None, 'agent_action_until': None}

    # 2. pending (reativação) presa, agente ainda em 'disabled' -> libera trava sem mentir no banco.
    _stick_action(aid, 'pending', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': aid, 'status': 'disabled'})
    res = admin.post(recover_url)
    assert res.status_code == 200 and res.json()['outcome'] == 'released'
    with tx() as conn:
        row = one(conn, 'select status, agent_action, agent_action_until from psn_accounts where id=%s', (aid,))
    assert row == {'status': 'disabled', 'agent_action': None, 'agent_action_until': None}

    # 3. pending (reativação) presa, agente já em 'pending' -> conclui reativação.
    _stick_action(aid, 'pending', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': aid, 'status': 'pending'})
    res = admin.post(recover_url)
    assert res.status_code == 200 and res.json()['outcome'] == 'completed'
    with tx() as conn:
        row = one(conn, 'select status, agent_action, agent_action_until from psn_accounts where id=%s', (aid,))
    assert row == {'status': 'pending', 'agent_action': None, 'agent_action_until': None}

    # 4. delete presa, agente ainda tem a conta (200) -> libera trava preservando a conta.
    _stick_action(aid, 'delete', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': aid, 'status': 'pending'})
    res = admin.post(recover_url)
    assert res.status_code == 200 and res.json()['outcome'] == 'released'
    with tx() as conn:
        row = one(conn, 'select status, agent_action from psn_accounts where id=%s', (aid,))
    assert row == {'status': 'pending', 'agent_action': None}

    # 5. delete presa (inclusive conta de owner), agente confirma 404 -> conclui exclusão como psn.account_deleted.
    owner = make_user()
    with tx() as conn:
        conn.execute('update psn_accounts set owner_user_id=%s where id=%s', (owner['id'], aid))
    _stick_action(aid, 'delete', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: (_ for _ in ()).throw(
        AppError(404, 'not_found', 'Conta PSN não encontrada no agente.')))
    res = admin.post(recover_url)
    assert res.status_code == 200 and res.json()['outcome'] == 'completed'
    with tx() as conn:
        assert one(conn, 'select id from psn_accounts where id=%s', (aid,)) is None
        audit = one(
            conn,
            "select details from audit_logs where action='psn.account_operation_recovered' "
            "and record_id=%s order by occurred_at desc, id desc limit 1",
            (aid,),
        )
        deleted_audit = one(
            conn,
            "select action from audit_logs where action in ('psn.account_deleted','owner.psn_account_deleted') "
            "and record_id=%s order by occurred_at desc, id desc limit 1",
            (aid,),
        )
    assert audit['details']['action'] == 'delete'
    assert audit['details']['outcome'] == 'completed'
    assert deleted_audit['action'] == 'psn.account_deleted'


def test_psn_recovery_fencing_blocks_stale_reconciler_and_respects_grace_window(monkeypatch):
    admin, _ = admin_api()
    _, account = _make_agent_and_account(admin, 'Conta Fence')
    aid = account['id']

    # Janela de carência do worker: expirado há 5s ainda não é tocado pelo lote automático.
    _stick_action(aid, 'disabled', expired_seconds_ago=5)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': aid, 'status': 'disabled'})
    assert psn_accounts.reconcile_pending_actions(grace_seconds=30) == 0
    with tx() as conn:
        assert one(conn, 'select agent_action from psn_accounts where id=%s', (aid,))['agent_action'] == 'disabled'

    # Fencing: se outra operação tomar o lease durante a verificação HTTP, o reconciliador antigo é descartado.
    _stick_action(aid, 'disabled', expired_seconds_ago=60)
    def overtake_during_get(target, suffix, payload=None, method='POST'):
        with tx() as conn:
            conn.execute('''
                update psn_accounts
                set agent_action_until=agent_action_until + interval '30 seconds'
                where id=%s
            ''', (aid,))
        return {'id': aid, 'status': 'disabled'}

    monkeypatch.setattr(psn_accounts, '_send_agent', overtake_during_get)
    result = psn_accounts.reconcile_account_action(aid, grace_seconds=0)
    assert result['outcome'] == 'changed'
    with tx() as conn:
        row = one(conn, 'select status, agent_action from psn_accounts where id=%s', (aid,))
    assert row['status'] == 'linked'
    assert row['agent_action'] == 'disabled'


def test_psn_recovery_runs_in_worker_and_get_sends_no_json_body(monkeypatch):
    admin, _ = admin_api()
    _, account = _make_agent_and_account(admin, 'Conta Worker')
    aid = account['id']
    _stick_action(aid, 'disabled', expired_seconds_ago=60)

    seen_requests = []
    def fake_request(method, url, **kwargs):
        seen_requests.append((method, url, kwargs))
        return httpx.Response(200, json={'id': aid, 'status': 'disabled'})

    monkeypatch.setattr(psn_accounts.endpoint_http, 'request', fake_request)
    out = worker.tick()
    assert out['psn_operations_reconciled'] == 1
    assert 'psn_operations_reconcile' in out['step_durations_ms']
    assert len(seen_requests) == 1
    method, url, kwargs = seen_requests[0]
    assert method == 'GET'
    assert url.endswith(f'/v1/psn/accounts/{aid}')
    assert 'json' not in kwargs
    with tx() as conn:
        row = one(conn, 'select status, agent_action, agent_action_until from psn_accounts where id=%s', (aid,))
    assert row == {'status': 'disabled', 'agent_action': None, 'agent_action_until': None}


def test_psn_recovery_keeps_lock_on_diverged_state_or_active_console_binding(monkeypatch):
    admin, _ = admin_api()
    agent, account = _make_agent_and_account(admin, 'Conta Diverged')
    aid = account['id']
    recover_url = f'/admin/psn-accounts/{aid}/recover'

    # Caso 1: banco já em 'disabled', mas agente ainda relata 'linked' -> divergência, mantém trava.
    with tx() as conn:
        conn.execute("update psn_accounts set status='disabled' where id=%s", (aid,))
    _stick_action(aid, 'disabled', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': aid, 'status': 'linked'})
    res = admin.post(recover_url)
    assert res.status_code == 409 and res.json()['code'] == 'psn_operation_diverged'
    with tx() as conn:
        row = one(conn, 'select status, agent_action from psn_accounts where id=%s', (aid,))
    assert row == {'status': 'disabled', 'agent_action': 'disabled'}

    # Caso 2: delete presa + agente devolve 404, mas existe console ativo vinculado -> não apaga nem destrava.
    with tx() as conn:
        conn.execute(
            "update psn_accounts set status='linked', agent_action=null, agent_action_until=null where id=%s",
            (aid,),
        )
    created_console = admin.post('/admin/consoles', json={'code': 'PS4-435', 'name': 'PS4-435', 'platform_code': 'PS4'})
    assert created_console.status_code == 201, created_console.text
    cid = created_console.json()['id']
    linked = admin.put(f'/admin/consoles/{cid}/connection', json={
        'method': 'remote_play_native', 'network_route': 'internet_psn',
        'agent_id': agent['id'], 'psn_account_id': aid,
    })
    assert linked.status_code == 200, linked.text
    _stick_action(aid, 'delete', expired_seconds_ago=60)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: (_ for _ in ()).throw(
        AppError(404, 'not_found', 'Conta PSN não encontrada no agente.')))
    res = admin.post(recover_url)
    assert res.status_code == 409 and res.json()['code'] == 'account_in_use'
    with tx() as conn:
        row = one(conn, 'select id, agent_action from psn_accounts where id=%s', (aid,))
    assert row is not None and row['agent_action'] == 'delete'
