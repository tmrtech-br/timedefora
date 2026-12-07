"""BUG-0066: dois pedidos seguidos (ex.: preparo/diagnóstico -> Reconhecer jogo) sem conflito de sessão."""
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from consoleagent import discovery  # noqa: E402
from consoleagent.config import AgentConfig  # noqa: E402
from consoleagent.links import LinkError, _raise_refusal  # noqa: E402
from consoleagent.media import Frame  # noqa: E402
from consoleagent.runtime import ConsoleRuntime, Deps, Target  # noqa: E402
from consoleagent.server import create_app  # noqa: E402

TOKEN = 'api-para-agente-123'
H = {'Authorization': f'Bearer {TOKEN}'}


class FakePad:
    def __init__(self):
        self.calls = []
        self.closed = False

    def press(self, name, hold=0.12):
        self.calls.append(('press', name, hold))

    def apply(self, cmd):
        self.calls.append(('apply', cmd))

    def reset(self):
        self.calls.append(('reset',))

    def close(self):
        self.closed = True


class FakeLink:
    kind = 'direct'
    available = True
    unavailable_reason = ''

    def __init__(self, busy_failures=0):
        self.running = False
        self.starts = 0
        self.stops = 0
        self.active_sessions = 0
        self.max_active_sessions = 0
        self.busy_failures = busy_failures
        self.last_video_at = 0.0

    def regist_key(self, t):
        return '0011223344556677'

    def start(self, t, sleep=lambda s: None):
        self.starts += 1
        assert self.active_sessions == 0, 'nunca duas sessões ao mesmo tempo'
        if self.busy_failures > 0:
            self.busy_failures -= 1
            _raise_refusal('O console recusou a conexão: ', 'Another Remote Play session is connected to host', t.platform)
        self.running = True
        # Native readiness requires a current decoded frame, not just a socket.
        self.last_video_at = time.monotonic()
        self.active_sessions += 1
        self.max_active_sessions = max(self.max_active_sessions, self.active_sessions)
        return ''

    def stop(self):
        self.stops += 1
        if self.running:
            self.running = False
            self.active_sessions = max(0, self.active_sessions - 1)

    def frame(self):
        if not self.running:
            return Frame(False, 'desconectado')
        return Frame(True, 'ok', std=10.0, image=SimpleNamespace(size=(640, 360), copy=lambda: None))

    def video_frame(self):
        if not self.running:
            return None
        self.last_video_at = time.monotonic()
        return object()

    def new_pad(self):
        return FakePad()

    def log_tail(self):
        return ''


def _cfg():
    return AgentConfig(
        api_url='http://127.0.0.1:8000',
        agent_token='agente',
        api_to_agent_token=TOKEN,
        chiaki_path='Z:/nao/existe/chiaki.exe',
        require_game_script=False,
    )


def _target():
    return Target(
        console_id='c1',
        route='lan',
        host='192.168.0.20',
        platform='PS4',
        identifier='PS4-118',
        nickname='PS4-118',
    )


def _discover(host, platform, timeout):
    return [discovery.ConsoleInfo(address=host or '192.168.0.20', state='ligado', status_code='200',
                                  host_id='AABBCCDDEEFF', host_type='PS4', host_name='PS4-118')]


def _stub_open(monkeypatch, rt):
    def opened(t, j, game):
        if not game.get('detect'):
            rt.ready_game = game.get('slug')
        return 'aberto'
    monkeypatch.setattr(rt, '_open_game', opened)


def test_reconhecer_jogo_reaproveita_conexao_aberta_do_preparo_anterior(monkeypatch):
    link = FakeLink()
    sleeps = []
    rt = ConsoleRuntime(_cfg(), Deps(link=link, discover=_discover, wake=lambda *a: None, sleep=sleeps.append))
    _stub_open(monkeypatch, rt)
    t = _target()

    first = rt.start_job(t, 'prepare', {'slug': 'jogo-a', 'title': 'Jogo A'}, wait=5.0)
    assert first.state == 'ok'
    assert link.starts == 1
    assert link.stops == 0
    assert rt.streaming is True

    # 6 s depois (antes da liberação ociosa de 15 s): Reconhecer jogo no mesmo slug reaproveita a conexão aberta.
    second = rt.start_job(t, 'prepare', {'slug': 'jogo-a', 'title': 'Jogo A', 'detect': True, 'force': True}, wait=5.0)
    assert second.state == 'ok'
    assert link.starts == 1  # reaproveitou a conexão aberta, não abriu segunda sessão
    assert link.max_active_sessions == 1
    assert link.stops == 1   # fechado apenas ao terminar o teste com force=True


