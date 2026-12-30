"""Regressão SQL isolada; não importa a aplicação nem conecta a um banco externo.

Executa as funções de produção com SQLite, traduzindo apenas parâmetros e travas
PostgreSQL. A suíte HTTP em tests/test_recognized_offerings.py cobre o contrato real.
"""
import ast
import __future__
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.services import owner_terms
from app.services.game_offerings import account_identity_sql
from app.services.profile_policy import normalize_account
from app.core.errors import AppError

ROOT = Path(__file__).resolve().parents[1] / 'app'
NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


def functions(path, names, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding='utf-8'))
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert len(nodes) == len(names)
    for node in nodes:
        node.decorator_list = []
        node.args.defaults = [ast.Constant(None) if isinstance(d, ast.Call) else d for d in node.args.defaults]
    module = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
    exec(compile(module, str(ROOT / path), 'exec', flags=__future__.annotations.compiler_flag), namespace)
    return namespace


class Database:
    def __init__(self):
        self.db = sqlite3.connect(':memory:')
        # SQLite devolve texto; o PostgreSQL devolve datetime (a validade do teste de rede faz conta com a data).
        self.db.row_factory = lambda c, row: {
            key: datetime.fromisoformat(value) if key == 'network_tested_at' and value else value
            for key, value in zip((x[0] for x in c.description), row)}
        self.db.create_function('btrim', 1, lambda value: None if value is None else str(value).strip())
        self.db.create_function('clock_timestamp', 0, lambda: NOW.isoformat())
        self.db.create_function('inventory_cutoff', 0, lambda: (NOW-timedelta(minutes=5)).isoformat())
        def identity(value):
            try:
                return normalize_account(value)
            except AppError:
                return None
        self.db.create_function('normalized_account', 1, identity)
        self.queries = []
        self.db.executescript('''
            create table global_settings (key text, value);
            create table policy_documents (id text, kind text, version text, is_current bool, requires_legal_review bool);
            create table consoles (id text, code text, name text, platform_id text, owner_user_id text,
                operating_starts_at text, operating_ends_at text, deleted_at text, is_published bool, status text);
            create table console_connection_configs (console_id text, method text, validated_at text);
            create table owner_console_rates (console_id text, paused bool);
            create table users (id text, username text, deleted_at text);
            create table console_game_assignments (id text, console_id text, game_id text, status text, ends_at text);
            create table game_launch_scripts (console_id text, game_id text, title_id text,
                detection_approved_at text, detection_submitted_at text, detection_notes text,
                detected_at text default 'observed');
            create table games (id text, title text, status text, deleted_at text,
                is_coming_soon bool not null default false);
            create table platforms (id text, code text);
            insert into consoles values ('c','C','Console','p',null,null,null,null,1,'online');
            insert into console_connection_configs values ('c','remote_play_native','ok');
            insert into games (id,title,status,deleted_at) values
                ('approved','Aprovado','published',null), ('hidden','Oculto','published',null);
            insert into console_game_assignments values ('a','c','approved','active','2027'), ('b','c','hidden','active','2027');
            insert into game_launch_scripts (console_id,game_id,title_id,detection_approved_at,detection_submitted_at,detection_notes) values ('c','approved','CUSA00001','ok',null,null);
            alter table consoles add column agent_capacity_released bool;
            alter table console_connection_configs add column agent_id text;
            alter table consoles add column network_tested_at text;
            alter table consoles add column network_download_mbps real;
            alter table consoles add column network_upload_mbps real;
        ''')

    def execute(self, sql, params=()):
        self.queries.append(sql)
        # A normalização PostgreSQL tem cobertura real em test_card338_publication.
        # Aqui só adaptamos o dialeto, como já fazemos com arrays e intervalos.
        for column in ('account.account_id', 'link.confirmed_account_id'):
            sql = sql.replace(account_identity_sql(column), f'normalized_account({column})')
        # SQLite não possui advisory locks; a concorrência real é coberta na suíte PostgreSQL.
        if sql == 'select pg_advisory_xact_lock_shared(%s)':
            return self.db.execute('select 1')
        sql = re.sub(r' for (?:no key update|update|share)(?: of [a-z, ]+)?$', '', sql.strip(), flags=re.I)
        sql = sql.replace('=any(', '= any(')
        sql = sql.replace("'true'::jsonb", "'true'")
        sql = sql.replace("clock_timestamp()-interval '5 minutes'", 'inventory_cutoff()')
        sql = sql.replace('= any(snap.codes)', ' in (select value from json_each(snap.codes))')
        sql = sql.replace('::uuid', '').replace('= any(%s)', ' in (select value from json_each(%s))')
        import json
        params = [json.dumps(p) if isinstance(p, list) else p.isoformat() if isinstance(p, datetime) else p for p in params]
        return self.db.execute(sql.replace('%s', '?'), params)


