"""Reconhecimento por código deve parar antes de afetar uma sessão do jogador."""
import pytest

from consoleagent import standard_flow as flow
from test_ps5_close_detect import Console, detect
from consoleagent.runtime import ConsoleRuntime, Deps, Job
from test_ps5_ps_button_prompt import FakeLink, FakePad, _cfg, _frame, _ps5_psn_target


@pytest.mark.parametrize('running', ['', 'PPSA11111'])
@pytest.mark.parametrize('authorized', [None, lambda: False])
def test_code_detection_requires_authorization_before_any_button(monkeypatch, running, authorized):
    console = Console()
    console.running = running
    with pytest.raises(flow.PS5FlowError, match='sessão ativa'):
        detect(monkeypatch, console, can_close_existing=authorized)
    assert console.calls == []


@pytest.mark.parametrize('running', ['', 'PPSA11111'])
@pytest.mark.parametrize('stop_after', ['dpad_left', 'options', 'cross'])
def test_code_detection_rechecks_authorization_before_each_button(monkeypatch, stop_after, running):
    console = Console()
    console.running = running
    authorized = lambda: stop_after not in console.calls
    with pytest.raises(flow.PS5FlowError, match='sessão ativa'):
        detect(monkeypatch, console, can_close_existing=authorized)
    assert console.calls[-1] == stop_after
    assert console.calls.count(stop_after) == 1


def test_code_detection_rechecks_authorization_before_ps_prompt(monkeypatch):
    console = Console()
    allowed = [True]
    prompts = []

    def snapshot(*args, **kwargs):
        allowed[0] = False
        kwargs['on_ps_prompt']()
        pytest.fail('A busca deveria ter sido interrompida antes do prompt PS.')

    monkeypatch.setattr(flow, '_ps5_snapshot', snapshot)
    with pytest.raises(flow.PS5FlowError, match='sessão ativa'):
        detect(monkeypatch, console, can_close_existing=lambda: allowed[0],
               can_send_ps_prompt=lambda: prompts.append('ps') or True)
    assert prompts == []
    assert console.calls == []


@pytest.mark.parametrize('blocked_by', ['session_id', 'activation_session', 'reconnect_session',
                                      'recovery_session_id', 'cancelled', 'not_detect', 'not_force', None])
def test_runtime_code_authorization_uses_existing_session_guards(monkeypatch, blocked_by):
    rt = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('a', 'a')], FakePad()), sleep=lambda _: None))
    job = Job('prepare', 'jogo-certo')
    rt.job = job
    game = {'title': 'Jogo Certo', 'title_id': 'PPSA00001', 'by_name': True,
            'detect': True, 'force': True}
    if blocked_by == 'session_id':
        rt.session_id = 'sess-ativa'
    elif blocked_by in ('activation_session', 'reconnect_session'):
        setattr(job, blocked_by, 'sess-ativa')
    elif blocked_by == 'recovery_session_id':
        game[blocked_by] = 'sess-ativa'
    elif blocked_by == 'cancelled':
        job.cancelled.set()
    elif blocked_by == 'not_detect':
        game['detect'] = False
    elif blocked_by == 'not_force':
        game['force'] = False
    seen = []

    def open_game(*args, **kwargs):
        seen.append(kwargs['can_close_existing']())
        return flow.FlowResult('PPSA00001', 'Jogo Certo', 'menu PS5', 1, 'ok')

    monkeypatch.setattr(flow, 'open_game', open_game)
    rt._standard_open(_ps5_psn_target(), job, game, 'Jogo Certo')
    assert seen == [blocked_by is None]
