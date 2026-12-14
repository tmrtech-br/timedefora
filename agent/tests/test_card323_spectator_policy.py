"""Privacy policy uses strict booleans; synthetic runtime, no console access."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent.screen_guard import SpectatorScreenGate
from consoleagent.spectators import ExistingVideoSource


def runtime(flag=False, platform='PS5'):
    return SimpleNamespace(
        link=SimpleNamespace(raw_remote_play_video=True), session_id='s', video_generation=1,
        _target=SimpleNamespace(platform=platform), cfg=SimpleNamespace(screen_guard_enabled=False),
        spectator_requires_screen_guard=flag, spectator_screen_gate=SpectatorScreenGate(),
        spectator_overlay_gate=SpectatorScreenGate(), media_allowed=lambda *args: True)


def test_explicit_false_allows_ps5_without_guard_screen_or_overlay_ocr():
    r = runtime()
    assert ExistingVideoSource(r, 's').allowed()


@pytest.mark.parametrize('flag', [True, None, 0, 1, 'false', [], {}])
def test_other_values_and_missing_policy_remain_closed(flag):
    r = runtime(flag)
    assert not ExistingVideoSource(r, 's').allowed()
    del r.spectator_requires_screen_guard
    assert not ExistingVideoSource(r, 's').allowed()


def test_false_never_bypasses_ps4_raw_frames_session_generation_or_media_authority():
    for key, value in [('_target', SimpleNamespace(platform='PS4')),
                       ('link', SimpleNamespace(raw_remote_play_video=False)),
                       ('session_id', 'other'), ('video_generation', 2),
                       ('media_allowed', lambda *args: False)]:
        r = runtime()
        source = ExistingVideoSource(r, 's')
        setattr(r, key, value)
        assert not source.allowed(), key


def test_policy_change_restores_both_ocr_gates_for_existing_source():
    r = runtime()
    source = ExistingVideoSource(r, 's')
    assert source.allowed()
    r.spectator_requires_screen_guard = True
    r.cfg.screen_guard_enabled = True
    assert not source.allowed()
    r.spectator_screen_gate.observe('s', 1, 'JOGO_ESPERADO')
    assert not source.allowed()
    r.spectator_overlay_gate.observe('s', 1, 'JOGO_ESPERADO')
    assert source.allowed()


@pytest.mark.parametrize('flag, expected', [(False, False), (True, True), (None, True), (0, True), ('false', True)])
def test_authenticated_offer_and_renew_receive_strict_policy(monkeypatch, flag, expected):
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent.server import create_app

    app = create_app(AgentConfig('unused', 'synthetic', 'synthetic'))
    r = runtime()
    r.session_id = str(uuid4())
    r.streaming = True
    app.state.runtimes['bench'] = r
    sources = []
    async def answer(binding, offer, source, allowed, **kw):
        sources.append(source)
        return {'type': 'answer', 'sdp': 'synthetic'}
    monkeypatch.setattr(app.state.spectators, 'answer', answer)
    monkeypatch.setattr(app.state.spectators, 'renew', lambda *args: None)
    body = {'target': {'physical_device_id': str(uuid4()), 'spectator_requires_screen_guard': flag},
            'grant_id': str(uuid4()), 'session_id': r.session_id, 'generation': 1,
            'lease_ms': 2000, 'offer': {}}
    client = TestClient(app)  # no background sampling or hardware
    endpoint = '/v1/spectators/bench/'
    assert client.post(endpoint+'offer', json=body).status_code == 401
    assert r.spectator_requires_screen_guard is False
    headers = {'Authorization': 'Bearer synthetic'}
    assert client.post(endpoint+'offer', json=body, headers=headers).status_code == 200
    assert r.spectator_requires_screen_guard is expected
    del body['target']['spectator_requires_screen_guard']
    assert client.post(endpoint+'renew', json=body, headers=headers).status_code == 200
    assert r.spectator_requires_screen_guard is True
