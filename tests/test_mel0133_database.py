"""Isolated PostgreSQL integration. Never imports app/main or production config.

Requires MEL0133_TEST_DSN, with a loopback host and a dedicated mel0133_*_test DB.
Only the isolated test database's public schema is recreated.
"""
import os
from pathlib import Path
import sys
import unittest
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from app.services import spectator_authority as authority
from app.services.spectators import Denied

DSN = os.getenv('MEL0133_TEST_DSN')


@unittest.skipUnless(DSN, 'Dedicated QA database not configured')
class Database(unittest.TestCase):
    def connect(self):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg.conninfo import conninfo_to_dict
        info = conninfo_to_dict(DSN)
        name = info.get('dbname', '')
        if (info.get('host') != '127.0.0.1' or not name.startswith('mel0133_') or not name.endswith('_test')
                or info.get('port') == '5432'):
            raise RuntimeError('Unsafe QA database refused')
        return psycopg.connect(DSN, row_factory=dict_row)

    def setUp(self):
        from psycopg.types.json import Jsonb
        self.device, self.console, self.viewer, self.player, self.queue, self.playing, self.session, self.game = [uuid4() for _ in range(8)]
        with self.connect() as c:
            c.execute('drop schema public cascade; create schema public')
            c.execute('''create table users(id uuid primary key,status text,deleted_at timestamptz);
                create table physical_console_devices(id uuid primary key);
                create table platforms(id uuid primary key,code text unique not null);
                create table consoles(id uuid primary key,physical_device_id uuid references physical_console_devices,
                    platform_id uuid not null references platforms,deleted_at timestamptz);
                create table reservations(id uuid primary key,user_id uuid references users,
                    console_id uuid references consoles,game_id uuid,mode text,status text,starts_at timestamptz,ends_at timestamptz, rescheduled_from uuid references reservations);
                create table game_sessions(id uuid primary key,reservation_id uuid references reservations,
                    user_id uuid references users,console_id uuid references consoles,status text,
                    contract_starts_at timestamptz,contract_ends_at timestamptz,console_video_generation int);
                create table console_preparations(reservation_id uuid primary key,console_id uuid,status text,
                    attempt_until timestamptz);
                create table global_settings(key text primary key,value jsonb);
                create table audit_logs(id bigint generated always as identity primary key,
                    source text,action text,table_name text,record_id text,actor_user_id uuid,
                    details jsonb not null default '{}'::jsonb)''')
            c.execute('''do $$ begin
                if not exists(select 1 from pg_roles where rolname='anon') then create role anon nologin; end if;
                if not exists(select 1 from pg_roles where rolname='authenticated') then create role authenticated nologin; end if;
                end $$;
                alter default privileges in schema public grant select,insert,update,delete on tables to anon,authenticated''')
            for name in ('099_spectator_preference.sql', '100_spectator_grants.sql','101_spectator_outbox_retry.sql',
                         '102_spectator_screen_guard.sql', '106_spectator_agent_generation.sql',
                         '131_spectator_preparation_authority.sql'):
                c.execute((ROOT / 'backend/migrations' / name).read_text(encoding='utf-8'))
            c.execute('insert into users values (%s,\'active\',null),(%s,\'active\',null)', (self.viewer, self.player))
            c.execute('insert into physical_console_devices values (%s)', (self.device,))
            platform = uuid4()
            c.execute("insert into platforms values (%s,'PS5'),(%s,'PS4')", (platform, uuid4()))
            c.execute('insert into consoles(id,physical_device_id,platform_id) values (%s,%s,%s)', (self.console, self.device, platform))
            for rid, uid, status, start in ((self.queue, self.viewer, 'confirmed', '10 minutes'),
                                             (self.playing, self.player, 'active', '-10 minutes')):
                c.execute('''insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
                    values(%s,%s,%s,%s,'queue',%s,clock_timestamp()+%s::interval,clock_timestamp()+interval '30 minutes')''',
                    (rid,uid,self.console,self.game,status,start))
            c.execute('''insert into game_sessions(id,reservation_id,user_id,console_id,status,contract_starts_at,
                contract_ends_at,console_video_generation) values(%s,%s,%s,%s,'active',clock_timestamp()-interval '10 minutes',
                clock_timestamp()+interval '10 minutes',1)''', (self.session,self.playing,self.player,self.console))
            c.execute("insert into global_settings values ('spectator_mode_enabled','true')")
            c.execute('insert into global_settings values (\'spectator_console_ids\',%s)', (Jsonb([str(self.console)]),))
            c.execute("insert into global_settings values ('screen_guard_enabled','true')")
            c.execute('update game_sessions set agent_video_generation=1,agent_video_observed_at=clock_timestamp()')

    def test_card581_inert_preparation_preserves_existing_grant(self):
        # A waiting preparation is not a physical claim, even on repeated updates.
        with self.connect() as c:
            token, grant = authority.issue(c, self.viewer, self.queue)
        other = uuid4()
        with self.connect() as c:
            c.execute("""insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
                values(%s,%s,%s,%s,'queue','confirmed',clock_timestamp()+interval '20 minutes',clock_timestamp()+interval '1 hour')""",
                (other,self.player,self.console,self.game))
            c.execute("insert into console_preparations(reservation_id,console_id,status) values(%s,%s,'pending')", (other,self.console))
            self.assertIsNone(c.execute('select revoked_at from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoked_at'])
            c.execute("update console_preparations set status='pending' where reservation_id=%s", (other,))
            self.assertIsNone(c.execute('select revoked_at from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoked_at'])
            with self.assertRaises(Denied): authority.eligible(c,self.viewer,self.queue)
            self.assertEqual(authority.validate(c,self.viewer,self.queue,token)['id'], grant['id'])
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 0)
        self.assertEqual(self.renew(token), {'ok': True})
        with self.connect() as c:
            c.execute("update console_preparations set attempt_until=clock_timestamp()+interval '1 minute' where reservation_id=%s", (other,))
            self.assertEqual(c.execute('select revoke_reason from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoke_reason'], 'preparation')
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 1)

    def test_card581_inert_update_preserves_existing_grant(self):
        other = uuid4()
        with self.connect() as c:
            c.execute("""insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
                values(%s,%s,%s,%s,'queue','confirmed',clock_timestamp()+interval '20 minutes',clock_timestamp()+interval '1 hour')""",
                (other,self.player,self.console,self.game))
            c.execute("insert into console_preparations(reservation_id,console_id,status) values(%s,%s,'failed')", (other,self.console))
            token, grant = authority.issue(c,self.viewer,self.queue)
        with self.connect() as c:
            c.execute("update console_preparations set status='pending' where reservation_id=%s", (other,))
            self.assertIsNone(c.execute('select revoked_at from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoked_at'])
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 0)
            with self.assertRaises(Denied): authority.eligible(c,self.viewer,self.queue)
            self.assertEqual(authority.validate(c,self.viewer,self.queue,token)['id'], grant['id'])
        self.assertEqual(self.renew(token), {'ok': True})

    def test_card581_actual_preparation_revokes_only_its_device(self):
        other_device, other_console, other_reservation = uuid4(), uuid4(), uuid4()
        with self.connect() as c:
            platform = c.execute('select platform_id from consoles where id=%s', (self.console,)).fetchone()['platform_id']
            c.execute('insert into physical_console_devices values (%s)', (other_device,))
            c.execute('insert into consoles(id,physical_device_id,platform_id) values (%s,%s,%s)', (other_console,other_device,platform))
            c.execute("""insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
                values(%s,%s,%s,%s,'queue','confirmed',clock_timestamp()+interval '20 minutes',clock_timestamp()+interval '1 hour')""",
                (other_reservation,self.player,other_console,self.game))
            token, grant = authority.issue(c,self.viewer,self.queue)
        with self.connect() as c:
            c.execute("insert into console_preparations(reservation_id,console_id,status,attempt_until) values(%s,%s,'pending',clock_timestamp()+interval '1 minute')", (other_reservation,other_console))
            self.assertIsNone(c.execute('select revoked_at from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoked_at'])
            self.assertEqual(authority.validate(c,self.viewer,self.queue,token)['id'], grant['id'])
            c.execute("insert into console_preparations(reservation_id,console_id,status,attempt_until) values(%s,%s,'pending',clock_timestamp()+interval '1 minute')", (self.playing,self.console))
            self.assertEqual(c.execute('select revoke_reason from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoke_reason'], 'preparation')
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 1)

    def test_card581_ready_transition_on_alias_revokes(self):
        alias, other = uuid4(), uuid4()
        with self.connect() as c:
            platform = c.execute('select platform_id from consoles where id=%s', (self.console,)).fetchone()['platform_id']
            c.execute('insert into consoles(id,physical_device_id,platform_id) values (%s,%s,%s)', (alias,self.device,platform))
            c.execute("""insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
                values(%s,%s,%s,%s,'queue','confirmed',clock_timestamp()+interval '20 minutes',clock_timestamp()+interval '1 hour')""",
                (other,self.player,alias,self.game))
            c.execute("insert into console_preparations(reservation_id,console_id,status) values(%s,%s,'failed')", (other,alias))
            _, grant = authority.issue(c,self.viewer,self.queue)
        with self.connect() as c:
            c.execute("update console_preparations set status='ready' where reservation_id=%s", (other,))
            self.assertEqual(c.execute('select revoke_reason from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoke_reason'], 'preparation')
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 1)

    def other_reservation(self, conn, user=None, console=None, start='20 minutes', end='1 hour', status='confirmed'):
        rid = uuid4()
        conn.execute("""insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
            values(%s,%s,%s,%s,'queue',%s,clock_timestamp()+%s::interval,clock_timestamp()+%s::interval)""",
            (rid, user or self.player, console or self.console, self.game, status, start, end))
        return rid

    def effective_preparation(self, conn, rid, console=None):
        conn.execute("""insert into console_preparations(reservation_id,console_id,status,attempt_until)
            values(%s,%s,'pending',clock_timestamp()+interval '1 minute')""", (rid, console or self.console))

    def wait_blocked(self, waiter, holder, future=None):
        """Só libera depois que o PostgreSQL mostra `waiter` parado em uma trava de `holder`."""
        from time import monotonic, sleep
        limit = monotonic() + 5
        with self.connect() as c:
            c.autocommit = True
            while monotonic() < limit:
                if c.execute('select %s::int = any(pg_blocking_pids(%s::int)) v', (holder, waiter)).fetchone()['v']:
                    return
                if future is not None and future.done():
                    break
                sleep(.02)
        self.fail('a segunda transação não ficou bloqueada pela primeira')

    def run_blocked(self, first, second):
        """`first` fica com a transação aberta até `second` aparecer bloqueada por ela."""
        from threading import Event
        from queue import Queue
        ready, release, pids = Event(), Event(), Queue()
        def holder():
            with self.connect() as c:
                result = first(c)
                pids.put(c.info.backend_pid)
                ready.set()
                if not release.wait(10): raise RuntimeError('test timed out')
            return result
        def waiter():
            with self.connect() as c:
                c.execute("set local lock_timeout='8s'")
                pids.put(c.info.backend_pid)
                return second(c)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(holder)
            try:
                if not ready.wait(5):
                    a.result(timeout=1)
                    self.fail('a primeira transação não ficou pronta')
                holder_pid = pids.get(timeout=5)
                b = pool.submit(waiter)
                self.wait_blocked(pids.get(timeout=5), holder_pid, b)
            finally:
                release.set()
            return a.result(timeout=10), b.result(timeout=10)

    def test_card581_concurrent_preparation_and_admission_are_serialized(self):
        with self.connect() as c:
            other = self.other_reservation(c)
        def admission(c):
            try:
                authority.issue(c,self.viewer,self.queue)
            except Denied: return 'denied'
            return 'issued'
        _, outcome = self.run_blocked(lambda c: self.effective_preparation(c, other), admission)
        self.assertEqual(outcome, 'denied')
        with self.connect() as c:
            self.assertEqual(c.execute('select count(*) n from spectator_grants').fetchone()['n'], 0)

    def test_card581_claim_racing_issued_grant_revokes_it(self):
        with self.connect() as c:
            other = self.other_reservation(c)
        (_, grant), _ = self.run_blocked(lambda c: authority.issue(c,self.viewer,self.queue),
                                         lambda c: self.effective_preparation(c, other))
        with self.connect() as c:
            self.assertEqual(c.execute('select revoke_reason from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoke_reason'], 'preparation')
            self.assertEqual(c.execute('select count(*) n from spectator_revocations where grant_id=%s', (grant['id'],)).fetchone()['n'], 1)

    def test_card581_console_lock_precedes_physical_admission_lock(self):
        from threading import Event
        other = uuid4()
        with self.connect() as c:
            c.execute("""insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
                values(%s,%s,%s,%s,'queue','confirmed',clock_timestamp()+interval '20 minutes',clock_timestamp()+interval '1 hour')""",
                (other,self.player,self.console,self.game))
        console_locked, admission_entered = Event(), Event()
        class ObservedConnection:
            def __init__(self, conn): self.conn = conn
            def execute(self, sql, *args):
                if 'select id from consoles where physical_device_id=' in sql:
                    admission_entered.set()
                return self.conn.execute(sql, *args)
        def prepare():
            with self.connect() as c:
                c.execute("set local lock_timeout='3s'")
                c.execute('select id from consoles where id=%s for update', (self.console,))
                console_locked.set()
                if not admission_entered.wait(5): raise RuntimeError('admission did not reach console lock')
                self.effective_preparation(c, other)
        def issue():
            if not console_locked.wait(5): raise RuntimeError('console lock timeout')
            try:
                with self.connect() as c:
                    c.execute("set local lock_timeout='3s'")
                    authority.issue(ObservedConnection(c),self.viewer,self.queue)
            except Denied: return 'denied'
            return 'issued'
        with ThreadPoolExecutor(max_workers=2) as pool:
            p, a = pool.submit(prepare), pool.submit(issue)
            p.result(timeout=10)
            self.assertEqual(a.result(timeout=10), 'denied')

    def revoked(self, conn):
        return {r['id']: r['revoke_reason'] for r in conn.execute(
            'select id,revoke_reason from spectator_grants where revoked_at is not null').fetchall()}

    def second_viewer(self, conn):
        from psycopg.types.json import Jsonb
        viewer = uuid4()
        conn.execute("insert into users(id,status) values(%s,'active')", (viewer,))
        conn.execute("insert into global_settings values('spectator_max_per_console',%s)", (Jsonb(2),))
        return viewer, self.other_reservation(conn, viewer, start='15 minutes')

    def test_card581_expired_and_failed_preparation_preserve_every_grant(self):
        with self.connect() as c:
            viewer, queue = self.second_viewer(c)
            other = self.other_reservation(c)
        with self.connect() as c: token, first = authority.issue(c,self.viewer,self.queue)
        with self.connect() as c: _, second = authority.issue(c,viewer,queue)
        with self.connect() as c:
            c.execute("""insert into console_preparations(reservation_id,console_id,status,attempt_until)
                values(%s,%s,'pending',clock_timestamp()-interval '1 minute')""", (other,self.console))
            c.execute("update console_preparations set status='failed', attempt_until=null where reservation_id=%s", (other,))
            self.assertEqual(self.revoked(c), {})
        self.assertEqual(self.renew(token), {'ok': True})
        with self.connect() as c:
            c.execute("""update console_preparations set status='pending',
                attempt_until=clock_timestamp()+interval '1 minute' where reservation_id=%s""", (other,))
            self.assertEqual(self.revoked(c), {first['id']: 'preparation', second['id']: 'preparation'})
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 2)

    def test_card581_own_inert_update_revokes_only_own_grant(self):
        with self.connect() as c:
            viewer, queue = self.second_viewer(c)
            c.execute("insert into console_preparations(reservation_id,console_id,status) values(%s,%s,'failed')", (self.queue,self.console))
        with self.connect() as c: _, first = authority.issue(c,self.viewer,self.queue)
        with self.connect() as c: authority.issue(c,viewer,queue)
        with self.connect() as c:
            c.execute("update console_preparations set status='pending' where reservation_id=%s", (self.queue,))
            self.assertEqual(self.revoked(c), {first['id']: 'preparation'})
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 1)

    def test_card581_own_inert_preparation_racing_admission_is_denied_on_revalidation(self):
        # Escrita inerte não trava o aparelho: a concessão que escapa morre na revalidação.
        with self.connect() as writer:
            writer.execute("insert into console_preparations(reservation_id,console_id,status) values(%s,%s,'pending')", (self.queue,self.console))
            with self.connect() as c:
                c.execute("set local lock_timeout='1s'")
                token, _ = authority.issue(c,self.viewer,self.queue)
        with self.connect() as c:
            with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)

    def test_card581_ready_preparation_of_other_reservation_denies_admission(self):
        with self.connect() as c:
            other = self.other_reservation(c)
            c.execute("insert into console_preparations(reservation_id,console_id,status) values(%s,%s,'ready')", (other,self.console))
            with self.assertRaises(Denied): authority.issue(c,self.viewer,self.queue)

    def test_card581_moving_preparation_revokes_old_device_only_if_it_occupied_it(self):
        for status, attempt, expected in (('pending', '1 minute', True), ('ready', None, True),
                                          ('pending', '-1 minute', False), ('pending', None, False)):
            with self.subTest(status=status, attempt=attempt):
                self.setUp()
                device, console = uuid4(), uuid4()
                with self.connect() as c:
                    platform = c.execute('select platform_id from consoles where id=%s', (self.console,)).fetchone()['platform_id']
                    c.execute('insert into physical_console_devices values (%s)', (device,))
                    c.execute('insert into consoles(id,physical_device_id,platform_id) values (%s,%s,%s)', (console,device,platform))
                    other = self.other_reservation(c)
                    c.execute("""insert into console_preparations(reservation_id,console_id,status,attempt_until)
                        values(%s,%s,%s,clock_timestamp()+%s::interval)""", (other,self.console,status,attempt))
                    # Concessão criada direto: a admissão negaria com este preparo vivo.
                    grant = uuid4()
                    c.execute("""insert into spectator_grants(id,token_hash,user_id,reservation_id,console_id,
                        physical_device_id,session_id,media_generation,expires_at)
                        values (%s,%s,%s,%s,%s,%s,%s,1,clock_timestamp()+interval '30 seconds')""",
                        (grant, uuid4().hex*2, self.viewer, self.queue, self.console, self.device, self.session))
                with self.connect() as c:
                    c.execute("""update console_preparations set console_id=%s,status='failed',attempt_until=null
                        where reservation_id=%s""", (console,other))
                    self.assertEqual(grant in self.revoked(c), expected)

    def test_card581_disabled_spectator_takes_no_admission_lock(self):
        with self.connect() as c:
            c.execute("update global_settings set value='false' where key='spectator_mode_enabled'")
        with self.connect() as held:
            held.execute('select id from consoles for update')
            held.execute('select id from physical_console_devices for update')
            with self.connect() as c:
                c.execute("set local lock_timeout='1s'")
                with self.assertRaises(Denied): authority.issue(c,self.viewer,self.queue)

    def test_card581_admission_allows_foreign_keys_to_device(self):
        with self.connect() as holder:
            authority.issue(holder,self.viewer,self.queue)
            with self.connect() as c:
                c.execute("set local lock_timeout='1s'")
                c.execute("""insert into consoles(id,physical_device_id,platform_id)
                    select %s,%s,platform_id from consoles where id=%s""", (uuid4(),self.device,self.console))

    def test_card581_admission_survives_device_then_console_writer(self):
        # Ordem de invalidate_profile_device (070): aparelho e depois consoles.
        self.lock_cycle(
            lambda c: c.execute('update physical_console_devices set id=id where id=%s', (self.device,)),
            lambda c: c.execute('update consoles set deleted_at=null where id=%s', (self.console,)))

    def test_card581_admission_survives_console_holder_referencing_viewer(self):
        # Reserva do mesmo usuário: console FOR UPDATE e depois FK para users.
        self.lock_cycle(
            lambda c: c.execute('select id from consoles where id=%s for update', (self.console,)),
            lambda c: self.other_reservation(c, self.viewer, start='2 hours', end='3 hours'))

    def lock_cycle(self, take, then):
        """Outra transação trava, espera a admissão parar nela (ou passar) e segue."""
        from concurrent.futures import TimeoutError as Pending
        from queue import Queue
        pids = Queue()
        def admission():
            with self.connect() as c:
                c.execute("set local lock_timeout='8s'")
                pids.put(c.info.backend_pid)
                return authority.issue(c,self.viewer,self.queue)[1]
        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.connect() as writer:
                writer.execute("set local lock_timeout='8s'")
                take(writer)
                future = pool.submit(admission)
                pid = pids.get(timeout=5)
                try:
                    future.result(timeout=.1)
                except Pending:
                    self.wait_blocked(pid, writer.info.backend_pid, future)
                then(writer)
            self.assertIsNotNone(future.result(timeout=10))

    def preparation_schema(self):
        """Colunas, FKs e guards reais (074) usados por expire_due, _fail e pela reserva."""
        source = (ROOT / 'backend/migrations/074_multi_game_physical_booking.sql').read_text(encoding='utf-8')
        with self.connect() as c:
            c.execute("""alter table users add column username text default 'synthetic';
                alter table physical_console_devices add column revision bigint not null default 0;
                alter table consoles add column code text default 'QA', add column name text default 'QA';
                create table games(id uuid primary key,title text,slug text);
                alter table reservations add column code text default 'SYNTHETIC', add column blocked_until timestamptz,
                    add column hold_expires_at timestamptz, add column created_at timestamptz default clock_timestamp(),
                    add column confirmed_at timestamptz, add column resolution_notes text;
                update reservations set blocked_until=ends_at;
                alter table console_preparations alter column status set default 'pending',
                    add column attempts int not null default 0, add column id uuid default gen_random_uuid(),
                    add column created_at timestamptz default clock_timestamp(), add column last_message text,
                    add column failed_at timestamptz, add column incident_id uuid,
                    add foreign key(console_id) references consoles,
                    add foreign key(reservation_id) references reservations;
                create table service_incidents(id uuid primary key default gen_random_uuid(),
                    console_id uuid references consoles,reservation_id uuid references reservations,
                    kind text,description text)""")
            c.execute(source[source.index('create or replace function public.physical_reservation_available'):])
            c.execute((ROOT / 'backend/migrations/133_preparation_cleanup_receipts.sql').read_text(encoding='utf-8'))
            c.execute("""create trigger reservations_physical_guard before insert or update on reservations
                for each row execute function public.guard_physical_reservation();
                create trigger preparations_physical_guard before insert or update on console_preparations
                for each row execute function public.guard_physical_runtime()""")

    def expiry_patches(self, **extra):
        from contextlib import ExitStack
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from app.services import preparation
        stack = ExitStack()
        def recompute(conn, console_id):
            conn.execute('select id from consoles where id=%s for update', (console_id,))
        for target, name, replacement in (
                (preparation, 'deadline', lambda *a: datetime.now(timezone.utc) - timedelta(seconds=1)),
                (preparation.agent_audit, 'record', lambda *a, **k: None),
                (preparation.notifications, 'notify', lambda *a, **k: None),
                (preparation, 'notify_staff', lambda *a, **k: None),
                (preparation.scheduling, 'recompute_queue', recompute),
                *((preparation, key, value) for key, value in extra.items())):
            stack.enter_context(patch.object(target, name, replacement))
        return stack

    def expire(self, conn, rid):
        from datetime import datetime, timezone
        from app.services import preparation
        return preparation.expire_due(conn, rid, datetime.now(timezone.utc))

    def book(self, conn):
        rid = self.other_reservation(conn, start='2 hours', end='3 hours')
        conn.execute('update reservations set blocked_until=ends_at where id=%s', (rid,))
        return 'booked'

    def test_card581_real_failure_of_other_reservation_keeps_grant_renewable(self):
        self.preparation_schema()
        with self.connect() as c:
            other = self.other_reservation(c, start='-2 hours', end='-1 hour')
            token, grant = authority.issue(c,self.viewer,self.queue)
        with self.expiry_patches(), self.connect() as c:
            self.assertTrue(self.expire(c, other))
        self.assertEqual(self.renew(token), {'ok': True})
        with self.connect() as c:
            self.assertEqual(self.revoked(c), {})
            self.assertEqual(c.execute('select status from console_preparations where reservation_id=%s', (other,)).fetchone()['status'], 'failed')

    def test_card581_expire_due_does_not_deadlock_booking_that_holds_console(self):
        from queue import Queue
        self.preparation_schema()
        with self.connect() as c:
            other = self.other_reservation(c, start='-2 hours', end='-1 hour')
        pids = Queue()
        def expiry():
            with self.connect() as c:
                c.execute("set local lock_timeout='8s'")
                pids.put(c.info.backend_pid)
                return self.expire(c, other)
        with self.expiry_patches(), ThreadPoolExecutor(max_workers=1) as pool:
            with self.connect() as booking:
                booking.execute("set local lock_timeout='8s'")
                booking.execute('select id from consoles where id=%s for update', (self.console,))
                future = pool.submit(expiry)
                self.wait_blocked(pids.get(timeout=5), booking.info.backend_pid, future)
                self.assertEqual(self.book(booking), 'booked')
            self.assertTrue(future.result(timeout=10))

    def test_card581_booking_waits_for_expire_due_that_inserted_the_preparation(self):
        from threading import Event
        from queue import Queue
        from app.services import preparation
        self.preparation_schema()
        with self.connect() as c:
            other = self.other_reservation(c, start='-2 hours', end='-1 hour')
        inserted, release, pids = Event(), Event(), Queue()
        original = preparation._timeout_message
        def pause(p):
            inserted.set()
            if not release.wait(10): raise RuntimeError('test timed out')
            return original(p)
        def expiry():
            with self.connect() as c:
                c.execute("set local lock_timeout='8s'")
                pids.put(c.info.backend_pid)
                return self.expire(c, other)
        def booking():
            with self.connect() as c:
                c.execute("set local lock_timeout='8s'")
                pids.put(c.info.backend_pid)
                c.execute('select id from consoles where id=%s for update', (self.console,))
                return self.book(c)
        with self.expiry_patches(_timeout_message=pause), ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(expiry)
            try:
                self.assertTrue(inserted.wait(5))
                holder = pids.get(timeout=5)
                second = pool.submit(booking)
                self.wait_blocked(pids.get(timeout=5), holder, second)
            finally:
                release.set()
            self.assertTrue(first.result(timeout=10))
            self.assertEqual(second.result(timeout=10), 'booked')

    def test_card581_physical_guard_rejects_claim_during_active_session(self):
        from psycopg.errors import ExclusionViolation
        other = uuid4()
        source = (ROOT / 'backend/migrations/074_multi_game_physical_booking.sql').read_text(encoding='utf-8')
        start = source.index('create or replace function public.guard_physical_runtime()')
        end = source.index('end $$;', start) + len('end $$;')
        with self.connect() as c:
            c.execute('alter table physical_console_devices add column revision integer not null default 0')
            c.execute("create function public.physical_reservation_available(uuid) returns boolean language sql as 'select true'")
            c.execute(source[start:end])
            c.execute("create trigger preparations_physical_guard before insert or update on console_preparations for each row execute function public.guard_physical_runtime()")
            c.execute("""insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
                values(%s,%s,%s,%s,'queue','confirmed',clock_timestamp()+interval '20 minutes',clock_timestamp()+interval '1 hour')""",
                (other,self.player,self.console,self.game))
            _, grant = authority.issue(c,self.viewer,self.queue)
        with self.connect() as c:
            c.execute("insert into console_preparations(reservation_id,console_id,status) values(%s,%s,'pending')", (other,self.console))
        with self.assertRaises(ExclusionViolation):
            with self.connect() as c:
                c.execute("update console_preparations set attempt_until=clock_timestamp()+interval '1 minute' where reservation_id=%s", (other,))
        with self.connect() as c:
            self.assertIsNone(c.execute('select revoked_at from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoked_at'])
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 0)

    def test_card581_migration_is_idempotent_and_reversible(self):
        sql = (ROOT / 'backend/migrations/131_spectator_preparation_authority.sql').read_text(encoding='utf-8')
        with self.connect() as c:
            c.execute(sql)
            c.execute(sql)
            c.execute("""drop trigger spectator_preparation_changed on console_preparations;
                create trigger spectator_preparation_changed before insert or update on console_preparations
                for each row execute function public.spectator_authority_changed();
                drop function public.spectator_preparation_authority_changed()""")
            token, grant = authority.issue(c,self.viewer,self.queue)
            c.execute("insert into console_preparations(reservation_id,console_id,status) values(%s,%s,'pending')", (self.playing,self.console))
            self.assertEqual(c.execute('select revoke_reason from spectator_grants where id=%s', (grant['id'],)).fetchone()['revoke_reason'], 'preparation')

    def test_card349_runtime_generation_is_independent_from_player_epoch(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        with self.connect() as c:
            c.execute('update game_sessions set agent_video_generation=null,agent_video_observed_at=null')
            with self.assertRaises(Denied):
                authority.issue(c, self.viewer, self.queue)
            session = c.execute('select * from game_sessions where id=%s for update', (self.session,)).fetchone()
            data = dict(session_id=str(self.session), session_active=True, streaming=True,
                        media_readiness_v1=True, video_generation=0)
            authority.confirm_generation(c, session, data, now)
            token, grant = authority.issue(c, self.viewer, self.queue)
            self.assertEqual(grant['media_generation'], 0)
            self.assertEqual(authority.validate(c, self.viewer, self.queue, token)['id'], grant['id'])
            session = c.execute('select * from game_sessions where id=%s for update', (self.session,)).fetchone()
            self.assertEqual(session['console_video_generation'], 1)
            authority.confirm_generation(c, session, {**data, 'video_generation': 2}, now + timedelta(seconds=2))
            session = c.execute('select * from game_sessions where id=%s for update', (self.session,)).fetchone()
            authority.confirm_generation(c, session, data, now + timedelta(seconds=1))
            authority.confirm_generation(c, session, data, now + timedelta(seconds=3))
            self.assertEqual(c.execute('select agent_video_generation from game_sessions').fetchone()['agent_video_generation'], 2)
            with self.assertRaises(Denied):
                authority.validate(c, self.viewer, self.queue, token)
            self.assertEqual(c.execute('select revoke_reason from spectator_grants where id=%s',
                                      (grant['id'],)).fetchone()['revoke_reason'], 'agent_generation_changed')
            self.assertEqual(c.execute('select count(*) n from spectator_revocations where grant_id=%s',
                                      (grant['id'],)).fetchone()['n'], 1)

    def test_card349_deploy_before_migration_preserves_legacy_contract(self):
        with self.connect() as c:
            c.execute('alter table game_sessions drop column agent_video_generation cascade')
            c.execute('alter table game_sessions drop column agent_video_observed_at')
            token, grant = authority.issue(c, self.viewer, self.queue)
            self.assertEqual(grant['media_generation'], 1)
            self.assertEqual(authority.validate(c, self.viewer, self.queue, token)['id'], grant['id'])

    def test_screen_guard_off_revokes_and_denies_new_issuance(self):
        with self.connect() as c: token,_=authority.issue(c,self.viewer,self.queue)
        with self.connect() as c:
            c.execute("update global_settings set value='false' where key='screen_guard_enabled'")
        with self.connect() as c:
            with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
            with self.assertRaises(Denied): authority.issue(c,self.viewer,self.queue)
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'],1)

    def test_card347_atomic_validation_requires_latest_unguarded_consent(self):
        with self.connect() as c:
            c.execute("insert into global_settings values ('spectator_requires_screen_guard','false')")
            c.execute("update global_settings set value='false' where key='screen_guard_enabled'")
            for details, allowed in [({}, False),
                    ({'allowed': True, 'consent_version': '2:guard'}, False),
                    ({'allowed': True, 'consent_version': '2:unguarded'}, True),
                    ({'allowed': False, 'consent_version': '2:unguarded'}, False)]:
                from psycopg.types.json import Jsonb
                c.execute('''insert into audit_logs(source,action,table_name,record_id,actor_user_id,details)
                    values('app','spectator.preference','reservations',%s,%s,%s)''',
                    (str(self.playing), self.player, Jsonb(details)))
                if allowed:
                    token, grant = authority.issue(c, self.viewer, self.queue)
                    self.assertEqual(authority.validate(c,self.viewer,self.queue,token)['id'],grant['id'])
                else:
                    with self.assertRaises(Denied): authority.issue(c,self.viewer,self.queue)
                    if 'token' in locals():
                        with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)

    def test_card347_remote_database_latency_does_not_starve_agent_lease(self):
        """Real SQL + virtual WAN time + real monotonic lease, no network/console."""
        from contextlib import contextmanager
        from types import SimpleNamespace
        from unittest.mock import patch
        from consoleagent.spectators import PeerLease
        from app.services import spectator_transport
        with self.connect() as c:
            token, _ = authority.issue(c,self.viewer,self.queue)
        clock = [0.]
        lease = PeerLease(clock=lambda: clock[0])

        class RemoteConnection:
            def __init__(self, conn): self.conn = conn
            def execute(self, *args):
                clock[0] += .15  # bounded remote DB round trip
                return self.conn.execute(*args)

        @contextmanager
        def qa_tx():
            clock[0] += .15
            with self.connect() as c:
                yield RemoteConnection(c)
            clock[0] += .15

        def ref(*args):
            clock[0] += .3  # console reference + current policy
            return SimpleNamespace(method='synthetic')

        def renew(ref, action, payload):
            self.assertEqual(action,'renew')
            lease.renew_ms(payload['lease_ms'])  # cannot resurrect an expired peer
            return {'ok': True}

        with patch('app.core.db.tx',qa_tx),patch('app.services.consoles.console_ref',ref), \
             patch('app.gamebridge.get_adapter',return_value=SimpleNamespace(spectator_call=renew)), \
             patch.object(spectator_transport,'time',SimpleNamespace(monotonic=lambda:clock[0])):
            for _ in range(4):
                self.assertEqual(spectator_transport.renew(self.viewer,self.queue,token),{'ok':True})
                clock[0] += .7

    def test_card347_denial_diagnostics_expiry_scope_and_session_window(self):
        with self.connect() as c:
            token, grant = authority.issue(c,self.viewer,self.queue)
            self.assertEqual(authority.denial_reason(c,self.player,self.queue,token),'grant_ausente')
            # contract_starts_at changes do not trigger grant revocation; the
            # live window must independently deny, and be observable as such.
            c.execute("update game_sessions set contract_starts_at=clock_timestamp()+interval '1 minute' where id=%s", (self.session,))
            with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
            self.assertEqual(authority.denial_reason(c,self.viewer,self.queue,token),'janela_sessao')
            c.execute("update spectator_grants set created_at=clock_timestamp()-interval '10 seconds',expires_at=clock_timestamp()-interval '1 second' where id=%s", (grant['id'],))
            with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
            self.assertEqual(authority.denial_reason(c,self.viewer,self.queue,token),'grant_expirado')

    def test_card347_denial_diagnostics_current_unguarded_consent(self):
        with self.connect() as c:
            c.execute("insert into global_settings values ('spectator_requires_screen_guard','false')")
            c.execute("update global_settings set value='false' where key='screen_guard_enabled'")
            c.execute('''insert into audit_logs(source,action,table_name,record_id,actor_user_id,details)
                values('app','spectator.preference','reservations',%s,%s,
                    '{"allowed":true,"consent_version":"2:unguarded"}'::jsonb)''', (str(self.playing),self.player))
            token, _ = authority.issue(c,self.viewer,self.queue)
            c.execute('''insert into audit_logs(source,action,table_name,record_id,actor_user_id,details)
                values('app','spectator.preference','reservations',%s,%s,
                    '{"allowed":false,"consent_version":"2:unguarded"}'::jsonb)''', (str(self.playing),self.player))
            with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
            self.assertEqual(authority.denial_reason(c,self.viewer,self.queue,token),'consentimento_ausente')

    def test_card347_deleted_consoles_pruned_and_recreation_needs_permission(self):
        from psycopg.types.json import Jsonb
        from app.services import spectator_consoles
        removed, new = uuid4(), uuid4()
        with self.connect() as c:
            platform = c.execute("select id from platforms where code='PS5'").fetchone()['id']
            c.execute('''insert into consoles(id,physical_device_id,platform_id,deleted_at)
                values(%s,%s,%s,clock_timestamp()),(%s,%s,%s,null)''',
                (removed,self.device,platform,new,self.device,platform))
            c.execute("update global_settings set value=%s where key='spectator_console_ids'",
                      (Jsonb([str(removed),str(self.console)]),))
            spectator_consoles.prune_deleted(c)
            saved = c.execute("select value from global_settings where key='spectator_console_ids'").fetchone()['value']
            self.assertEqual(saved,[str(self.console)])
            self.assertNotIn(str(new),saved)
            token, grant = authority.issue(c,self.viewer,self.queue)
            spectator_consoles.prune_deleted(c)  # no-op must not fire revocation trigger
            self.assertEqual(authority.validate(c,self.viewer,self.queue,token)['id'],grant['id'])
            c.execute('update consoles set deleted_at=clock_timestamp() where id=%s',(self.console,))
            with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
            spectator_consoles.prune_deleted(c)
            self.assertEqual(c.execute("select value from global_settings where key='spectator_console_ids'").fetchone()['value'],[])

    def test_ps4_source_or_reservation_denied_even_without_screen_guard(self):
        for ps4_reservation in (False, True):
            with self.subTest(ps4_reservation=ps4_reservation):
                self.setUp()
                with self.connect() as c:
                    c.execute("insert into global_settings values ('spectator_requires_screen_guard','false')")
                    c.execute("update global_settings set value='false' where key='screen_guard_enabled'")
                    # Unguarded PS5 needs the player's current explicit consent.
                    row, _ = authority.eligible(c, self.viewer, self.queue)
                    self.assertFalse(row['broadcast_allowed'])
                    with self.assertRaises(Denied):
                        authority.issue(c, self.viewer, self.queue)
                    c.execute('''insert into audit_logs(source,action,table_name,record_id,actor_user_id,details)
                        values('app','spectator.preference','reservations',%s,%s,
                            '{"allowed":true,"consent_version":"2:unguarded"}'::jsonb)''',
                        (str(self.playing), self.player))
                    row, _ = authority.eligible(c, self.viewer, self.queue)
                    self.assertTrue(row['broadcast_allowed'])
                    alias = uuid4()
                    c.execute('''insert into consoles(id,physical_device_id,platform_id) values (%s,%s,
                        (select id from platforms where code='PS4'))''', (alias, self.device))
                    if ps4_reservation:
                        c.execute('update reservations set console_id=%s where id=%s', (alias, self.queue))
                    else:
                        c.execute('update game_sessions set console_id=%s where id=%s', (alias, self.session))
                    with self.assertRaises(Denied):
                        authority.eligible(c, self.viewer, self.queue)
                    with self.assertRaises(Denied):
                        authority.issue(c, self.viewer, self.queue)

    def test_guard_delete_and_non_boolean_values_revoke(self):
        for statement in ("delete from global_settings where key='screen_guard_enabled'",
                          "update global_settings set value='\"true\"' where key='screen_guard_enabled'",
                          "update global_settings set value='null' where key='screen_guard_enabled'"):
            with self.subTest(statement=statement):
                self.setUp()
                with self.connect() as c: token,_=authority.issue(c,self.viewer,self.queue)
                with self.connect() as c: c.execute(statement)
                with self.connect() as c:
                    with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
                    self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'],1)

    def test_explicit_role_revokes_override_supabase_default_privileges(self):
        with self.connect() as c:
            for role in ('anon','authenticated'):
                for table in ('spectator_grants','spectator_attempts','spectator_revocations'):
                    for permission in ('SELECT','INSERT','UPDATE','DELETE'):
                        self.assertFalse(c.execute('select has_table_privilege(%s,%s,%s) allowed',
                                                   (role,'public.'+table,permission)).fetchone()['allowed'])

    def test_migration099_lock_timeout_prevents_indefinite_queueing(self):
        from psycopg.errors import LockNotAvailable
        with self.connect() as held:
            held.execute('lock table reservations in access share mode')
            with self.assertRaises(LockNotAvailable):
                with self.connect() as c:
                    c.execute("set local statement_timeout='5s'")
                    c.execute((ROOT/'backend/migrations/099_spectator_preference.sql').read_text(encoding='utf-8'))

    def test_independent_connections_validate_and_optout_revokes(self):
        with self.connect() as c: token, grant = authority.issue(c,self.viewer,self.queue)
        with self.connect() as c:
            self.assertEqual(authority.validate(c,self.viewer,self.queue,token)['id'],grant['id'])
            c.execute('update game_sessions set spectator_broadcast_allowed=false where id=%s', (self.session,))
        with self.connect() as c:
            with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'],1)

    def test_invalid_queue_game_and_user(self):
        with self.connect() as c:
            with self.assertRaises(Denied): authority.issue(c,self.player,self.queue)
            c.execute('update reservations set game_id=%s where id=%s', (uuid4(),self.queue))
            with self.assertRaises(Denied): authority.issue(c,self.viewer,self.queue)

    def test_reservation_optout_defeats_stale_session_copy(self):
        with self.connect() as c:
            c.execute('update reservations set spectator_broadcast_allowed=false where id=%s',(self.playing,))
        with self.connect() as c:
            self.assertTrue(c.execute('select spectator_broadcast_allowed v from game_sessions where id=%s',
                                     (self.session,)).fetchone()['v'])
            row,_=authority.eligible(c,self.viewer,self.queue)
            self.assertFalse(row['broadcast_allowed'])
            with self.assertRaises(Denied): authority.issue(c,self.viewer,self.queue)

    def test_unreachable_console_does_not_starve_newer_console(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        from unittest.mock import patch,Mock
        from app.services import spectator_transport
        bad,good=uuid4(),uuid4()
        with self.connect() as c:
            for index in range(51):
                c.execute('''insert into spectator_revocations(grant_id,console_id,session_id,created_at)
                    values(%s,%s,%s,clock_timestamp()+%s*interval '1 microsecond')''',
                    (uuid4(),bad if index<50 else good,self.session,index))
        @contextmanager
        def qa_tx():
            with self.connect() as c: yield c
        calls=[]
        adapter=Mock()
        def network(ref,*args,**kwargs):
            calls.append(ref.console_id)
            if ref.console_id==bad: raise TimeoutError('synthetic unreachable console')
            return {}
        adapter.spectator_call.side_effect=network
        with patch('app.services.spectators.REVIEW_APPROVED',True),patch('app.core.db.tx',qa_tx), \
             patch('app.services.consoles.console_ref',side_effect=lambda c,k:SimpleNamespace(method='synthetic',console_id=k)), \
             patch('app.gamebridge.get_adapter',return_value=adapter):
            spectator_transport.flush_revocations()
        self.assertIn(good,calls)
        self.assertEqual(calls.count(bad),1)
        with self.connect() as c:
            row=c.execute('''select sum(attempts) attempts,count(*) filter(
                where next_attempt_at>clock_timestamp()) deferred from spectator_revocations where console_id=%s''',
                (bad,)).fetchone()
            self.assertEqual(row['attempts'],1)
            self.assertEqual(row['deferred'],50)

    def test_outbox_skips_row_locked_by_another_consumer(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        from unittest.mock import patch,Mock
        from app.services import spectator_transport
        locked,free=uuid4(),uuid4()
        with self.connect() as c:
            for peer in (locked,free):
                c.execute('insert into spectator_revocations(grant_id,console_id,session_id) values(%s,%s,%s)',
                          (peer,self.console,self.session))
        @contextmanager
        def qa_tx():
            with self.connect() as c: yield c
        adapter=Mock()
        with self.connect() as held:
            held.execute('select grant_id from spectator_revocations where grant_id=%s for update',(locked,))
            with patch('app.services.spectators.REVIEW_APPROVED',True),patch('app.core.db.tx',qa_tx), \
                 patch('app.services.consoles.console_ref',return_value=SimpleNamespace(method='synthetic')), \
                 patch('app.gamebridge.get_adapter',return_value=adapter):
                self.assertEqual(spectator_transport.flush_revocations(),1)
        self.assertEqual(adapter.spectator_call.call_count,1)
        self.assertEqual(adapter.spectator_call.call_args.args[2]['grant_id'],str(free))

    def test_concurrent_issuance_enforces_cap(self):
        def issue(_):
            try:
                with self.connect() as c: return authority.issue(c,self.viewer,self.queue)[0]
            except Denied: return None
        with ThreadPoolExecutor(max_workers=2) as pool: tokens=list(pool.map(issue,range(2)))
        self.assertEqual(sum(t is not None for t in tokens),1)

    def test_card562_busy_claim_preserves_spectator_grant_and_previous_diagnosis(self):
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.services import preparation, psapp_flow

        with self.connect() as c:
            c.execute("alter table reservations add column code text default 'SYNTHETIC'")
            c.execute("alter table game_sessions add column agent_cleanup_pending boolean not null default false")
            c.execute("alter table console_preparations add column id uuid default gen_random_uuid(), add column created_at timestamptz default clock_timestamp(), add column last_message text default ''")
            c.execute('create table console_diagnostic_runs(console_id uuid, status text)')
            c.execute("create function public.physical_console_ids(uuid) returns setof uuid language sql as 'select $1'")
            c.execute("update reservations set starts_at=clock_timestamp()-interval '1 second' where id=%s", (self.queue,))
            c.execute("insert into console_preparations(reservation_id,console_id,status,last_message) values(%s,%s,'pending','diagnóstico anterior')", (self.queue, self.console))
            grant = uuid4()
            c.execute('''insert into spectator_grants(id,token_hash,user_id,reservation_id,console_id,physical_device_id,
                      session_id,media_generation,expires_at) values (%s,%s,%s,%s,%s,%s,%s,1,clock_timestamp()+interval '30 seconds')''',
                      (grant, uuid4().hex * 2, self.viewer, self.queue, self.console, self.device, self.session))

        def claim(_):
            with self.connect() as c:
                return preparation._claim(c, self.queue, datetime.now(timezone.utc))
        with patch.object(preparation.maintenance, 'lock'), patch.object(psapp_flow, 'require_console_link'), \
             patch.object(preparation, 'deadline', side_effect=lambda *a: datetime.now(timezone.utc) + timedelta(minutes=3)), \
             patch.object(preparation, 'lead', return_value=timedelta(minutes=5)), \
             patch.object(preparation, 'blocked_by_maintenance', return_value=False), \
             patch.object(preparation, 'console_ref', return_value=SimpleNamespace(settings={})):
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(claim, range(2))), ['pending', 'pending'])
        with self.connect() as c:
            self.assertIsNone(c.execute('select revoked_at from spectator_grants where id=%s', (grant,)).fetchone()['revoked_at'])
            self.assertEqual(c.execute('select last_message from console_preparations where reservation_id=%s', (self.queue,)).fetchone()['last_message'], 'diagnóstico anterior')

    def test_cancel_suspend_preparation_and_kill_switch(self):
        changes = [
            ('update reservations set status=\'cancelled\' where id=%s',(self.queue,)),
            ('update users set status=\'suspended\' where id=%s',(self.viewer,)),
            ('insert into console_preparations values (%s,%s,\'pending\')',(self.queue,self.console)),
            ("update global_settings set value='false' where key='spectator_mode_enabled'",()),
        ]
        for sql,args in changes:
            with self.subTest(sql=sql):
                self.setUp()
                # Rebind values generated by the fresh fixture.
                args = ((self.queue,) if 'update reservations' in sql else
                        (self.viewer,) if 'update users' in sql else
                        (self.queue,self.console) if 'console_preparations' in sql else ())
                with self.connect() as c: token,_=authority.issue(c,self.viewer,self.queue)
                with self.connect() as c: c.execute(sql,args)
                with self.connect() as c:
                    with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
                    self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'],1)

    def add_preparation(self, conn, status, attempt=None):
        """Preparo pendente de outra reserva no mesmo aparelho físico."""
        rid = uuid4()
        conn.execute("""insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
            values(%s,%s,%s,%s,'queue',%s,clock_timestamp()-interval '2 hours',clock_timestamp()-interval '1 hour')""",
            (rid, self.viewer, self.console, self.game, status))
        conn.execute("""insert into console_preparations(reservation_id,console_id,status,attempt_until)
            values(%s,%s,'pending',clock_timestamp()+%s::interval)""", (rid, self.console, attempt))

    def test_card418_orphan_preparation_of_closed_reservation_is_ignored(self):
        for status in ('cancelled', 'completed', 'expired', 'no_show', 'refunded'):
            for attempt in (None, '-1 minute'):
                with self.subTest(status=status, attempt=attempt):
                    self.setUp()
                    with self.connect() as c: self.add_preparation(c, status, attempt)
                    with self.connect() as c:
                        token, grant = authority.issue(c, self.viewer, self.queue)
                        self.assertEqual(authority.validate(c, self.viewer, self.queue, token)['id'], grant['id'])

    def test_card418_live_or_in_flight_preparation_still_blocks(self):
        cases = [(status, None) for status in ('pending_payment', 'confirmed', 'active', 'needs_resolution')]
        # Reserva encerrada, mas o agente ainda pode estar operando o console.
        cases.append(('cancelled', '1 minute'))
        for status, attempt in cases:
            with self.subTest(status=status, attempt=attempt):
                self.setUp()
                with self.connect() as c: token, _ = authority.issue(c, self.viewer, self.queue)
                with self.connect() as c:
                    self.add_preparation(c, status, attempt)
                    with self.assertRaises(Denied): authority.validate(c, self.viewer, self.queue, token)
                    with self.assertRaises(Denied): authority.eligible(c, self.viewer, self.queue)

    def renew(self, token):
        """Renovação real do backend; só o agente e a referência do console são falsos."""
        from contextlib import contextmanager
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.services import spectator_transport

        @contextmanager
        def qa_tx():
            with self.connect() as c: yield c
        adapter = SimpleNamespace(spectator_call=lambda *a, **k: {'ok': True})
        with patch('app.core.db.tx', qa_tx), \
             patch('app.services.consoles.console_ref', return_value=SimpleNamespace(method='synthetic')), \
             patch('app.gamebridge.get_adapter', return_value=adapter):
            return spectator_transport.renew(self.viewer, self.queue, token)

    def age(self, grant, seconds_left):
        """Envelhece a concessão sem violar o limite de 60 s da tabela."""
        with self.connect() as c:
            c.execute("""update spectator_grants set created_at=statement_timestamp()+%s*interval '1 second'
                -interval '60 seconds', expires_at=statement_timestamp()+%s*interval '1 second' where id=%s""",
                (seconds_left, seconds_left, grant))

    def window(self, grant):
        with self.connect() as c:
            return c.execute("""select extract(epoch from expires_at-clock_timestamp())::float8 remaining,
                expires_at from spectator_grants where id=%s""", (grant,)).fetchone()

    def test_card418_renewal_slides_grant_while_still_entitled(self):
        with self.connect() as c: token, grant = authority.issue(c, self.viewer, self.queue)
        for _ in range(3):  # cada volta equivale a passar da metade da janela de 60 s
            self.age(grant['id'], 5)
            self.assertEqual(self.renew(token), {'ok': True})
            self.assertGreater(self.window(grant['id'])['remaining'], 55)
        with self.connect() as c:
            self.assertEqual(authority.validate(c, self.viewer, self.queue, token)['id'], grant['id'])
            self.assertEqual(c.execute('select count(*) n from spectator_revocations').fetchone()['n'], 0)
            # O início original continua auditável na tentativa de mesmo id.
            row = c.execute('''select a.created_at<g.created_at original from spectator_attempts a
                join spectator_grants g on g.id=a.id where a.id=%s''', (grant['id'],)).fetchone()
            self.assertTrue(row['original'])

    def test_card418_renewal_never_passes_viewer_turn_or_contract_end(self):
        for sql in ("update reservations set starts_at=clock_timestamp()+interval '12 seconds' where id=%s",
                    "update game_sessions set contract_ends_at=clock_timestamp()+interval '12 seconds' where id=%s"):
            with self.subTest(sql=sql):
                self.setUp()
                target = self.queue if 'reservations' in sql else self.session
                with self.connect() as c: c.execute(sql, (target,))
                with self.connect() as c: token, grant = authority.issue(c, self.viewer, self.queue)
                self.age(grant['id'], 5)
                self.renew(token)
                remaining = self.window(grant['id'])['remaining']
                self.assertGreater(remaining, 5)
                self.assertLessEqual(remaining, 12)

    def test_card418_lost_right_or_expired_grant_is_never_extended(self):
        changes = [
            ("update reservations set status='cancelled' where id=%s", 'queue'),
            ("update reservations set starts_at=clock_timestamp()-interval '1 second' where id=%s", 'queue'),
            ('update reservations set spectator_broadcast_allowed=false where id=%s', 'playing'),
            ("update users set status='suspended' where id=%s", 'viewer'),
            (None, None),  # janela vencida sem renovação
        ]
        for sql, target in changes:
            with self.subTest(sql=sql):
                self.setUp()
                with self.connect() as c: token, grant = authority.issue(c, self.viewer, self.queue)
                self.age(grant['id'], 5 if sql else -1)
                if sql:
                    with self.connect() as c: c.execute(sql, (getattr(self, target),))
                before = self.window(grant['id'])['expires_at']
                with self.assertRaises(Denied): self.renew(token)
                self.assertEqual(self.window(grant['id'])['expires_at'], before)

    def test_wrong_scope_expiry_and_turn(self):
        with self.connect() as c: token,_=authority.issue(c,self.viewer,self.queue)
        with self.connect() as c:
            with self.assertRaises(Denied): authority.validate(c,self.player,self.queue,token)
            c.execute('update reservations set starts_at=clock_timestamp()-interval \'1 second\' where id=%s', (self.queue,))
        with self.connect() as c:
            with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)

    def test_close_before_issue_tombstone_and_old_close_cannot_revoke_new_attempt(self):
        old,new=uuid4(),uuid4()
        with self.connect() as c: authority.revoke(c,self.viewer,self.queue,old)
        with self.connect() as c:
            with self.assertRaises(Denied): authority.issue(c,self.viewer,self.queue,old)
        with self.connect() as c: token,grant=authority.issue(c,self.viewer,self.queue,new)
        with self.connect() as c: authority.revoke(c,self.viewer,self.queue,old)
        with self.connect() as c:
            self.assertEqual(authority.validate(c,self.viewer,self.queue,token)['id'],grant['id'])

    def test_http_review_gate_and_scoped_cleanup(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from types import SimpleNamespace
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from fastapi.responses import JSONResponse
        from app.routers import play
        from app.core.errors import AppError
        app=FastAPI()
        app.include_router(play.router)
        @app.exception_handler(AppError)
        async def error(request, exc):
            return JSONResponse(status_code=exc.status,content={'code':exc.code,'detail':exc.message})
        app.dependency_overrides[play.current_user]=lambda: SimpleNamespace(user_id=str(self.viewer))
        @contextmanager
        def qa_tx():
            with self.connect() as c: yield c
        with patch.object(play,'tx',qa_tx):
            client=TestClient(app)
            attempt=uuid4()
            with patch('app.services.spectators.REVIEW_APPROVED',False):
                response=client.post(f'/reservations/{self.queue}/spectator-token',json={'attempt_id':str(attempt)})
            self.assertEqual(response.status_code,403)
            self.assertEqual(response.json()['code'],'privacy_not_proven')
            for action,body in [('spectator-offer',{'type':'offer','sdp':'synthetic'}),('spectator-renew',{})]:
                with patch('app.services.spectators.REVIEW_APPROVED',False):
                    response=client.post(f'/reservations/{self.queue}/{action}',json=body)
                self.assertEqual(response.status_code,403)
            with self.connect() as c: token,_=authority.issue(c,self.viewer,self.queue,attempt)
            response=client.post(f'/reservations/{self.queue}/spectator-close',json={'attempt_id':str(attempt)})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers.get('cache-control'),'no-store')
            with self.connect() as c:
                with self.assertRaises(Denied): authority.validate(c,self.viewer,self.queue,token)
            app.dependency_overrides[play.current_user]=lambda: SimpleNamespace(user_id=str(self.player))
            self.assertEqual(client.post(f'/reservations/{self.queue}/spectator-token',
                json={'attempt_id':str(uuid4())}).status_code,404)

if __name__ == '__main__': unittest.main()
