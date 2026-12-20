"""Card 435 (AUD-018): testes unitários (sem banco/serviços) da recuperação PSN com verificação e fencing."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
import uuid

import httpx
import pytest

from app.core.errors import AppError
from app.routers import psn_accounts


def _setup_state(monkeypatch, row, *, used_consoles=None, phase3_lease_override=None):
    state = {
        'row': dict(row),
        'expired_calls': [],
        'updates': [],
        'audits': [],
        'deleted': [],
    }
    lease = datetime(2026, 12, 20, 18, 0, 0, tzinfo=timezone.utc)

    class FakeConn:
        def execute(self, sql, params=None):
            if 'set agent_action_until=clock_timestamp()' in sql:
                state['expired_calls'].append(params)
            return Mock(fetchall=Mock(return_value=[]), fetchone=Mock(return_value=None))

    @contextmanager
    def fake_tx(*args, **kwargs):
        yield FakeConn()

    call_index = {'select': 0}

    def fake_one(conn, sql, params=None):
        if sql.startswith('select * from psn_accounts where id=%s for update'):
            call_index['select'] += 1
            current = dict(state['row'])
            if call_index['select'] >= 2 and phase3_lease_override is not None:
                current['agent_action_until'] = phase3_lease_override
            return current
        if 'update psn_accounts' in sql and 'returning agent_action_until' in sql:
            if state['row'].get('_active_lease'):
                return None
            state['row']['agent_action_until'] = lease
            return {'agent_action_until': lease}
        return None

    def fake_all(conn, sql, params=None):
        if 'from console_connection_configs' in sql:
            return list(used_consoles or [])
        return []

    def fake_update(conn, table, rec_id, values):
        state['updates'].append((table, rec_id, dict(values)))
        state['row'].update(values)
        return dict(state['row'])

    def fake_audit(conn, action, table, rec_id, **kwargs):
        state['audits'].append((action, table, rec_id, kwargs))

    def fake_delete(conn, account_id, reason, owner_id, *, clear_owner_requests=False):
        state['deleted'].append((account_id, reason, owner_id, clear_owner_requests))

    monkeypatch.setattr(psn_accounts, 'tx', fake_tx)
    monkeypatch.setattr(psn_accounts, 'one', fake_one)
    monkeypatch.setattr(psn_accounts, 'all_', fake_all)
    monkeypatch.setattr(psn_accounts, 'update', fake_update)
    monkeypatch.setattr(psn_accounts, 'audit_event', fake_audit)
    monkeypatch.setattr(psn_accounts, '_delete_account_record', fake_delete)
    monkeypatch.setattr(psn_accounts, '_agent_target', lambda conn, r: ('http://agent.invalid/v1/psn/accounts/' + str(r['id']), 'tok'))
    return state, lease


def test_send_agent_get_omits_json_and_uses_reconcile_timeout(monkeypatch):
    seen = []

    def fake_request(method, url, **kwargs):
        seen.append((method, url, kwargs))
        return httpx.Response(200, json={'id': 'a1', 'status': 'disabled'})

    monkeypatch.setattr(psn_accounts.endpoint_http, 'request', fake_request)
    data = psn_accounts._send_agent(('http://agent.invalid/v1/psn/accounts/a1', 'secret'), '', None, 'GET')
    assert data == {'id': 'a1', 'status': 'disabled'}
    assert len(seen) == 1
    method, url, kwargs = seen[0]
    assert method == 'GET'
    assert url == 'http://agent.invalid/v1/psn/accounts/a1'
    assert kwargs['timeout'] == psn_accounts.RECONCILE_HTTP_TIMEOUT
    assert 'json' not in kwargs


def test_verify_agent_account_handles_404_and_rejects_invalid_payload(monkeypatch):
    aid = str(uuid.uuid4())
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: (_ for _ in ()).throw(
        AppError(404, 'not_found', 'Ausente')))
    assert psn_accounts._verify_agent_account(('u', 't'), aid) == (False, None)

    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': aid, 'status': 'invalido'})
    with pytest.raises(AppError) as err:
        psn_accounts._verify_agent_account(('u', 't'), aid)
    assert err.value.code == 'agent_invalid_response'

    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': str(uuid.uuid4()), 'status': 'disabled'})
    with pytest.raises(AppError) as err2:
        psn_accounts._verify_agent_account(('u', 't'), aid)
    assert err2.value.code == 'agent_invalid_response'


def test_reconcile_never_unlocks_when_agent_unreachable_or_lease_active(monkeypatch):
    aid = str(uuid.uuid4())
    base = {'id': aid, 'status': 'linked', 'agent_id': str(uuid.uuid4()), 'owner_user_id': None,
            'agent_action': 'disabled', 'agent_action_until': datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)}

    # Janela ativa não é interrompida.
    _setup_state(monkeypatch, {**base, '_active_lease': True})
    assert psn_accounts.reconcile_account_action(aid, grace_seconds=0)['outcome'] == 'active'
    with pytest.raises(AppError) as active_err:
        psn_accounts.reconcile_account_action(aid, grace_seconds=0, raise_on_error=True)
    assert active_err.value.code == 'psn_operation_pending'

    # Agente offline (502): expira lease com fencing, mas NÃO destrava nem altera status.
    state, lease = _setup_state(monkeypatch, base)
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: (_ for _ in ()).throw(
        AppError(502, 'agent_unreachable', 'Offline')))
    res = psn_accounts.reconcile_account_action(aid, grace_seconds=0)
    assert res['outcome'] == 'unverified'
    assert state['updates'] == []
    assert state['expired_calls'] == [(aid, lease)]
    assert state['row']['agent_action'] == 'disabled'


@pytest.mark.parametrize('action,db_status,agent_resp,expected_outcome,expected_status', [
    ('disabled', 'linked', {'status': 'disabled'}, 'completed', 'disabled'),
    ('disabled', 'linked', '404', 'completed', 'disabled'),
    ('disabled', 'linked', {'status': 'linked'}, 'released', 'linked'),
    ('disabled', 'disabled', {'status': 'linked'}, 'diverged', 'disabled'),
    ('pending', 'disabled', {'status': 'pending'}, 'completed', 'pending'),
    ('pending', 'disabled', {'status': 'disabled'}, 'released', 'disabled'),
    ('pending', 'pending', {'status': 'disabled'}, 'diverged', 'pending'),
    ('delete', 'linked', {'status': 'linked'}, 'released', 'linked'),
])
def test_reconcile_transitions_match_verified_agent_state(
    monkeypatch, action, db_status, agent_resp, expected_outcome, expected_status,
):
    aid = str(uuid.uuid4())
    base = {'id': aid, 'status': db_status, 'agent_id': str(uuid.uuid4()), 'owner_user_id': None,
            'agent_action': action, 'agent_action_until': datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)}
    state, _ = _setup_state(monkeypatch, base)
    if agent_resp == '404':
        monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: (_ for _ in ()).throw(
            AppError(404, 'not_found', 'Ausente')))
    else:
        monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: {'id': aid, **agent_resp})

    res = psn_accounts.reconcile_account_action(aid, grace_seconds=0)
    assert res['outcome'] == expected_outcome
    assert state['row']['status'] == expected_status
    if expected_outcome in ('completed', 'released'):
        assert state['row']['agent_action'] is None
        assert state['audits'][0][0] == 'psn.account_operation_recovered'
    else:
        assert state['row']['agent_action'] == action
        assert state['updates'] == []


def test_reconcile_never_leaks_credentials_fields_in_response(monkeypatch):
    aid = str(uuid.uuid4())
    secret_fields = {
        'credentials_enc': 'blob-cifrado-secreto',
        'access_token': 'tok-a',
        'refresh_token': 'tok-r',
        'outbound_token_enc': 'tok-out',
    }
    base = {
        'id': aid, 'label': 'Conta Secreta', 'status': 'linked',
        'agent_id': str(uuid.uuid4()), 'owner_user_id': None,
        'agent_action': None, 'agent_action_until': None,
        **secret_fields,
    }
    _setup_state(monkeypatch, base)
    noop = psn_accounts.reconcile_account_action(aid, grace_seconds=0)
    assert noop['outcome'] == 'noop'
    assert not set(secret_fields).intersection(noop['account'])

    # Também valida nos caminhos completed e released.
    for action, agent_status, expected in (
        ('disabled', 'disabled', 'completed'),
        ('disabled', 'linked', 'released'),
    ):
        _setup_state(monkeypatch, {
            **base, 'agent_action': action,
            'agent_action_until': datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc),
        })
        monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, _st=agent_status, **kw: {'id': aid, 'status': _st})
        res = psn_accounts.reconcile_account_action(aid, grace_seconds=0)
        assert res['outcome'] == expected
        assert not set(secret_fields).intersection(res['account'])
        assert set(res['account']).issubset(psn_accounts._PUBLIC_ACCOUNT_FIELDS)


def test_reconcile_delete_checks_active_consoles_and_fencing(monkeypatch):
    aid = str(uuid.uuid4())
    owner_uid = str(uuid.uuid4())
    base = {'id': aid, 'status': 'linked', 'agent_id': str(uuid.uuid4()), 'owner_user_id': owner_uid,
            'agent_action': 'delete', 'agent_action_until': datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)}

    # Delete confirmado no agente (404) sem consoles ativos -> conclui exclusão como psn.account_deleted
    # (owner_id=None) mas limpa owner_requested_psn_account_id (clear_owner_requests=True).
    state, _ = _setup_state(monkeypatch, base, used_consoles=[])
    monkeypatch.setattr(psn_accounts, '_send_agent', lambda *a, **kw: (_ for _ in ()).throw(
        AppError(404, 'not_found', 'Ausente')))
    res = psn_accounts.reconcile_account_action(aid, grace_seconds=0)
    assert res['outcome'] == 'completed'
    assert len(state['deleted']) == 1
    assert state['deleted'][0][2] is None
    assert state['deleted'][0][3] is True

    # Delete confirmado no agente (404), mas há console ativo vinculado -> bloqueia e preserva trava.
    state_used, _ = _setup_state(monkeypatch, base, used_consoles=[{'code': 'PS4-01'}])
    res_used = psn_accounts.reconcile_account_action(aid, grace_seconds=0)
    assert res_used['outcome'] == 'diverged'
    assert state_used['deleted'] == []

    # Fencing: se o lease mudou durante o GET no agente, descarta sem gravar nada.
    stale_lease = datetime(2026, 12, 20, 18, 5, 0, tzinfo=timezone.utc)
    state_fenced, _ = _setup_state(monkeypatch, base, phase3_lease_override=stale_lease)
    res_fenced = psn_accounts.reconcile_account_action(aid, grace_seconds=0)
    assert res_fenced['outcome'] == 'changed'
    assert state_fenced['deleted'] == []
    assert state_fenced['updates'] == []
    with pytest.raises(AppError) as fenced_err:
        psn_accounts.reconcile_account_action(aid, grace_seconds=0, raise_on_error=True)
    assert fenced_err.value.code == 'psn_operation_changed'


def test_reconcile_pending_actions_counts_recovered_and_isolates_errors(monkeypatch):
    outcomes = iter([
        {'outcome': 'completed'},
        RuntimeError('erro isolado'),
        {'outcome': 'unverified'},
        {'outcome': 'released'},
    ])

    def fake_reconcile(account_id, **kwargs):
        nxt = next(outcomes)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    monkeypatch.setattr(psn_accounts, 'reconcile_account_action', fake_reconcile)
    assert psn_accounts.reconcile_pending_actions(account_ids=['a1', 'a2', 'a3', 'a4']) == 2


def test_reconcile_pending_actions_respects_cycle_time_budget(monkeypatch):
    clock = {'t': 100.0}
    processed = []

    def fake_reconcile(account_id, **kwargs):
        processed.append(account_id)
        clock['t'] += 12.0
        return {'outcome': 'unverified'}

    monkeypatch.setattr(psn_accounts.time, 'monotonic', lambda: clock['t'])
    monkeypatch.setattr(psn_accounts, 'reconcile_account_action', fake_reconcile)
    assert psn_accounts.reconcile_pending_actions(
        account_ids=['a1', 'a2', 'a3', 'a4'], max_seconds=20.0,
    ) == 0
    assert processed == ['a1', 'a2']