class InventoryDatabase(Database):
    """Schema PS5 exclusivo desta suíte; Database também atende outros fixtures."""

    def __init__(self):
        super().__init__()
        self.db.executescript('''
            alter table consoles add column owner_ps5_selection_id text;
            alter table consoles add column physical_device_id text;
            alter table console_connection_configs add column network_route text;
            alter table console_connection_configs add column ps5_selection_id text;
            create table ps5_console_selections (id text, psn_account_id text, revision int,
                invalidated_at text, console_id text, physical_device_id text, owner_user_id text);
            create table psapp_links (psn_account_id text, revision int, confirmed_account_id text,
                state text, cleanup_pending bool);
            create table psn_accounts (id text, status text, agent_action text, account_id text);
            create table psapp_inventory_snapshots (id text, console_id text, psn_account_id text,
                selection_id text, selection_revision int, link_revision int, result text, captured_at text, codes text);
        ''')


@pytest.fixture
def inventory():
    db = InventoryDatabase()
    ns = {'timeutil': SimpleNamespace(now=lambda: NOW, local=lambda dt: dt.astimezone(ZoneInfo('America/Fortaleza'))),
          'disabled_platforms': lambda conn: [], 'owner_terms': owner_terms,
          'mel0049_gate': SimpleNamespace(storage_present=lambda conn: False, lock_for_sale=lambda conn, ids: None),
          'psapp_flow': SimpleNamespace(console_link_ready=lambda conn, console_id: True)}
    offerings = ROOT / 'services' / 'game_offerings.py'
    if offerings.exists():
        errors = {}
        exec((ROOT / 'core' / 'errors.py').read_text(encoding='utf-8'), errors)
        ns.update(errors)
        offer_ns = {'timeutil': ns['timeutil'], 'conflict': errors['conflict']}
        names = [n.name for n in ast.parse(offerings.read_text(encoding='utf-8')).body if isinstance(n, ast.FunctionDef)]
        functions('services/game_offerings.py', names, offer_ns)
        ns['game_offerings'] = SimpleNamespace(**offer_ns)
    functions('services/scheduling.py', ['eligible_consoles'], ns)
    return db, ns


@pytest.mark.parametrize('title,approved,submitted,notes', [
    (None, None, None, None), ('CUSA00002', None, 'sent', None),
    ('CUSA00002', None, None, 'Reprovado'), (None, 'ok', None, None),
])
def test_unrecognized_pending_rejected_and_missing_title_hidden(inventory, title, approved, submitted, notes):
    db, ns = inventory
    db.execute('insert into game_launch_scripts (console_id,game_id,title_id,detection_approved_at,detection_submitted_at,detection_notes) values (%s,%s,%s,%s,%s,%s)', ('c', 'hidden', title, approved, submitted, notes))
    assert ns['eligible_consoles'](db, 'hidden') == []
    assert len(ns['eligible_consoles'](db, 'approved')) == 1
    assert len(ns['eligible_consoles'](db, None)) == 1


def test_simulated_exempt_and_approval_scoped_to_console(inventory):
    db, ns = inventory
    db.execute("insert into game_launch_scripts (console_id,game_id,title_id,detection_approved_at,detection_submitted_at,detection_notes) values ('other','hidden','CUSA00002','ok',null,null)")
    assert ns['eligible_consoles'](db, 'hidden') == []
    db.execute("update console_connection_configs set method='simulated'")
    assert len(ns['eligible_consoles'](db, 'hidden')) == 1


def ps5_inventory(db):
    db.db.executescript('''
        insert into global_settings values ('psapp_link_enabled','true');
        insert into platforms values ('p','PS5');
        update consoles set physical_device_id='device';
        update console_connection_configs set network_route='internet_psn', ps5_selection_id='selection';
        insert into ps5_console_selections values ('selection','account',1,null,'c','device',null);
        insert into psapp_links values ('account',1,'123','active',0);
        insert into psn_accounts values ('account','linked',null,'123');
    ''')
    db.execute('insert into psapp_inventory_snapshots values (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
               ('snapshot', 'c', 'account', 'selection', 1, 1, 'success', NOW, '["CUSA00001"]'))


@pytest.mark.parametrize('mutation', [
    "update game_launch_scripts set detection_approved_at=null",
    "update psapp_inventory_snapshots set codes='[]'",
    "update psapp_inventory_snapshots set result='unavailable', codes='[]'",
    "update psapp_inventory_snapshots set captured_at='2026-12-01T23:55:00+00:00'",
    "update psapp_inventory_snapshots set captured_at='2026-12-02T00:01:00+00:00'",
    "update ps5_console_selections set revision=2",
    "update ps5_console_selections set invalidated_at='revoked'",
    "update psapp_links set revision=2",
    "update psapp_links set state='revoked'",
    "update psn_accounts set account_id='changed'",
])
def test_ps5_offer_needs_approved_detection_and_current_inventory(inventory, mutation):
    db, ns = inventory
    ps5_inventory(db)
    assert len(ns['eligible_consoles'](db, 'approved')) == 1
    db.execute(mutation)
    assert ns['eligible_consoles'](db, 'approved') == []


