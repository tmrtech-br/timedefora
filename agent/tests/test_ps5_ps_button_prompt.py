"""Testes sintéticos (sem console) para BUG-0077 parte 2: toque único de PS no PS5 PSN."""
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from consoleagent import server, standard_flow, vision  # noqa: E402
from consoleagent.config import AgentConfig  # noqa: E402
from consoleagent.gamepad import PLAYER_BLOCKED  # noqa: E402
from consoleagent.links import DirectPad  # noqa: E402
from consoleagent.media import Frame  # noqa: E402
from consoleagent.presence import Presence, StateReader  # noqa: E402
from consoleagent.runtime import ConsoleRuntime, Deps, Job, Target  # noqa: E402


PS_PROMPT_PT = 'Pressione o botão PS para usar o controle'
PS_PROMPT_EN = 'Press the PS button to use the controller'


def _cfg(**kw) -> AgentConfig:
    return AgentConfig(
        api_url='http://127.0.0.1:8000',
        agent_token='agente-para-api',
        api_to_agent_token='api-para-agente',
        chiaki_path='Z:/nao/existe/chiaki.exe',
        **{'control_test_button': 'dpad_right', **kw},
    )


def _img(variant: str = 'a') -> Image.Image:
    im = Image.new('L', (1280, 720), 20)
    draw = ImageDraw.Draw(im)
    if variant == 'a':
        draw.text((250, 175), 'Boas-vindas', fill=230)  # título em traço fino, como na tela
    elif variant == 'b':
        draw.text((550, 175), 'PlayStation Store', fill=230)
    elif variant == 'prompt':
        draw.rectangle((300, 300, 900, 380), fill=220)
    return im


def _frame(tag: str, variant: str = 'a') -> Frame:
    im = _img(variant)
    im.info['tag'] = tag
    return Frame(True, 'ok', 40.0, 20.0, im.size, im)


class FakePad:
    def __init__(self, on_press=None):
        self.calls: list[tuple[str, float]] = []
        self._on_press = on_press

    def press(self, name: str, hold: float = 0.12) -> None:
        self.calls.append((name, hold))
        if self._on_press is not None:
            self._on_press(name, hold)

    def apply(self, command: dict) -> None:
        raise AssertionError('apply não deve ser chamado nestes testes')

    def reset(self) -> None:
        pass

    def close(self) -> None:
        pass


class FakeLink:
    def __init__(self, frames: list[Frame], pad: FakePad, *, kind: str = 'direct'):
        self.kind = kind
        self.running = True
        self.available = True
        self.unavailable_reason = ''
        self.last_video_at = time.monotonic()
        self._frames = list(frames)
        self._pad = pad

    def frame(self) -> Frame:
        if len(self._frames) > 1:
            return self._frames.pop(0)
        return self._frames[0]

    def new_pad(self) -> FakePad:
        return self._pad

    def stop(self) -> None:
        self.running = False


def _ps5_psn_target(**kw) -> Target:
    defaults = dict(
        console_id='ps5-1',
        route='internet_psn',
        host=None,
        platform='PS5',
        identifier='PS5-LAB',
        nickname='PS5-LAB',
        psn_account_id='acc-1',
    )
    defaults.update(kw)
    return Target(**defaults)


def test_jogador_nunca_recebe_botao_ps(monkeypatch):
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    assert {'ps', 'home', 'guide', 'touchpad', 'touchpad_settings'} <= PLAYER_BLOCKED

    class DummyController:
        on_state_sent = None

        def button(self, *a, **kw):
            raise AssertionError('jogador não pode enviar PS ao controller')

    dpad = DirectPad(DummyController())
    for blocked in ('ps', 'home', 'guide'):
        with pytest.raises(PermissionError):
            dpad.apply({'type': 'button', 'name': blocked, 'pressed': True})

    pad = FakePad()
    rt = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('idle', 'a')], pad), sleep=lambda _: None))
    rt.session_id = 'sess-ativa'
    with pytest.raises(PermissionError):
        rt.input('sess-ativa', {'type': 'button', 'name': 'ps', 'pressed': True})
    assert pad.calls == []


