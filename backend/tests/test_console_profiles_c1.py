"""Regressões C1; PostgreSQL descartável da CI, OAuth/agente sempre dublados."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.core import timeutil
from app.core.db import insert, one, tx
from app.core.errors import AppError, conflict
from app.routers import psn_accounts
from app.services import console_profiles as profiles, launch_scripts, payments, preparation, recovery
from app.services.settings_store import get_settings
from conftest import login, make_user, pay
from test_console_profiles import owned, propose, review, activate
from test_physical_console import sibling, book


def material(w):
    with tx() as conn:
        conn.execute('''insert into game_launch_scripts(console_id,game_id,steps,title_id,evidence_png,detection_approved_at)
                        values(%s,%s,'["cross"]','CUSA00001','synthetic',%s)''',
                     (w['console']['id'], w['game']['id'], timeutil.now()))
        insert(conn, 'console_connection_tests', {'console_id': w['console']['id'], 'test_type': 'connection', 'result': 'passed'})
        insert(conn, 'remote_play_pairings', {'console_id': w['console']['id'], 'status': 'paired'})


def operational(conn):
    return {table: conn.execute(f'select to_jsonb(t) data from {table} t order by id').fetchall()
            for table in ('consoles', 'console_connection_configs', 'console_connection_tests',
                          'game_launch_scripts', 'remote_play_pairings')}


@pytest.mark.parametrize('action', ['propor', 'aprovar', 'suspender', 'retirar', 'conta', 'excluir', 'transporte'])
def test_disabled_after_every_action_keeps_offer_validation_evidence_and_play(owned, freeze, action):
    material(owned)
    with tx() as conn:
        before = operational(conn)
        payload = launch_scripts.game_payload(conn, owned['console']['id'], owned['game'])
    profile = propose(owned)
    if action in ('aprovar', 'suspender', 'retirar'):
        review(owned, profile)
    if action in ('suspender', 'retirar'):
        review(owned, profile, action)
    with tx() as conn:
        if action == 'conta':
            conn.execute("update psn_accounts set account_id='43' where id=%s", (owned['account']['id'],))
        elif action == 'excluir':
            conn.execute('delete from psn_accounts where id=%s', (owned['account']['id'],))
        elif action == 'transporte':
            conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s',
                         (owned['account']['id'], owned['console']['id']))
            # A referência de transporte muda; nenhuma validação é revogada pela F2 desligada.
            before['console_connection_configs'][0]['data']['psn_account_id'] = str(owned['account']['id'])
            before['console_connection_configs'][0]['data']['updated_at'] = one(conn, 'select to_jsonb(cfg) data from console_connection_configs cfg')['data']['updated_at']
        assert operational(conn) == before
        assert launch_scripts.game_payload(conn, owned['console']['id'], owned['game']) == payload
        assert launch_scripts.for_console(conn, owned['console']['id'], owned['game']['id'])['steps'] == ['cross']
        profiles.lock_material_version(conn, owned['console']['id'], None)
        conn.execute('update consoles set is_published=false where id=%s', (owned['console']['id'],))
        conn.execute('update consoles set is_published=true where id=%s', (owned['console']['id'],))
    api = login(make_user('off_player'))
    response = book(api, owned)
    assert response.status_code == 201, response.text
    rid = response.json()['id']
    assert pay(api, rid).status_code == 200
    freeze(timeutil.now().replace(hour=8))
    assert preparation.ensure_now(rid) == 'ready'
    joined = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text


def test_disable_requirement_before_proof_restores_legacy_offer(owned, freeze):
    material(owned)
    activate(owned)
    with tx() as conn:
        assert one(conn, "select link from notifications where event_code='profile_adequacy'")['link'] == '/proprietario'
    profile = propose(owned)
    freeze(timeutil.now() + timedelta(days=7))
    with tx() as conn:
        conn.execute("update console_game_assignments set ends_at=ends_at+interval '8 days'")
        assert profiles.expire_deadlines(conn, timeutil.now(), strict=True) == {'expired': 1, 'failed': 0}
        assert not one(conn, 'select is_published from consoles')['is_published']
        assert one(conn, 'select title_id,evidence_png from game_launch_scripts')['evidence_png'] == 'synthetic'
        result = profiles.deactivate_requirement(conn, owned['console']['id'])
        assert not result['requirement_enabled']
        assert one(conn, 'select is_published from consoles')['is_published']
        assert launch_scripts.game_payload(conn, owned['console']['id'], owned['game'])['title_id'] == 'CUSA00001'
        assert profiles.current(conn, owned['console']['id'])['profile']['id'] == profile['id']
    with tx() as conn:
        lead = int(get_settings(conn)['scheduled_lead_minutes'])
    start = (timeutil.now() + timedelta(minutes=lead + 1)).replace(second=0, microsecond=0)
    response = book(login(make_user('rollback_player')), owned, start=start)
    assert response.status_code == 201, response.text


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('outcome', ['same', 'different', 'failed', 'expired'])
def test_relogin_only_changes_profile_when_identity_really_changes(owned, monkeypatch, enabled, outcome):
    profile = propose(owned)
    review(owned, profile)
    reservation = book(login(make_user('renew_player')), owned)
    assert reservation.status_code == 201, reservation.text
    if enabled:
        activate(owned, expired=True)
    with tx() as conn:
        started = datetime.now(timezone.utc) - timedelta(minutes=20 if outcome == 'expired' else 0)
        conn.execute("update psn_accounts set status='expired',login_started_at=%s where id=%s", (started, owned['account']['id']))
        before = profiles.current(conn, owned['console']['id'])
        before_operational = operational(conn)
        before_payload = launch_scripts.game_payload(conn, owned['console']['id'], owned['game']) if not enabled else None
    def sony(_):
        assert outcome != 'expired'
        if outcome == 'failed':
            raise conflict('sony_unavailable', 'Falha sintética')
        return {'refresh_token': 'synthetic'}, {'account_id': '43' if outcome == 'different' else '42'}
    monkeypatch.setattr(psn_accounts.psn_oauth, 'login', sony)
    if outcome in ('failed', 'expired'):
        with pytest.raises(AppError):
            psn_accounts.finish_account_login(owned['account']['id'], psn_accounts.FinishLogin(redirect_url='https://synthetic.invalid/callback'), str(owned['owner']['id']))
    else:
        psn_accounts.finish_account_login(owned['account']['id'], psn_accounts.FinishLogin(redirect_url='https://synthetic.invalid/callback'), str(owned['owner']['id']))
    with tx() as conn:
        after = profiles.current(conn, owned['console']['id'])
        if outcome == 'different':
            assert after['version'] == before['version'] + 1 and after['profile'] is None
            assert one(conn, 'select is_published from consoles')['is_published'] is (not enabled)
        else:
            assert after == before
            assert one(conn, 'select is_published from consoles')['is_published']
        if not enabled:
            assert operational(conn) == before_operational
            assert launch_scripts.game_payload(conn, owned['console']['id'], owned['game']) == before_payload


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('outcome', ['same', 'different', 'failed'])
def test_import_only_revokes_after_successful_identity_change(owned, monkeypatch, enabled, outcome):
    profile = propose(owned)
    review(owned, profile)
    response = book(login(make_user('import_player')), owned)
    assert response.status_code == 201, response.text
    if enabled:
        activate(owned, expired=True)
    with tx() as conn:
        before_operational = operational(conn)
    monkeypatch.setattr(psn_accounts.settings, 'psn_chiaki_import_enabled', True)
    monkeypatch.setattr(psn_accounts, '_agent_target', lambda *a: ('http://synthetic.invalid', 'synthetic'))
    def agent(*args):
        if outcome == 'failed':
            raise conflict('agent_failure', 'Falha sintética')
        return {'ok': True, 'account': {'account_id': '43' if outcome == 'different' else '42'}}
    monkeypatch.setattr(psn_accounts, '_send_agent', agent)
    if outcome == 'failed':
        with pytest.raises(AppError):
            psn_accounts.import_chiaki(owned['account']['id'], SimpleNamespace(user_id=str(owned['owner']['id'])))
    else:
        psn_accounts.import_chiaki(owned['account']['id'], SimpleNamespace(user_id=str(owned['owner']['id'])))
    with tx() as conn:
        after = profiles.current(conn, owned['console']['id'])
        assert after['version'] == (2 if outcome == 'different' else 1)
        assert (after['profile'] is None) is (outcome == 'different')
        assert one(conn, 'select is_published from consoles')['is_published'] is (not (enabled and outcome == 'different'))
        if not enabled:
            assert operational(conn) == before_operational


@pytest.mark.parametrize('paid', [False, True])
def test_deadline_has_own_truthful_notice_and_never_requests_refund(world, freeze, paid):
    api = login(make_user('deadline_c1'))
    response = book(api, world)
    assert response.status_code == 201, response.text
    rid = response.json()['id']
    if paid:
        assert pay(api, rid).status_code == 200
    else:
        assert api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).status_code == 200
    with tx() as conn:
        # A reserva além do futuro prazo existe antes da adequação, não é contratada durante ela.
        conn.execute("update console_game_assignments set ends_at=ends_at+interval '8 days'")
        conn.execute("update reservations set starts_at=starts_at+interval '8 days',ends_at=ends_at+interval '8 days',blocked_until=blocked_until+interval '8 days' where id=%s", (rid,))
        profiles.activate_deadline(conn, world['console']['id'])
    freeze(timeutil.now() + timedelta(days=7))
    with tx() as conn:
        assert profiles.expire_deadlines(conn, timeutil.now(), strict=True) == {'expired': 1, 'failed': 0}
        row = one(conn, 'select * from reservations where id=%s', (rid,))
        assert row['status'] == ('needs_resolution' if paid else 'expired')
        if not paid:
            assert recovery.eligibility(conn, row) is None  # não concede crédito sem pagamento
            hold = one(conn, 'select released_at,release_reason from reservation_holds where reservation_id=%s', (rid,))
            assert hold['released_at'] and hold['release_reason'] == 'expired'
        notice = one(conn, "select title,body from notifications where event_code='profile_adequacy_expired'")
        assert notice and 'analisará' in notice['body']
        assert 'Pagamento recebido' not in notice['title'] and 'Recebemos o pagamento' not in notice['body']
        assert 'Iniciamos o reembolso' not in notice['body']
        assert not one(conn, 'select 1 from refunds')
        if not paid:
            payment = one(conn, 'select id from payments where reservation_id=%s', (rid,))
            payments.apply_status(conn, payment['id'], 'approved', 'webhook')  # origem válida; provedor segue simulado
            assert not one(conn, 'select 1 from refunds')  # nem o callback tardio cria estorno
            assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'needs_resolution'
    payments.dispatch_refunds()
    with tx() as conn:
        assert not one(conn, 'select 1 from refunds')


def test_one_bad_deadline_rolls_back_only_its_device(world, monkeypatch):
    other = sibling(world, same=False)
    for w in (world, other):
        activate(w)
    real_expire = profiles._expire_device
    calls = []
    def expire(conn, device_id, moment):
        calls.append(device_id)
        if device_id == world['console']['physical_device_id']:
            conn.execute('select 1/0')
        return real_expire(conn, device_id, moment)
    monkeypatch.setattr(profiles, '_expire_device', expire)
    with tx() as conn:
        assert profiles.expire_deadlines(conn, timeutil.now() + timedelta(days=7)) == {'expired': 1, 'failed': 1}
        error = one(conn, "select details from audit_logs where action='profile.deadline_failed'")
        assert error['details']['sqlstate'] == '22012'
        assert error['details']['error_type'] == 'DivisionByZero'
        assert len(calls) == 2
        assert one(conn, 'select is_published from consoles where id=%s', (world['console']['id'],))['is_published']
        assert not one(conn, 'select is_published from consoles where id=%s', (other['console']['id'],))['is_published']


def test_bad_profile_preparation_does_not_prevent_other_console(owned, freeze, monkeypatch):
    other = sibling(owned, same=False)
    bad_api, good_api = login(make_user('bad_profile')), login(make_user('good_profile'))
    bad, good = book(bad_api, owned), book(good_api, other)
    assert bad.status_code == 201, bad.text
    assert good.status_code == 201, good.text
    assert pay(bad_api, bad.json()['id']).status_code == 200
    assert pay(good_api, good.json()['id']).status_code == 200
    propose(owned)  # cadastro desligado não interfere com a reserva já feita
    activate(owned, expired=True)
    adapter = preparation.get_adapter('simulated')
    original_prepare = adapter.prepare_console
    sent = []
    def prepare(ref, game):
        sent.append(ref.console_id)
        return original_prepare(ref, game)
    monkeypatch.setattr(adapter, 'prepare_console', prepare)
    freeze(timeutil.now().replace(hour=8))
    assert preparation.ensure_now(bad.json()['id']) == 'pending'
    assert preparation.ensure_now(good.json()['id']) == 'ready'
    assert sent == [str(other['console']['id'])]
    with tx() as conn:
        row = one(conn, 'select last_message,attempt_until from console_preparations where reservation_id=%s', (bad.json()['id'],))
        assert 'aprovação' in row['last_message'] and row['attempt_until'] is None


def test_actor_uuid_is_text_in_postgresql(owned):
    with tx(UUID(str(owned['owner']['id']))) as conn:
        assert one(conn, "select current_setting('app.actor_id') actor")['actor'] == str(owned['owner']['id'])
