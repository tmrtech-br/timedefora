"""MEL-0068 e5: exclusão real em PostgreSQL descartável, sem rede Sony."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.core import endpoint_http
from app.core.db import tx, insert, one
from app.core.errors import AppError
from app.services import operational_leases as leases
from app.services.consoles import console_ref
from test_ps5_selection import selected_world, platform_world, sibling


def claim(w, **kwargs):
    with tx() as conn:
        ref = console_ref(conn, w['console']['id'])
    return leases.acquire(ref, **kwargs)


@pytest.mark.parametrize('receipt_ok', [False, True])
def test_expired_orphan_recovery_requires_agent_receipt(selected_world, monkeypatch, receipt_ok):
    import httpx
    from types import SimpleNamespace
    from app.core import security
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native',network_route='lan' where console_id=%s",
                     (selected_world['console']['id'],))
        conn.execute('update console_agents set endpoint_url=%s,outbound_token_enc=%s where id=%s',
                     ('https://agent.invalid', security.encrypt('synthetic'), selected_world['agent']['id']))
    old = claim(selected_world)
    with tx() as conn:
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 second'")
    calls = []
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'idle_cleanup_v1']}))
    def post(url, **kw):
        calls.append(kw['json'])
        receipt = {'generation': old['generation'], 'binding': old['binding'] if receipt_ok else 'wrong'}
        return SimpleNamespace(status_code=200, json=lambda: {'ok': True, 'data': {'operational_cleanup': receipt}})
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert leases.recover_orphans(selected_world['console']['id']) is receipt_ok
    assert calls[0]['idle_only'] is True
    assert calls[0]['operational_lease']['generation'] == old['generation']
    with tx() as conn:
        row = one(conn, 'select released_at from operational_leases where generation=%s', (old['generation'],))
    assert (row['released_at'] is not None) is receipt_ok
    if receipt_ok:
        assert claim(selected_world)['generation'] > old['generation']


def test_orphan_recovery_never_dispatches_live_lease(selected_world, monkeypatch):
    import httpx
    claim(selected_world)
    monkeypatch.setattr(endpoint_http, 'post', lambda *a, **kw: pytest.fail('Lease viva não pode ser limpa'))
    assert leases.recover_orphans(selected_world['console']['id']) is True


@pytest.mark.parametrize('case,dispatch', [
    ('waiting', True), ('bad_receipt', True), ('offline', True),
    ('live_lease', False), ('session', False), ('attempt', False),
    ('ready', False), ('unscoped', False), ('other_operation', False),
    ('newer_detection', False), ('diagnostic', False),
])
def test_card343_waiting_reservation_recovers_only_old_idle_detection(selected_world, monkeypatch, case, dispatch):
    """A reserva que aguarda não pode impedir a limpeza da detecção anterior."""
    from types import SimpleNamespace
    from test_assignment_delete import reservation, session
    from app.core import timeutil
    from app.gamebridge.contract import AdapterError
    from app.gamebridge import registry

    old = claim(selected_world)
    booking = reservation(selected_world, confirmed_at=timeutil.now())
    with tx() as conn:
        conn.execute('''update operational_leases set
            created_at=clock_timestamp()-interval '1 minute',
            expires_at=clock_timestamp()-interval '1 second',job_permission=%s
            where generation=%s''',
            ('action:POST:/admin/consoles/{console_id}/launch-scripts/{game_id}/detect', old['generation']))
        insert(conn, 'console_preparations', dict(reservation_id=booking['id'],
            console_id=booking['console_id'], status='ready' if case == 'ready' else 'pending'))
        if case == 'session':
            session(conn, booking)
        if case == 'attempt':
            conn.execute("update console_preparations set attempt_until=clock_timestamp()+interval '1 minute'")
        if case == 'live_lease':
            conn.execute("update operational_leases set expires_at=clock_timestamp()+interval '1 minute'")
        if case == 'other_operation':
            conn.execute('update operational_leases set job_permission=null')
        if case == 'newer_detection':
            conn.execute("update operational_leases set created_at=clock_timestamp()+interval '1 second'")
        if case == 'diagnostic':
            insert(conn, 'console_diagnostic_runs', dict(console_id=booking['console_id'],
                requested_by=selected_world['owner']['id'], status='running', started_at=timeutil.now()))

    calls = []

    def cleanup(ref):
        calls.append(ref.settings['central_exclusion_generation'])
        if case == 'offline':
            raise AdapterError('agent_unreachable', 'offline')
        # Simula o recibo validado pelo adapter, nunca liberação por tempo.
        confirmed = case != 'bad_receipt'
        leases.release(old, confirmed=confirmed)
        return SimpleNamespace(ok=confirmed)

    monkeypatch.setattr(registry, 'get_adapter', lambda method: SimpleNamespace(cleanup_idle_connection=cleanup))
    waiting = None if case == 'unscoped' else booking['id']
    recovered = leases.recover_orphans(booking['console_id'], waiting_reservation_id=waiting)
    assert calls == ([old['generation']] if dispatch else [])
    assert recovered is (case not in ('bad_receipt', 'offline'))
    with tx() as conn:
        released = one(conn, 'select released_at from operational_leases where generation=%s', (old['generation'],))
        assert (released['released_at'] is not None) is (dispatch and case not in ('bad_receipt', 'offline'))


@pytest.mark.parametrize('owner', ['reservation', 'session', 'preparation', 'diagnostic_alias'])
def test_orphan_recovery_preserves_active_owners(selected_world, monkeypatch, owner):
    from test_assignment_delete import reservation, session
    from app.core import timeutil
    from app.gamebridge import registry
    from types import SimpleNamespace
    old = claim(selected_world)
    if owner == 'diagnostic_alias':
        alias = sibling(selected_world)
        with tx() as conn:
            insert(conn, 'console_diagnostic_runs', dict(console_id=alias['console']['id'],
                requested_by=selected_world['owner']['id'], status='running', started_at=timeutil.now()))
    else:
        booking = reservation(selected_world)
        with tx() as conn:
            if owner == 'session':
                session(conn, booking)
                conn.execute("update reservations set status='completed' where id=%s", (booking['id'],))
            elif owner == 'preparation':
                insert(conn, 'console_preparations', dict(reservation_id=booking['id'],
                    console_id=selected_world['console']['id'], status='pending'))
                # Preparo com tentativa em curso (limpeza ainda reivindicada) é dono ativo.
                conn.execute("update console_preparations set attempt_until=clock_timestamp()+interval '5 minutes' where reservation_id=%s", (booking['id'],))
                conn.execute("update reservations set status='completed' where id=%s", (booking['id'],))
    with tx() as conn:
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 second'")
    def forbidden(*a, **kw):
        pytest.fail('Dono ativo impede qualquer desconexão')
    monkeypatch.setattr(registry, 'get_adapter', lambda method: SimpleNamespace(cleanup_idle_connection=forbidden))
    assert leases.recover_orphans(selected_world['console']['id']) is True
    with tx() as conn:
        assert one(conn, 'select released_at from operational_leases where generation=%s',
                   (old['generation'],))['released_at'] is None


def test_orphan_recovery_ignores_stale_ready_preparation_of_finished_reservation(selected_world, monkeypatch):
    """Preparos 'ready' de reservas já concluídas ficam para sempre; não podem bloquear a recuperação."""
    from test_assignment_delete import reservation
    from app.gamebridge import registry
    from types import SimpleNamespace
    old = claim(selected_world)
    booking = reservation(selected_world)
    with tx() as conn:
        insert(conn, 'console_preparations', dict(reservation_id=booking['id'],
            console_id=selected_world['console']['id'], status='ready'))
        conn.execute("update reservations set status='completed' where id=%s", (booking['id'],))
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 second'")
    called = []
    monkeypatch.setattr(registry, 'get_adapter', lambda method: SimpleNamespace(
        cleanup_idle_connection=lambda ref: called.append(ref.settings.get('central_exclusion_generation')) or SimpleNamespace(ok=True)))
    assert leases.recover_orphans(selected_world['console']['id']) is True
    assert called == [old['generation']]


@pytest.mark.parametrize('fixture_name', ['selected_world', 'platform_world'])
@pytest.mark.parametrize('route,alias_platform,alias_route', [
    ('internet_psn', 'PS4', 'internet_psn'), ('internet_psn', 'PS5', 'lan'), ('lan', 'PS4', 'internet_psn')])
def test_alias_accounts_routes_and_agents_compete(request, fixture_name, route, alias_platform, alias_route):
    w = request.getfixturevalue(fixture_name)
    alias = sibling(w, same_physical=False)
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native',network_route=%s where console_id=%s",
                     (route, w['console']['id']))
        agent = insert(conn, 'console_agents', {'name': 'other', 'host_name': 'isolated'})
        account = insert(conn, 'psn_accounts', {'label': 'Alias', 'agent_id': agent['id'],
                         'owner_user_id': w['owner']['id'], 'status': 'linked', 'account_id': 'synthetic-sony'})
        conn.execute('update consoles set platform_id=(select id from platforms where code=%s) where id=%s',
                     (alias_platform, alias['console']['id']))
        conn.execute("update console_connection_configs set method='remote_play_native', network_route=%s, agent_id=%s, psn_account_id=%s where console_id=%s",
                     (alias_route, agent['id'], account['id'], alias['console']['id']))
    barrier = Barrier(2)
    def attempt(item):
        barrier.wait(timeout=5)
        try:
            claim(item)
            return 'ok'
        except AppError as exc:
            assert exc.code == 'operation_busy'
            return 'busy'
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, [w, alias])) == ['busy', 'ok']


def test_physical_alias_blocks_without_psn_account(selected_world):
    alias = sibling(selected_world)
    first = claim(selected_world)
    with pytest.raises(AppError) as error:
        claim(alias)
    assert error.value.code == 'operation_busy'
    assert first['generation'] > 0


def test_expiration_does_not_release_and_late_cleanup_cannot_release_successor(selected_world):
    old = claim(selected_world)
    with tx() as conn:
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 second'")
    with pytest.raises(AppError) as error:
        claim(selected_world)
    assert error.value.code == 'operation_cleanup_pending'
    assert not leases.release(old, confirmed=False)
    assert leases.release(old, confirmed=True)
    new = claim(selected_world)
    assert new['generation'] > old['generation']
    assert not leases.release(old, confirmed=True)
    assert claim(selected_world)['generation'] == new['generation']


def test_renew_and_context_changes_fail_closed(selected_world):
    first = claim(selected_world)
    assert claim(selected_world)['generation'] == first['generation']
    with tx() as conn:
        conn.execute('update console_connection_configs set version=version+1 where console_id=%s',
                     (selected_world['console']['id'],))
    with pytest.raises(AppError) as error:
        claim(selected_world)
    assert error.value.code == 'operation_busy'


def test_rls_and_idempotent_upgrade(selected_world):
    from pathlib import Path
    claim(selected_world)
    with tx() as conn:
        path = Path(__file__).resolve().parents[1] / 'migrations/076_operational_leases.sql'
        conn.execute(path.read_text(encoding='utf-8'))
        assert conn.execute("select relrowsecurity from pg_class where oid='operational_leases'::regclass").fetchone()['relrowsecurity']
        assert not conn.execute("select 1 from pg_policies where tablename='operational_leases'").fetchone()
        conn.execute('create role lease_untrusted nologin')
        try:
            conn.execute('grant usage on schema public to lease_untrusted')
            conn.execute('grant select on operational_leases to lease_untrusted')
            conn.execute('set local role lease_untrusted')
            assert conn.execute('select * from operational_leases').fetchall() == []
            conn.execute('reset role')
        finally:
            conn.execute('drop owned by lease_untrusted')
            conn.execute('drop role lease_untrusted')


def test_disabled_has_no_lease_but_existing_lease_can_drain(selected_world):
    w = selected_world
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
    assert claim(w) is None
    with tx() as conn:
        assert conn.execute('select count(*) n from operational_leases').fetchone()['n'] == 0
        conn.execute("update global_settings set value='true' where key='ps5_psn_enabled'")
    old = claim(w)
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
    assert claim(w, cleanup=True)['generation'] == old['generation']
    assert leases.release(old, confirmed=True)
    assert claim(w) is None


def test_configuration_change_blocked_until_cleanup(selected_world):
    from app.services.connection_config import _ensure_idle
    old = claim(selected_world)
    with tx() as conn:
        with pytest.raises(AppError) as error:
            _ensure_idle(conn, selected_world['console']['id'])
        assert error.value.code == 'operation_busy'
    leases.release(old, confirmed=True)
    with tx() as conn:
        _ensure_idle(conn, selected_world['console']['id'])


def test_stale_ref_cannot_lease_new_configuration(selected_world):
    with tx() as conn:
        ref = console_ref(conn, selected_world['console']['id'])
        conn.execute('update console_connection_configs set version=version+1 where console_id=%s',
                     (ref.console_id,))
    with pytest.raises(AppError) as error:
        leases.acquire(ref)
    assert error.value.code == 'operation_busy'


def test_disabled_preserves_075_without_076_tables(selected_world, monkeypatch):
    from contextlib import contextmanager
    from app.services.connection_config import _ensure_idle
    with tx() as conn:
        conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
        ref = console_ref(conn, selected_world['console']['id'])
        with conn.transaction(force_rollback=True):
            conn.execute('drop table operational_lease_resources, operational_leases')
            @contextmanager
            def same_connection():
                yield conn
            monkeypatch.setattr(leases, 'tx', same_connection)
            assert leases.for_dispatch(ref, 'connect') is None
            assert leases.for_dispatch(ref, 'disconnect') is None
            _ensure_idle(conn, ref.console_id)


def test_health_renews_existing_lease_without_creating_one(selected_world):
    with tx() as conn:
        ref = console_ref(conn, selected_world['console']['id'])
    assert leases.for_dispatch(ref, 'health') is None
    old = leases.for_dispatch(ref, 'connect')
    renewed = leases.for_dispatch(ref, 'health')
    assert renewed['generation'] == old['generation']


def test_delayed_cleanup_ref_preserves_old_generation(selected_world):
    with tx() as conn:
        ref = console_ref(conn, selected_world['console']['id'])
    old = leases.for_dispatch(ref, 'connect')
    assert leases.release(old, confirmed=True)
    new = claim(selected_world)
    assert new['generation'] != old['generation']
    assert leases.for_dispatch(ref, 'disconnect')['generation'] == old['generation']


@pytest.mark.parametrize('cleanup', ['manual', 'failed_job', 'restarted_agent'])
def test_backend_agent_cleanup_receipt_roundtrip(selected_world, monkeypatch, tmp_path, cleanup):
    """DB real → adapter HTTP → agente com link falso → recibo → DB real."""
    import time
    from types import SimpleNamespace
    import httpx
    from fastapi.testclient import TestClient
    from consoleagent import server, operational_lease as local
    from consoleagent.config import AgentConfig
    from consoleagent.runtime import Deps
    from app.core import timeutil
    from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
    monkeypatch.setattr(local, 'time', SimpleNamespace(time=lambda: timeutil.now().timestamp(),
                                                     monotonic=time.monotonic))
    guard = local.LeaseGuard(tmp_path)
    monkeypatch.setattr(server, 'LeaseGuard', lambda: guard)
    class Link:
        kind = 'direct'
        running = False
        def stop(self):
            self.running = False
    app = server.create_app(AgentConfig('unused', 'synthetic', 'synthetic'), deps=Deps(link=Link()))
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native',network_route='lan' where console_id=%s",
                     (selected_world['console']['id'],))
        conn.execute("update console_agents set endpoint_url='https://agent.invalid',outbound_token_enc=%s where id=%s",
                     (leases.security.encrypt('synthetic'), selected_world['agent']['id']))
        ref = console_ref(conn, selected_world['console']['id'])
    adapter = NativePsnOrLanRemotePlayAdapter()
    with TestClient(app) as client:
        monkeypatch.setattr(endpoint_http, 'get', lambda url, **kw: client.get('/', headers=kw['headers']))
        monkeypatch.setattr(endpoint_http, 'post', lambda url, **kw: client.post(url.removeprefix('https://agent.invalid'),
                                                                      json=kw['json'], headers=kw['headers']))
        # The roundtrip tests cleanup of an existing operational grant.
        leases.for_dispatch(ref, 'connect')
        if cleanup != 'restarted_agent':
            adapter.get_stream_status(ref, 'synthetic-session')
        with tx() as conn:
            assert conn.execute('select count(*) n from operational_lease_resources').fetchone()['n'] == 2
        if cleanup == 'manual':
            result = adapter.disconnect(ref)
            assert result.ok and 'operational_cleanup' not in result.data
        else:
            if cleanup == 'failed_job':
                from consoleagent.runtime import Job
                app.state.runtimes[ref.console_id].job = Job('prepare', 'detect', state='failed', panel_test=True)
            with tx() as conn:
                conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 second'")
            assert leases.recover_orphans(ref.console_id)
        with tx() as conn:
            assert conn.execute('select count(*) n from operational_lease_resources').fetchone()['n'] == 0
            assert conn.execute('select released_at from operational_leases').fetchone()['released_at']


def test_session_metrics_never_creates_lease(selected_world, monkeypatch):
    """BUG-0083: a tela consulta métricas depois do fim; isso não pode prender o console."""
    from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
    seen = []
    adapter = NativePsnOrLanRemotePlayAdapter()
    def fake_call(ref, action, payload=None, **kwargs):
        seen.append(leases.for_dispatch(ref, action))
        return {'metrics': {}}
    monkeypatch.setattr(adapter, '_call', fake_call)
    with tx() as conn:
        ref = console_ref(conn, selected_world['console']['id'])
    adapter.get_metrics(ref, 'sessao-encerrada')
    assert seen == [None]
    with tx() as conn:
        assert not one(conn, 'select 1 from operational_leases where released_at is null')
    # Com trava existente, a consulta da sessão segue usando a mesma geração.
    old = leases.for_dispatch(ref, 'connect')
    adapter.get_metrics(ref, 'sessao-ativa')
    assert seen[-1]['generation'] == old['generation']


@pytest.mark.parametrize('action', ['health', 'metrics', 'stream/status', 'script/status', 'discover'])
@pytest.mark.parametrize('session_metrics', [False, True])
def test_read_dispatch_never_creates_or_renews(selected_world, action, session_metrics):
    from datetime import timedelta
    from app.core import timeutil
    with tx() as conn:
        ref = console_ref(conn, selected_world['console']['id'])
    ref.settings['_session_metrics'] = session_metrics
    assert leases.for_dispatch(ref, action) is None
    old = leases.for_dispatch(ref, 'screen/snapshot')
    with tx() as conn:
        conn.execute('update operational_leases set expires_at=%s where generation=%s',
                     (timeutil.now() + timedelta(seconds=15), old['generation']))
        before = conn.execute('select * from operational_leases').fetchall()
    grant = leases.for_dispatch(ref, action)
    assert grant['generation'] == old['generation']
    with tx() as conn:
        assert conn.execute('select * from operational_leases').fetchall() == before
        conn.execute('update operational_leases set expires_at=clock_timestamp() where generation=%s', (old['generation'],))
    assert leases.for_dispatch(ref, action) is None


def test_card512_lease_of_deleted_console_is_recovered_by_agent_receipt(selected_world, monkeypatch):
    """Excluir o console o deixa 'unconfigured'; a concessão não pode ficar presa para sempre."""
    from types import SimpleNamespace
    from app.core import security
    from app.services.consoles import retire_console
    console_id = selected_world['console']['id']
    with tx() as conn:
        conn.execute("update console_connection_configs set method='remote_play_native',network_route='lan' where console_id=%s",
                     (console_id,))
        conn.execute('update console_agents set endpoint_url=%s,outbound_token_enc=%s where id=%s',
                     ('https://agent.invalid', security.encrypt('synthetic'), selected_world['agent']['id']))
    old = claim(selected_world)
    with tx() as conn:
        retire_console(conn, console_id)
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '1 second'")
    monkeypatch.setattr(endpoint_http, 'get', lambda *a, **kw: SimpleNamespace(status_code=200,
        json=lambda: {'capabilities': [leases.CAPABILITY, 'idle_cleanup_v1']}))
    sent = []

    def post(url, **kw):
        sent.append((url, kw['json']))
        receipt = {'generation': old['generation'], 'binding': old['binding']}
        return SimpleNamespace(status_code=200, json=lambda: {'ok': True, 'data': {'operational_cleanup': receipt}})

    monkeypatch.setattr(endpoint_http, 'post', post)
    assert leases.recover_orphans(console_id) is True
    assert sent[0][0].endswith('/disconnect') and sent[0][1]['idle_only'] is True
    assert sent[0][1]['target']['physical_device_id'] in old['resources'][0] + old['resources'][-1]
    with tx() as conn:
        assert not conn.execute('select 1 from operational_lease_resources').fetchall()
