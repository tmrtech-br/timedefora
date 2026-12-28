"""BUG-0079: PostgreSQL descartável → adapter → agente com transporte falso."""
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest

from app.core import endpoint_http
from app.core import timeutil
from app.core.db import insert, tx
from app.gamebridge.contract import AdapterResult
from app.services import operational_leases as leases, preparation
from app.services.consoles import console_ref
from conftest import login, make_user
from test_diagnostic_lease_cleanup import diagnostic_transport, selected_world


def reservation(w, start=None):
    n = start or timeutil.now()
    user = make_user('prep_' + uuid4().hex[:8])
    with tx() as conn:
        return insert(conn, 'reservations', dict(code='PREP-' + uuid4().hex[:8], user_id=user['id'],
            game_id=w['game']['id'], console_id=w['console']['id'], assignment_id=w['assignment']['id'],
            mode='scheduled', minutes=1, starts_at=n, ends_at=n+timedelta(minutes=1),
            blocked_until=n+timedelta(minutes=1), status='confirmed', confirmed_at=n,
            price_cents=100, discount_cents=0, total_cents=100))


def open_preparation(w, r, adapter, *, legacy=False):
    with tx() as conn:
        p = insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'],
            created_at=timeutil.now(), attempt_until=timeutil.now()+timedelta(seconds=30), attempts=1))
        if not legacy:
            conn.execute('''insert into preparation_cleanup_receipts
                (preparation_id,reservation_id,console_id,attempt) values (%s,%s,%s,1)''',
                (p['id'],r['id'],r['console_id']))
        ref = console_ref(conn, r['console_id'])
    # Usa o transporte de status para evitar drivers; a associação é a mesma
    # que prepare_console persiste atomicamente antes do POST.
    if not legacy:
        ref.settings['_preparation_reservation_id'] = str(r['id'])
        ref.settings['_preparation_attempt'] = 1
    # Establish ownership explicitly; status is now a read-only operation.
    leases.for_dispatch(ref, 'console/prepare')
    adapter.get_stream_status(ref, '')
    with tx() as conn:
        lease = conn.execute('select * from operational_leases where released_at is null').fetchone()
    return p, ref, lease


@pytest.mark.parametrize('reason', ['failed', 'ended', 'expired', 'legacy'])
def test_terminal_preparation_recovers_receipt_and_allows_next_attempt(diagnostic_transport, reason):
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    p, ref, old = open_preparation(w, r, adapter, legacy=reason == 'legacy')
    with tx() as conn:
        if reason in ('failed', 'legacy'):
            conn.execute("update console_preparations set status='failed' where id=%s", (p['id'],))
        if reason in ('expired', 'legacy'):
            conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '31 seconds'")
    if reason == 'ended':
        timeutil.set_now(r['ends_at'])
        assert preparation.ensure_now(r['id']) == 'failed'
        with tx() as conn:
            assert conn.execute('select status from console_preparations where id=%s', (p['id'],)).fetchone()['status'] == 'failed'
    if reason == 'legacy':
        assert not leases.recover_preparations(r['console_id'])
        with tx() as conn:
            assert conn.execute('select released_at from operational_leases where generation=%s',
                                (old['generation'],)).fetchone()['released_at'] is None
        return
    assert leases.recover_preparations(r['console_id'])
    with tx() as conn:
        assert conn.execute('select released_at from operational_leases where generation=%s', (old['generation'],)).fetchone()['released_at']
        assert not conn.execute('select 1 from operational_lease_resources').fetchone()
        assert not conn.execute('select 1 from global_settings where key=%s', (leases.PREPARATION_KEY+str(old['generation']),)).fetchone()
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
    successor = reservation(w, max(timeutil.now(), r['ends_at']))
    _, _, new = open_preparation(w, successor, adapter)
    assert new['generation'] > old['generation']
    assert leases.cleanup_preparation(old['generation'], r['id'])
    with tx() as conn:
        assert conn.execute('select released_at from operational_leases where generation=%s', (new['generation'],)).fetchone()['released_at'] is None


