"""Escopo do fechamento: reconhecimento administrativo, nunca preparo por nome."""
import pytest

from consoleagent import standard_flow
from consoleagent.runtime import ConsoleRuntime, Deps, Job
from test_ps5_ps_button_prompt import FakeLink, FakePad, _cfg, _frame, _ps5_psn_target


@pytest.mark.parametrize('recognize,session_active,expected', [
    (False, False, False), (False, True, False),
    (True, False, True), (True, True, False),
])
def test_runtime_by_name_close_requires_admin_recognition_without_session(
        monkeypatch, recognize, session_active, expected):
    seen = []

    def open_game(*args, **kwargs):
        assert kwargs['detect'] is True  # mesmo modo de busca, permissões distintas
        seen.append(kwargs['can_close_existing']())
        return standard_flow.FlowResult('PPSA00001', 'Jogo Certo', 'menu PS5', 1, 'ok')

    monkeypatch.setattr(standard_flow, 'open_game', open_game)
    rt = ConsoleRuntime(_cfg(), Deps(link=FakeLink([_frame('a', 'a')], FakePad()), sleep=lambda _: None))
    j = Job('prepare', 'jogo-certo', reservation_id='' if recognize else 'reserva-paga')
    rt.job = j
    rt.session_id = 'sess-ativa' if session_active else None
    game = {'title': 'Jogo Certo', 'by_name': True}
    if recognize:
        game.update(detect=True, force=True)
    rt._standard_open(_ps5_psn_target(), j, game, 'Jogo Certo')
    assert seen == [expected]
