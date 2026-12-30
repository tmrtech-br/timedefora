from types import SimpleNamespace

import pytest

from consoleagent.links import LinkError, PsnLink


def test_lost_guest_does_not_trap_local_cleanup(monkeypatch):
    link = PsnLink()
    link._guest = SimpleNamespace(state='lost')
    link._multiplayer_gate_active = True
    events = []
    link._multiplayer_gate = SimpleNamespace(signal=lambda op, clean=False: events.append((op, clean)))
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    with pytest.raises(LinkError):
        link.stop()
    assert link._guest is None and not link._multiplayer_gate_active
    link.stop()
    assert events == [('closed', False)]


def test_lost_close_signal_retains_remote_gate_but_not_local_transport(monkeypatch):
    link = PsnLink()
    link._multiplayer_gate_active = True
    def fail(*args, **kwargs):
        raise RuntimeError('resposta perdida')
    link._multiplayer_gate = SimpleNamespace(signal=fail)
    monkeypatch.setattr(link, '_stop_without_gate', lambda: None)
    with pytest.raises(LinkError):
        link.stop()
    assert not link._multiplayer_gate_active
    link.stop()
