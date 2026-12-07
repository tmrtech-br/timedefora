"""MEL-0074 P2: PostgreSQL descartável do conftest/CI, sem Sony/cofre/agente."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

from psycopg.errors import CheckViolation
import pytest

from app.core.db import insert, one, tx
from app.core.deps import load_principal
from app.core.errors import AppError
from app.services import ps_app_link as authorization, psapp_link as service, ps5_selection
from conftest import admin_api
from test_console_reconnect import active


@pytest.fixture
def link_world(world):
    api, user = admin_api('psapp_data_admin')
    p = load_principal(api.c.cookies.get('lp_session'))
    assert p and p.mfa_enabled and p.mfa_verified
    with tx() as conn:
        account = insert(conn, 'psn_accounts', {
            'agent_id': world['agent']['id'], 'label': 'Synthetic P2',
            'status': 'linked', 'account_id': '12345', 'online_id': 'Player_1'})
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s',
                     (account['id'], world['console']['id']))
    return {**world, 'p': p, 'user': user, 'account': account}


def issue(w):
    return authorization.start(w['p'], w['account']['id'], authorization.StartIn(
        password=w['user']['password'], action='link', version=authorization.VERSION))['authorization']


def accept(conn, w, token):
    doc = service.notice()
    return service.register_acceptance(conn, w['p'], w['account']['id'], token,
                                       notice_version=doc['version'], notice_hash=doc['hash'], accepted=True)


def activate(w):
    token = issue(w)
    with tx(w['p'].user_id) as conn:
        evidence = accept(conn, w, token)
        row = service.mark_state(conn, w['account']['id'], 'active', expected_revision=1,
                                 acceptance_id=evidence['id'], confirmed_account_id='12345',
                                 confirmed_online_id='Player_1', vault_ref=uuid4())
    return evidence, row


def backfill(conn):
    migration = Path(__file__).resolve().parents[1] / 'migrations/084_psapp_link_data.sql'
    # Somente no banco descartável da CI; nunca chamado contra produção.
    sql = migration.read_text(encoding='utf-8').split('-- Backfill')[1].split('-- Sem policies')[0]
    conn.execute(sql[sql.index('insert into'):])


def test_acceptance_hash_evidence_idempotence_and_no_secrets(link_world, caplog):
    w = link_world
    token = issue(w)
    with tx(w['p'].user_id) as conn:
        first = accept(conn, w, token)
        assert accept(conn, w, token) == first
        row = one(conn, 'select * from psapp_acceptances where id=%s', (first['id'],))
        doc = one(conn, 'select * from psapp_notices where version=%s', (service.NOTICE_VERSION,))
        assert doc['body'] == service.notice()['text']
        assert doc['text_hash'] == row['notice_hash'] == service.notice()['hash']
        assert row['actor_user_id'] == w['user']['id']
        assert str(row['auth_session_id']) == w['p'].session_id
        assert row['password_verified_at'] <= row['accepted_at']
        assert row['mfa_verified_at'] <= row['accepted_at']
        assert one(conn, 'select count(*) n from psapp_acceptances where authorization_id=%s',
                   (row['authorization_id'],))['n'] == 1
    assert token not in repr(row) + repr(first) + caplog.text
    assert w['user']['password'] not in repr(row) + repr(first) + caplog.text
    assert not {'password', 'password_hash', 'binding_hmac', 'npsso', 'access_token', 'refresh_token'} & row.keys()


@pytest.mark.parametrize('operation', [
    'update psapp_acceptances set notice_hash=notice_hash where id=%s',
    'delete from psapp_acceptances where id=%s',
    'update psapp_notices set body=body where version=%s',
    'delete from psapp_notices where version=%s',
    'truncate psapp_acceptances cascade',
    'truncate psapp_notices cascade',
])
def test_acceptance_and_notice_immutable_in_database(link_world, operation):
    evidence, _ = activate(link_world)
    params = None if operation.startswith('truncate') else (
        (service.NOTICE_VERSION,) if 'psapp_notices' in operation else (evidence['id'],))
    with tx() as conn:
        with pytest.raises(CheckViolation), conn.transaction():
            conn.execute(operation, params)


def test_acceptance_rolls_back_together_with_action(link_world):
    token = issue(link_world)
    with pytest.raises(RuntimeError):
        with tx() as conn:
            evidence = accept(conn, link_world, token)
            raise RuntimeError('synthetic action failed')
    with tx() as conn:
        assert not one(conn, 'select 1 from psapp_acceptances where id=%s', (evidence['id'],))
        assert accept(conn, link_world, token)


@pytest.mark.parametrize('version,digest', [('old', None), (None, '0' * 64)])
def test_outdated_notice_does_not_consume_authorization(link_world, version, digest):
    token = issue(link_world)
    doc = service.notice()
    with tx() as conn:
        with pytest.raises(AppError) as error:
            service.register_acceptance(conn, link_world['p'], link_world['account']['id'], token,
                                        notice_version=version or doc['version'],
                                        notice_hash=digest or doc['hash'], accepted=True)
        assert error.value.code == 'psapp_notice_outdated'
        assert accept(conn, link_world, token)


def test_legacy_backfill_is_incomplete_without_interrupting_session(link_world, freeze):
    w = link_world
    _, _, sid = active(w, freeze)
    with tx() as conn:
        before = one(conn, 'select status from game_sessions where id=%s', (sid,))
        backfill(conn)
        backfill(conn)
        row = service.state(conn, w['account']['id'])
        assert row['state'] == 'incomplete' and row['revision'] == 1
        assert one(conn, 'select status from game_sessions where id=%s', (sid,)) == before
        assert one(conn, 'select status,account_id from psn_accounts where id=%s',
                   (w['account']['id'],)) == {'status': 'linked', 'account_id': '12345'}


def test_ps4_legacy_account_is_not_backfilled(link_world):
    w = link_world
    with tx() as conn:
        account = insert(conn, 'psn_accounts', {
            'agent_id': w['agent']['id'], 'label': 'Synthetic PS4',
            'status': 'linked', 'account_id': '98765'})
        platform = one(conn, "select id from platforms where code='PS4'")
        console = insert(conn, 'consoles', {'code': 'PS4-P2', 'name': 'Synthetic PS4',
            'platform_id': platform['id'], 'agent_id': w['agent']['id']})
        insert(conn, 'console_connection_configs', {'console_id': console['id'],
            'method': 'simulated', 'agent_id': w['agent']['id'], 'psn_account_id': account['id']})
        backfill(conn)
        assert not one(conn, 'select 1 from psapp_links where psn_account_id=%s', (account['id'],))


def test_concurrent_revocation_is_idempotent_and_marks_cleanup(link_world):
    w = link_world
    _, initial = activate(w)
    pending_token = issue(w)
    def revoke(_):
        with tx() as conn:
            return service.mark_state(conn, w['account']['id'], 'revoked', expected_revision=initial['revision'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(revoke, range(2)))
    assert results[0] == results[1]
    assert results[0]['revision'] == initial['revision'] + 1
    assert results[0]['state'] == 'revoked' and results[0]['cleanup_pending']
    with tx() as conn:
        private = one(conn, 'select vault_ref,cleanup_vault_ref from psapp_links where psn_account_id=%s', (w['account']['id'],))
        assert private['vault_ref'] is None
        assert private['cleanup_vault_ref'] is not None
        assert one(conn, 'select 1 from psapp_acceptances where psn_account_id=%s', (w['account']['id'],))
        assert one(conn, 'select consumed_at from ps_app_link_authorizations where token_hash=%s',
                   (authorization.security.sha256(pending_token),))['consumed_at'] is not None


def test_live_session_blocks_revocation(link_world, freeze):
    w = link_world
    _, initial = activate(w)
    _, _, sid = active(w, freeze)
    with tx() as conn:
        with pytest.raises(AppError) as error:
            service.mark_state(conn, w['account']['id'], 'revoked', expected_revision=initial['revision'])
        assert error.value.code == 'app_link_busy'
        assert service.state(conn, w['account']['id'])['state'] == 'active'
        assert one(conn, 'select status from game_sessions where id=%s', (sid,))['status'] == 'active'


def test_inventory_snapshot_separates_empty_failure_and_stale_revision(link_world):
    w = link_world
    _, initial = activate(w)
    with tx() as conn:
        # DUID no formato usado nos testes PS5; o cipher deve ter >=100 caracteres (075).
        selection = ps5_selection.persist_resolved_selection('ab' * 32,
            w['console']['id'], w['account']['id'], destination='configuration', conn=conn)
        def snapshot(result, codes, revision=initial['revision'], selection_revision=None):
            return insert(conn, 'psapp_inventory_snapshots', {
                'psn_account_id': w['account']['id'], 'console_id': w['console']['id'],
                'selection_id': selection['selection_id'],
                'selection_revision': selection['revision'] if selection_revision is None else selection_revision,
                'link_revision': revision, 'result': result, 'codes': codes})
        assert snapshot('success', [])['codes'] == []
        assert snapshot('success', ['PPSA12345'])['codes'] == ['PPSA12345']
        assert snapshot('unavailable', [])['result'] == 'unavailable'
        with pytest.raises(CheckViolation), conn.transaction():
            snapshot('success', [], selection_revision=selection['revision'] + 1)
        for result, codes, rev in [('invalid', ['PPSA12345'], initial['revision']),
                                   ('success', ['secret-token'], initial['revision']),
                                   ('success', [], initial['revision'] + 1)]:
            with pytest.raises(CheckViolation), conn.transaction():
                snapshot(result, codes, rev)
        service.mark_state(conn, w['account']['id'], 'revoked', expected_revision=initial['revision'])
        with pytest.raises(CheckViolation), conn.transaction():
            snapshot('success', [])