@pytest.mark.parametrize('failure', ['offline', 'lost_receipt'])
def test_cleanup_retries_without_releasing_until_receipt(diagnostic_transport, monkeypatch, failure):
    from types import SimpleNamespace
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    p, ref, old = open_preparation(w, r, adapter)
    with tx() as conn:
        conn.execute("update console_preparations set status='failed' where id=%s", (p['id'],))

    def failed(url, **kw):
        if failure == 'offline':
            raise httpx.ConnectError('offline')
        response = post(url, **kw)
        body = response.json()
        body['data'].pop('operational_cleanup', None)
        return SimpleNamespace(status_code=response.status_code, json=lambda: body)

    monkeypatch.setattr(endpoint_http, 'post', failed)
    for _ in range(2):
        assert not leases.recover_preparations(r['console_id'])
        with tx() as conn:
            assert conn.execute('select 1 from operational_lease_resources').fetchone()
            assert conn.execute('select released_at from operational_leases').fetchone()['released_at'] is None
    monkeypatch.setattr(endpoint_http, 'post', post)
    assert leases.recover_preparations(r['console_id'])


def test_active_session_of_another_reservation_blocks_cleanup(diagnostic_transport):
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    p, ref, old = open_preparation(w, r, adapter)
    other = reservation(w, r['ends_at'])
    with tx() as conn:
        conn.execute("update console_preparations set status='failed',attempt_until=null where id=%s", (p['id'],))
        session = insert(conn, 'game_sessions', dict(reservation_id=other['id'], user_id=other['user_id'],
            console_id=other['console_id'], status='active', adapter_method='remote_play_native',
            contract_starts_at=other['starts_at'], contract_ends_at=other['ends_at']))
    assert not leases.recover_preparations(r['console_id'])
    with tx() as conn:
        assert conn.execute('select status from game_sessions where id=%s', (session['id'],)).fetchone()['status'] == 'active'
        assert conn.execute('select released_at from operational_leases').fetchone()['released_at'] is None


def test_repeated_failure_stops_at_reservation_end(diagnostic_transport, monkeypatch):
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    p, ref, old = open_preparation(w, r, adapter)
    # A falha OCR é não permanente: repetir até o limite, sem estender a reserva.
    monkeypatch.setattr(preparation, 'grace', lambda *a: timedelta(minutes=3))
    for seconds in (0, 10, 20, 40, 60):
        timeutil.set_now(r['starts_at']+timedelta(seconds=seconds))
        with tx() as conn:
            current = conn.execute('select * from console_preparations where id=%s', (p['id'],)).fetchone()
            result = preparation._finish(conn, r, current, adapter,
                AdapterResult(False, False, message='PS5: tela não reconhecida (jogo/outra tela)'), None, timeutil.now())
        assert result == ('failed' if seconds == 60 else 'pending')
    assert leases.recover_preparations(r['console_id'])
    with tx() as conn:
        assert conn.execute('select status from reservations where id=%s', (r['id'],)).fetchone()['status'] == 'needs_resolution'
        assert conn.execute('select released_at from operational_leases').fetchone()['released_at']


def test_waiting_room_returns_safe_reason_instead_of_agent_details(diagnostic_transport):
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    with tx() as conn:
        insert(conn, 'console_preparations', dict(reservation_id=r['id'], console_id=r['console_id'],
            status='failed', last_message='PS5: tela não reconhecida; token=segredo https://interno.invalid'))
        conn.execute("update reservations set status='needs_resolution' where id=%s", (r['id'],))
        user = conn.execute('select * from users where id=%s', (r['user_id'],)).fetchone()
    room = login({**user, 'password': 'SenhaForte123'}).get(f"/reservations/{r['id']}/waiting-room")
    assert room.status_code == 200, room.text
    assert room.json()['preparation']['status'] == 'failed'
    assert 'tela inicial' in room.json()['preparation']['message']
    assert 'segredo' not in room.text and 'interno.invalid' not in room.text


def test_receipt_does_not_clear_a_later_claim_of_same_reservation(diagnostic_transport):
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    p, ref, old = open_preparation(w, r, adapter)
    with tx() as conn:
        conn.execute('update console_preparations set attempts=attempts+1 where id=%s', (p['id'],))
    # Entre snapshot e recibo, outro claim pode ter incrementado attempts.
    ref.settings['_preparation_cleanup'] = True
    ref.settings['_preparation_cleanup_snapshot'] = {'reservation_id': str(r['id']), 'attempts': 1}
    adapter.stop_preparation(ref, str(r['id']), standby=False)
    with tx() as conn:
        row = conn.execute('select attempts,attempt_until from console_preparations where id=%s', (p['id'],)).fetchone()
        assert row['attempts'] == 2 and row['attempt_until'] is not None