def test_latest_failed_inventory_overrides_previous_success_and_lan_unchanged(inventory):
    db, ns = inventory
    ps5_inventory(db)
    db.execute('insert into psapp_inventory_snapshots values (%s,%s,%s,%s,%s,%s,%s,%s,%s)',
               ('z-newer', 'c', 'account', 'selection', 1, 1, 'unavailable', NOW, '[]'))
    assert ns['eligible_consoles'](db, 'approved') == []
    db.execute("update console_connection_configs set network_route='lan'")
    assert len(ns['eligible_consoles'](db, 'approved')) == 1


def test_later_link_hidden_until_approved(inventory):
    db, ns = inventory
    db.execute("insert into games (id,title,status,deleted_at) values ('later','Posterior','published',null)")
    db.execute("insert into console_game_assignments values ('later','c','later','active','2027')")
    assert ns['eligible_consoles'](db, 'later') == []
    db.execute("insert into game_launch_scripts (console_id,game_id,title_id,detection_approved_at,detection_submitted_at,detection_notes) values ('c','later','CUSA00003','ok',null,null)")
    assert len(ns['eligible_consoles'](db, 'later')) == 1


def test_no_approved_game_removes_console_from_general_availability(inventory):
    db, ns = inventory
    db.execute('delete from game_launch_scripts')
    assert ns['eligible_consoles'](db, None) == []


def publishers(inventory):
    db, ns = inventory
    active = []

    @contextmanager
    def transaction():
        active.append(db)
        try:
            yield db
        finally:
            active.pop()

    def view(conn, row):
        assert active == [conn]
        return row

    ns.update(tx=transaction, one=lambda conn, sql, params=(): conn.execute(sql, params).fetchone(),
              _console_view=view, audit_event=lambda *a, **kw: None,
              catalog_service=SimpleNamespace(invalidate_after_commit=lambda conn: None),
              agent_capacity=SimpleNamespace(for_console=lambda *a: None, snapshot=lambda *a: None,
                                             validate=lambda *a, **kw: None),
              owner_payouts=SimpleNamespace(has_pix_key=lambda conn, uid: True),
              psycopg=SimpleNamespace(errors=SimpleNamespace(CheckViolation=type('CheckViolation', (Exception,), {}))))
    functions('routers/admin.py', ['_publish_console', '_publish_console_in_transaction'], ns)
    owner_ns = {**ns, 'admin': SimpleNamespace(_publish_console=ns['_publish_console']),
                'owned_console': lambda conn, cid, uid, **kw: {'owner_approved_at': NOW, 'owner_review_status': 'approved'},
                'require_connection_tested': lambda *a: None, 'require_network_test': lambda row: None}
    owner_ns['one'] = lambda *a: {}
    functions('routers/owner.py', ['owner_publish'], owner_ns)
    return ns, owner_ns


@pytest.mark.parametrize('entry', ['publish_console', 'publish_onboarding', '_publish_console_in_transaction'])
@pytest.mark.parametrize('download,upload,tested,allowed', [
    (None, None, None, False),
    (100, 50, None, False),
    (49.9, 15, NOW, False),
    (50, 14.9, NOW, False),
    (50, 15, NOW, True),
    (50, 15, NOW - timedelta(days=30), True),
    (50, 15, NOW - timedelta(days=31), False),
])
def test_owner_network_required_at_every_staff_entry(inventory, monkeypatch, entry, download, upload, tested, allowed):
    import sys
    from types import ModuleType

    db, _ = inventory
    ns, _ = publishers(inventory)
    # Carrega a política real sem importar a aplicação nem abrir conexões externas.
    policy = ModuleType('app.routers.owner')
    policy.__dict__.update(NETWORK_MIN_DOWNLOAD_MBPS=50, NETWORK_MIN_UPLOAD_MBPS=15,
                           OWNER_NETWORK_TEST_MAX_AGE_DAYS=30, timeutil=ns['timeutil'], timedelta=timedelta,
                           conflict=ns['conflict'])
    functions('routers/owner.py', ['network_test_expired', 'network_ok', 'require_network_test'], policy.__dict__)
    monkeypatch.setitem(sys.modules, 'app.routers.owner', policy)
    errors = {}
    exec((ROOT / 'core' / 'errors.py').read_text(encoding='utf-8'), errors)
    ns.update(__package__='app.routers', is_allowed=lambda *a: True, action_key=lambda *a: '',
              forbidden=errors['forbidden'], OWNER_CONSOLE_MESSAGE='console do proprietário')
    functions('routers/admin.py', ['_deny_owner_console', 'publish_console', 'publish_onboarding'], ns)
    db.execute('''update consoles set owner_user_id='owner', is_published=false,
                  network_download_mbps=%s, network_upload_mbps=%s, network_tested_at=%s''',
               (download, upload, tested))
    db.execute("insert into owner_console_rates values ('c',false)")
    if entry == '_publish_console_in_transaction':
        publish = lambda: ns[entry](db, 'c')
        ns['_console_view'] = lambda conn, row: row
    else:
        principal = SimpleNamespace(permissions={})
        publish = lambda: ns[entry]('c', principal)
        # Só o proprietário publica o console dele: as entradas da equipe recusam, com ou sem rede suficiente.
        with pytest.raises(errors['AppError']) as error:
            publish()
        assert error.value.status == 403
        assert not db.execute('select is_published from consoles').fetchone()['is_published']
        return
    if allowed:
        assert publish()['is_published']
    else:
        with pytest.raises(ns['AppError']) as error:
            publish()
        assert error.value.status == 409
        if tested and tested < NOW - timedelta(days=30):
            assert error.value.code == 'network_test_expired' and '30 dias' in error.value.message
        else:
            assert error.value.code == 'network_too_slow'
            assert '50 Mbps' in error.value.message and '15 Mbps' in error.value.message
        assert 'aba Teste de internet' in error.value.message
    assert bool(db.execute('select is_published from consoles').fetchone()['is_published']) == allowed


