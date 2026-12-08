"""BUG-0107: motivo da parada no log e erro repetido registrado uma vez só."""
import logging

from pyremoteplay.controller import Controller
from pyremoteplay.session import Session


def test_parada_da_sessao_registra_quem_parou_e_o_erro(caplog):
    class Stopping:
        state = None
        error = 'transporte indisponível'
        disconnect_reason = ''
        _stop_event = _stream = _tasks = _thread_executor = _protocol = events = None

    with caplog.at_level(logging.INFO, logger='pyremoteplay.session'):
        Session.stop(Stopping())
    message = next(r.getMessage() for r in caplog.records if 'remoteplay.session_stop' in r.getMessage())
    assert 'test_bug0107_logs.py:test_parada_da_sessao' in message and 'transporte indisponível' in message


def test_erro_igual_da_thread_do_controle_aparece_uma_vez(caplog, monkeypatch):
    controller = Controller()
    calls = []

    def fail():
        calls.append(1)
        if len(calls) >= 5:
            controller.stop()
        raise ConnectionError('Queda de conexão Remote Play: sessão encerrada.')

    monkeypatch.setattr(Controller, 'running', property(lambda self: not self._stop_event.is_set()))
    monkeypatch.setattr(Controller, 'ready', property(lambda self: True))
    monkeypatch.setattr(controller, 'update_sticks', fail)
    monkeypatch.setattr(controller, '_should_send', type('Open', (), {'acquire': lambda self, timeout=None: True})())
    with caplog.at_level(logging.INFO, logger='pyremoteplay.controller'):
        controller._Controller__worker()
    messages = [r.getMessage() for r in caplog.records]
    assert sum('Error in controller thread' in m for m in messages) == 1
    assert any('repeated 4 more times' in m for m in messages)


def test_botao_sem_sessao_devolve_falso():
    assert Controller().button('cross', 'press') is False
