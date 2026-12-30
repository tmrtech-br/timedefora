from types import SimpleNamespace
import asyncio

import pytest

from consoleagent.links import LinkError, PsnLink


class Signals:
    def __init__(self, fail=None):
        self.events = []
        self.fail = fail
        self.interval_seconds = 10
    def signal(self, name, *, clean=False):
        self.events.append((name, clean))
        if name == self.fail:
            raise RuntimeError('falha simulada')


def test_psn_link_reports_accepted_open_and_local_close(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate = signals = Signals()
    def start(*args):
        link._connection = SimpleNamespace(done=lambda: False)
        return 'started'
    monkeypatch.setattr(link, '_start_without_gate', start)
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    target = SimpleNamespace(platform='PS5', route='internet_psn')
    assert link.start(target) == 'started'
    link.stop()
    assert signals.events == [('begin', False), ('opened', False), ('closed', True)]


def test_open_without_gate_confirmation_closes_link(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate = signals = Signals(fail='opened')
    stopped = []
    monkeypatch.setattr(link, '_start_without_gate', lambda *args: 'started')
    monkeypatch.setattr(link, '_stop_without_gate', lambda: stopped.append(True))
    with pytest.raises(LinkError):
        link.start(SimpleNamespace(platform='PS5', route='internet_psn'))
    assert stopped and not link._multiplayer_gate_active
    assert signals.events == [('begin', False), ('opened', False), ('closed', False)]


def test_ungated_existing_connection_cannot_be_silently_replaced(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate = signals = Signals()
    link._connection = object()
    monkeypatch.setattr(link, '_start_without_gate', lambda *args: pytest.fail('Não deve abrir'))
    monkeypatch.setattr(link, '_stop_without_gate', lambda: pytest.fail('Não deve apagar evidência'))
    with pytest.raises(LinkError, match='sem fechamento registrado'):
        link.start(SimpleNamespace(platform='PS5', route='internet_psn'))
    assert signals.events == []


def test_new_open_waits_from_confirmed_local_close(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate = Signals()
    link._multiplayer_gate_closed_at = 100.0
    monkeypatch.setattr('consoleagent.links.time.monotonic', lambda: 105.0)
    def start(*args):
        link._connection = SimpleNamespace(done=lambda: False)
        return 'started'
    monkeypatch.setattr(link, '_start_without_gate', start)
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    waits = []
    assert link.start(SimpleNamespace(platform='PS5', route='internet_psn'), waits.append) == 'started'
    assert waits == [5.0]


def test_cancel_during_interval_does_not_begin_open(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate = signals = Signals()
    link._multiplayer_gate_closed_at = 100.0
    monkeypatch.setattr('consoleagent.links.time.monotonic', lambda: 105.0)
    monkeypatch.setattr(link, '_start_without_gate', lambda *args: pytest.fail('Não deve abrir'))
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    def cancel(_):
        raise RuntimeError('cancelado')
    with pytest.raises(RuntimeError, match='cancelado'):
        link.start(SimpleNamespace(platform='PS5', route='internet_psn'), cancel)
    assert signals.events == []


def test_unexpected_drop_reports_uncertainty_and_blocks_parallel_stop(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate = signals = Signals()
    link._multiplayer_gate_active = True
    link._multiplayer_gate_drop_pending = True
    monkeypatch.setattr(link, '_stop_without_gate', lambda: pytest.fail('Não deve concorrer com a queda'))
    with pytest.raises(LinkError, match='queda anterior'):
        link.stop()
    asyncio.run(link._multiplayer_unexpected_drop())
    assert signals.events == [('closed', False)]
    assert not link._multiplayer_gate_active and not link._multiplayer_gate_drop_pending


def test_drop_signal_failure_never_reports_later_close_as_clean(monkeypatch):
    link = PsnLink()
    class FailOnce(Signals):
        def signal(self, name, *, clean=False):
            self.events.append((name, clean))
            if len(self.events) == 1:
                raise RuntimeError('sinal perdido')
    link._multiplayer_gate = signals = FailOnce()
    link._multiplayer_gate_active = True
    link._multiplayer_gate_drop_pending = True
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    asyncio.run(link._multiplayer_unexpected_drop())
    with pytest.raises(LinkError):
        link.stop()
    assert signals.events == [('closed', False), ('closed', False)]
    link.stop()


def test_drop_during_open_confirmation_never_reports_ready(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate = signals = Signals()
    def start(*args):
        link._connection = SimpleNamespace(done=lambda: True)
        return 'started'
    monkeypatch.setattr(link, '_start_without_gate', start)
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    with pytest.raises(LinkError, match='caiu durante'):
        link.start(SimpleNamespace(platform='PS5', route='internet_psn'))
    assert signals.events == [('begin', False), ('opened', False), ('closed', False)]


def test_drop_during_open_with_lost_signal_is_never_closed_clean(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate = signals = Signals(fail='closed')
    def start(*args):
        link._connection = SimpleNamespace(done=lambda: True)
        return 'started'
    monkeypatch.setattr(link, '_start_without_gate', start)
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    with pytest.raises(LinkError, match='caiu durante'):
        link.start(SimpleNamespace(platform='PS5', route='internet_psn'))
    with pytest.raises(LinkError):
        link.stop()
    assert signals.events == [('begin', False), ('opened', False), ('closed', False), ('closed', False)]


@pytest.mark.parametrize(('reason', 'expected_clean'), [('timeout', True), ('http', False)])
def test_retry_only_after_classified_failure_and_local_cleanup(monkeypatch, reason, expected_clean):
    link = PsnLink()
    class RetrySignals(Signals):
        def signal(self, name, *, clean=False):
            super().signal(name, clean=clean)
            return 'retry_wait' if name == 'failed' and clean else 'blocked'
    link._multiplayer_gate = signals = RetrySignals()
    error = LinkError('simulado')
    error.retryable = True
    error.reason = reason
    error.stage = 'console_join'
    def start(*_):
        raise error
    monkeypatch.setattr(link, '_start_without_gate', start)
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    monkeypatch.setattr(type(link), 'running', property(lambda self: False))
    with pytest.raises(LinkError):
        link.start(SimpleNamespace(platform='PS5', route='internet_psn'))
    assert signals.events[-1] == ('failed', expected_clean)
    assert error.retryable is expected_clean