def test_require_connection_tested_mentions_new_tab_name():
    errors = {}
    exec((ROOT / 'core' / 'errors.py').read_text(encoding='utf-8'), errors)
    ns = {'conflict': errors['conflict'], '_is_connection_validated': lambda conn, cid: False}
    functions('routers/owner.py', ['require_connection_tested'], ns)
    with pytest.raises(errors['AppError']) as error:
        ns['require_connection_tested'](None, 'c')
    assert error.value.status == 409
    assert error.value.code == 'not_validated'
    assert 'aba Teste de conexão com o console' in error.value.message


def test_house_console_does_not_require_network_test(inventory):
    db, _ = inventory
    ns, _ = publishers(inventory)
    db.execute('update consoles set is_published=false')
    assert ns['_publish_console']('c')['is_published']


@pytest.mark.parametrize('role', ['admin', 'owner'])
@pytest.mark.parametrize('scenario', ['mixed', 'none', 'simulated'])
def test_publication_partial_or_zero_for_both_roles(inventory, role, scenario):
    db, _ = inventory
    ns, owner_ns = publishers(inventory)
    db.execute('update consoles set is_published=false')
    if scenario == 'none':
        db.execute('delete from game_launch_scripts')
    elif scenario == 'simulated':
        db.execute('delete from game_launch_scripts')
        db.execute("update console_connection_configs set method='simulated'")
    publish = (lambda: ns['_publish_console']('c')) if role == 'admin' else (
        lambda: owner_ns['owner_publish']('c', SimpleNamespace(user_id='owner')))
    if scenario == 'none':
        with pytest.raises(ns['AppError']) as error:
            publish()
        assert error.value.code == 'no_recognized_games'
        assert 'nenhum jogo' in error.value.message
        assert not db.execute('select is_published from consoles').fetchone()['is_published']
    else:
        assert publish()['is_published']
        report = ns['game_offerings'].publication_games(db, 'c')
        assert report['offered_count'] == (2 if scenario == 'simulated' else 1)
        assert [g['title'] for g in report['excluded_games']] == ([] if scenario == 'simulated' else ['Oculto'])
    lock = next(i for i, q in enumerate(db.queries) if 'from consoles' in q and 'for update' in q)
    check = next(i for i, q in enumerate(db.queries) if 'select distinct g.id game_id' in q)
    assert lock < check


def test_card352_detection_state_covers_games_on_screen_without_changing_offers(inventory):
    db, ns = inventory
    service = ns['game_offerings']
    report = service.publication_games(db, 'c', explain=False)
    assert report['detection'] == {'total_count': 2, 'recognized_count': 1}
    assert report['offered_count'] == 1
    service.require_publishable(db, 'c')  # Laranja não bloqueia a publicação.
    db.execute("insert into game_launch_scripts (console_id,game_id,title_id,detection_approved_at,detection_submitted_at,detection_notes) values ('c','hidden','CUSA00002','ok',null,null)")
    db.execute("update games set status='draft' where id='hidden'")
    report = service.publication_games(db, 'c', explain=False)
    assert report['detection'] == {'total_count': 2, 'recognized_count': 2}
    assert report['offered_count'] == 1  # Rascunho reconhecido não vira oferta.
    db.execute("update console_game_assignments set status='cancelled' where game_id='hidden'")
    assert service.publication_games(db, 'c', explain=False)['detection'] == {
        'total_count': 1, 'recognized_count': 1,
    }