def test_controls_ps5_psn_envia_um_toque_ps_e_reconfere_passa(monkeypatch):
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    frames = [
        _frame('prompt', 'prompt'),  # before: pede PS
        _frame('a1', 'a'),           # after PS tap: tela limpa
        _frame('a2', 'a'),           # idle
        _frame('b1', 'b'),           # after dpad_right
        _frame('b1', 'b'),           # 2º aperto: ponta, nada muda
        _frame('a3', 'a'),           # restored after dpad_left
    ]
    pad = FakePad()
    rt = ConsoleRuntime(_cfg(), Deps(link=FakeLink(frames, pad), sleep=lambda _: None))
    target = _ps5_psn_target()

    monkeypatch.setattr(
        vision, 'read_text',
        lambda im: [PS_PROMPT_PT] if im.info.get('tag') == 'prompt' else ['Jogo X'],
    )

    res = server._test_controls(_cfg(), rt, target)
    assert res['ok'] is True
    assert res['data']['control_result'] == 'passed'
    ps_calls = [(n, h) for n, h in pad.calls if n == 'ps']
    assert len(ps_calls) == 1
    assert ps_calls[0][1] <= 0.25


def test_controls_ps5_psn_aviso_persiste_inconclusivo_sem_segundo_toque(monkeypatch):
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    frames = [
        _frame('prompt1', 'prompt'),
        _frame('prompt2', 'prompt'),
    ]
    pad = FakePad()
    rt = ConsoleRuntime(_cfg(), Deps(link=FakeLink(frames, pad), sleep=lambda _: None))
    monkeypatch.setattr(vision, 'read_text', lambda im: [PS_PROMPT_EN])

    res = server._test_controls(_cfg(), rt, _ps5_psn_target())
    assert res['ok'] is False
    assert res['data']['control_result'] == 'inconclusive'
    assert 'botão PS' in res['message']
    assert [n for n, _ in pad.calls] == ['ps']


def test_controls_ps5_psn_aviso_durante_ciclo_envia_no_maximo_um_ps_e_retesta(monkeypatch):
    monkeypatch.setattr(time, 'sleep', lambda _: None)
    frames = [
        _frame('a0', 'a'),           # before
        _frame('a1', 'a'),           # idle
        _frame('prompt', 'prompt'),  # after dpad_right -> aviso apareceu
        _frame('prompt', 'a'),       # restored: aviso ainda na tela
        _frame('a3', 'a'),           # recheck after PS tap -> limpo
        _frame('a4', 'a'),           # idle do reteste
        _frame('b1', 'b'),           # after dpad_right do reteste
        _frame('b1', 'b'),           # 2º aperto: ponta
        _frame('b1', 'b'),           # ponta: segunda olhada
        _frame('a4', 'a'),           # oposto desfaz o 1º aperto
        _frame('a5', 'a'),           # restored do reteste
    ]
    pad = FakePad()
    rt = ConsoleRuntime(_cfg(), Deps(link=FakeLink(frames, pad), sleep=lambda _: None))
    monkeypatch.setattr(
        vision, 'read_text',
        lambda im: [PS_PROMPT_PT] if im.info.get('tag') == 'prompt' else ['Jogo X'],
    )

    res = server._test_controls(_cfg(), rt, _ps5_psn_target())
    assert res['ok'] is True
    assert len([n for n, _ in pad.calls if n == 'ps']) == 1


