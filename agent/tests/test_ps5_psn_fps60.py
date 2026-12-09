"""MEL-0132: pedir 720p a 60 FPS ao PS5 pela PSN (chave local, desligada por padrão; recusa volta a 30)."""
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import av
import pytest

from consoleagent.config import AgentConfig, ConfigError, load
from consoleagent.links import PsnLink
from remoteplay.psn import media
from remoteplay.psn.media import MediaNegotiationError, stream_options
from remoteplay.psn.native import open_authorized_connection
from test_ps5_psn_720p_high import Store, TARGET


def test_default_is_unchanged():
    assert AgentConfig('offline', 'synthetic', 'synthetic').ps5_psn_fps60_enabled is False
    assert PsnLink()._ps5_fps60 is False
    assert PsnLink(ps5_psn_fps60_enabled=True)._ps5_fps60 is True
    assert stream_options(None, None, None, platform='PS5') == dict(resolution='720p', fps=30, quality='medium')
    assert stream_options(None, None, None, platform='PS5', ps5_720p_high=True)['fps'] == 30


def test_fps60_only_for_ps5_720p():
    assert stream_options(None, None, None, platform='PS5', ps5_fps60=True) == dict(
        resolution='720p', fps=60, quality='medium')
    assert stream_options(None, None, None, platform='PS5', ps5_fps60=True, ps5_720p_high=True) == dict(
        resolution='720p', fps=60, quality='high')
    # 1080p nunca vai a 60; PS4 segue o cadastro do console.
    assert stream_options(None, None, None, platform='PS5', ps5_fps60=True, ps5_1080p=True)['fps'] == 30
    assert stream_options('720p', 30, 6000, ps5_fps60=True) == stream_options('720p', 30, 6000)


@pytest.mark.parametrize('value', ['true', 0, 1, None])
def test_invalid_flag(tmp_path, value):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='offline', agent_token='synthetic',
                                    api_to_agent_token='synthetic', ps5_psn_fps60_enabled=value)))
    with pytest.raises(ConfigError, match='ps5_psn_fps60_enabled'):
        load(path)


def _patch_connection(monkeypatch, receiver, refuse):
    calls = []

    @asynccontextmanager
    async def connection(*args, **kw):
        calls.append((kw['resolution'], kw['fps'], kw['quality']))
        if calls[-1] in refuse:
            raise MediaNegotiationError('recusa sintética')
        receiver.latest_video = av.VideoFrame(1280, 720, 'yuv420p')
        yield NS()

    monkeypatch.setattr('remoteplay.psn.connection.open_psn_connection', connection)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize('flags,refuse,expected', [
    (dict(), (), [('720p', 30, 'medium')]),
    (dict(ps5_fps60=True), (), [('720p', 60, 'medium')]),
    (dict(ps5_fps60=True, ps5_720p_high=True), (), [('720p', 60, 'high')]),
    # recusa do 60 FPS cai para os perfis de 30 FPS já existentes
    (dict(ps5_fps60=True, ps5_720p_high=True), (('720p', 60, 'high'),), [('720p', 60, 'high'), ('720p', 30, 'high')]),
    (dict(ps5_fps60=True), (('720p', 60, 'medium'),), [('720p', 60, 'medium'), ('720p', 30, 'medium')]),
    # com 1080p pedido, o 60 FPS não entra
    (dict(ps5_fps60=True, ps5_1080p=True), (), [('1080p', 30, 'very_high')]),
])
async def test_profiles_and_fallback(monkeypatch, flags, refuse, expected):
    receiver = NS(latest_video=None)
    calls = _patch_connection(monkeypatch, receiver, refuse)
    async with open_authorized_connection(None, Store(), TARGET, receiver, None, enabled=True, **flags):
        pass
    assert calls == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('fps,flag,expected', [(30, False, 30), (60, False, 30), (60, True, 60), (30, True, 60)])
async def test_media_channel_only_honors_explicit_ps5_fps60(monkeypatch, fps, flag, expected):
    seen = {}

    class Stop(Exception):
        pass

    def session(*args, **kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(media, 'Session', session)
    with pytest.raises(Stop):
        async with media.open_ps4_media(NS(transport=None), {'addr': '0', 'port': 1}, None, None, None, b'x',
                                        None, platform='PS5', resolution='720p', fps=fps, quality='high', ps5_fps60=flag):
            pytest.fail('não abre')
    assert seen['fps'] == expected