def test_card352_recognition_indicator_does_not_replace_approval(inventory):
    db, ns = inventory
    service = ns['game_offerings']
    db.execute("insert into game_launch_scripts (console_id,game_id,title_id,detection_approved_at,detection_submitted_at,detection_notes) values ('c','hidden','CUSA00002',null,'sent',null)")
    db.execute('update game_launch_scripts set detection_approved_at=null')
    report = service.publication_games(db, 'c', explain=False)
    assert report['detection'] == {'total_count': 2, 'recognized_count': 2}
    assert report['offered_count'] == 0
    with pytest.raises(ns['AppError']) as error:
        service.require_publishable(db, 'c')
    assert error.value.code == 'no_recognized_games'


def test_card355_catalog_code_without_detection_is_not_recognized(inventory):
    db, ns = inventory
    db.execute("update game_launch_scripts set detected_at=null")
    assert ns['game_offerings'].publication_games(db, 'c', explain=False)['detection'] == {
        'total_count': 2, 'recognized_count': 0,
    }
    db.execute("update game_launch_scripts set detected_at='observed'")
    assert ns['game_offerings'].publication_games(db, 'c', explain=False)['detection']['recognized_count'] == 1


def test_catalog_hides_unapproved_but_keeps_editorial_and_other_console_approval(inventory):
    db, ns = inventory
    db.db.create_function('clock_timestamp', 0, lambda: NOW.isoformat())
    functions('services/catalog.py', ['visible_sql'], ns)
    sql = 'select id from games where ' + ns['visible_sql']() + ' order by id'
    assert [r['id'] for r in db.execute(sql)] == ['approved']
    db.execute("insert into games values ('editorial','Em breve','published',null,true)")
    db.execute("insert into games values ('orphan','Sem oferta','published',null,false)")
    assert [r['id'] for r in db.execute(sql)] == ['approved', 'editorial']
    db.execute("insert into consoles (id,is_published) values ('other',true)")
    db.execute("insert into console_game_assignments values ('x','other','hidden','active','2027')")
    db.execute("insert into game_launch_scripts (console_id,game_id,title_id,detection_approved_at,detection_submitted_at,detection_notes) values ('other','hidden','CUSA00002','ok',null,null)")
    assert [r['id'] for r in db.execute(sql)] == ['approved', 'editorial', 'hidden']


def test_payment_of_previous_reservation_does_not_require_recognition(inventory):
    _, ns = inventory
    from datetime import timedelta
    row = {'id': 'existing', 'status': 'pending_payment', 'console_id': 'c',
           'hold_expires_at': NOW + timedelta(minutes=10), 'starts_at': NOW + timedelta(hours=1),
           'blocked_until': NOW + timedelta(hours=2)}

    class Connection:
        def execute(self, sql, params=()):
            self.result = row
            if sql == 'select public.physical_reservation_available(%s) available':
                assert params == ('existing',)
                self.result = {'available': True}
            if sql.startswith("update reservations set status='confirmed'"):
                row['status'] = 'confirmed'
            return self

        def fetchone(self):
            return self.result

        def transaction(self):
            return nullcontext()

    ns.update(maintenance=SimpleNamespace(intersects=lambda *a: False, booking_block=lambda *a: None),
              _start_at_payment=lambda *a: None, recompute_queue=lambda *a: None)
    functions('services/scheduling.py', ['physical_slot_available', 'confirm_reservation'], ns)
    assert ns['confirm_reservation'](Connection(), 'existing', 'test') == 'confirmed'
    assert row['status'] == 'confirmed'


@pytest.mark.parametrize('revoke_after_first_read', [False, True])
def test_new_reservation_refuses_unrecognized_and_rechecks_after_lock(inventory, revoke_after_first_read):
    db, ns = inventory
    from datetime import timedelta
    db.db.executescript('''
        create table reservations (id text, user_id text, game_id text, console_id text, status text,
                                   hold_expires_at text, ends_at text);
        create table payments (reservation_id text, status text);
    ''')
    settings = {'queue_mode_enabled': True, 'scheduled_mode_enabled': True, 'sales_paused': False,
                'max_pending_holds_per_user': 5, 'max_future_reservations_per_user': 5,
                'booking_rate_cents_per_minute': 100, 'setup_minutes': 0, 'booking_horizon_days': 7}

    def lock(conn, ids):
        conn.execute('select id from consoles where id = any(%s) for update', (list(ids),)).fetchall()
        if revoke_after_first_read:
            conn.execute("update game_launch_scripts set detection_approved_at=null where console_id='c'")

    ns.update(get_settings=lambda conn: settings, datetime=datetime, timedelta=timedelta,
              validate_booking_minutes=lambda m: m,
              maintenance=SimpleNamespace(require_booking_open=lambda conn: {'state': 'open'}),
              lock_consoles_for_capacity=lock, expire_stale_holds=lambda conn: 0,
              explain_unavailable=lambda *a, **kw: 'Nenhum jogo aprovado disponível.')
    functions('services/scheduling.py', ['game_sellable', 'join_bonus', '_today_bounds', 'find_slots', 'create_reservation'], ns)
    gid = 'approved' if revoke_after_first_read else 'hidden'
    with pytest.raises(ns['AppError']) as error:
        ns['create_reservation'](SimpleNamespace(user_id='client'), gid, 10, 'queue', None, None, True, conn=db)
    assert error.value.code == 'no_availability'
    assert db.execute('select count(*) n from reservations').fetchone()['n'] == 0
    if revoke_after_first_read:
        checks = [i for i, q in enumerate(db.queries) if 'select c.id, c.code' in q]
        stable = next(i for i, q in enumerate(db.queries) if 'from game_launch_scripts' in q and 'for share' in q)
        assert checks[0] < stable < checks[1]


