"""AUD-008: vídeo pedido antes da revogação não sobrevive a ela. Sem console nem rede."""
import asyncio
import threading
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from consoleagent.links import DirectLink  # noqa: F401  (usado pela fixture http_agent)
from test_ps5_backend_association import http_agent, CID  # noqa: F401


@pytest.mark.parametrize('route', ['lan', 'internet_psn'])
def test_video_requested_before_revocation_does_not_survive_it(http_agent, monkeypatch, route):  # noqa: F811
    client, app, _guard, payload, _config, link = http_agent
    payload['target']['route'] = route
    headers = {'Authorization': 'Bearer synthetic'}

    def call(action, **extra):
        return client.post(f'/v1/consoles/{CID}/{action}', json=payload | extra, headers=headers)

    assert call('stream/status').status_code == 200
    runtime = app.state.runtimes[CID]
    monkeypatch.setattr(link, 'new_pad', lambda: NS(reset=lambda: None, close=lambda: None, apply=lambda c: None))
    link._on = True
    assert call('stream/start', session_id='s').json()['ok']

    hub = app.state.webrtc
    negotiating, release = threading.Event(), threading.Event()
    pc = NS(close=AsyncMock())

    async def answer(console_id, session_id, offer, link, on_input=None, **options):
        negotiating.set()
        await asyncio.get_running_loop().run_in_executor(None, release.wait, 10)
        hub.peers[console_id] = {'session_id': session_id, 'pc': pc, 'video': None, 'audio': None}
        return {'type': 'answer', 'sdp': 'simulated'}, 'ok'

    monkeypatch.setattr(hub, 'answer', answer)
    result = {}
    request = threading.Thread(target=lambda: result.update(
        response=call('stream/webrtc', session_id='s', offer={'type': 'offer', 'sdp': 'simulated'})))
    request.start()
    assert negotiating.wait(10)
    runtime.revoke('s')
    release.set()
    request.join(10)

    response = result['response']
    assert response.status_code == 403
    assert response.json()['code'] == 'input_revoked'
    assert CID not in hub.peers
