"""MEL-0042: somente OCR sintético e links/controles simulados."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from consoleagent.screen_guard import classify_screen, profile_verdict, ScreenMonitor
from consoleagent.config import AgentConfig
from consoleagent.runtime import ConsoleRuntime, Deps


@pytest.mark.parametrize('text,kind', [
    ('Ghost Recon Wildlands', 'JOGO_ESPERADO'),
    ('Ghost Recon Wildlands\nCONTROLE SEM FIO\nConecte um controle sem fio.\nOK', 'TELA_DE_SISTEMA'),
    ('Ghost Recon Wildlands\nCONTROLE SEM FIO\nOK', 'TELA_DE_SISTEMA'),
    ('Ghost Recon Wildlands\nConecte um controle', 'DESCONHECIDA'),
    ('Não é possível usar esse recurso enquanto outro usuário estiver conectado a esse PS4 pelo Uso remoto.', 'TELA_DE_SISTEMA'),
    ('Quem está usando este controle?\nPerfil A\nPerfil B', 'TELA_DE_SISTEMA'),
    ('Menu rápido\nFechar aplicativo\nEnergia', 'TELA_DE_SISTEMA'),
    ('Novidades\nO que você anda fazendo\nPlayStation Store\nPerfil A', 'TELA_DE_SISTEMA'),
    ('Ghost Recon Wildlands\nPausado\nContinuar\nOpções', 'JOGO_ESPERADO'),
    ('Carregando…', 'DESCONHECIDA'),
    ('cutscene\nConecte a antena\nOK', 'DESCONHECIDA'),
    ('Ghost Recon', 'DESCONHECIDA'),
    ('Conecte um controle', 'DESCONHECIDA'),
    ('Ghost Recon Wildlands 2', 'DESCONHECIDA'),
])
def test_classification(text, kind):
    assert classify_screen(text.splitlines(), 'Ghost Recon Wildlands') == kind


@pytest.mark.parametrize('names,unique,result', [
    (['Perfil A'], True, 'confirmado'),
    (['Perfil B'], True, 'divergente'),
    (['Perfil A', 'Perfil A'], True, 'inconclusivo'),
    (['Perfil A'], False, 'inconclusivo'),
    ([], True, 'inconclusivo'),
    (['???'], True, 'inconclusivo'),
    (['Perfil'], True, 'divergente'),
])
def test_profile(names, unique, result):
    assert profile_verdict(names, 'Perfil A', unique=unique) == result


def test_monitor_transients_and_latched_interruption():
    m = ScreenMonitor('Ghost Recon Wildlands', grace=3)
    for t, lines in [(0, ['Ghost Recon Wildlands']), (1, []), (2, ['Carregando']),
                     (3, ['Ghost Recon Wildlands', 'Pausado']), (5, []), (7, ['cutscene'])]:
        assert not m.observe(lines, t)
    assert m.observe([], 8)  # jogo derrubado, título ausente por 3 s
    assert m.observe(['Ghost Recon Wildlands'], 9)  # voltar não reconfirma perfil


def test_system_overlay_interrupts_immediately():
    assert ScreenMonitor('Ghost Recon Wildlands').observe(
        ['Ghost Recon Wildlands', 'Conecte um controle sem fio.', 'OK'], 0)


def runtime(enabled=True):
    pad = SimpleNamespace(reset=lambda: None, close=lambda: None,
                          apply=lambda c: pytest.fail('input não deveria chegar ao console'))
    link = SimpleNamespace(running=True, new_pad=lambda: pad, last_video_at=1,
                           video_frame=lambda: object())
    r = ConsoleRuntime(AgentConfig('fake', 'fake', 'fake', screen_guard_enabled=enabled), Deps(link))
    r.session_id = 'simulated-session'
    return r


def test_f4_recovery_is_bound_to_session_and_generation(monkeypatch):
    from consoleagent.runtime import Target, Job
    r = runtime()
    r._screen_interrupted = True
    launched = []
    def launch(*args, **kwargs):
        launched.append(args)
        return Job('prepare', 'qa', 'running')
    monkeypatch.setattr(r, '_launch', launch)
    game = {'slug': 'qa', 'recovery_session_id': r.session_id, 'profile_generation_floor': 27}
    assert r.start_job(Target('qa', 'lan', None, 'PS4', '', ''), 'prepare', game).state == 'running'
    assert len(launched) == 1
    assert r.start_job(Target('qa', 'lan', None, 'PS4', '', ''), 'prepare', {**game, 'recovery_session_id': 'other'}).state == 'failed'
    assert len(launched) == 1


def test_f4_recovery_after_restart_uses_generation_floor(monkeypatch):
    import time
    from consoleagent.runtime import Target
    r = runtime()
    r.session_id = ''
    r.link.last_video_at = time.monotonic()
    monkeypatch.setattr(r, '_bringup', lambda *a: 'Conectado')
    monkeypatch.setattr(r, '_open_game', lambda *a: 'Confirmado')
    monkeypatch.setattr(r, '_job_event', lambda *a, **k: None)
    job = r.start_job(Target('qa', 'lan', None, 'PS4', '', '', profile_version=2), 'prepare',
                      {'slug': 'qa', 'recovery_session_id': 'recovering', 'profile_generation_floor': 27})
    job.thread.join(3)
    assert job.state == 'ok'
    assert job.data['profile_check']['generation'] > 27
    assert not r.media_allowed('recovering', 27)
    reused = r.start_job(Target('qa', 'lan', None, 'PS4', '', '', profile_version=2), 'prepare',
                        {'slug': 'qa', 'recovery_session_id': 'recovering', 'profile_generation_floor': 28})
    assert reused is job  # O status inconclusivo do trabalho não cria outro trabalho.
    r._profile_proof_at -= 31
    renewed = r.start_job(Target('qa', 'lan', None, 'PS4', '', '', profile_version=2), 'prepare',
                         {'slug': 'qa', 'recovery_session_id': 'recovering', 'profile_generation_floor': 28})
    renewed.thread.join(3)
    assert renewed is not job


def test_runtime_cuts_control_and_invalidates_generation(monkeypatch):
    r = runtime()
    r._screen_monitor = ScreenMonitor('Ghost Recon Wildlands')
    r._profile_confirmed = True
    r.pad = r.link.new_pad()
    monkeypatch.setattr(r, '_screen_text', lambda: ['Conecte um controle sem fio.'])
    r._poll_screen()
    assert r._screen_interrupted and r.pad is None
    assert r.video_generation == 1
    assert not r.media_allowed('simulated-session', 0)
    assert r.stream_status()['screen_state'] == 'interrompida'
    r.input('simulated-session', {})
    monkeypatch.setattr(r, '_screen_text', lambda: ['Ghost Recon Wildlands'])
    r._poll_screen()
    assert not r.media_allowed('simulated-session', 1)
    assert r.video_generation == 1


def test_disabled_preserves_path():
    r = runtime(False)
    assert r.media_allowed('simulated-session', 0)


@pytest.mark.parametrize('running,lines', [
    ('CUSA00001', ['Ghost Recon Wildlands']),
    ('', ['Ghost Recon Wildlands', 'Conecte um controle sem fio.']),
    ('', ['Conecte um controle']),
])
def test_safe_prepare_never_touches_unknown_or_already_open(running, lines):
    from consoleagent.standard_flow import open_game, FlowError
    state = SimpleNamespace(available=True, read=lambda: SimpleNamespace(
        online=True, title_id=running, title_name='Ghost Recon Wildlands'))
    pad = SimpleNamespace(press=lambda *a: pytest.fail('toque inseguro'))
    with pytest.raises(FlowError, match='[Ii]nconclusivo'):
        open_game(pad, state, lambda: True, 'CUSA00001', safe_screen=True,
                  read_name=lambda: 'Ghost Recon Wildlands', read_screen=lambda: lines,
                  title_name='Ghost Recon Wildlands', sleep=lambda _: None)


def test_safe_prepare_overlay_after_launch():
    from consoleagent.standard_flow import open_game, FlowError
    launched = [False]
    def press(*args):
        launched[0] = True
    def lines():
        return (['Ghost Recon Wildlands', 'Conecte um controle sem fio.'] if launched[0]
                else ['Ghost Recon Wildlands', 'Iniciar'])
    state = SimpleNamespace(available=True, read=lambda: SimpleNamespace(
        online=True, title_id='CUSA00001' if launched[0] else '', title_name='Ghost Recon Wildlands'))
    with pytest.raises(FlowError, match='[Ii]nconclusivo'):
        open_game(SimpleNamespace(press=press), state, lambda: True, 'CUSA00001',
                  safe_screen=True, read_name=lambda: 'Ghost Recon Wildlands', read_screen=lines,
                  verify_profile=lambda: True,
                  title_name='Ghost Recon Wildlands', sleep=lambda _: None, settle=0)


def test_safe_prepare_success_requires_profile_and_new_game():
    from consoleagent.standard_flow import open_game
    launched, presses, proofs = [False], [], []
    def press(name, hold):
        presses.append(name)
        launched[0] = True
    state = SimpleNamespace(available=True, read=lambda: SimpleNamespace(
        online=True, title_id='CUSA00001' if launched[0] else '', title_name='Ghost Recon Wildlands'))
    result = open_game(SimpleNamespace(press=press), state, lambda: True, 'CUSA00001',
                       safe_screen=True, read_name=lambda: 'Ghost Recon Wildlands',
                       read_screen=lambda: ['Ghost Recon Wildlands'] if launched[0] else
                           ['Ghost Recon Wildlands', 'Iniciar'],
                       verify_profile=lambda: proofs.append(True) or True,
                       title_name='Ghost Recon Wildlands', sleep=lambda _: None, settle=0)
    assert result.title_id == 'CUSA00001' and proofs == [True]
    assert presses == ['cross']


def test_safe_prepare_refuses_duplicate_profile_before_cross():
    from consoleagent.standard_flow import open_game, FlowError
    state = SimpleNamespace(available=True, read=lambda: SimpleNamespace(online=True, title_id=''))
    with pytest.raises(FlowError, match='Inconclusivo'):
        open_game(SimpleNamespace(press=lambda *a: pytest.fail('perfil ambíguo')), state,
                  lambda: True, 'CUSA00001', safe_screen=True,
                  read_name=lambda: 'Ghost Recon Wildlands',
                  read_screen=lambda: ['Ghost Recon Wildlands', 'Iniciar'],
                  verify_profile=lambda: profile_verdict(['Perfil A', 'Perfil A'], 'Perfil A', unique=True) == 'confirmado',
                  title_name='Ghost Recon Wildlands')


def test_preparation_needs_fresh_video(monkeypatch):
    r = runtime()
    r.link.last_video_at = 0
    assert not r._fresh_screen()


def test_revoking_does_not_reuse_profile_proof():
    r = runtime()
    r._profile_confirmed = True
    r.revoke('simulated-session')
    assert not r._profile_confirmed


def test_profile_event_is_local_and_escaped(caplog):
    from consoleagent.telemetry import profile_observed
    with caplog.at_level('INFO', logger='consoleagent.lifecycle'):
        profile_observed('divergente', ['Perfil sintético\nevent=falso'])
    assert 'profile.observed' in caplog.text
    assert r'\nevent=falso' in caplog.text
    r = runtime()
    assert 'Perfil sintético' not in str(r.stream_status())


def test_packet_gate_blocks_encoded_and_retransmitted_packets():
    from consoleagent.webrtc import guard_transport
    allowed, sent = [True], []
    async def send(packet):
        sent.append(packet)
    transport = SimpleNamespace(_send_rtp=send)
    guard_transport(transport, lambda: allowed[0])
    asyncio.run(transport._send_rtp(b'frame'))
    allowed[0] = False
    with pytest.raises(ConnectionError):
        asyncio.run(transport._send_rtp(b'nack-retransmission'))
    assert sent == [b'frame']


def test_input_of_old_generation_cannot_reactivate_after_new_proof():
    r = runtime()
    r._profile_confirmed = True
    r.video_generation = 2
    r.input('simulated-session', {}, generation=1)


def test_system_screen_before_activation_blocks_even_recent_proof(monkeypatch):
    import time
    r = runtime()
    r.session_id = None
    r._profile_confirmed = True
    r._profile_proof_at = time.monotonic()
    r._screen_monitor = ScreenMonitor('Ghost Recon Wildlands')
    monkeypatch.setattr(r, '_screen_text', lambda: ['Conecte um controle sem fio.'])
    assert not r.start_session('simulated-session')[0]


def test_complete_simulated_preparation_interruption_and_new_proof(monkeypatch):
    import time
    from PIL import Image
    from consoleagent import presence, vision
    from consoleagent.runtime import Target, Job
    r = runtime()
    r.session_id = None
    r.link.last_video_at = time.monotonic()
    r.link.frame = lambda: SimpleNamespace(ok=True, image=Image.new('RGB', (1000, 600)), message='simulado')
    r.link.kind = 'simulation'
    launched = [False]
    state = SimpleNamespace(available=True, read=lambda: SimpleNamespace(
        online=True, title_id='CUSA00001' if launched[0] else '', title_name='Ghost Recon Wildlands'))
    monkeypatch.setattr(presence, 'StateReader', lambda *a: state)
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Perfil A'])
    monkeypatch.setattr(r, '_screen_text', lambda image=None: ['Ghost Recon Wildlands'] if launched[0]
                        else ['Ghost Recon Wildlands', 'Iniciar'])
    monkeypatch.setattr(r, '_focused_name', lambda image=None: 'Ghost Recon Wildlands')
    monkeypatch.setattr(r, '_bringup', lambda *a: 'Conexão simulada.')
    monkeypatch.setattr(r, '_schedule_idle_release', lambda *a: None)
    monkeypatch.setattr(r, '_sleep', lambda s: None)
    pad = SimpleNamespace(reset=lambda: None, close=lambda: None,
                          press=lambda *a: launched.__setitem__(0, True))
    r.link.new_pad = lambda: pad
    t = Target('simulado', 'lan', None, 'PS4', '', '', expected_profile_name='Perfil A',
               profile_version=1, profile_name_unique=True)
    game = {'slug': 'ghost', 'title': 'Ghost Recon Wildlands', 'title_id': 'CUSA00001', 'settle_seconds': 0}
    j = Job('prepare', 'ghost')
    r.job = j
    r._run(t, j, game)
    assert j.state == 'ok' and j.data['profile_check']['status'] == 'confirmado'
    first_generation = r.video_generation
    r.session_id = 'simulated-session'
    monkeypatch.setattr(r, '_screen_text', lambda image=None: ['Menu inicial'])
    r._poll_screen()
    assert r._screen_interrupted and not r.media_allowed(r.session_id, first_generation)
    launched[0] = False  # equipe voltou ao menu correto, sem aplicação aberta
    monkeypatch.setattr(r, '_screen_text', lambda image=None: ['Ghost Recon Wildlands'] if launched[0]
                        else ['Ghost Recon Wildlands', 'Iniciar'])
    j2 = Job('prepare', 'ghost')
    r.job = j2
    r._run(t, j2, game, reset_connection=False)
    assert j2.state == 'ok' and r.video_generation > first_generation
    assert r.media_allowed(r.session_id, r.video_generation)
    assert not r.media_allowed(r.session_id, first_generation)


@pytest.mark.parametrize('passthrough', [False, True])
def test_webrtc_hub_wires_generation_gate_to_all_media(passthrough):
    from aiortc import RTCPeerConnection, MediaStreamTrack
    from aiortc.mediastreams import MediaStreamError
    from consoleagent.webrtc import WebRtcHub

    class SyntheticTrack(MediaStreamTrack):
        fallback = True

        def __init__(self, kind):
            super().__init__()
            self.kind = kind

        async def recv(self):
            pytest.fail('mídia revogada chegou à fonte simulada')

        def use_fallback(self):
            pass

    async def run():
        peer = RTCPeerConnection()
        peer.addTransceiver('video', direction='recvonly')
        peer.addTransceiver('audio', direction='recvonly')
        allowed = [True]
        audio = SyntheticTrack('audio')
        link = SimpleNamespace(running=True, video_fps=30, audio_track=lambda: audio,
                               encoded_video_track=lambda decoded: SyntheticTrack('video'))
        hub = WebRtcHub(ice_servers=[], experimental_h264_passthrough=passthrough)
        connection = None
        try:
            await peer.setLocalDescription(await peer.createOffer())
            await hub.answer('simulado', 's', {'type': 'offer', 'sdp': peer.localDescription.sdp},
                             link, media_allowed=lambda: allowed[0])
            connection = hub.peers['simulado']['pc']
            allowed[0] = False
            for kind in ('video', 'audio'):
                with pytest.raises(MediaStreamError):
                    await hub.peers['simulado'][kind].recv()
            with pytest.raises(ConnectionError):
                await connection.getSenders()[0].transport._send_rtp(b'simulated-packet')
        finally:
            await hub.close('simulado')
            if connection:
                await connection.close()
            await peer.close()

    asyncio.run(run())


@pytest.mark.parametrize('kind', ['video', 'audio', 'h264'])
def test_media_guard_checks_after_pending_receive(kind):
    from aiortc.mediastreams import MediaStreamError
    from consoleagent.webrtc import guard_track
    allowed = [True]

    class Track:
        stopped = False

        async def recv(self):
            allowed[0] = False  # invalidação enquanto recv estava aguardando
            return kind

        def stop(self):
            self.stopped = True

    t = Track()
    guard_track(t, lambda: allowed[0])
    with pytest.raises(MediaStreamError):
        asyncio.run(t.recv())
    assert t.stopped


def test_profile_cut_discards_output_before_pad_cleanup(monkeypatch):
    r = runtime()
    r._screen_monitor = ScreenMonitor('Ghost Recon Wildlands')
    r._profile_confirmed = True
    calls = []
    r.link.set_video_output_blocked = lambda blocked: calls.append((blocked, r.video_generation))
    monkeypatch.setattr(r, '_drop_pad', lambda: calls.append('pad'))
    monkeypatch.setattr(r, '_screen_text', lambda: ['Conecte um controle sem fio.'])
    r._poll_screen()
    assert calls == [(True, 1), 'pad']
    assert not r.media_allowed(r.session_id, 0)


def test_receiver_profile_block_preserves_diagnostics_but_not_output():
    from consoleagent.links import _make_receiver
    rec = _make_receiver(object, passthrough=True)
    old, blocked, fresh = object(), object(), object()
    rec.handle_video(old)
    rec.encoded.push(b'\x00\x00\x01\x67\x42\xe0\x1f\x00\x00\x01\x68\xce\x00\x00\x01\x65old')
    assert rec.encoded._frames
    rec.set_video_output_blocked(True)
    assert rec.latest_video is None
    assert not rec.encoded._frames
    rec.handle_video(blocked)
    assert rec.latest_video is None
    assert rec.diagnostic_video is blocked
    rec.set_video_output_blocked(False)
    assert rec.latest_video is None
    assert rec.encoded._needs_idr
    rec.handle_video(fresh)
    assert rec.latest_video is fresh


def test_video_decode_and_cut_are_serialized():
    import threading
    from consoleagent.links import _make_receiver
    entered, release, cut_started = threading.Event(), threading.Event(), threading.Event()
    class Base:
        def handle_video_data(self, buf):
            entered.set()
            assert release.wait(2)
            self.handle_video(buf)
    rec = _make_receiver(Base)
    producer = threading.Thread(target=rec.handle_video_data, args=(object(),))
    def cut():
        cut_started.set()
        rec.set_video_output_blocked(True)
    producer.start()
    assert entered.wait(2)
    cutter = threading.Thread(target=cut)
    cutter.start()
    assert cut_started.wait(2)
    release.set()
    producer.join(2)
    cutter.join(2)
    assert not producer.is_alive() and not cutter.is_alive()
    assert rec.latest_video is None
    rec.set_video_output_blocked(False)
    assert rec.latest_video is None


def test_blocked_encoded_producer_never_repopulates_queue():
    from consoleagent.links import _make_receiver
    class Base:
        def handle_video_data(self, data):
            self.handle_video(data)
    rec = _make_receiver(Base, passthrough=True, output_blocked=True)
    rec._session = SimpleNamespace(codec='h264')
    idr = b'\x00\x00\x01\x67\x42\xe0\x1f\x00\x00\x01\x68\xce\x00\x00\x01\x65frame'
    rec.handle_video_data(idr)
    assert rec.latest_video is None and not rec.encoded._frames
    assert rec.diagnostic_video == idr
    rec.set_video_output_blocked(False)
    assert rec.latest_video is None and not rec.encoded._frames
    rec.handle_video_data(b'\x00\x00\x01\x41predicted')
    assert not rec.encoded._frames  # output needs a post-proof IDR
    rec.handle_video_data(idr)
    assert len(rec.encoded._frames) == 1


def test_reconfirmation_reopens_output_only_after_media_readiness(monkeypatch):
    from consoleagent.runtime import Target
    r = runtime()
    r._screen_interrupted = True
    r.link.last_video_at = __import__('time').monotonic()
    r.link.frame = lambda: SimpleNamespace(ok=True)
    calls = []
    r.link.set_video_output_blocked = calls.append
    monkeypatch.setattr(r, '_bringup', lambda *a: 'Conectado')
    monkeypatch.setattr(r, '_open_game', lambda *a: 'Confirmado')
    monkeypatch.setattr(r, '_job_event', lambda *a, **k: None)
    job = r.start_job(Target('qa', 'lan', None, 'PS4', '', ''), 'prepare',
                      {'slug': 'qa', 'recovery_session_id': r.session_id, 'profile_generation_floor': 10})
    job.thread.join(3)
    assert job.state == 'ok'
    assert calls == [True, False]
    assert r._profile_confirmed and not r._screen_interrupted
    assert not r.media_allowed(r.session_id, 0)


def test_chiaki_output_block_never_captures_player_frame():
    from consoleagent.links import ChiakiLink
    link = object.__new__(ChiakiLink)
    link.set_video_output_blocked(True)
    assert link.video_frame() is None  # no window/driver access while blocked


@pytest.mark.parametrize('action', ['attach', 'prepare', 'revoke'])
def test_profile_revocation_persistently_discards_native_output(monkeypatch, action):
    from consoleagent.links import _make_receiver
    from consoleagent.runtime import Target

    class Base:
        def handle_video_data(self, data):
            self.handle_video(data)

    rec = _make_receiver(Base, passthrough=True)
    rec._session = SimpleNamespace(codec='h264')
    idr = b'\x00\x00\x01\x67\x42\xe0\x1f\x00\x00\x01\x68\xce\x00\x00\x01\x65frame'
    rec.handle_video_data(idr)
    assert rec.latest_video is not None and rec.encoded._frames
    r = runtime()
    r.link.set_video_output_blocked = rec.set_video_output_blocked
    r.link.frame = lambda: SimpleNamespace(ok=True)
    r._profile_confirmed = True
    r._profile_proof_at = __import__('time').monotonic()
    r._screen_monitor = ScreenMonitor('Ghost Recon Wildlands')
    monkeypatch.setattr(r, '_job_event', lambda *a, **k: None)

    def assert_blocked():
        assert rec.latest_video is None and not rec.encoded._frames
        rec.handle_video_data(idr)
        assert rec.diagnostic_video == idr
        assert rec.latest_video is None and not rec.encoded._frames

    if action == 'attach':
        r.session_id = None
        monkeypatch.setattr(r, 'media_ready', lambda: True)
        monkeypatch.setattr(r, '_screen_text', lambda: ['Conecte um controle sem fio.'])
        assert not r.start_session('next-session')[0]
    elif action == 'prepare':
        r._screen_interrupted = True
        def bringup(*args):
            assert_blocked()  # antes de navegar ou confirmar o perfil
            raise RuntimeError('Perfil inconclusivo')
        monkeypatch.setattr(r, '_bringup', bringup)
        job = r.start_job(Target('qa', 'lan', None, 'PS4', '', ''), 'prepare',
                          {'slug': 'qa', 'recovery_session_id': r.session_id, 'profile_generation_floor': 0})
        job.thread.join(3)
        assert not job.thread.is_alive() and job.state == 'failed'
    else:
        r.revoke(r.session_id)
    assert not r._profile_confirmed
    assert_blocked()


@pytest.mark.parametrize('enabled,session', [(True, 'other-session'), (False, 'simulated-session')])
def test_revoke_keeps_output_when_guard_disabled_or_session_does_not_match(enabled, session):
    r = runtime(enabled)
    calls = []
    r.link.set_video_output_blocked = calls.append
    r.revoke(session)
    assert calls == []


def test_failed_profile_prepare_does_not_reopen_output(monkeypatch):
    from consoleagent.runtime import Target
    r = runtime()
    r._screen_interrupted = True
    calls = []
    r.link.set_video_output_blocked = calls.append
    monkeypatch.setattr(r, '_bringup', lambda *a: 'Conectado')
    def reject(*args):
        raise RuntimeError('Perfil inconclusivo')
    monkeypatch.setattr(r, '_open_game', reject)
    monkeypatch.setattr(r, '_job_event', lambda *a, **k: None)
    job = r.start_job(Target('qa', 'lan', None, 'PS4', '', ''), 'prepare',
                      {'slug': 'qa', 'recovery_session_id': r.session_id, 'profile_generation_floor': 10})
    job.thread.join(3)
    assert job.state == 'failed'
    assert calls == [True]
    assert not r._profile_confirmed


@pytest.mark.parametrize('diagnostic', ['absent', None, 'private'])
def test_diagnostic_capture_legacy_fallback_preserves_explicit_none(monkeypatch, diagnostic):
    from consoleagent import links, media
    link = links.DirectLink()
    output = SimpleNamespace(width=16, height=16)
    private = SimpleNamespace(width=32, height=32)
    link.receiver = SimpleNamespace(latest_video=output)
    if diagnostic != 'absent':
        link.receiver.diagnostic_video = private if diagnostic == 'private' else None
    captured = []
    monkeypatch.setattr(links, '_luma', lambda frame: captured.append(frame))
    monkeypatch.setattr(media, 'frame_from_luma', lambda *args: media.Frame(True, 'live'))
    result = link.frame()
    assert result.ok is (diagnostic is not None)
    assert captured == ([] if diagnostic is None else [private if diagnostic == 'private' else output])