def test_locked_eligibility_rechecks_after_waiting_for_recognition(inventory):
    db, ns = inventory
    original = ns['game_offerings'].lock_recognition

    def changed_while_waiting(conn, ids):
        conn.execute("update game_launch_scripts set detection_approved_at=null where console_id='c'")
        original(conn, ids)

    ns['game_offerings'].lock_recognition = changed_while_waiting
    assert ns['eligible_consoles'](db, 'approved', lock=True) == []
    assert any('from game_launch_scripts' in q and 'for share' in q for q in db.queries)


def test_recovery_suggestions_filter_each_game_on_mixed_console(inventory):
    db, ns = inventory
    from datetime import timedelta
    db.db.executescript('''
        alter table games add column slug text;
        alter table games add column cover_url text;
        alter table console_game_assignments add column starts_at text;
        update console_game_assignments set starts_at='2026-12-02T08:00:00+00:00', ends_at='2026-12-02T12:00:00+00:00';
    ''')

    def datetime_rows(cursor, row):
        return {column[0]: datetime.fromisoformat(value) if isinstance(value, str) and 'T' in value else value
                for column, value in zip(cursor.description, row)}

    db.db.row_factory = datetime_rows
    ns.update(timedelta=timedelta, Slot=lambda *a: a,
              get_settings=lambda conn: {'setup_minutes': 0, 'booking_horizon_days': 7, 'queue_lead_minutes': 0},
              _busy=lambda *a: [], _hours=lambda *a: [], _first_free_start=lambda start, *a: start)
    functions('services/scheduling.py', ['recovery_queue_slots', 'join_bonus', '_ceil_minute'], ns)
    assert [w['game_id'] for w, _ in ns['recovery_queue_slots'](db, 10)] == ['approved']


def test_simulated_console_without_assignments_can_publish(inventory):
    db, _ = inventory
    ns, _ = publishers(inventory)
    db.execute("update console_connection_configs set method='simulated'")
    db.execute('delete from console_game_assignments')
    db.execute('delete from game_launch_scripts')
    db.execute('update consoles set is_published=false')
    assert ns['_publish_console']('c')['is_published']


@pytest.mark.parametrize('published,status,assignment_status,deleted', [
    (False, 'online', 'active', None),
    (True, 'offline', 'active', None),
    (False, 'offline', 'pending_review', None),
    (True, 'online', 'pending_review', None),
    (False, 'offline', 'active', 'deleted'),
])
@pytest.mark.parametrize('simulated', [False, True])
def test_catalog_recognition_independent_of_publication_and_status(inventory, published, status, assignment_status, deleted, simulated):
    db, ns = inventory
    db.db.create_function('clock_timestamp', 0, lambda: NOW.isoformat())
    functions('services/catalog.py', ['visible_sql'], ns)
    db.execute('update consoles set is_published=%s, status=%s, deleted_at=%s', (published, status, deleted))
    db.execute('update console_game_assignments set status=%s', (assignment_status,))
    if simulated:
        db.execute("update console_connection_configs set method='simulated'")
        db.execute('delete from game_launch_scripts')
    ids = [r['id'] for r in db.execute('select id from games where ' + ns['visible_sql']() + ' order by id')]
    # BUG-316: exclusão definitiva retira a oferta; offline/publicação não
    # substituem reconhecimento nem tornam vínculos removidos visíveis.
    assert ('approved' in ids) == (deleted is None)
    assert ('hidden' in ids) == (simulated and deleted is None)


