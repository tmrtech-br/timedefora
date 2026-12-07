"""MEL-0058: API/banco isolado; adaptador em memória, nenhum console."""
from types import SimpleNamespace as NS
from uuid import uuid4
import pytest
from psycopg.errors import ExclusionViolation
from app.core.db import tx, one
from app.routers import launch_scripts as router
from test_roteiros import _owner
from conftest import admin_api


def _claim(cid, *, recent=False):
    token = uuid4()
    with tx() as c:
        c.execute('''update physical_console_devices set recognition_token=%s,
            recognition_claimed_at=clock_timestamp() - (%s * interval '1 second')
            where id=(select physical_device_id from consoles where id=%s)''',
                  (token, 0 if recent else 30, cid))
    return token


def _fence(cid):
    with tx() as c:
        return one(c, '''select recognition_token,recognition_claimed_at from physical_console_devices
            where id=(select physical_device_id from consoles where id=%s)''', (cid,))


def test_lost_job_idle_status_recovers_and_allows_new_detection(recognition):
    api, cid, gid, current, sent = recognition
    _claim(cid)
    assert api.get(f'/owner/consoles/{cid}/launch-test').status_code == 200
    assert _fence(cid) == dict(recognition_token=None, recognition_claimed_at=None)
    _claim(cid)
    token = str(uuid4())
    response = api.post(f'/owner/consoles/{cid}/launch-scripts/{gid}/detect', json={'recognition_token': token})
    assert response.status_code == 200, response.text
    assert str(_fence(cid)['recognition_token']) == token
    assert _fence(cid)['recognition_claimed_at'] is not None
    assert len(sent) == 1


@pytest.mark.parametrize('state', ['stopped', 'connecting'])
def test_recent_or_running_claim_is_not_recovered(recognition, state):
    api, cid, gid, current, sent = recognition
    token = _claim(cid, recent=state == 'stopped')
    current['state'] = state
    assert api.get(f'/owner/consoles/{cid}/launch-test').status_code == 200
    assert _fence(cid)['recognition_token'] == token


def test_unreachable_status_and_admin_release_keep_fence(recognition, monkeypatch):
    from app.gamebridge import AdapterError
    api, cid, gid, current, sent = recognition
    token = _claim(cid)
    def timeout(*a):
        raise AdapterError('agent_timeout', 'Timeout')
    monkeypatch.setattr(router, 'get_adapter', lambda *a: NS(script_status=timeout))
    admin, _ = admin_api('recover_timeout', role='operator')
    assert api.get(f'/owner/consoles/{cid}/launch-test').status_code == 409
    assert admin.post(f'/admin/consoles/{cid}/launch-scripts/recognition/release').status_code == 409
    assert _fence(cid)['recognition_token'] == token


def test_admin_recovery_requires_permission_idle_agent_and_audits(recognition):
    api, cid, gid, current, sent = recognition
    token = _claim(cid)
    path = f'/admin/consoles/{cid}/launch-scripts/recognition/release'
    assert api.post(path).status_code == 403
    admin, user = admin_api('recover_operator', role='operator')
    current['state'] = 'connecting'
    assert admin.post(path).status_code == 409
    assert _fence(cid)['recognition_token'] == token
    current['state'] = 'stopped'
    assert admin.post(path).json() == {'ok': True, 'released': True}
    assert _fence(cid)['recognition_token'] is None
    with tx() as c:
        event = one(c, "select actor_user_id, details from audit_logs where action='console.recognition_released' and record_id=%s", (str(cid),))
        assert event['actor_user_id'] == user['id']
        assert event['details']['recognition_token'] == str(token)
        assert event['details']['released'] is True


def test_status_compare_and_set_preserves_replacement_claim(recognition, monkeypatch):
    api, cid, gid, current, sent = recognition
    _claim(cid)
    replacement = []
    def status(ref):
        replacement.append(_claim(cid, recent=True))
        return dict(current)
    monkeypatch.setattr(router, 'get_adapter', lambda *a: NS(script_status=status))
    assert api.get(f'/owner/consoles/{cid}/launch-test').status_code == 200
    assert _fence(cid)['recognition_token'] == replacement[0]

@pytest.fixture
def recognition(world,monkeypatch):
    api,user=_owner('dono_mel0058')
    cid=world['console']['id'];gid=world['game']['id']
    with tx() as c:
        c.execute("update consoles set owner_user_id=%s,status='maintenance' where id=%s",(user['id'],cid))
    current=dict(ok=False,state='stopped',message='Nenhum trabalho',data={})
    sent=[]
    def start(ref,game):
        sent.append(game)
        current.update(ok=False,state='connecting',message='Reconhecendo',data={})
        return dict(current)
    adapter=NS(script_status=lambda ref:dict(current),script_test=start)
    monkeypatch.setattr(router,'console_ref',lambda *a:NS(method='test',agent_endpoint='local',settings={}))
    monkeypatch.setattr(router,'get_adapter',lambda *a:adapter)
    monkeypatch.setattr(router,'require_connection_tested',lambda *a:None)
    return api,cid,gid,current,sent