def test_controls_nao_envia_ps_em_ps4_lan_chiaki_frase_parcial_ou_sessao_ativa(monkeypatch):
    monkeypatch.setattr(time, 'sleep', lambda _: None)

    # 1) PS4: nunca envia PS
    pad_ps4 = FakePad()
    rt_ps4 = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('prompt', 'prompt')], pad_ps4)))
    monkeypatch.setattr(vision, 'read_text', lambda im: [PS_PROMPT_PT])
    res_ps4 = server._test_controls(_cfg(), rt_ps4, _ps5_psn_target(platform='PS4'))
    assert res_ps4['ok'] is False
    assert pad_ps4.calls == []

    # 2) PS5 rota LAN (não PSN): nunca envia PS
    pad_lan = FakePad()
    rt_lan = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('prompt', 'prompt')], pad_lan)))
    res_lan = server._test_controls(_cfg(), rt_lan, _ps5_psn_target(route='lan'))
    assert res_lan['ok'] is False
    assert pad_lan.calls == []

    # 3) PS5 via chiaki: nunca envia PS
    pad_chiaki = FakePad()
    rt_chiaki = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('prompt', 'prompt')], pad_chiaki, kind='chiaki')))
    res_chiaki = server._test_controls(_cfg(), rt_chiaki, _ps5_psn_target())
    assert res_chiaki['ok'] is False
    assert pad_chiaki.calls == []

    # 4) Frase parcial (sem frase completa): nunca envia PS
    pad_partial = FakePad()
    rt_partial = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('a1', 'a'), _frame('a2', 'a'), _frame('b1', 'b'), _frame('b1', 'b'), _frame('b1', 'b'), _frame('a3', 'a')], pad_partial)))
    monkeypatch.setattr(vision, 'read_text', lambda im: ['Pressione para continuar'])
    res_partial = server._test_controls(_cfg(), rt_partial, _ps5_psn_target())
    assert res_partial['ok'] is True
    assert not any(n == 'ps' for n, _ in pad_partial.calls)

    # 5) Sessão de jogador ativa: bloqueado antes, 0 PS
    pad_sess = FakePad()
    rt_sess = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('prompt', 'prompt')], pad_sess)))
    rt_sess.session_id = 'sess-1'
    monkeypatch.setattr(vision, 'read_text', lambda im: [PS_PROMPT_PT])
    res_sess = server._test_controls(_cfg(), rt_sess, _ps5_psn_target())
    assert res_sess['ok'] is False
    assert pad_sess.calls == []


def test_preparo_ps5_psn_envia_um_toque_ps_e_continua_ou_falha_se_persistir(monkeypatch):
    monkeypatch.setattr(vision, 'ps5_screen', lambda image, focus, lines: 'home' if focus in ('PlayStation Store', 'Jogo Certo') else 'other')
    monkeypatch.setattr(vision, 'ps5_title_matches', lambda focus, target: focus == target)
    monkeypatch.setattr(vision, 'ps5_remote_connection_notice', lambda focus, lines: False)
    monkeypatch.setattr(vision, 'focused_name', lambda image, platform: image.info.get('focus', ''))
    monkeypatch.setattr(vision, 'read_text', lambda image: image.info.get('lines', []))

    def make_screen_seq(specs):
        seq = []
        for idx, (focus, lines) in enumerate(specs):
            im = _img('a')
            im.info['focus'] = focus
            im.info['lines'] = lines
            im.info['idx'] = idx
            seq.append(im)

        def screen():
            return seq.pop(0) if len(seq) > 1 else seq[0]

        return screen

    class FakePresence:
        available = True

        def __init__(self):
            self.calls = 0

        def read(self):
            self.calls += 1
            if self.calls <= 1:
                return Presence(True, '', '', 'psn')
            return Presence(True, 'PPSA00001', 'Jogo Certo', 'psn')

    # Caso 1: aviso aparece no início do preparo PS5 PSN, 1 toque curto PS limpa a tela e abre o jogo
    pad_ok = FakePad()
    screen_ok = make_screen_seq([
        ('', [PS_PROMPT_PT]),
        ('PlayStation Store', ['PlayStation Store']),
        ('PlayStation Store', ['PlayStation Store']),
        ('PlayStation Store', ['PlayStation Store']),
        ('PlayStation Store', ['PlayStation Store']),
        ('Jogo Certo', ['Jogo Certo']),
        ('Jogo Certo', ['Jogo Certo']),
        ('in_game', ['Loading']),
        ('in_game', ['Playing']),
    ])
    res = standard_flow.open_game(
        pad_ok, FakePresence(), lambda: True, 'PPSA00001',
        sleep=lambda _: None, clock=lambda: 0.0, settle=0,
        screen=screen_ok, title_name='Jogo Certo', platform='PS5',
        can_send_ps_prompt=lambda: True,
    )
    assert res.title_id == 'PPSA00001'
    ps_calls = [(n, h) for n, h in pad_ok.calls if n == 'ps']
    assert len(ps_calls) == 1
    assert ps_calls[0][1] <= 0.25

    # Caso 2: aviso persiste após 1 toque PS -> falha e nunca envia segundo PS
    pad_persist = FakePad()
    screen_persist = make_screen_seq([
        ('', [PS_PROMPT_PT]),
        ('', [PS_PROMPT_PT]),
    ])
    with pytest.raises(standard_flow.PS5FlowError):
        standard_flow.open_game(
            pad_persist, FakePresence(), lambda: True, 'PPSA00001',
            sleep=lambda _: None, clock=lambda: 0.0, settle=0,
            screen=screen_persist, title_name='Jogo Certo', platform='PS5',
            can_send_ps_prompt=lambda: True,
        )
    assert [n for n, _ in pad_persist.calls] == ['ps']

    # Caso 3: aviso aparece duas vezes -> no máximo 1 toque PS no preparo inteiro
    pad_twice = FakePad()
    screen_twice = make_screen_seq([
        ('', [PS_PROMPT_PT]),
        ('PlayStation Store', ['PlayStation Store']),
        ('PlayStation Store', ['PlayStation Store']),
        ('PlayStation Store', ['PlayStation Store']),
        ('', [PS_PROMPT_EN]),
    ])
    with pytest.raises(standard_flow.PS5FlowError):
        standard_flow.open_game(
            pad_twice, FakePresence(), lambda: True, 'PPSA00001',
            sleep=lambda _: None, clock=lambda: 0.0, settle=0,
            screen=screen_twice, title_name='Jogo Certo', platform='PS5',
            can_send_ps_prompt=lambda: True,
        )
    assert len([n for n, _ in pad_twice.calls if n == 'ps']) == 1


