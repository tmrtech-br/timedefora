"""Etapa 3: banco descartável de conftest/CI; nenhuma consulta Sony/agente."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest

from app import migrate
from app.core import security
from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.services import ps5_discovery as discovery, ps5_selection as service
from conftest import TEST_DB, make_user

MIGRATION = Path(__file__).resolve().parents[1] / 'migrations/075_ps5_private_selection.sql'
DUID = 'ab' * 32


@pytest.fixture
def selected_world(world):
    owner = make_user('ps5owner')
    with tx() as conn:
        account = insert(conn, 'psn_accounts', {
            'label': 'Synthetic PS5', 'agent_id': world['agent']['id'],
            'owner_user_id': owner['id'], 'status': 'linked', 'account_id': 'synthetic-sony'})
        conn.execute('update consoles set owner_user_id=%s, owner_requested_psn_account_id=%s where id=%s',
                     (owner['id'], account['id'], world['console']['id']))
        conn.execute('update console_connection_configs set psn_account_id=%s where console_id=%s',
                     (account['id'], world['console']['id']))
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled','true')")
    return {**world, 'owner': owner, 'account': account}


@pytest.fixture
def platform_world(selected_world):
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=null where id=%s', (selected_world['console']['id'],))
        conn.execute('update psn_accounts set owner_user_id=null where id=%s', (selected_world['account']['id'],))
    return {**selected_world, 'owner': {'id': None}}


def token(conn, w, duid=DUID, *, expires=None, display_name=None):
    c, a = discovery._context(conn, w['console']['id'], w['account']['id'], w['owner']['id'])
    return security.encrypt(json.dumps({'display_name': display_name, 'purpose': 'ps5-discovery-v1', 'binding': discovery._binding(c, a),
                                       'expires': expires or int(time.time()) + 300, 'duid': duid}))


def persist(w, destination='configuration', **kwargs):
    with tx() as conn:
        return service.persist_selection(token(conn, w, **kwargs), w['console']['id'], w['account']['id'],
                                         owner_user_id=w['owner']['id'], destination=destination, conn=conn)


@pytest.mark.parametrize('name', ['Sala', None])
def test_saved_display_name_roundtrip_without_private_fields(selected_world, name):
    w = selected_world
    result = persist(w, display_name=name)
    with tx() as conn:
        row = one(conn, 'select display_name from ps5_console_selections where id=%s', (result['selection_id'],))
        assert row['display_name'] == name
        summary = service.selection_summary(conn, w['console']['id'], result['selection_id'], w['account']['id'])
    assert summary == {'ps5_selection_id': result['selection_id'], 'ps5_display_name': name}
    assert DUID not in str(summary)
    assert set(summary) == {'ps5_selection_id', 'ps5_display_name'}


def sibling(w, *, same_physical=True, owner=None):
    with tx() as conn:
        data = {'code': 'PS5-' + uuid4().hex[:10].upper(), 'name': 'Synthetic alias',
                'platform_id': w['platform']['id'], 'owner_user_id': (owner or w['owner'])['id']}
        if same_physical:
            data['physical_device_id'] = w['console']['physical_device_id']
        c = insert(conn, 'consoles', data)
        insert(conn, 'console_connection_configs', {'console_id': c['id'], 'agent_id': w['agent']['id']})
    return {**w, 'console': c, 'owner': owner or w['owner']}


def test_upgrade_074_and_idempotence_in_disposable_database(monkeypatch):
    """074 com dados existentes -> 075 duas vezes; nunca usa DATABASE_URL da aplicação."""
    name = 'ps5_upgrade_' + uuid4().hex
    base = psycopg.conninfo.conninfo_to_dict(TEST_DB)
    assert base.get('host') in ('localhost', '127.0.0.1', '/tmp', None)
    with psycopg.connect(TEST_DB, autocommit=True) as admin:
        admin.execute(sql.SQL('create database {}').format(sql.Identifier(name)))
        try:
            dsn = psycopg.conninfo.make_conninfo(TEST_DB, dbname=name)
            files = migrate._files()
            with monkeypatch.context() as patch:
                patch.setattr(migrate, '_files', lambda: [p for p in files if p.name < MIGRATION.name])
                migrate.migrate(dsn, verbose=False)
            with psycopg.connect(dsn) as conn:
                platform = conn.execute("insert into platforms(code,name,manufacturer,family) values ('PS4','PS4','Sony','playstation') returning id").fetchone()[0]
                cid = conn.execute("insert into consoles(code,name,platform_id) values ('LEGACY','LAN',%s) returning id",
                                   (platform,)).fetchone()[0]
                conn.execute("insert into console_connection_configs(console_id,method,network_route) values (%s,'remote_play_native','lan')", (cid,))
                before = conn.execute('select physical_device_id from consoles where id=%s', (cid,)).fetchone()
            assert migrate.migrate(dsn, verbose=False) == [p.name for p in files if p.name >= MIGRATION.name]
            with psycopg.connect(dsn) as conn:
                conn.execute(MIGRATION.read_text(encoding='utf-8'))
                assert conn.execute('select physical_device_id from consoles where id=%s', (cid,)).fetchone() == before
                assert conn.execute('select count(*) from ps5_console_selections').fetchone()[0] == 0
                assert conn.execute('select ps5_selection_id from console_connection_configs where console_id=%s', (cid,)).fetchone() == (None,)
        finally:
            admin.execute(sql.SQL('drop database {} with (force)').format(sql.Identifier(name)))


@pytest.mark.parametrize('destination', ['configuration', 'proposal'])
def test_private_persistence_and_reselection(selected_world, destination):
    w = selected_world
    first = persist(w, destination)
    second = persist(w, destination)
    assert first['selection_id'] != second['selection_id'] and second['revision'] == 2
    with tx() as conn:
        rows = conn.execute('select * from ps5_console_selections order by revision').fetchall()
        assert rows[0]['invalidated_at'] and rows[1]['invalidated_at'] is None
        assert security.decrypt(rows[1]['device_identity_enc']) == DUID
        assert rows[1]['physical_device_id'] == w['console']['physical_device_id']
        cfg = one(conn, 'select * from console_connection_configs where console_id=%s', (w['console']['id'],))
        c = one(conn, 'select * from consoles where id=%s', (w['console']['id'],))
        assert (cfg['ps5_selection_id'] if destination == 'configuration' else c['owner_ps5_selection_id']) == second['selection_id']
        audit = conn.execute('select old_data,new_data from audit_logs').fetchall()
        assert DUID not in str(audit) and rows[1]['device_identity_enc'] not in str(audit)


@pytest.mark.parametrize('destination', ['configuration', 'proposal'])
@pytest.mark.parametrize('mutation', ['console_owner', 'account_owner', 'account', 'platform', 'deleted'])
def test_platform_selection_persists_reselects_and_invalidates(platform_world, destination, mutation):
    w = platform_world
    first = persist(w, destination)
    second = persist(w, destination)
    assert first['selection_id'] != second['selection_id'] and second['revision'] == 2
    with tx() as conn:
        row = one(conn, 'select * from ps5_console_selections where id=%s', (second['selection_id'],))
        assert row['owner_user_id'] is None and row['invalidated_at'] is None
        assert one(conn, 'select invalidated_at from ps5_console_selections where id=%s',
                   (first['selection_id'],))['invalidated_at'] is not None
        # Ambas as referências precisam ser limpas também em NULL -> titular.
        conn.execute('update consoles set owner_ps5_selection_id=%s where id=%s',
                     (second['selection_id'], w['console']['id']))
        conn.execute('update console_connection_configs set ps5_selection_id=%s where console_id=%s',
                     (second['selection_id'], w['console']['id']))
        if mutation == 'console_owner':
            conn.execute('update consoles set owner_user_id=%s where id=%s',
                         (w['account']['owner_user_id'], w['console']['id']))
        elif mutation == 'account_owner':
            conn.execute('update psn_accounts set owner_user_id=%s where id=%s',
                         (w['account']['owner_user_id'], w['account']['id']))
        elif mutation == 'account':
            conn.execute('update console_connection_configs set psn_account_id=null where console_id=%s', (w['console']['id'],))
        elif mutation == 'platform':
            conn.execute("update consoles set platform_id=(select id from platforms where code='PS4') where id=%s", (w['console']['id'],))
        else:
            conn.execute('update consoles set deleted_at=now() where id=%s', (w['console']['id'],))
        assert one(conn, 'select invalidated_at from ps5_console_selections where id=%s',
                   (second['selection_id'],))['invalidated_at'] is not None
        assert one(conn, 'select owner_ps5_selection_id from consoles where id=%s',
                   (w['console']['id'],))['owner_ps5_selection_id'] is None
        assert one(conn, 'select ps5_selection_id from console_connection_configs where console_id=%s',
                   (w['console']['id'],))['ps5_selection_id'] is None


@pytest.mark.parametrize('platform_first', [True, False])
@pytest.mark.parametrize('same_physical', [True, False])
def test_platform_and_owner_cannot_share_device(platform_world, platform_first, same_physical):
    w = platform_world
    other = sibling(w, same_physical=same_physical, owner=make_user('privateowner'))
    with tx() as conn:
        other['account'] = insert(conn, 'psn_accounts', {
            'label': 'Private owner', 'agent_id': w['agent']['id'], 'status': 'linked',
            'owner_user_id': other['owner']['id'], 'account_id': 'synthetic-private-owner'})
    first, second = (w, other) if platform_first else (other, w)
    if not same_physical:
        persist(first)
    # Mesmo físico: o guard já recusa o primeiro por titular incompatível no LAN.
    with pytest.raises(AppError) as error:
        persist(second)
    if same_physical:
        # Alias da plataforma (owner NULL) no mesmo físico é "plataforma"; o inverso é alias genérico.
        expected = 'ps5_device_platform_owned' if platform_first else 'ps5_device_alias_conflict'
    else:
        expected = 'ps5_device_other_owner' if not platform_first else 'ps5_device_platform_owned'
    assert error.value.code == expected


@pytest.mark.parametrize('key', ['device_hmac', 'physical_device_id'])
@pytest.mark.parametrize('platform_first', [True, False])
def test_owner_exclusion_includes_null_without_guards(selected_world, key, platform_first):
    ref = persist(selected_world)['selection_id']
    with tx() as conn:
        # Copia os índices/EXCLUDE reais para isolar a garantia da constraint,
        # sem os guards de contexto que já recusam aliases incompatíveis.
        conn.execute('create temporary table ps5_exclusion_probe (like ps5_console_selections including all) on commit drop')
        conn.execute('alter table ps5_exclusion_probe alter column owner_user_id drop not null')
        constraints = conn.execute("""select conname, pg_get_constraintdef(oid) definition from pg_constraint
            where conrelid='pg_temp.ps5_exclusion_probe'::regclass and contype='x'""").fetchall()
        matching = []
        for constraint in constraints:
            if key in constraint['definition'] and 'owner_user_id' in constraint['definition']:
                matching.append(constraint)
            else:
                conn.execute(sql.SQL('alter table ps5_exclusion_probe drop constraint {}')
                             .format(sql.Identifier(constraint['conname'])))
        assert len(matching) == 1
        row = one(conn, 'select * from ps5_console_selections where id=%s', (ref,))
        owner = row['owner_user_id']
        row['owner_user_id'] = None if platform_first else owner
        insert(conn, 'ps5_exclusion_probe', row)
        row.update(id=uuid4(), console_id=uuid4(), owner_user_id=owner if platform_first else None)
        with pytest.raises(psycopg.errors.ExclusionViolation), conn.transaction():
            insert(conn, 'ps5_exclusion_probe', row)


def test_platform_aliases_can_share_same_physical_device(platform_world):
    other = sibling(platform_world)
    persist(platform_world)
    persist(other)
    with tx() as conn:
        assert one(conn, 'select count(*) n from ps5_console_selections where invalidated_at is null')['n'] == 2


@pytest.mark.parametrize('null_side', ['console', 'account'])
def test_platform_owner_context_must_match(selected_world, null_side):
    w = selected_world
    with tx() as conn:
        if null_side == 'console':
            conn.execute('update consoles set owner_user_id=null where id=%s', (w['console']['id'],))
        else:
            conn.execute('update psn_accounts set owner_user_id=null where id=%s', (w['account']['id'],))
    with pytest.raises(AppError):
        persist(w)
    with tx() as conn:
        assert one(conn, 'select count(*) n from ps5_console_selections')['n'] == 0


def test_rls_deny_without_policy_and_public_grants(selected_world):
    persist(selected_world)
    with tx() as conn:
        assert one(conn, "select relrowsecurity from pg_class where oid='ps5_console_selections'::regclass")['relrowsecurity']
        assert one(conn, "select count(*) n from pg_policies where tablename='ps5_console_selections'")['n'] == 0
        # Concessão explícita comprova que RLS, além de ACL, nega leitura/escrita.
        with conn.transaction(force_rollback=True):
            conn.execute('create role ps5_rls_test nologin')
            conn.execute('grant usage on schema public to ps5_rls_test')
            conn.execute('grant select,insert,update,delete on ps5_console_selections to ps5_rls_test')
            conn.execute('set local role ps5_rls_test')
            assert conn.execute('select * from ps5_console_selections').fetchall() == []
            assert conn.execute('update ps5_console_selections set revision=revision+1').rowcount == 0
        assert not one(conn, """select exists(select 1 from pg_class c,
            lateral aclexplode(coalesce(c.relacl,acldefault('r',c.relowner))) a
            where c.oid='ps5_console_selections'::regclass and a.grantee=0) allowed""")['allowed']


def test_constraints_and_immutable_history(selected_world):
    ref = persist(selected_world)['selection_id']
    with tx() as conn:
        assert one(conn, """select count(*) n from pg_constraint
            where conrelid='ps5_console_selections'::regclass and contype='f'""")['n'] == 4
        with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
            conn.execute('''insert into ps5_console_selections
                (console_id,psn_account_id,physical_device_id,owner_user_id,device_identity_enc,device_hmac,origin,revision)
                select console_id,psn_account_id,physical_device_id,owner_user_id,device_identity_enc,device_hmac,origin,revision+1
                from ps5_console_selections where id=%s''',(ref,))
        for field, value in [('origin','local_config'),('revision',0),('device_hmac','invalid'),
                             ('device_identity_enc',DUID),('owner_user_id',None)]:
            with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute(sql.SQL('update ps5_console_selections set {}=%s where id=%s')
                             .format(sql.Identifier(field)),(value,ref))
        conn.execute('update ps5_console_selections set invalidated_at=clock_timestamp() where id=%s',(ref,))
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute('update ps5_console_selections set invalidated_at=null where id=%s',(ref,))


def test_failed_reselection_preserves_prior_reference(selected_world):
    w = selected_world
    other = sibling(w,same_physical=False)
    original = persist(w)['selection_id']
    persist(other, duid='cd'*32)
    with tx() as conn:
        with pytest.raises(AppError):
            service.persist_selection(token(conn,w,duid='cd'*32),w['console']['id'],w['account']['id'],conn=conn)
        assert one(conn,'select invalidated_at from ps5_console_selections where id=%s',(original,))['invalidated_at'] is None
        assert one(conn,'select ps5_selection_id from console_connection_configs where console_id=%s',(w['console']['id'],))['ps5_selection_id']==original


@pytest.mark.parametrize('same_physical,duid,allowed', [(True,DUID,True), (False,DUID,False), (True,'cd'*32,False)])
def test_physical_identity_constraints(selected_world, same_physical, duid, allowed):
    w = selected_world
    other = sibling(w, same_physical=same_physical)
    persist(w)
    if allowed:
        persist(other, duid=duid)
    else:
        with pytest.raises(AppError) as error:
            persist(other, duid=duid)
        assert error.value.code == 'ps5_device_identity_mismatch'


def test_alias_accounts_cannot_bypass_owner_or_physical(selected_world):
    w = selected_world
    other = sibling(w, same_physical=False, owner=make_user('otherowner'))
    with tx() as conn:
        other['account'] = insert(conn, 'psn_accounts', {
            'label': 'Alias', 'agent_id': w['agent']['id'], 'owner_user_id': other['owner']['id'],
            'status': 'linked', 'account_id': 'another-canonical-account'})
    persist(w)
    with pytest.raises(AppError):
        persist(other)


def test_lan_alias_with_incompatible_owner_prevents_selection(selected_world):
    sibling(selected_world, owner=make_user('lanowner'))
    with pytest.raises(AppError) as error:
        persist(selected_world)
    assert error.value.code == 'ps5_device_alias_conflict'


def test_lan_owner_change_invalidates_physical_binding(selected_world):
    other = sibling(selected_world)
    ref = persist(selected_world)['selection_id']
    with tx() as conn:
        conn.execute('update consoles set owner_user_id=null where id=%s', (other['console']['id'],))
        assert one(conn, 'select invalidated_at from ps5_console_selections where id=%s', (ref,))['invalidated_at']


def test_option_cannot_follow_changed_physical_device(selected_world):
    w = selected_world
    with tx() as conn:
        tok = token(conn,w)
        device = conn.execute('insert into physical_console_devices default values returning id').fetchone()['id']
        conn.execute('update consoles set physical_device_id=%s where id=%s', (device,w['console']['id']))
        with pytest.raises(AppError) as error:
            service.persist_selection(tok,w['console']['id'],w['account']['id'],conn=conn)
        assert error.value.code == 'ps5_option_invalid'


@pytest.mark.parametrize('mutation', ['owner','platform','physical','soft_delete','requested_account',
                                     'configured_account','account_owner','sony','status','agent','pending_account'])
def test_context_change_invalidates_both_references(selected_world, mutation):
    w = selected_world
    ref = persist(w)['selection_id']
    with tx() as conn:
        conn.execute('update consoles set owner_ps5_selection_id=%s where id=%s', (ref,w['console']['id']))
        if mutation == 'owner':
            conn.execute('update consoles set owner_user_id=null where id=%s', (w['console']['id'],))
        elif mutation == 'platform':
            conn.execute("update consoles set platform_id=(select id from platforms where code='PS4') where id=%s", (w['console']['id'],))
        elif mutation == 'physical':
            device = conn.execute('insert into physical_console_devices default values returning id').fetchone()['id']
            conn.execute('update consoles set physical_device_id=%s where id=%s', (device,w['console']['id']))
        elif mutation == 'soft_delete':
            conn.execute('update consoles set deleted_at=now() where id=%s', (w['console']['id'],))
        elif mutation == 'requested_account':
            conn.execute('update consoles set owner_requested_psn_account_id=null where id=%s', (w['console']['id'],))
        elif mutation == 'configured_account':
            conn.execute('update console_connection_configs set psn_account_id=null where console_id=%s', (w['console']['id'],))
        elif mutation == 'pending_account':
            conn.execute("""update consoles set owner_pending='{"connection":{"psn_account_id":"changed"}}'::jsonb where id=%s""", (w['console']['id'],))
        elif mutation == 'agent':
            conn.execute('update console_connection_configs set agent_id=null where console_id=%s', (w['console']['id'],))
        else:
            field, value = {'account_owner':('owner_user_id',None), 'sony':('account_id','new'), 'status':('status','disabled')}[mutation]
            conn.execute(sql.SQL('update psn_accounts set {}=%s where id=%s').format(sql.Identifier(field)), (value,w['account']['id']))
        assert one(conn,'select invalidated_at from ps5_console_selections where id=%s',(ref,))['invalidated_at']
        assert one(conn,'select ps5_selection_id from console_connection_configs where console_id=%s',(w['console']['id'],))['ps5_selection_id'] is None
        assert one(conn,'select owner_ps5_selection_id from consoles where id=%s',(w['console']['id'],))['owner_ps5_selection_id'] is None
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute('update consoles set owner_ps5_selection_id=%s where id=%s',(ref,w['console']['id']))


def test_hard_delete_and_foreign_reference(selected_world):
    w = selected_world
    other = sibling(w)
    ref = persist(other)['selection_id']
    with tx() as conn:
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute('update consoles set owner_ps5_selection_id=%s where id=%s',(ref,w['console']['id']))
        conn.execute('delete from consoles where id=%s',(other['console']['id'],))
        assert one(conn,'select id from ps5_console_selections where id=%s',(ref,)) is None


@pytest.mark.parametrize('problem', ['expired','tampered','swapped','disabled'])
def test_resolve_and_write_atomic(selected_world, problem):
    w = selected_world
    with tx() as conn:
        tok = token(conn,w,expires=int(time.time())-1) if problem=='expired' else token(conn,w)
        if problem=='tampered': tok = ('A' if tok[0]!='A' else 'B') + tok[1:]
        if problem=='swapped':
            conn.execute("update psn_accounts set account_id='changed' where id=%s",(w['account']['id'],))
        if problem=='disabled': conn.execute("update global_settings set value='false' where key='ps5_psn_enabled'")
        with pytest.raises(AppError):
            service.persist_selection(tok,w['console']['id'],w['account']['id'],conn=conn)
        assert one(conn,'select count(*) n from ps5_console_selections')['n']==0


@pytest.mark.parametrize('isolation', [psycopg.IsolationLevel.READ_COMMITTED, psycopg.IsolationLevel.REPEATABLE_READ])
def test_concurrent_incompatible_bindings(selected_world,isolation):
    w = selected_world
    other = sibling(w,same_physical=False)
    with tx() as conn:
        other['account'] = insert(conn, 'psn_accounts', {
            'label': 'Concurrent alias', 'agent_id': w['agent']['id'],
            'owner_user_id': w['owner']['id'], 'status': 'linked', 'account_id': 'synthetic-alias'})
    barrier = Barrier(2)
    def attempt(item):
        try:
            with psycopg.connect(TEST_DB,row_factory=dict_row) as conn:
                conn.isolation_level=isolation
                conn.execute('set local statement_timeout=5000')
                tok=token(conn,item)
                barrier.wait(timeout=5)
                service.persist_selection(tok,item['console']['id'],item['account']['id'],conn=conn)
            return 'ok'
        except AppError as error:
            assert error.code.startswith('ps5_')
            return 'conflict'
        except psycopg.errors.SerializationFailure:
            return 'conflict'
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt,[w,other]))==['conflict','ok']


def _code(w, **kwargs):
    with pytest.raises(AppError) as error:
        persist(w, **kwargs)
    assert error.value.status == 409
    for private in (DUID, 'synthetic-sony', str(w['console']['id']), str(w['account']['id'])):
        assert private not in error.value.message
    return error.value.code


def test_mapping_platform_lab_console_holds_same_device(selected_world):
    """Caso real dos cards 389/392: console de laboratório (titular nulo) com a seleção ativa."""
    w = selected_world
    lab = sibling(w, same_physical=False, owner={'id': None})
    with tx() as conn:
        lab['account'] = insert(conn, 'psn_accounts', {
            'label': 'Lab', 'agent_id': w['agent']['id'], 'status': 'linked', 'account_id': 'synthetic-lab'})
    persist(lab)
    assert _code(w) == 'ps5_device_platform_owned'
    assert 'suporte' in service._MESSAGES['ps5_device_platform_owned']


def test_mapping_account_agent_and_console_state(selected_world):
    w = selected_world
    with tx() as conn:
        other = insert(conn, 'psn_accounts', {'label': 'Outra', 'agent_id': w['agent']['id'],
                       'owner_user_id': w['owner']['id'], 'status': 'linked', 'account_id': 'synthetic-other'})
    with tx() as conn:
        with pytest.raises(AppError) as error:
            service.persist_resolved_selection(DUID, w['console']['id'], other['id'], destination='configuration', conn=conn)
        assert error.value.code == 'ps5_account_mismatch'
    with tx() as conn:
        agent = insert(conn, 'console_agents', {'name': 'outro', 'host_name': 'o', 'is_simulated': True, 'status': 'online'})
        conn.execute('update psn_accounts set agent_id=%s where id=%s', (agent['id'], w['account']['id']))
    # O token de descoberta já falha antes por mudança de contexto; o diagnóstico é chamado direto.
    with tx() as conn:
        assert service.diagnose_selection(conn, w['console']['id'], w['account']['id'], DUID) == 'ps5_agent_mismatch'
        conn.execute("update psn_accounts set agent_id=%s, status='pending' where id=%s", (w['agent']['id'], w['account']['id']))
        assert service.diagnose_selection(conn, w['console']['id'], w['account']['id'], DUID) == 'ps5_account_unavailable'
        conn.execute('delete from console_connection_configs where console_id=%s', (w['console']['id'],))
        assert service.diagnose_selection(conn, w['console']['id'], w['account']['id'], DUID) == 'ps5_config_missing'


@pytest.mark.parametrize('mutation,code', [('deleted', 'ps5_console_unavailable'), ('platform', 'ps5_console_not_ps5')])
def test_mapping_console_removed_or_other_platform(selected_world, mutation, code):
    w = selected_world
    with tx() as conn:
        tok = token(conn, w)
        if mutation == 'deleted':
            conn.execute('update consoles set deleted_at=now() where id=%s', (w['console']['id'],))
        else:
            conn.execute("update consoles set platform_id=(select id from platforms where code='PS4') where id=%s", (w['console']['id'],))
        with pytest.raises(AppError) as error:
            service.persist_resolved_selection(DUID, w['console']['id'], w['account']['id'], destination='configuration', conn=conn)
        assert error.value.code == code


def test_gist_constraint_names_are_the_real_ones(selected_world):
    """Os nomes mapeados em _CONSTRAINT_CODES precisam ser os gerados pelo PostgreSQL em 075."""
    with tx() as conn:
        names = {r['conname'] for r in conn.execute(
            "select conname from pg_constraint where conrelid='ps5_console_selections'::regclass and contype='x'").fetchall()}
    assert set(service._CONSTRAINT_CODES) == names


@pytest.mark.parametrize('same_physical', [True, False])
def test_gist_violation_maps_by_constraint_name_without_precheck(selected_world, monkeypatch, same_physical):
    """Corrida: sem a pré-checagem, diag.constraint_name da EXCLUDE real define o código."""
    w = selected_world
    other = sibling(w, same_physical=same_physical)
    persist(w)
    monkeypatch.setattr(service, 'diagnose_selection', lambda *a, **k: None)
    with pytest.raises(AppError) as error:
        persist(other, duid=DUID if not same_physical else 'cd' * 32)
    assert error.value.code == 'ps5_device_identity_mismatch'
