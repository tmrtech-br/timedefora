from types import SimpleNamespace

import httpx
import pytest

from consoleagent.multiplayer_gate import GateSignalError, GateSignals


def client(post):
    return GateSignals('https://example.invalid', 'fake-token',
                       {'console_id': 'console', 'generation': 9, 'binding': 'a' * 64}, 4, post=post)


def test_signal_binds_generation_and_lease():
    sent = []
    def post(url, **kwargs):
        sent.append((url, kwargs))
        return SimpleNamespace(status_code=200, json=lambda: {'state': 'opening', 'generation': 5})
    signals = client(post)
    assert signals.signal('begin') == 'opening'
    assert signals.generation == 5
    assert sent[0][1]['json']['gate_generation'] == 4
    assert sent[0][1]['json']['lease_generation'] == 9
    assert sent[0][1]['headers']['Authorization'] == 'Bearer fake-token'


def test_uncertain_or_stale_response_never_advances():
    signals = client(lambda *a, **kw: SimpleNamespace(status_code=200,
                     json=lambda: {'state': 'opening', 'generation': 99}))
    with pytest.raises(GateSignalError):
        signals.signal('begin')
    assert signals.generation == 4
    def failure(*args, **kwargs):
        raise httpx.ReadTimeout('test')
    with pytest.raises(GateSignalError):
        client(failure).signal('begin')


def test_heartbeat_includes_boot_only_when_gate_enabled():
    import json
    from consoleagent import heartbeat
    from consoleagent.boot_identity import BOOT_ID
    from consoleagent.config import AgentConfig
    seen = []
    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={'ok': True})
    cfg = AgentConfig('https://example.invalid', 'fake-token', 'fake-command')
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert heartbeat.send_once(cfg, client)[0]
        cfg.mel0049_gate_enabled = True
        assert heartbeat.send_once(cfg, client)[0]
    assert 'agent_boot_id' not in seen[0]
    assert seen[1]['agent_boot_id'] == BOOT_ID