def test_runtime_standard_open_bloqueia_ps_em_sessao_ativa_ou_ps4(monkeypatch):
    seen_flags = []

    def fake_open_game(*args, **kwargs):
        seen_flags.append(kwargs['can_send_ps_prompt']())
        return standard_flow.FlowResult('PPSA00001', 'Jogo Certo', 'menu PS5', 1, 'ok')

    monkeypatch.setattr(standard_flow, 'open_game', fake_open_game)

    pad = FakePad()
    rt = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('a', 'a')], pad), sleep=lambda _: None))
    t_ps5 = _ps5_psn_target()
    j_prepare = Job('prepare', 'jogo-certo')
    rt._standard_open(t_ps5, j_prepare, {'title_id': 'PPSA00001', 'title': 'Jogo Certo'}, 'Jogo Certo')
    assert seen_flags[-1] is True

    # Com sessão de jogador ativa, nunca autoriza envio de PS
    rt.session_id = 'sess-ativa'
    rt._standard_open(t_ps5, j_prepare, {'title_id': 'PPSA00001', 'title': 'Jogo Certo'}, 'Jogo Certo')
    assert seen_flags[-1] is False
    rt.session_id = None

    # Em PS4 ou rota LAN, nunca autoriza envio de PS
    rt._standard_open(_ps5_psn_target(route='lan'), j_prepare, {'title_id': 'PPSA00001', 'title': 'Jogo Certo'}, 'Jogo Certo')
    assert seen_flags[-1] is False
    rt._standard_open(_ps5_psn_target(platform='PS4'), j_prepare, {'title_id': 'CUSA00001', 'title': 'Jogo Certo'}, 'Jogo Certo')
    assert seen_flags[-1] is False


def test_toque_ps_negado_com_jogador_no_trabalho_e_repeticao():
    rt = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('a', 'a')], FakePad())))
    for field in ('activation_session', 'reconnect_session'):
        rt.job = Job('connect', 'jogo-certo', **{field: 'sess-1'})
        assert rt.claim_ps_prompt() is False
    rt.job = None
    assert rt.claim_ps_prompt() is True
    assert rt.claim_ps_prompt() is False


def test_aviso_exige_frase_completa():
    assert vision.asks_ps_button_lines([PS_PROMPT_PT])
    assert vision.asks_ps_button_lines([PS_PROMPT_EN])
    assert vision.asks_ps_button_lines(['Press the PS button to use this controller.'])
    assert not vision.asks_ps_button_lines(['Pause', 'PS button'])
    assert not vision.asks_ps_button_lines(['Press the PS button to open the control center'])
    assert not vision.asks_ps_button_lines(['Botão PS', 'Usar controle'])
