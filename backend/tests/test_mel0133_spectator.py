"""Real schema and API flow with simulated adapter, only disposable local QA DB."""
from uuid import UUID
from psycopg.types.json import Jsonb

from app.core.db import tx
from app.services import spectator_authority
from app.services.spectators import Denied
from conftest import at, login, make_user, pay, reserve
import pytest


@pytest.mark.parametrize('deleted_by', ['admin', 'owner'])
def test_card347_console_lifecycle_prunes_permission_and_prompts_for_new_identity(world, deleted_by):
    from conftest import admin_api
    api, _ = admin_api('card347_superadmin')
    assert api.put('/admin/settings/spectator_mode_enabled',
                   json={'value': True, 'reason': 'Card 347: habilitar modo espectador no teste'}).status_code == 200
    body = {'code': 'PS5-CARD347', 'name': 'Console espectador', 'platform_code': 'PS5'}
    created = api.post('/admin/consoles', json=body)
    assert created.status_code == 201, created.text
    old = created.json()['id']
    saved = api.put('/admin/settings/spectator_console_ids',
                    json={'value': [old], 'reason': 'Card 347: liberar console de teste'})
    assert saved.status_code == 200, saved.text
    assert api.get(f'/admin/consoles/{old}').json()['spectator_warning'] is None
    deleting_api = api
    if deleted_by == 'owner':
        from test_owner import _owner
        deleting_api, owner = _owner('card347_owner')
        with tx() as conn:
            conn.execute('update consoles set owner_user_id=%s where id=%s', (owner['id'],old))
    deleted = deleting_api.delete(f'/{deleted_by}/consoles/{old}',
                                  json={'reason': 'Card 347: recriar cadastro'})
    assert deleted.status_code == 200, deleted.text
    assert api.get('/admin/settings').json()['values']['spectator_console_ids'] == []
    recreated = api.post('/admin/consoles', json=body)
    assert recreated.status_code == 201, recreated.text
    assert recreated.json()['id'] != old
    assert 'superadministrador' in recreated.json()['spectator_warning']
    assert api.get('/admin/settings').json()['values']['spectator_console_ids'] == []


