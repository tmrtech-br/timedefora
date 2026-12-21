"""PERFIL-F2A: PostgreSQL descartável da CI; nunca usa DATABASE_URL de produção."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4
import re

import psycopg
import pytest

from app.core import security, timeutil
from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.services import console_profiles as profiles, launch_scripts
from conftest import add_pix, enrollment_payload, TEST_DB, admin_api, login, make_user, reserve
from test_physical_console import sibling, book


@pytest.fixture
def owned(world):
    owner = make_user('profile_owner', roles=('owner',))
    with tx() as conn:
        conn.execute('''update consoles set owner_user_id=%s, network_tested_at=%s,
                        network_download_mbps=50, network_upload_mbps=15 where id=%s''',
                     (owner['id'], timeutil.now(), world['console']['id']))
        insert(conn, 'owner_console_rates', {'console_id': world['console']['id'], 'min_minutes': 10,
                         'max_minutes': 120, 'rate_unit': 'minute', 'rate_cents': 100})
        account = insert(conn, 'psn_accounts', {'agent_id': world['agent']['id'], 'owner_user_id': owner['id'],
                         'label': 'QA', 'account_id': 'KgAAAAAAAAA=', 'status': 'linked',
                         'sony_tested_at': timeutil.now()})
        add_pix(conn, owner['id'])
    return {**world, 'owner': owner, 'account': account}


def propose(w, version=0, name='Perfil QA', psn_online_id='QA_PSN'):
    with tx(w['owner']['id']) as conn:
        return profiles.propose(conn, w['console']['id'], str(w['owner']['id']), name, w['account']['id'], version, psn_online_id)


def review(w, profile, action='aprovar', *, name_unique_attested=False):
    with tx(w['owner']['id']) as conn:
        return profiles.review(conn, w['console']['id'], profile['id'], profile['version'], w['owner']['id'], action,
                               name_unique_attested=name_unique_attested)


def activate(w, *, expired=False):
    with tx() as conn:
        profiles.activate_deadline(conn, w['console']['id'])
        if expired:
            # Cenário de exigência já vencida, distinto da adequação inicial aberta.
            conn.execute("""update physical_console_devices
                            set profile_required_since='2000-01-01 00:00:00+00',
                                profile_deadline='2000-01-08 00:00:00+00'
                            where id=%s""", (w['console']['physical_device_id'],))


def owner_api(w):
    api = login(w['owner'])
    terms = api.get('/owner/terms').json()
    assert api.post('/owner/enrollment', json=enrollment_payload(terms)).status_code == 200
    return api


def test_ownership_and_roles(owned):
    api = owner_api(owned)
    path = f"/owner/consoles/{owned['console']['id']}/profile"
    other = make_user('other_owner', roles=('owner',))
    foreign = owner_api({**owned, 'owner': other})
    assert foreign.get(path).status_code == 404
    body = {'display_name': 'QA', 'psn_online_id': 'QA_PSN', 'psn_account_id': str(owned['account']['id']), 'expected_version': 0}
    assert foreign.post(path, json=body).status_code == 404
    assert api.post(path, json={**body, 'state': 'habilitado'}).status_code == 422
    proposal = api.post(path, json=body)
    assert proposal.status_code == 201, proposal.text
    profile = proposal.json()
    admin_path = path.replace('/owner/', '/admin/')
    payload = {'profile_id': profile['id'], 'version': profile['version'], 'action': 'aprovar'}
    assert api.post(admin_path + '/review', json=payload).status_code == 403
    operator, _ = admin_api('profile_operator', role='operator')
    assert operator.post(admin_path + '/review', json=payload).status_code == 403
    admin, _ = admin_api('profile_admin', role='admin')
    assert admin.post(admin_path + '/review', json=payload).status_code == 200
    assert api.delete(admin_path + '/adequacy').status_code == 403
    assert admin.delete(admin_path + '/adequacy').status_code == 200
    for action in ('verificado', 'habilitado'):
        assert admin.post(admin_path + '/review', json={**payload, 'action': action}).status_code == 422


def test_foreign_account_and_device_ownership(owned):
    other = sibling(owned)
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=null where id=%s', (other['console']['id'],))
    with pytest.raises(AppError, match='conferir'):
        propose(owned)
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owned['owner']['id'], other['console']['id']))
        conn.execute('update psn_accounts set owner_user_id=null where id=%s', (owned['account']['id'],))
    with pytest.raises(AppError) as error:
        propose(owned)
    assert error.value.status == 404


def test_unique_default_version_snapshot_and_no_secrets_in_audit(owned):
    first = propose(owned)
    approved = review(owned, first)
    assert approved['state'] == 'aprovado_para_teste' and approved['approved_at']
    second = propose(owned, 1, 'Outro perfil')
    with tx() as conn:
        rows = conn.execute('select * from console_profiles order by version').fetchall()
        assert len(rows) == 2
        assert rows[0]['state'] == 'retirado' and not rows[0]['is_current']
        assert rows[1]['is_current'] and rows[1]['version'] == 2
        assert security.decrypt(rows[1]['expected_account_enc']) == '42'
        logs = conn.execute("select old_data,new_data,details from audit_logs where action like 'profile.%'").fetchall()
        serialized = str(logs)
        assert rows[1]['expected_account_enc'] not in serialized
        assert rows[1]['expected_account_hash'] not in serialized
        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            conn.execute('''insert into console_profiles(physical_device_id,version,display_name,psn_online_id,expected_account_enc,
                            expected_account_hash,proposed_by,proposed_at) values(%s,3,'QA','QA_PSN','x','y',%s,now())''',
                         (rows[1]['physical_device_id'], owned['owner']['id']))
    with pytest.raises(AppError) as error:
        review(owned, first)
    assert error.value.code == 'stale_profile'
    assert second['state'] == 'proposto'


@pytest.mark.parametrize('isolation', [psycopg.IsolationLevel.READ_COMMITTED, psycopg.IsolationLevel.REPEATABLE_READ])
def test_concurrent_approval_is_single_use(owned, isolation):
    profile = propose(owned)
    barrier = Barrier(2)
    def approve(_):
        try:
            with psycopg.connect(TEST_DB, row_factory=psycopg.rows.dict_row) as conn:
                conn.isolation_level = isolation
                conn.execute('set local statement_timeout=5000')
                barrier.wait(timeout=5)
                profiles.review(conn, owned['console']['id'], profile['id'], 1, owned['owner']['id'], 'aprovar')
            return 'ok'
        except (AppError, psycopg.errors.SerializationFailure):
            return 'conflict'
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(approve, range(2))) == ['conflict', 'ok']


@pytest.mark.parametrize('change', ['account', 'delete', 'transport', 'profile'])
def test_change_invalidates_every_sibling_and_all_material(owned, change):
    other = sibling(owned)
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where id=%s', (owned['owner']['id'], other['console']['id']))
    activate(owned, expired=True)
    profile = propose(owned)
    review(owned, profile)
    with tx() as conn:
        for cid in (owned['console']['id'], other['console']['id']):
            conn.execute('''update console_connection_configs set validated_at=now(),video_validated_at=now(),
                            audio_validated_at=now(),control_validated_at=now(),heartbeat_validated_at=now() where console_id=%s''', (cid,))
            insert(conn, 'console_connection_tests', {'console_id': cid, 'test_type': 'controls', 'result': 'passed'})
            insert(conn, 'game_launch_scripts', {'console_id': cid, 'game_id': owned['game']['id'],
                    'title_id': 'CUSA00001', 'detection_approved_at': timeutil.now(), 'evidence_png': 'synthetic'})
        if change == 'account':
            conn.execute("update psn_accounts set account_id='43' where id=%s", (owned['account']['id'],))
        elif change == 'delete':
            conn.execute('delete from psn_accounts where id=%s', (owned['account']['id'],))
        elif change == 'transport':
            conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s',
                         (owned['account']['id'], owned['console']['id']))
    if change == 'profile':
        propose(owned, 1, 'Alterado')
    with tx() as conn:
        assert one(conn, 'select profile_version from physical_console_devices where id=%s',
                   (profile['physical_device_id'],))['profile_version'] == 2
        # Preserva os dados; sua versão antiga não é válida sob a exigência.
        assert one(conn, 'select 1 from console_connection_configs where validated_at is not null')
        assert not one(conn, 'select 1 from console_connection_tests where profile_invalidated_at is null')
        assert one(conn, "select count(*) n from game_launch_scripts where title_id='CUSA00001' and evidence_png='synthetic' and profile_version=1")['n'] == 2
        for cid in (owned['console']['id'], other['console']['id']):
            with pytest.raises(AppError):
                launch_scripts.game_payload(conn, cid, owned['game'])
            with pytest.raises(AppError):
                launch_scripts.for_console(conn, cid, owned['game']['id'])
    with pytest.raises(AppError):
        review(owned, profile)


def test_online_id_and_equivalent_account_do_not_revoke(owned):
    profile = propose(owned)
    review(owned, profile)
    with tx() as conn:
        conn.execute("update psn_accounts set online_id='Alias novo',account_id='42' where id=%s", (owned['account']['id'],))
        assert profiles.current(conn, owned['console']['id'])['version'] == 1
        assert profiles.current(conn, owned['console']['id'])['profile']['state'] == 'aprovado_para_teste'
        assert one(conn, "select public.profile_sony_account('KgAAAAAAAAA=') normalized")['normalized'] == '42'


def test_enabled_requires_physical_proof_even_in_database(owned):
    profile = propose(owned)
    review(owned, profile)
    with tx() as conn:
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("update console_profiles set state='habilitado' where id=%s", (profile['id'],))


def test_future_reservation_blocks_change_on_sibling(owned):
    other = sibling(owned)
    api = login(make_user('future_player'))
    assert book(api, other).status_code == 201
    activate(owned, expired=True)
    # Titularidade homogênea antes de testar A14.
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=%s where physical_device_id=%s',
                     (owned['owner']['id'], owned['console']['physical_device_id']))
    with pytest.raises(AppError) as error:
        propose(owned)
    assert error.value.code == 'profile_device_busy'


@pytest.mark.parametrize('action', ['suspender', 'retirar'])
def test_retire_or_suspend_never_resurrects(owned, action):
    activate(owned, expired=True)
    profile = propose(owned)
    review(owned, profile)
    review(owned, profile, action)
    with pytest.raises(AppError):
        review(owned, profile)
    with tx() as conn:
        assert profiles.current(conn, owned['console']['id'])['profile'] is None
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute('update consoles set is_published=true where id=%s', (owned['console']['id'],))


def test_seven_days_only_after_explicit_activation(world, freeze):
    api = login(make_user('deadline_player'))
    reservation = reserve(api, world, 30, 'scheduled', timeutil.now() + timedelta(hours=1))
    assert reservation.status_code == 201
    with tx() as conn:
        assert profiles.current(conn, world['console']['id'])['deadline'] is None
        start = timeutil.now()
        # Compromisso já existente ANTES da ativação; novas reservas não podem atravessar o prazo.
        conn.execute("update console_game_assignments set ends_at=ends_at+interval '8 days'")
        conn.execute("""update reservations set starts_at=starts_at+interval '8 days',ends_at=ends_at+interval '8 days',
                      blocked_until=blocked_until+interval '8 days' where id=%s""", (reservation.json()['id'],))
        state = profiles.activate_deadline(conn, world['console']['id'])
        assert state['deadline'] == start + timedelta(days=7)
        assert profiles.expire_deadlines(conn, start + timedelta(days=7, microseconds=-1), strict=True) == {'expired': 0, 'failed': 0}
        assert one(conn, 'select is_published from consoles')['is_published']
    freeze(start + timedelta(days=7))
    with tx() as conn:
        assert profiles.activate_deadline(conn, world['console']['id'])['deadline'] == state['deadline']
        assert profiles.expire_deadlines(conn, timeutil.now(), strict=True) == {'expired': 1, 'failed': 0}
        assert profiles.expire_deadlines(conn, timeutil.now(), strict=True) == {'expired': 0, 'failed': 0}
        assert not one(conn, 'select is_published from consoles')['is_published']
        assert one(conn, 'select status from reservations')['status'] == 'expired'


def test_off_keeps_publication_and_local_fallback_payload(world):
    with tx() as conn:
        before = launch_scripts.game_payload(conn, world['console']['id'], world['game'])
        assert 'launch' not in before and 'title_id' not in before
        assert profiles.expire_deadlines(conn, timeutil.now() + timedelta(days=365), strict=True) == {'expired': 0, 'failed': 0}
        assert one(conn, 'select is_published from consoles')['is_published']
        assert launch_scripts.game_payload(conn, world['console']['id'], world['game']) == before


def test_stale_material_request_rejected(owned):
    activate(owned, expired=True)
    profile = propose(owned)
    review(owned, profile)
    propose(owned, 1)
    with tx() as conn, pytest.raises(AppError):
        profiles.lock_material_version(conn, owned['console']['id'], 1)


@pytest.mark.parametrize('busy', ['session', 'cleanup', 'preparation'])
def test_runtime_and_cleanup_block_profile_changes(owned, freeze, busy):
    from test_console_reconnect import active
    _, rid, sid = active(owned, freeze)
    activate(owned, expired=True)
    with tx() as conn:
        # Isola a trava de runtime da trava de reserva, ambas necessárias.
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
        if busy != 'session':
            conn.execute("update game_sessions set status='ended',agent_cleanup_pending=%s where id=%s", (busy == 'cleanup', sid))
        if busy == 'preparation':
            conn.execute("update console_preparations set status='pending',attempt_until=%s where reservation_id=%s",
                         (timeutil.now() + timedelta(minutes=1), rid))
    with pytest.raises(AppError) as error:
        propose(owned)
    assert error.value.code == 'profile_device_busy'


def test_rls_and_no_browser_grants():
    with tx() as conn:
        row = one(conn, """select c.relrowsecurity,(select count(*) from pg_policy where polrelid=c.oid) policies
                           from pg_class c where c.oid='public.console_profiles'::regclass""")
        assert row['relrowsecurity'] and row['policies'] == 0
        for role in ('anon', 'authenticated'):
            if one(conn, 'select 1 from pg_roles where rolname=%s', (role,)):
                assert not one(conn, "select has_table_privilege(%s,'public.console_profiles','select') allowed", (role,))['allowed']


def test_replacement_wins_over_late_review(owned):
    profile = propose(owned)
    barrier = Barrier(2)
    def attempt(replace):
        with psycopg.connect(TEST_DB, row_factory=psycopg.rows.dict_row) as conn:
            conn.execute('set local statement_timeout=5000')
            barrier.wait(timeout=5)
            try:
                if replace:
                    profiles.propose(conn, owned['console']['id'], str(owned['owner']['id']), 'Novo QA', owned['account']['id'], 1, 'QA_PSN')
                else:
                    profiles.review(conn, owned['console']['id'], profile['id'], 1, owned['owner']['id'], 'aprovar')
                return 'ok'
            except AppError as error:
                assert not replace and error.code == 'stale_profile'
                conn.rollback()
                return 'stale'
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, [True, False]))
        assert results[0] == 'ok'
    with tx() as conn:
        state = profiles.current(conn, owned['console']['id'])
        assert state['version'] == 2 and state['profile']['state'] == 'proposto'


@pytest.mark.parametrize('upgrade', [False, True])
def test_install_and_upgrade_070_are_additive(world, upgrade):
    # DDL transacional em schema descartável; não altera public nem as migrations existentes.
    schema = 'profile_test_' + uuid4().hex
    migrations = Path(__file__).parents[1] / 'migrations'
    with psycopg.connect(TEST_DB) as conn:
        try:
            conn.execute(f'create schema {schema}')
            conn.execute(f'set local search_path={schema},extensions')
            for path in sorted(migrations.glob('[0-9][0-9][0-9]_*.sql')):
                if path.name.startswith('070'):
                    if upgrade:
                        conn.execute(f'''insert into {schema}.platforms(code,name,manufacturer,family) values('PS4','QA','Sony','playstation');
                            insert into {schema}.consoles(code,name,platform_id)
                            select 'LEGACY','QA',id from {schema}.platforms where code='PS4';
                            insert into {schema}.console_connection_configs(console_id,method,validated_at,
                                video_validated_at,audio_validated_at,control_validated_at,heartbeat_validated_at)
                            select id,'simulated',now(),now(),now(),now(),now() from {schema}.consoles;
                            update {schema}.consoles set is_published=true''')
                    conn.execute(migration_in_schema(path.read_text(encoding='utf-8'), schema))
                    break
                # 007 altera grants globais; executá-la em schema temporário sem efeitos fora dele.
                conn.execute(migration_in_schema(path.read_text(encoding='utf-8'), schema))
            assert conn.execute(f'select count(*) from {schema}.console_profiles').fetchone()[0] == 0
            if upgrade:
                assert conn.execute(f'select is_published from {schema}.consoles').fetchone()[0]
                assert conn.execute(f'select profile_version from {schema}.physical_console_devices').fetchone()[0] == 0
        finally:
            conn.rollback()


def migration_in_schema(sql, schema):
    # Não substituir a role PUBLIC nem substrings como 'publication'.
    sql = re.sub(r'\bpublic\.', schema + '.', sql)
    sql = sql.replace("'public'", "'" + schema + "'")
    return re.sub(r'(?i)(\b(?:schema|search_path\s*=)\s*)public\b', lambda m: m[1] + schema, sql)


@pytest.mark.parametrize('field', ['display_name', 'psn_online_id'])
@pytest.mark.parametrize('value', [None, '', '   ', 'X' * 81])
def test_api_requires_both_names(owned, field, value):
    api = owner_api(owned)
    body = {'display_name': 'Barra QA', 'psn_online_id': 'QA_PSN',
            'psn_account_id': str(owned['account']['id']), 'expected_version': 0}
    path = f"/owner/consoles/{owned['console']['id']}/profile"
    missing = dict(body)
    del missing[field]
    assert api.post(path, json=missing).status_code == 422
    response = api.post(path, json={**body, field: value})
    assert response.status_code == 422, response.text
    if value is not None:
        assert response.json()['code'] == ('invalid_profile_name' if field == 'display_name' else 'invalid_psn_online_id')
    with tx() as conn:
        assert profiles.current(conn, owned['console']['id'])['version'] == 0


def test_two_name_snapshot_and_warning_survive_review_and_account_rename(owned):
    profile = propose(owned, name='Barra QA', psn_online_id='QA_PSN')
    assert profile['display_name'] == 'Barra QA' and profile['psn_online_id'] == 'QA_PSN'
    assert profile['warning_code'] == 'psn_online_id_mismatch'
    assert 'Barra QA' not in profile['warning'] and 'QA_PSN' not in profile['warning']
    review(owned, profile)
    with tx() as conn:
        conn.execute("update psn_accounts set online_id='Novo PSN' where id=%s", (owned['account']['id'],))
    api = owner_api(owned)
    admin, _ = admin_api('names_admin', role='admin')
    for client, role in ((api, 'owner'), (admin, 'admin')):
        response = client.get(f"/{role}/consoles/{owned['console']['id']}/profile")
        assert response.status_code == 200, response.text
        current = response.json()['profile']
        assert current['psn_online_id'] == 'QA_PSN' and current['display_name'] == 'Barra QA'
        assert current['state'] == 'aprovado_para_teste'
        assert current['warning_code'] == 'psn_online_id_mismatch'


@pytest.mark.parametrize('field', ['display_name', 'psn_online_id'])
@pytest.mark.parametrize('value', [None, '', '   ', 'X' * 81])
def test_database_requires_both_names(owned, field, value):
    profile = propose(owned)
    with tx() as conn:
        with pytest.raises((psycopg.errors.CheckViolation, psycopg.errors.NotNullViolation)), conn.transaction():
            conn.execute(f'update console_profiles set {field}=%s where id=%s', (value, profile['id']))