def test_async_preparation_survives_repeated_ensure_and_worker_until_ready(diagnostic_transport, monkeypatch):
    from types import SimpleNamespace
    from app import worker
    from app.services import launch_scripts
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    with tx() as conn:
        conn.execute('update reservations set ends_at=starts_at+interval \'3 minutes\', blocked_until=starts_at+interval \'3 minutes\' where id=%s', (r['id'],))
    monkeypatch.setattr(preparation, 'grace', lambda *a: timedelta(minutes=3))
    monkeypatch.setattr(launch_scripts, 'game_payload', lambda conn, cid, game: game)
    monkeypatch.setattr(worker, '_console_health', lambda *a: None)
    actions, generations = [], []
    ready = False

    def asynchronous_agent(url, **kw):
        action = url.split('/')[-1]
        actions.append(action)
        if action == 'prepare':
            generations.append(kw['json']['operational_lease']['generation'])
            return SimpleNamespace(status_code=200, json=lambda: dict(ok=ready, simulated=False,
                message='Jogo pronto.' if ready else 'Preparo em andamento.',
                data={'running': not ready}))
        return post(url, **kw)

    monkeypatch.setattr(endpoint_http, 'post', asynchronous_agent)
    for seconds in (0, 15, 30, 45, 60, 75):
        timeutil.set_now(r['starts_at']+timedelta(seconds=seconds))
        assert preparation.ensure_now(r['id']) == 'pending'
        assert worker.tick()['sessions_started'] == 0
        assert 'stop' not in actions, 'Preparo assíncrono foi descartado e recebeu stream/stop'
        with tx() as conn:
            p = conn.execute('select * from console_preparations where reservation_id=%s', (r['id'],)).fetchone()
            assert p['status'] == 'pending' and p['attempt_until'] is None
    ready = True
    assert preparation.ensure_now(r['id']) == 'ready'
    assert len(set(generations)) == 1
    assert 'stop' not in actions


def test_running_job_renews_with_null_attempt_until_but_stops_at_deadline(diagnostic_transport, monkeypatch):
    from app.core.errors import AppError
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    p, ref, old = open_preparation(w, r, adapter)
    with tx() as conn:
        conn.execute('update console_preparations set attempt_until=null where id=%s', (p['id'],))
    timeutil.set_now(r['starts_at']+timedelta(seconds=10))
    with pytest.raises(AppError):
        leases.renew_for_agent(old['agent_id'], leases._envelope(old),
            dict(reservation_id=str(r['id']), job_running=False))
    operation = dict(reservation_id=str(r['id']), job_running=True)
    renewed = leases.renew_for_agent(old['agent_id'], leases._envelope(old), operation)
    assert renewed['generation'] == old['generation']
    assert renewed['expires_at'] == r['ends_at'].timestamp()
    timeutil.set_now(r['ends_at'])
    with pytest.raises(AppError):
        leases.renew_for_agent(old['agent_id'], renewed, operation)


def test_pending_lease_waits_for_expiry_grace_before_cleanup(diagnostic_transport, monkeypatch):
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    p, ref, old = open_preparation(w, r, adapter)
    stops = []

    def observed(url, **kw):
        if url.endswith('/stream/stop'):
            stops.append(kw['json']['operational_lease']['generation'])
        return post(url, **kw)

    monkeypatch.setattr(endpoint_http, 'post', observed)
    with tx() as conn:
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '29 seconds'")
    assert leases.recover_preparations(r['console_id'])
    assert not stops
    with tx() as conn:
        assert conn.execute('select released_at from operational_leases').fetchone()['released_at'] is None
        conn.execute("update operational_leases set expires_at=clock_timestamp()-interval '31 seconds'")
    assert leases.recover_preparations(r['console_id'])
    assert stops == [old['generation']]


def test_running_job_renewal_is_capped_by_preparation_grace(diagnostic_transport):
    from app.core.errors import AppError
    w, adapter, post = diagnostic_transport
    r = reservation(w)
    with tx() as conn:
        conn.execute("update reservations set ends_at=starts_at+interval '10 minutes', blocked_until=starts_at+interval '10 minutes' where id=%s", (r['id'],))
    p, ref, old = open_preparation(w, r, adapter)
    with tx() as conn:
        conn.execute('update console_preparations set attempt_until=null where id=%s', (p['id'],))
    grant = leases._envelope(old)
    for seconds in (10, 40, 70):
        timeutil.set_now(r['starts_at']+timedelta(seconds=seconds))
        grant = leases.renew_for_agent(old['agent_id'], grant,
            dict(reservation_id=str(r['id']), job_running=True))
        assert grant['expires_at'] <= (r['starts_at']+timedelta(seconds=90)).timestamp()
    timeutil.set_now(r['starts_at']+timedelta(seconds=90))
    with pytest.raises(AppError):
        leases.renew_for_agent(old['agent_id'], grant, dict(reservation_id=str(r['id']), job_running=True))