def test_preference_race_cannot_leave_new_session_opted_in(world, freeze, monkeypatch):
    """Pause after the reservation snapshot; opt-out races the missing session."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from psycopg.errors import LockNotAvailable
    from app.services import sessions, spectators
    api=login(make_user('race_player'))
    response=reserve(api,world,10)
    assert response.status_code==201,response.text
    reservation=response.json()
    assert pay(api,reservation['id']).status_code==200
    freeze(at(2,8))
    monkeypatch.setattr(sessions.timeutil,'now',lambda: at(2,8))
    paused,resume=Event(),Event()
    class PausedConnection:
        def __init__(self,conn): self.conn=conn
        def execute(self,sql,args=None):
            if isinstance(sql,str) and sql.startswith('select method from console_connection_configs'):
                paused.set()
                assert resume.wait(10),'Preference contender did not release preparation'
            return self.conn.execute(sql,args)
        def __getattr__(self,key): return getattr(self.conn,key)
    def prepare():
        with tx() as conn:
            r=conn.execute('select * from reservations where id=%s',(reservation['id'],)).fetchone()
            sessions.prepare_session(PausedConnection(conn),r)
    def optout():
        with tx() as conn:
            conn.execute("set local lock_timeout='300ms'")
            r=conn.execute('select * from reservations where id=%s for update',(reservation['id'],)).fetchone()
            spectators.set_preference(conn,r,str(r['user_id']),False)
    blocked=False
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(prepare)
        try:
            assert paused.wait(10),'Preparation did not reach the snapshot barrier'
            try: optout()
            except LockNotAvailable: blocked=True
        finally:
            resume.set()
        future.result(timeout=10)
    if blocked: optout()  # model the waiting transaction continuing after the session commits
    with tx() as conn:
        row=conn.execute('''select r.spectator_broadcast_allowed r,s.spectator_broadcast_allowed s
            from reservations r join game_sessions s on s.reservation_id=r.id where r.id=%s''',
            (reservation['id'],)).fetchone()
    assert row=={'r':False,'s':False}
    assert blocked,'Creation must lock the reservation before copying the preference'


@pytest.mark.parametrize('requires_guard', [None, True, False])
def test_paid_queue_active_session_optout_and_http_gate(world, freeze,monkeypatch,requires_guard):
    player, viewer = make_user('spectator_player'), make_user('spectator_viewer')
    playing_api, viewer_api = login(player), login(viewer)
    first = reserve(playing_api, world, 10)
    assert first.status_code == 201, first.text
    first=first.json()
    assert pay(playing_api,first['id']).status_code == 200
    queued = reserve(viewer_api, world, 10)
    assert queued.status_code == 201, queued.text
    queued=queued.json()
    assert pay(viewer_api,queued['id']).status_code == 200
    freeze(at(2,8,0))
    joined=playing_api.post(f'/reservations/{first["id"]}/join',json={'input_device':'gamepad'})
    assert joined.status_code == 200, joined.text
    sid=joined.json()['session_id']
    snapshot=playing_api.get(f'/sessions/{sid}')
    assert snapshot.status_code==200,snapshot.text
    assert snapshot.json()['spectator_broadcast_allowed'] is True
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('spectator_mode_enabled','true') on conflict(key) do update set value=excluded.value")
        conn.execute("insert into global_settings(key,value) values ('spectator_console_ids',%s)",
                     (Jsonb([str(world['console']['id'])]),))
        conn.execute("insert into global_settings(key,value) values('screen_guard_enabled','false')")
        if requires_guard is not None:
            conn.execute("insert into global_settings(key,value) values('spectator_requires_screen_guard',%s)",
                         (Jsonb(requires_guard),))
        from app.services.consoles import console_ref
        from app.gamebridge.agent_client import AgentDelegatingAdapter
        ref = console_ref(conn, world['console']['id'])
        assert ref.settings['spectator_requires_screen_guard'] is (requires_guard is not False)
        assert AgentDelegatingAdapter._target(ref)['spectator_requires_screen_guard'] is (requires_guard is not False)
        if requires_guard is not False:
            with pytest.raises(Denied):
                spectator_authority.eligible(conn,viewer['id'],UUID(queued['id']))
            conn.execute("update global_settings set value='true' where key='screen_guard_enabled'")
    policy = playing_api.get(f'/reservations/{first["id"]}/spectator-preference').json()
    assert policy['broadcast_allowed'] is (requires_guard is not False)
    assert playing_api.put(f'/reservations/{first["id"]}/spectator-preference',
                           json={'allowed': True}).status_code == (403 if requires_guard is False else 200)
    if requires_guard is False:
        with tx() as conn:
            with pytest.raises(Denied):
                spectator_authority.issue(conn, viewer['id'], UUID(queued['id']))
    assert playing_api.put(f'/reservations/{first["id"]}/spectator-preference',
                           json={'allowed': True, 'consent_version': policy['consent_version']}).status_code == 200
    from app.services.console_reconnect import apply_console_status
    from app.core import timeutil
    apply_console_status(UUID(sid), dict(session_id=sid, session_active=True, streaming=True,
        media_readiness_v1=True, video_generation=0), timeutil.now())
    with tx() as conn:
        token,grant=spectator_authority.issue(conn,viewer['id'],UUID(queued['id']))
        assert grant['media_generation'] == 0
    room=viewer_api.get(f'/reservations/{queued["id"]}/waiting-room')
    assert room.status_code==200,room.text
    assert room.json()['spectator']['enabled'] is True
    with tx() as conn:
        assert spectator_authority.validate(conn,viewer['id'],UUID(queued['id']),token)['id']==grant['id']
        # A previously allowlisted physical source cannot issue or validate PS4
        # grants, including when protection is explicitly disabled.
        conn.execute("update consoles set platform_id=(select id from platforms where code='PS4') where id=%s",
                     (world['console']['id'],))
        with pytest.raises(Denied):
            spectator_authority.eligible(conn, viewer['id'], UUID(queued['id']))
        with pytest.raises(Denied):
            spectator_authority.issue(conn, viewer['id'], UUID(queued['id']))
        with pytest.raises(Denied):
            spectator_authority.validate(conn, viewer['id'], UUID(queued['id']), token)
    ps4_room = viewer_api.get(f'/reservations/{queued["id"]}/waiting-room')
    assert ps4_room.status_code == 200, ps4_room.text
    assert ps4_room.json()['spectator']['configured'] is False
    assert ps4_room.json()['spectator']['enabled'] is False
    ps4_player = playing_api.get(f'/sessions/{sid}')
    assert ps4_player.json()['platform_code'] == 'PS4'
    with tx() as conn:
        conn.execute("update consoles set platform_id=(select id from platforms where code='PS5') where id=%s",
                     (world['console']['id'],))
    with monkeypatch.context() as m:
        m.setattr('app.services.spectators.REVIEW_APPROVED',False)
        denied=viewer_api.post(f'/reservations/{queued["id"]}/spectator-token',json={'attempt_id':str(grant['id'])})
    assert denied.status_code == 403 and denied.json()['code']=='privacy_not_proven'
    opted=playing_api.put(f'/reservations/{first["id"]}/spectator-preference',json={'allowed':False})
    assert opted.status_code == 200, opted.text
    snapshot=playing_api.get(f'/sessions/{sid}')
    assert snapshot.status_code==200,snapshot.text
    assert snapshot.json()['spectator_broadcast_allowed'] is False
    assert snapshot.json()['status']=='active'
    assert viewer_api.put(f'/reservations/{first["id"]}/spectator-preference',
                          json={'allowed':True}).status_code==404
    with tx() as conn:
        with pytest.raises(Denied): spectator_authority.validate(conn,viewer['id'],UUID(queued['id']),token)
    with monkeypatch.context() as m:
        m.setattr('app.services.spectators.REVIEW_APPROVED',True)
        room=viewer_api.get(f'/reservations/{queued["id"]}/waiting-room')
    assert room.status_code == 200, room.text
    assert room.json()['spectator']['state']=='player_opted_out'
    assert room.json()['spectator']['enabled'] is False


def test_card581_waiting_room_keeps_existing_viewer_during_inert_preparation(world, freeze):
    """A tela usa a regra do renew para quem já assiste e a de admissão para quem não assiste."""
    apis, ids, users = [], [], []
    for name in ('c581_player', 'c581_viewer', 'c581_next'):
        user = make_user(name)
        api = login(user)
        response = reserve(api, world, 10)
        assert response.status_code == 201, response.text
        assert pay(api, response.json()['id']).status_code == 200
        apis.append(api)
        ids.append(response.json()['id'])
        users.append(user)
    playing_api, viewer_api = apis[0], apis[1]
    viewer, queued, later = users[1]['id'], UUID(ids[1]), UUID(ids[2])
    freeze(at(2, 8, 0))
    joined = playing_api.post(f'/reservations/{ids[0]}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    sid = joined.json()['session_id']
    with tx() as conn:
        for key, value in (('spectator_mode_enabled', True), ('screen_guard_enabled', True),
                           ('spectator_console_ids', [str(world['console']['id'])])):
            conn.execute('''insert into global_settings(key,value) values (%s,%s)
                on conflict(key) do update set value=excluded.value''', (key, Jsonb(value)))
    from app.services.console_reconnect import apply_console_status
    from app.core import timeutil
    apply_console_status(UUID(sid), dict(session_id=sid, session_active=True, streaming=True,
        media_readiness_v1=True, video_generation=0), timeutil.now())

    def room():
        response = viewer_api.get(f'/reservations/{queued}/waiting-room')
        assert response.status_code == 200, response.text
        spectator = response.json()['spectator']
        return spectator['state'], spectator['enabled']

    assert room() == ('available', True)
    with tx() as conn:
        token, grant = spectator_authority.issue(conn, viewer, queued)
        conn.execute('insert into console_preparations(reservation_id,console_id) values (%s,%s)',
                     (later, world['console']['id']))
    assert room() == ('available', True)
    with tx() as conn:
        assert spectator_authority.validate(conn, viewer, queued, token)['id'] == grant['id']
        spectator_authority.revoke(conn, viewer, queued)
    # Sem concessão vale a admissão: o mesmo preparo inerte nega uma nova.
    assert room() == ('unavailable', False)


def test_only_superadmin_can_change_spectator_flag_and_allowlist():
    from conftest import admin_api
    admin,_=admin_api('spectator_admin',role='admin')
    for key,value in [('spectator_mode_enabled',True),('spectator_console_ids',[]),('spectator_max_per_console',2),
                      ('spectator_requires_screen_guard',False)]:
        response=admin.put(f'/admin/settings/{key}',json={'value':value,'reason':'Teste de acesso MEL-0133'})
        assert response.status_code==403,response.text
    superadmin,_=admin_api('spectator_superadmin')
    for key,value in [('spectator_mode_enabled',True),('spectator_console_ids',[]),('spectator_max_per_console',2),
                      ('spectator_max_per_console',11),('spectator_max_per_console',50),
                      ('spectator_requires_screen_guard',False)]:
        response=superadmin.put(f'/admin/settings/{key}',json={'value':value,'reason':'Teste de acesso MEL-0133'})
        assert response.status_code==200,response.text
    for invalid_limit in (0, 51, True, '10'):
        response=superadmin.put('/admin/settings/spectator_max_per_console',
                                json={'value':invalid_limit,'reason':'Limite inválido #330'})
        assert response.status_code==422,response.text
    for value in (None, 0, 1, 'false', [], {}):
        response=superadmin.put('/admin/settings/spectator_requires_screen_guard',
                                json={'value':value,'reason':'Teste booleano #321'})
        assert response.status_code==422,response.text
    settings=superadmin.get('/admin/settings').json()
    assert settings['defaults']['spectator_requires_screen_guard'] is True
    assert 'spectator_requires_screen_guard' in settings['critical']


def test_ps4_cannot_enter_spectator_allowlist(world):
    from conftest import admin_api
    from app.core import timeutil
    from app.core.db import insert, one
    api, _ = admin_api('card323_superadmin')
    cid = str(world['console']['id'])
    with tx() as conn:
        conn.execute("update consoles set platform_id=(select id from platforms where code='PS4') where id=%s", (cid,))
    response = api.put('/admin/settings/spectator_console_ids',
                       json={'value': [cid], 'reason': 'Card 323: PS4 proibido'})
    assert response.status_code == 422, response.text
    with tx() as conn:
        conn.execute("update consoles set platform_id=(select id from platforms where code='PS5') where id=%s", (cid,))
        ps4_plat = one(conn, "select id from platforms where code='PS4'")
        ps4_console = insert(conn, 'consoles', {
            'code': 'PS4-TDF-0001', 'name': 'PS4-TDF-0001',
            'platform_id': ps4_plat['id'], 'status': 'online', 'agent_id': world['agent']['id'],
        })
        deleted_ps5 = insert(conn, 'consoles', {
            'code': 'PS5-DEL-0001', 'name': 'PS5 Deletado',
            'platform_id': world['platform']['id'], 'status': 'offline',
            'agent_id': world['agent']['id'], 'deleted_at': timeutil.now(),
        })
    deleted_res = api.put('/admin/settings/spectator_console_ids',
                          json={'value': [str(deleted_ps5['id'])], 'reason': 'Card 330: PS5 deletado proibido'})
    assert deleted_res.status_code == 422, deleted_res.text
    real_ps4_res = api.put('/admin/settings/spectator_console_ids',
                           json={'value': [str(ps4_console['id'])], 'reason': 'Card 330: PS4 real proibido'})
    assert real_ps4_res.status_code == 422, real_ps4_res.text
    response = api.put('/admin/settings/spectator_console_ids',
                       json={'value': [cid], 'reason': 'Card 323: PS5 permitido'})
    assert response.status_code == 200, response.text
    # Card 330: lista salva manualmente com PS4 real é substituída pelo PS5 no PUT e refletida no GET (normalizada).
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('spectator_console_ids',%s) "
                     "on conflict (key) do update set value=excluded.value", (Jsonb([str(ps4_console['id'])]),))
    replaced = api.put('/admin/settings/spectator_console_ids',
                       json={'value': [cid.upper(), cid], 'reason': 'Card 330: substitui PS4 legado por PS5'})
    assert replaced.status_code == 200, replaced.text
    assert api.get('/admin/settings').json()['values']['spectator_console_ids'] == [cid]


def test_waiting_room_closed_gate_does_not_query_spectator_authority(world,monkeypatch):
    api=login(make_user('closed_gate_viewer'))
    response=reserve(api,world,10)
    assert response.status_code==201,response.text
    rid=response.json()['id']
    assert pay(api,rid).status_code==200
    monkeypatch.setattr('app.services.spectators.REVIEW_APPROVED',False)
    monkeypatch.setattr(spectator_authority,'eligible',lambda *a,**k:pytest.fail('Closed gate must not query authority'))
    room=api.get(f'/reservations/{rid}/waiting-room')
    assert room.status_code==200,room.text
    assert room.json()['spectator']['enabled'] is False