def test_deleted_console_approval_does_not_unhide_live_unrecognized_link(inventory):
    db, ns = inventory
    db.db.create_function('clock_timestamp', 0, lambda: NOW.isoformat())
    functions('services/catalog.py', ['visible_sql'], ns)
    db.execute("insert into consoles (id,deleted_at,is_published) values ('deleted','deleted',true)")
    db.execute("insert into console_game_assignments values ('deleted','deleted','hidden','active','2027')")
    db.execute("insert into game_launch_scripts (console_id,game_id,title_id,detection_approved_at,detection_submitted_at,detection_notes) values ('deleted','hidden','CUSA00002','ok',null,null)")
    assert [r['id'] for r in db.execute('select id from games where ' + ns['visible_sql']())] == ['approved']


def test_unconfigured_publication_keeps_error_prefix_expected_by_jornada(inventory):
    db, _ = inventory
    ns, _ = publishers(inventory)
    db.execute("update console_connection_configs set method='unconfigured'")
    db.execute('delete from console_game_assignments')
    with pytest.raises(ns['AppError']) as error:
        ns['_publish_console']('c')
    assert 'Publicação bloqueada' in error.value.message


def blocked(db, ns):
    """Mensagem real da publicação recusada no console 'c' (card #332)."""
    with pytest.raises(ns['AppError']) as error:
        ns['game_offerings'].require_publishable(db, 'c')
    assert error.value.code == 'no_recognized_games'
    assert error.value.status == 409
    return error.value.message


def only_approved(db):
    db.execute("delete from console_game_assignments where game_id='hidden'")


def test_blocked_without_any_linked_game(inventory):
    db, ns = inventory
    db.execute('delete from console_game_assignments')
    message = blocked(db, ns)
    assert 'nenhum jogo' in message and 'Vínculo de jogos' in message
    assert 'Aprovado' not in message


def test_blocked_by_draft_game_names_it_and_the_catalog(inventory):
    db, ns = inventory
    only_approved(db)
    db.execute("update games set status='draft'")
    message = blocked(db, ns)
    assert 'em rascunho' in message and 'no Catálogo: Aprovado' in message
    assert 'Detectar jogo' not in message and 'Vínculo de jogos' not in message


@pytest.mark.parametrize('status', ['unpublished', 'archived'])
def test_blocked_by_game_out_of_catalog(inventory, status):
    db, ns = inventory
    only_approved(db)
    db.execute('update games set status=%s', (status,))
    assert 'publique novamente no Catálogo: Aprovado' in blocked(db, ns)


@pytest.mark.parametrize('mutation', [
    "update console_game_assignments set status='cancelled'",
    "update console_game_assignments set ends_at='2026-01-01'",
])
def test_blocked_by_cancelled_or_expired_link(inventory, mutation):
    db, ns = inventory
    only_approved(db)
    db.execute(mutation)
    message = blocked(db, ns)
    assert 'vincule novamente em "Vínculo de jogos": Aprovado' in message
    assert 'Catálogo' not in message and 'Detectar jogo' not in message


def test_blocked_by_link_waiting_approval(inventory):
    db, ns = inventory
    only_approved(db)
    db.execute("update console_game_assignments set status='pending_review'")
    assert 'aprovar o vínculo: Aprovado' in blocked(db, ns)


def test_blocked_without_approved_recognition(inventory):
    db, ns = inventory
    only_approved(db)
    db.execute('update game_launch_scripts set detection_approved_at=null')
    message = blocked(db, ns)
    assert '"Detectar jogo no console" e aprove: Aprovado' in message
    assert 'Atualizar jogos instalados' not in message


@pytest.mark.parametrize('mutation', [
    'delete from psapp_inventory_snapshots',
    "update psapp_inventory_snapshots set captured_at='2026-12-01T23:55:00+00:00'",
    "update psapp_inventory_snapshots set codes='[]'",
])
def test_blocked_by_missing_or_stale_psn_inventory(inventory, mutation):
    db, ns = inventory
    ps5_inventory(db)
    only_approved(db)
    db.execute(mutation)
    message = blocked(db, ns)
    assert 'atualize os jogos instalados e tente de novo: Aprovado' in message
    assert 'Detectar jogo' not in message


def test_blocked_real_case_lists_each_game_with_its_own_path(inventory):
    """Card #332: reconhecido porém em rascunho; o publicado com vínculo cancelado e sem reconhecimento."""
    db, ns = inventory
    db.execute("update games set status='draft' where id='approved'")
    db.execute("update console_game_assignments set status='cancelled' where game_id='hidden'")
    message = blocked(db, ns)
    assert 'Para liberar pelo menos um jogo' in message and 'no Catálogo: Aprovado' in message
    # Há vínculo vigente: o histórico cancelado não polui a mensagem.
    assert 'Oculto' not in message


