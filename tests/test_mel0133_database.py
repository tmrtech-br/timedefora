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
                create table consoles(id uuid primary key,physical_device_id uuid references physical_console_devices);
                create table reservations(id uuid primary key,user_id uuid references users,
                    console_id uuid references consoles,game_id uuid,mode text,status text,starts_at timestamptz,ends_at timestamptz);
                create table game_sessions(id uuid primary key,reservation_id uuid references reservations,
                    user_id uuid references users,console_id uuid references consoles,status text,
                    contract_starts_at timestamptz,contract_ends_at timestamptz,console_video_generation int);
                create table console_preparations(reservation_id uuid primary key,console_id uuid,status text);
                create table global_settings(key text primary key,value jsonb)''')
            for name in ('099_spectator_preference.sql', '100_spectator_grants.sql'):
                c.execute((ROOT / 'backend/migrations' / name).read_text(encoding='utf-8'))
            c.execute('insert into users values (%s,\'active\',null),(%s,\'active\',null)', (self.viewer, self.player))
            c.execute('insert into physical_console_devices values (%s)', (self.device,))
            c.execute('insert into consoles values (%s,%s)', (self.console, self.device))
            for rid, uid, status, start in ((self.queue, self.viewer, 'confirmed', '10 minutes'),
                                             (self.playing, self.player, 'active', '-10 minutes')):
                c.execute('''insert into reservations(id,user_id,console_id,game_id,mode,status,starts_at,ends_at)
                    values(%s,%s,%s,%s,'queue',%s,clock_timestamp()+%s::interval,clock_timestamp()+interval '30 minutes')''',
                    (rid,uid,self.console,self.game,status,start))
            c.execute('''insert into game_sessions(id,reservation_id,user_id,console_id,status,contract_starts_at,
                contract_ends_at,console_video_generation) values(%s,%s,%s,%s,'active',clock_timestamp()-interval '10 minutes',
                clock_timestamp()+interval '10 minutes',1)''', (self.session,self.playing,self.player,self.console))
            c.execute('insert into global_settings values (\'spectator_console_ids\',%s)', (Jsonb([str(self.console)]),))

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

    def test_concurrent_issuance_enforces_cap(self):
        def issue(_):
            try:
                with self.connect() as c: return authority.issue(c,self.viewer,self.queue)[0]
            except Denied: return None
        with ThreadPoolExecutor(max_workers=2) as pool: tokens=list(pool.map(issue,range(2)))
        self.assertEqual(sum(t is not None for t in tokens),1)

    def test_cancel_suspend_preparation_and_kill_switch(self):
        changes = [
            ('update reservations set status=\'cancelled\' where id=%s',(self.queue,)),
            ('update users set status=\'suspended\' where id=%s',(self.viewer,)),
            ('insert into console_preparations values (%s,%s,\'pending\')',(self.queue,self.console)),
            ('insert into global_settings values (\'spectator_mode_enabled\',\'false\')',()),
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
            response=client.post(f'/reservations/{self.queue}/spectator-token',json={'attempt_id':str(attempt)})
            self.assertEqual(response.status_code,403)
            self.assertEqual(response.json()['code'],'privacy_not_proven')
            for action,body in [('spectator-offer',{'type':'offer','sdp':'synthetic'}),('spectator-renew',{})]:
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