def test_claim_fences_maintenance_and_terminal_result_releases_it(recognition):
    api,cid,gid,current,sent=recognition
    base=f'/owner/consoles/{cid}'
    token=str(uuid4())
    response=api.post(f'{base}/launch-scripts/{gid}/detect',json={'recognition_token':token})
    assert response.status_code==200,response.text
    assert sent[0]['row_name_verified'] is True
    with tx() as c:
        assert str(one(c,'select recognition_token from physical_console_devices where id=(select physical_device_id from consoles where id=%s)',(cid,))['recognition_token'])==token
    with pytest.raises(ExclusionViolation):
        with tx() as c:c.execute("update consoles set status='online' where id=%s",(cid,))
    with pytest.raises(ExclusionViolation):
        with tx() as c:c.execute('update physical_console_devices set profile_version=profile_version+1 where id=(select physical_device_id from consoles where id=%s)',(cid,))
    refused=api.post(f'{base}/launch-scripts/{gid}/detect',json={'recognition_token':str(uuid4())})
    assert refused.status_code==409 and len(sent)==1
    current.update(ok=True,state='streaming',message='Confirmado',data={
        'game_id':str(gid),'recognition_token':token,'title_id':'CUSA05904',
        'title_name':'Far cry@ 5','closed':True,'profile_version':0})
    saved=api.put(f'{base}/launch-scripts/{gid}/title',json={'recognition_token':token,
        'title_id':'CUSA05904','title_name':'Far cry@ 5','from_detection':True})
    assert saved.status_code==200,saved.text
    with tx() as c:
        row=one(c,'select * from game_launch_scripts where console_id=%s and game_id=%s',(cid,gid))
        assert row['row_name_verified'] and row['title_name']=='Far cry@ 5'
        assert row['evidence_png'] is None and row['detection_approved_at'] is None
        assert one(c,'select recognition_token from physical_console_devices where id=(select physical_device_id from consoles where id=%s)',(cid,))['recognition_token'] is None
        c.execute("update consoles set status='online' where id=%s",(cid,))

def test_old_script_is_not_a_live_assignment(recognition):
    api,cid,gid,current,sent=recognition
    with tx() as c:
        c.execute('insert into game_launch_scripts(console_id,game_id) values (%s,%s)',(cid,gid))
        c.execute('delete from console_game_assignments where console_id=%s and game_id=%s',(cid,gid))
    result=api.post(f'/owner/consoles/{cid}/launch-scripts/{gid}/detect',json={'recognition_token':str(uuid4())})
    assert result.status_code==404,result.text
    assert sent==[]

def test_status_without_recognition_does_not_deadlock_with_profile_lock(world):
    import threading
    import psycopg
    from conftest import TEST_DB
    cid=world['console']['id'];locked=threading.Event();errors=[]
    def status():
        try:
            with psycopg.connect(TEST_DB) as c:
                c.execute("set local lock_timeout='10s'")
                c.execute('select id from consoles where id=%s for update',(cid,))
                locked.set()
                c.execute("update consoles set status='maintenance' where id=%s",(cid,))
        except Exception as error:errors.append(error)
    with psycopg.connect(TEST_DB) as profile:
        profile.execute("set local lock_timeout='10s'")
        profile.execute('select id from physical_console_devices where id=(select physical_device_id from consoles where id=%s) for update',(cid,))
        worker=threading.Thread(target=status);worker.start()
        try:
            assert locked.wait(5)
            profile.execute('update consoles set is_published=false where id=%s',(cid,))
            profile.commit()
        finally:
            profile.rollback();worker.join(15)
    assert not worker.is_alive() and errors==[]

def test_definitive_agent_refusal_does_not_leave_claim_stuck(recognition,monkeypatch):
    api,cid,gid,current,sent=recognition
    monkeypatch.setattr(router,'_agent',lambda *a:(NS(script_test=lambda *a:dict(
        ok=False,state='error',message='Há outro trabalho em andamento.',data={})),None))
    response=api.post(f'/owner/consoles/{cid}/launch-scripts/{gid}/detect',json={'recognition_token':str(uuid4())})
    assert response.status_code==200 and response.json()['ok'] is False
    with tx() as c:
        assert one(c,'select recognition_token from physical_console_devices where id=(select physical_device_id from consoles where id=%s)',(cid,))['recognition_token'] is None

def test_ambiguous_timeout_keeps_claim_until_agent_receipt(recognition,monkeypatch):
    from app.gamebridge import AdapterError
    api,cid,gid,current,sent=recognition;token=str(uuid4())
    def timeout(*args):raise AdapterError('agent_timeout','Aguarde a confirmação do agente.')
    monkeypatch.setattr(router,'_agent',lambda *a:(NS(script_test=timeout),None))
    response=api.post(f'/owner/consoles/{cid}/launch-scripts/{gid}/detect',json={'recognition_token':token})
    assert response.status_code==409 and response.json()['code']=='agent_timeout'
    with tx() as c:
        assert str(one(c,'select recognition_token from physical_console_devices where id=(select physical_device_id from consoles where id=%s)',(cid,))['recognition_token'])==token
