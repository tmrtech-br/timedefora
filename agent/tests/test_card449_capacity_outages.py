"""Card 449: episódios de falta de vídeo por lotação informados à API."""
import asyncio
from types import SimpleNamespace

import pytest


def _ledger():
    from consoleagent.capacity_outages import CapacityOutages
    clock = [100.0]
    return CapacityOutages(now=lambda: clock[0]), clock


def test_blocked_video_is_one_episode_from_start_to_recovery():
    ledger, clock = _ledger()
    ledger.begin('s', free=lambda: False, attached=True)
    clock[0] += 10
    ledger.begin('s', free=lambda: False, attached=True)  # novo aviso do mesmo bloqueio
    clock[0] += 25
    [open_] = ledger.report('s')
    assert open_['started_seconds_ago'] == 35 and open_['ended_seconds_ago'] is None
    ledger.end('s')
    clock[0] += 5
    [done] = ledger.report('s')
    assert done['episode'] == open_['episode'] and len(done['episode']) == 32
    assert done['started_seconds_ago'] == 40 and done['ended_seconds_ago'] == 5
    assert ledger.report('outra') == []


def test_without_a_live_peer_the_episode_ends_when_capacity_is_free_again():
    ledger, clock = _ledger()
    free = [False]
    ledger.begin('s', free=lambda: free[0], attached=False)
    clock[0] += 35
    assert ledger.report('s')[0]['ended_seconds_ago'] is None
    free[0] = True
    assert ledger.report('s')[0]['ended_seconds_ago'] == 0
    clock[0] += 60
    assert ledger.report('s')[0]['ended_seconds_ago'] == 60


def test_closing_a_blocked_peer_keeps_counting_while_the_pc_is_full():
    ledger, clock = _ledger()
    ledger.begin('s', free=lambda: False, attached=True)
    ledger.detach('s')
    clock[0] += 20
    assert ledger.report('s')[0]['ended_seconds_ago'] is None


def _full_hub(monkeypatch):
    from consoleagent import n12_slots, webrtc
    slots = n12_slots.NvencSlots()
    monkeypatch.setattr(n12_slots, 'NVENC_SLOTS', slots)
    leases = [slots.try_acquire(30) for _ in range(4)]
    return webrtc, webrtc.WebRtcHub(prefer_h264=True, video_h264_hardware='nvenc'), leases


def test_refused_admission_opens_an_episode_and_success_closes_it(monkeypatch):
    webrtc, hub, leases = _full_hub(monkeypatch)
    link = SimpleNamespace(video_fps=30)

    async def negotiate(*args, **kwargs):
        return {}, 'ok'

    monkeypatch.setattr(hub, '_answer', negotiate)
    with pytest.raises(webrtc.N12HostCapacity):
        asyncio.run(hub.answer('c', 's', {'type': 'offer'}, link))
    assert hub.capacity_outages.report('s')[0]['ended_seconds_ago'] is None
    leases.pop().release()
    asyncio.run(hub.answer('c', 's', {'type': 'offer'}, link))
    assert hub.capacity_outages.report('s')[0]['ended_seconds_ago'] is not None


def test_refusal_while_the_previous_video_still_plays_is_not_an_outage(monkeypatch):
    webrtc, hub, leases = _full_hub(monkeypatch)
    hub.peers['c'] = {'session_id': 's'}  # vídeo direto ativo: sem ponto próprio
    with pytest.raises(webrtc.N12HostCapacity):
        asyncio.run(hub.answer('c', 's', {'type': 'offer'}, SimpleNamespace(video_fps=30)))
    assert hub.capacity_outages.report('s') == []


def test_software_encoder_reports_when_it_produces_again(monkeypatch):
    from consoleagent import video_encoder
    recovered = []
    encoder = video_encoder.HardwareH264(6000, None, None)
    encoder.on_capacity_recovered = lambda: recovered.append(True)
    encoder._capacity_waiting = True
    monkeypatch.setattr(video_encoder.PresetH264, '_encode_frame', lambda self, frame, force: iter([b'x']))
    assert list(encoder._encode_frame(None, False)) == [b'x'] and recovered == [True]


def test_incompatible_direct_video_reports_blocked_and_released():
    from remoteplay.media.encoded_h264 import EncodedH264Buffer
    track = EncodedH264Buffer().make_track(lambda: None, SimpleNamespace(stop=lambda: None))
    seen, available = [], [False]
    track.on_video_blocked = seen.append
    track.on_fallback_request = lambda: available[0]
    track.use_fallback('teto')  # direto continua visível: não é falta de vídeo
    assert seen == []
    track.use_fallback('codec_incompativel', block_direct=True)
    assert seen == [True]
    available[0] = True
    track.retry_pending_fallback(force=True)
    assert seen == [True, False]
    track.stop()


def test_direct_video_coming_back_closes_the_open_episode():
    from types import SimpleNamespace
    from consoleagent import webrtc
    hub = webrtc.WebRtcHub()
    entry = {'session_id': 'sid-000002'}
    hub.peers['c'] = entry
    hub._video_blocked(entry, True)  # encoder esperando vaga quando o direto volta
    webrtc.release_for_direct(entry, SimpleNamespace(fallback=False))
    assert hub.capacity_outages.report('sid-000002')[0]['ended_seconds_ago'] is not None
    assert not entry['capacity_blocked']


def test_late_notice_from_a_closed_connection_is_ignored():
    from consoleagent import webrtc
    hub = webrtc.WebRtcHub()
    old = {'session_id': 'sid-000003'}
    hub.peers['c'] = {'session_id': 'sid-000003'}  # a conexão atual já é outra
    hub._video_blocked(old, True)
    assert hub.capacity_outages.report('sid-000003') == []