def test_reconhecer_jogo_espera_liberacao_quando_console_ainda_esta_ocupado(monkeypatch):
    link = FakeLink(busy_failures=2)
    sleeps = []
    rt = ConsoleRuntime(_cfg(), Deps(link=link, discover=_discover, wake=lambda *a: None, sleep=sleeps.append))
    _stub_open(monkeypatch, rt)
    t = _target()

    first = rt.start_job(t, 'prepare', {'slug': 'jogo-a', 'title': 'Jogo A', 'force': True}, wait=5.0)
    assert first.state == 'ok'
    assert link.starts == 3  # 2 recusas por sessão anterior + 1 sucesso
    assert link.max_active_sessions == 1
    assert len(sleeps) >= 2

    # Segundo pedido seguido após _end_panel_test: console ainda ocupado por mais 1 tentativa.
    link.busy_failures = 1
    second = rt.start_job(t, 'prepare', {'slug': 'jogo-b', 'title': 'Jogo B', 'force': True}, wait=5.0)
    assert second.state == 'ok'
    assert link.starts == 5
    assert link.max_active_sessions == 1


def test_troca_de_jogo_encerra_anterior_e_espera_liberacao_no_console(monkeypatch):
    link = FakeLink()
    sleeps = []
    rt = ConsoleRuntime(_cfg(), Deps(link=link, discover=_discover, wake=lambda *a: None, sleep=sleeps.append))
    _stub_open(monkeypatch, rt)
    t = _target()

    first = rt.start_job(t, 'prepare', {'slug': 'jogo-a', 'title': 'Jogo A'}, wait=5.0)
    assert first.state == 'ok'
    assert link.starts == 1 and link.stops == 0

    # Troca para outro jogo antes dos 15 s: encerra a anterior e aguarda liberação se o console recusar logo após stop().
    link.busy_failures = 1
    second = rt.start_job(t, 'prepare', {'slug': 'jogo-b', 'title': 'Jogo B', 'detect': True, 'force': True}, wait=5.0)
    assert second.state == 'ok'
    assert link.stops == 2
    assert link.starts == 3
    assert link.max_active_sessions == 1
    assert len(sleeps) >= 1


def test_falha_quando_console_permanece_ocupado_alem_do_limite():
    link = FakeLink(busy_failures=20)
    sleeps = []
    rt = ConsoleRuntime(_cfg(), Deps(link=link, discover=_discover, wake=lambda *a: None, sleep=sleeps.append))

    job = rt.start_job(_target(), 'prepare', {'slug': 'jogo-a', 'title': 'Jogo A', 'force': True}, wait=5.0)
    assert job.state == 'failed'
    assert 'outra sessão de Uso Remoto' in job.message
    assert link.max_active_sessions == 0


def test_sessao_de_jogador_nao_e_afetada_por_reconhecer_jogo():
    link = FakeLink()
    deps = Deps(link=link, discover=_discover, wake=lambda *a: None, sleep=lambda s: None)
    with TestClient(create_app(_cfg(), deps=deps)) as client:
        prep = client.post('/v1/consoles/c1/connect', json={'method': 'remote_play_direct',
                           'target': {'route': 'lan', 'host': '192.168.0.20', 'console_identifier': 'PS4-118'}},
                           headers=H).json()
        assert prep['ok'] is True

        started = client.post('/v1/consoles/c1/stream/start', json={'session_id': 'sess-1'}, headers=H).json()
        assert started['ok'] is True

        res = client.post('/v1/consoles/c1/script/test', json={
            'method': 'remote_play_direct',
            'target': {'route': 'lan', 'host': '192.168.0.20', 'console_identifier': 'PS4-118'},
            'game': {'slug': 'jogo-b', 'title': 'Jogo B', 'detect': True},
        }, headers=H)
        assert res.status_code == 409
        assert res.json()['code'] == 'session_active'
        assert link.running is True
        assert link.stops == 0


def test_raise_refusal_marca_apenas_sessao_ocupada():
    with pytest.raises(LinkError) as busy:
        _raise_refusal('O console recusou a conexão: ', 'Another Remote Play session is connected to host', 'PS4')
    assert getattr(busy.value, 'busy_session', False) is True

    with pytest.raises(LinkError) as busy2:
        _raise_refusal('O console recusou a conexão: ', 'Remote Play busy on host; previous session not released', 'PS5')
    assert getattr(busy2.value, 'busy_session', False) is True

    with pytest.raises(LinkError) as crash:
        _raise_refusal('O console recusou a conexão: ', 'RP Crashed on Host; Host needs restart', 'PS4')
    assert getattr(crash.value, 'busy_session', False) is False