def test_blocked_message_ignores_other_consoles_and_deleted_games(inventory):
    db, ns = inventory
    only_approved(db)
    db.execute('update game_launch_scripts set detection_approved_at=null')
    db.execute("insert into games (id,title,status) values ('alheio','Jogo de outro dono','draft')")
    db.execute("insert into games (id,title,status,deleted_at) values ('apagado','Jogo apagado','published','x')")
    db.execute("insert into console_game_assignments values ('x','other','alheio','cancelled','2027'),"
               " ('y','c','apagado','active','2027')")
    message = blocked(db, ns)
    assert 'outro dono' not in message and 'apagado' not in message


def test_blocked_message_limits_long_name_lists(inventory):
    db, ns = inventory
    db.execute('delete from console_game_assignments')
    for n in range(5):
        db.execute('insert into games (id,title,status) values (%s,%s,%s)', (f'g{n}', f'Jogo {n}', 'draft'))
        db.execute('insert into console_game_assignments values (%s,%s,%s,%s,%s)', (f'a{n}', 'c', f'g{n}', 'active', '2027'))
    message = blocked(db, ns)
    assert 'Jogo 0, Jogo 1, Jogo 2 e mais 2' in message and 'Jogo 3' not in message


def test_blocked_history_is_listed_only_without_a_current_link(inventory):
    db, ns = inventory
    db.execute("update console_game_assignments set status='cancelled'")
    message = blocked(db, ns)
    assert 'vincule novamente em "Vínculo de jogos": Aprovado, Oculto' in message


@pytest.mark.parametrize('owner,expected', [
    (False, 'a equipe precisa aprovar em "Detectar jogo no console": Aprovado'),
    (True, 'reconhecimento enviado, aguarde a aprovação da equipe: Aprovado'),
])
def test_blocked_by_recognition_waiting_approval(inventory, owner, expected):
    db, ns = inventory
    only_approved(db)
    db.execute('update consoles set is_published=false')
    db.execute("update game_launch_scripts set detection_approved_at=null, detection_submitted_at='sent'")
    message = ns['game_offerings'].publication_games(db, 'c', owner=owner)['blocker']
    assert expected in message and 'sem reconhecimento' not in message


@pytest.mark.parametrize('mutation', [
    "update psn_accounts set status='expired'",
    "update ps5_console_selections set invalidated_at='revoked'",
    "update psapp_links set state='revoked'",
])
def test_blocked_by_psn_link_or_selection(inventory, mutation):
    db, ns = inventory
    ps5_inventory(db)
    only_approved(db)
    db.execute(mutation)
    message = blocked(db, ns)
    expected = ('vínculo do PlayStation App ausente ou cancelado, refaça o vínculo e selecione o PS5'
                if "state='revoked'" in mutation else 'confira o vínculo da conta PSN e a seleção do PS5')
    assert f'{expected} em "Conexão e transmissão": Aprovado' in message
    assert 'atualize os jogos instalados' not in message


def test_blocked_owner_console_refused_before_recognition_check(inventory, monkeypatch):
    """Card #332 em console de proprietário: rascunho e vínculo cancelado são recusados antes, com o motivo."""
    db, _ = inventory
    ns, owner_ns = publishers(inventory)
    policy = SimpleNamespace(require_network_test=lambda row: None)
    monkeypatch.setitem(__import__('sys').modules, 'app.routers.owner', policy)
    ns.update(__package__='app.routers', __name__='app.routers.admin')
    db.execute('alter table console_game_assignments add column starts_at text')
    db.execute("update consoles set is_published=false, owner_user_id='owner'")
    db.execute("insert into owner_console_rates values ('c',false)")
    db.execute("update games set status='draft' where id='approved'")
    db.execute("update console_game_assignments set status='cancelled' where game_id='hidden'")
    with pytest.raises(ns['AppError']) as error:
        owner_ns['owner_publish']('c', SimpleNamespace(user_id='owner'))
    assert error.value.code == 'game_pending_review'
    assert 'aguarde a equipe publicar: Aprovado' in error.value.message
    assert 'Catálogo:' not in error.value.message
    report = ns['game_offerings'].publication_games(db, 'c', owner=True)
    assert report['blocker'] == error.value.message


def test_no_blocker_when_publishable_or_simulated_house_console(inventory):
    db, ns = inventory
    assert 'blocker' not in ns['game_offerings'].publication_games(db, 'c')
    db.execute('delete from console_game_assignments')
    db.execute("update console_connection_configs set method='simulated'")
    assert 'blocker' not in ns['game_offerings'].publication_games(db, 'c')


def test_blocker_is_built_only_for_unpublished_console_that_asks(inventory):
    db, ns = inventory
    db.execute('delete from game_launch_scripts')
    report = ns['game_offerings'].publication_games
    assert 'blocker' not in report(db, 'c')   # publicado
    db.execute('update consoles set is_published=false')
    assert 'blocker' not in report(db, 'c', explain=False)
    db.queries.clear()
    blocked(db, ns)
    assert sum('a.ends_at>%s in_period' in query for query in db.queries) == 1
