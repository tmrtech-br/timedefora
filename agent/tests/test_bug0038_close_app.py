"""BUG-0038: telas e presença simuladas, sem conexão com console."""
import pytest

from consoleagent.presence import Presence
from consoleagent.standard_flow import FlowError
from test_fluxo_padrao import FakePS4, _name_run


class ClosingPS4(FakePS4):
    def __init__(self, app='THE PLAYROOM', *, failure='', delay=0, confirmation=True, reported_id=True):
        super().__init__('game' if app else 'home', running='CUSA00001' if app else '')
        self.names['CUSA00001'] = app
        self.failure, self.delay, self.confirmation = failure, delay, confirmation
        self.reported_id = reported_id
        self.events = []
        self.closing_reads = 0

    def press(self, name, hold=0.12):
        if self.dialog and name == 'cross' and (self.delay or self.failure):
            # O segundo cross cego chega antes do diálogo ou o fechamento falha.
            self.presses.append(name)
            return
        if self.screen == 'options' and name == 'cross':
            self.presses.append(name)
            self.events.append('close-request')
            if self.confirmation:
                self.screen = 'closing'
            elif self.failure != 'stuck':
                self.running, self.screen = '', 'home'
            return
        if self.screen == 'closing' and name == 'cross':
            self.presses.append(name)
            if self.closing_reads > self.delay and self.failure != 'stuck':
                self.events.append('closed')
                self.running, self.screen = '', 'home'
            return
        super().press(name, hold)

    def _launch(self, title):
        self.events.append(('launch', title, self.running))
        super()._launch(title)

    def screen_text(self):
        if self.screen == 'options' and self.failure == 'options':
            return ['Informações', 'Excluir']
        if self.screen == 'closing':
            self.closing_reads += 1
            if self.failure == 'unreadable':
                return []
            return [] if self.closing_reads <= self.delay else ['O aplicativo será fechado.', 'Cancelar', 'OK']
        return super().screen_text()

    def read(self):
        if self.failure == 'unknown' and 'close-request' in self.events:
            return None
        if self.failure == 'offline' and 'close-request' in self.events:
            return Presence(False, '', '', 'psn')
        p = super().read()
        if not self.reported_id and self.running == 'CUSA00001':
            p.title_id = ''
        if 'close-request' in self.events and not p.title_id and not p.title_name:
            self.events.append('verified')
        return p


@pytest.mark.parametrize('app', ['THE PLAYROOM', 'Outro aplicativo'])
@pytest.mark.parametrize('reported_id', [True, False])
@pytest.mark.parametrize('detect', [True, False])
def test_fecha_e_confirma_antes_de_abrir_jogo(app, reported_id, detect):
    ps4 = ClosingPS4(app, reported_id=reported_id)
    result = _name_run(ps4, title_name='Far Cry 5', detect=detect, expected_name='Far Cry 5')
    assert result.title_id == 'CUSA05904'
    assert ps4.events.index('verified') < next(i for i, e in enumerate(ps4.events) if isinstance(e, tuple))
    assert ('launch', 'CUSA05904', '') in ps4.events


def test_sem_aplicativo_aberto():
    ps4 = ClosingPS4('')
    assert _name_run(ps4, title_name='Far Cry 5').title_id == 'CUSA05904'
    assert 'options' not in ps4.presses


@pytest.mark.parametrize('delay,confirmation', [(3, True), (0, False)])
def test_aguarda_confirmacao_ou_fechamento_direto(delay, confirmation):
    ps4 = ClosingPS4(delay=delay, confirmation=confirmation)
    assert _name_run(ps4, title_name='Far Cry 5').title_id == 'CUSA05904'
    assert 'verified' in ps4.events
    assert ps4.events.count('close-request') == 1


@pytest.mark.parametrize('failure', ['stuck', 'options', 'unknown', 'offline', 'unreadable'])
def test_falha_de_fechamento_interrompe_busca(failure):
    ps4, progress = ClosingPS4(failure=failure), []
    with pytest.raises(FlowError, match='encerramento'):
        _name_run(ps4, title_name='Far Cry 5', progress=progress.append)
    assert not any(isinstance(e, tuple) for e in ps4.events)
    assert any('encerramento' in step for step in progress)
    if failure == 'unreadable':
        assert ps4.presses.count('cross') == 1  # só Options, sem confirmar tela desconhecida


def test_runtime_nao_conclui_preparo_quando_fechamento_falha(monkeypatch, caplog):
    from test_job_isolation import runtime, target
    from consoleagent.runtime import ConsoleRuntime
    from consoleagent import presence

    rt, _ = runtime(monkeypatch)
    ps4 = ClosingPS4(failure='stuck')
    monkeypatch.setattr(rt, '_open_game', ConsoleRuntime._open_game.__get__(rt))
    monkeypatch.setattr(rt, '_standard_open', ConsoleRuntime._standard_open.__get__(rt))
    monkeypatch.setattr(presence, 'PsnPresence', lambda *a: ps4)
    monkeypatch.setattr(rt, 'ensure_pad', lambda: ps4)
    monkeypatch.setattr(rt, '_focused_name', ps4.focused_name)
    monkeypatch.setattr(rt, '_screen_text', ps4.screen_text)
    # Relógio virtual: o timeout de fechamento não espera tempo real.
    from consoleagent import standard_flow
    real_open = standard_flow.open_game
    clock = [0.0]

    def simulated_open(*args, **kwargs):
        kwargs.update(sleep=lambda s: clock.__setitem__(0, clock[0] + s), clock=lambda: clock[0])
        return real_open(*args, **kwargs)

    monkeypatch.setattr(standard_flow, 'open_game', simulated_open)
    job = rt.start_job(target(), 'prepare', {'slug': 'farcry', 'title': 'Far Cry 5', 'title_id': 'CUSA05904'})
    assert job.state == 'failed' and 'encerramento' in job.message
    assert rt.ready_game is None and rt.ready_identity is None
    assert 'preparação falhou' in caplog.text
