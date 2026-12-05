"""MEL-0083: pedir 720p em qualidade alta ao PS5 pela PSN (opt-in local)."""
import base64
import json
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS

import av
import pytest

from consoleagent.config import AgentConfig, ConfigError, load
from consoleagent.links import PsnLink
from remoteplay.psn import media
from remoteplay.psn.media import MediaNegotiationError, stream_options
from remoteplay.psn.native import open_authorized_connection


class Store:
    def get(self, key):
        return dict(status='linked', account_id=base64.b64encode((42).to_bytes(8, 'little')).decode())

    async def access_token(self, key, renew):
        return 'synthetic'


TARGET = NS(platform='PS5', ps5_psn_authorized=True, psn_account_id='synthetic', psn_device_uid='ab' * 32)


@pytest.mark.parametrize('value', ['true', 0, 1, None])
def test_invalid_flag(tmp_path, value):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='offline', agent_token='synthetic',
                                    api_to_agent_token='synthetic', ps5_psn_720p_high_enabled=value)))
    with pytest.raises(ConfigError, match='ps5_psn_720p_high_enabled'):
        load(path)


def test_default_is_unchanged():
    assert AgentConfig('offline', 'synthetic', 'synthetic').ps5_psn_720p_high_enabled is False
    assert PsnLink()._ps5_720p_high is False
    assert PsnLink(ps5_psn_720p_high_enabled=True)._ps5_720p_high is True
    assert stream_options(None, None, None, platform='PS5') == dict(resolution='720p', fps=30, quality='medium')
    assert stream_options(None, None, None, platform='PS5', ps5_720p_high=True) == dict(
        resolution='720p', fps=30, quality='high')
    # PS4 segue o cadastro do console.
    assert stream_options('720p', 30, 6000, ps5_720p_high=True) == stream_options('720p', 30, 6000)


def _patch_connection(monkeypatch, receiver, refuse=()):
    calls = []

    @asynccontextmanager
    async def connection(*args, **kw):
        calls.append((kw['resolution'], kw['quality']))
        if (kw['resolution'], kw['quality']) in refuse:
            raise MediaNegotiationError('recusa sintética')
        receiver.latest_video = av.VideoFrame(1280, 720, 'yuv420p')
        yield NS()

    monkeypatch.setattr('remoteplay.psn.connection.open_psn_connection', connection)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize('flags,refuse,expected', [
    (dict(), (), [('720p', 'medium')]),
    (dict(ps5_720p_high=True), (), [('720p', 'high')]),
    (dict(ps5_720p_high=True), (('720p', 'high'),), [('720p', 'high'), ('720p', 'medium')]),
    (dict(ps5_720p_high=True, ps5_1080p=True), (('1080p', 'very_high'), ('720p', 'high')),
     [('1080p', 'very_high'), ('720p', 'high'), ('720p', 'medium')]),
])
async def test_profiles_and_fallback(monkeypatch, caplog, flags, refuse, expected):
    receiver = NS(latest_video=None)
    calls = _patch_connection(monkeypatch, receiver, refuse)
    caplog.set_level(logging.INFO, logger='consoleagent.psn_video')
    async with open_authorized_connection(None, Store(), TARGET, receiver, None, enabled=True, **flags):
        pass
    assert calls == expected
    assert f'quality={expected[0][1]}' in caplog.text


@pytest.mark.asyncio
async def test_refusal_of_conservative_profile_is_raised(monkeypatch):
    receiver = NS(latest_video=None)
    calls = _patch_connection(monkeypatch, receiver, (('720p', 'high'), ('720p', 'medium')))
    with pytest.raises(MediaNegotiationError):
        async with open_authorized_connection(None, Store(), TARGET, receiver, None, enabled=True,
                                              ps5_720p_high=True):
            pytest.fail('sessão recusada')
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('quality,bitrate_name', [('medium', 'medium'), ('high', 'high'), ('very_low', 'medium')])
async def test_media_channel_keeps_requested_ps5_quality(monkeypatch, quality, bitrate_name):
    seen = {}

    class Stop(Exception):
        pass

    def session(*args, **kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(media, 'Session', session)
    with pytest.raises(Stop):
        async with media.open_ps4_media(NS(transport=None), {'addr': '0', 'port': 1}, None, None, None, b'x',
                                        None, platform='PS5', resolution='720p', quality=quality):
            pytest.fail('não abre')
    assert (seen['resolution'], seen['quality']) == ('720p', bitrate_name)


@pytest.mark.asyncio
async def test_retry_discards_audio_from_refused_attempt(monkeypatch):
    from consoleagent.links import _make_receiver

    class Base:
        pass

    receiver = _make_receiver(Base)
    audio = av.AudioFrame(format='s16', layout='stereo', samples=480)
    audio.sample_rate = 48000
    seen = []

    @asynccontextmanager
    async def connection(*args, **kw):
        seen.append(len(receiver.audio_snapshot()))
        if kw['quality'] == 'high':
            receiver.handle_audio(audio)
            raise MediaNegotiationError('recusa sintética')
        yield NS()

    monkeypatch.setattr('remoteplay.psn.connection.open_psn_connection', connection)
    async with open_authorized_connection(None, Store(), TARGET, receiver, None, enabled=True,
                                          ps5_720p_high=True):
        pass
    assert seen == [0, 0]
