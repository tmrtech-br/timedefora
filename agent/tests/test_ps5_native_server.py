from types import SimpleNamespace

from fastapi.testclient import TestClient

from consoleagent.config import AgentConfig
from consoleagent.server import create_app


BODY = {'method':'remote_play_native', 'target':{'route':'internet_psn','platform_code':'PS5','psn_account_id':'record'}}
H = {'Authorization':'Bearer synthetic'}


def test_disabled_server_never_opens_transport(monkeypatch):
    monkeypatch.setattr('consoleagent.links._rp', lambda: (_ for _ in ()).throw(AssertionError('externo')))
    cfg=AgentConfig('unused','synthetic','synthetic')
    app=create_app(cfg)
    with TestClient(app) as client:
        response=client.post('/v1/consoles/bench/connect',json=BODY,headers=H)
    assert response.status_code==501 and not app.state.runtimes


def test_missing_local_binding_rejected_before_transport():
    cfg=AgentConfig('unused','synthetic','synthetic',ps5_psn_native_enabled=True)
    app=create_app(cfg)
    with TestClient(app) as client:
        response=client.post('/v1/consoles/bench/connect',json=BODY,headers=H)
    assert response.status_code==422 and not app.state.runtimes


def test_cleanup_survives_disabled_flag():
    cfg=AgentConfig('unused','synthetic','synthetic')
    app=create_app(cfg)
    calls=[]
    runtime=SimpleNamespace(job=None,session_id='',streaming=False,
                            retire_session=lambda sid: calls.append('retire'),revoke=lambda sid: calls.append('revoke'),
                            disconnect_if_idle=lambda *a,**kw: True)
    app.state.runtimes['bench']=runtime
    with TestClient(app) as client:
        response=client.post('/v1/consoles/bench/stream/stop',json=BODY,headers=H)
    assert response.status_code==200 and response.json()['ok']
    assert calls==['retire','revoke']
