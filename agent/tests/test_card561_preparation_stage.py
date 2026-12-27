import threading
from types import SimpleNamespace

import pytest

from consoleagent.runtime import ConsoleRuntime, Job
from consoleagent.server import _preparation_status, create_app
from consoleagent.config import AgentConfig
from fastapi.testclient import TestClient


class Link:
    preparation_progress = None

    def set_attempt(self, attempt):
        pass

    def start(self, target, sleep):
        return None


def runtime(job):
    return SimpleNamespace(job=job, _lock=threading.RLock(), link=Link(), _sleep=lambda _: None)


def test_stage_belongs_to_current_running_reservation_and_never_contains_message():
    job = Job('prepare', 'game', reservation_id='reserva-a')
    rt = runtime(job)
    ConsoleRuntime._start_link(rt, None, job, True, 1, 1)
    callback = rt.link.preparation_progress
    callback('device_validated')
    assert _preparation_status(rt, 'reserva-a')['data'] == {'stage': 'device_validated'}
    assert _preparation_status(rt, 'reserva-b')['data'] == {}
    callback('segredo de rede')
    assert _preparation_status(rt, 'reserva-a')['data'] == {}
    callback('console_join')
    job.cancelled.set()
    callback('media_video')
    assert _preparation_status(rt, 'reserva-a')['data'] == {}


@pytest.mark.parametrize('state,kind,reconnect,activation', [
    ('failed', 'prepare', None, None), ('ok', 'prepare', None, None),
    ('running', 'connect', 'sessao', None), ('running', 'prepare', None, 'sessao'),
])
def test_terminal_and_reconnection_jobs_never_expose_stage(state, kind, reconnect, activation):
    job = Job(kind, 'game', state=state, reservation_id='a', preparation_stage='media_video',
              reconnect_session=reconnect, activation_session=activation)
    assert _preparation_status(runtime(job), 'a')['data'] == {}


def test_retry_and_replacement_fence_old_callbacks():
    old = Job('prepare', 'game', reservation_id='a')
    rt = runtime(old)
    ConsoleRuntime._start_link(rt, None, old, True, 1, 2)
    first = rt.link.preparation_progress
    first('console_join')
    ConsoleRuntime._start_link(rt, None, old, True, 2, 2)
    first('media_video')
    assert _preparation_status(rt, 'a')['data'] == {}
    second = rt.link.preparation_progress
    second('session_created')
    assert _preparation_status(rt, 'a')['data'] == {'stage': 'session_created'}
    rt.job = Job('prepare', 'game', reservation_id='b')
    second('media_video')
    assert _preparation_status(rt, 'b')['data'] == {}


def test_status_requires_agent_authentication_and_is_read_only():
    cfg = AgentConfig(api_url='http://invalid', agent_token='unused', api_to_agent_token='test-token')
    app = create_app(cfg)
    app.state.runtimes['c'] = runtime(Job('prepare', 'game', reservation_id='a', preparation_stage='control_ack'))
    client = TestClient(app)
    path = '/v1/consoles/c/preparation/status'
    assert client.post(path, json={'reservation_id': 'a'}).status_code == 401
    response = client.post(path, json={'reservation_id': 'a'}, headers={'Authorization': 'Bearer test-token'})
    assert response.status_code == 200
    assert response.json()['data'] == {'stage': 'control_ack'}
    response = client.post(path, json={'reservation_id': 'b'}, headers={'Authorization': 'Bearer test-token'})
    assert response.json()['data'] == {}
