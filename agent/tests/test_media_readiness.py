"""BUG-0056: preparo antigo e socket aberto não provam mídia atual."""
import time
from dataclasses import replace

import pytest

from test_job_isolation import runtime, target
from consoleagent.media import Frame


@pytest.fixture(autouse=True)
def frozen_media_clock(monkeypatch):
    monkeypatch.setattr(time, 'monotonic', lambda: 1000.0)


def test_stale_host_without_first_frame_cannot_start_session(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    monkeypatch.setattr(link, 'frame', lambda: Frame(False, 'Sem quadro no IP salvo.'))
    ok, message = rt.start_session('s1')
    try:
        assert not ok
        assert 'Inconclusivo' in message and 'IP' in message
        assert not rt.session_id and rt.pad is None
    finally:
        rt.revoke('s1')


def test_completed_prepare_without_current_image_is_not_reused(monkeypatch):
    rt, link = runtime(monkeypatch)
    game = {'slug': 'a', 'reservation_id': 'paid'}
    old = rt.start_job(target(), 'prepare', game)
    monkeypatch.setattr(link, 'frame', lambda: Frame(False, 'Sem imagem.'))
    # Isola a reutilização: uma tentativa nova não chega ao hardware.
    monkeypatch.setattr(rt, '_bringup', lambda *args: (_ for _ in ()).throw(RuntimeError('sem mídia')))
    new = rt.start_job(target(), 'prepare', game)
    assert new is not old and new.state == 'failed'


def test_image_lost_during_open_game_cannot_finish_prepare(monkeypatch):
    rt, link = runtime(monkeypatch)
    def opened(*args):
        monkeypatch.setattr(link, 'frame', lambda: Frame(False, 'Sem imagem.'))
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opened)
    job = rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    assert job.state == 'failed'
    assert 'Inconclusivo' in job.message


@pytest.mark.parametrize('age,has_frame,expected', [(0, True, True), (10, True, False), (0, False, False)])
def test_native_media_requires_recent_decoded_frame_even_when_socket_running(monkeypatch, age, has_frame, expected):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'connect')
    link.last_video_at = time.monotonic() - age
    # Um quadro preto decodificado também prova transporte; frame().ok mede conteúdo.
    link.video_frame = lambda: object() if has_frame else None
    monkeypatch.setattr(link, 'frame', lambda: Frame(False, 'Imagem preta.'))
    ok, _ = rt.start_session('s1')
    try:
        assert ok is expected
    finally:
        rt.revoke('s1')


def test_same_ip_and_legacy_psn_happy_path(monkeypatch):
    rt, _ = runtime(monkeypatch)
    t = replace(target(), local_host='192.0.2.10')
    assert rt.start_job(t, 'prepare', {'slug': 'a', 'reservation_id': 'paid'}).state == 'ok'
    assert rt.start_session('s1')[0]
    rt.revoke('s1')


def test_agent_restart_does_not_reuse_previous_proof(monkeypatch):
    rt, _ = runtime(monkeypatch)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    restarted, _ = runtime(monkeypatch)
    assert not restarted.start_session('s1')[0]
    assert not restarted.session_id


def test_registration_mac_mismatch_never_publishes_ready(monkeypatch):
    from consoleagent import links
    from types import SimpleNamespace
    rt, link = runtime(monkeypatch)
    t = replace(target(), protected_identity=True, expected_account_id='42',
                approved_mac='001122334455', approved_duid='ab' * 32)
    def start(*args):
        # Mesmo check usado pelo DirectLink ao selecionar o registro da interface.
        links.DirectLink()._user_for(SimpleNamespace(mac_address='112233445566'), t, None)
    monkeypatch.setattr(link, 'start', start)
    job = rt.start_job(t, 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    assert job.state == 'failed' and not rt.session_id
    assert 'Inconclusivo' in job.message and 'IP' in job.message


def test_retry_after_lost_start_response_requires_media_again(monkeypatch):
    rt, link = runtime(monkeypatch)
    rt.start_job(target(), 'prepare', {'slug': 'a', 'reservation_id': 'paid'})
    assert rt.start_session('s1')[0]  # agente liberou, mas API não recebeu a resposta
    monkeypatch.setattr(link, 'frame', lambda: Frame(False, 'Sem imagem.'))
    try:
        ok, message = rt.start_stream(target(), 's1', require_media=True)
        assert not ok and 'Inconclusivo' in message
    finally:
        rt.revoke('s1')
