"""Card 435 (AUD-022): unicidade do canal de controle WebRTC por rótulo."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from consoleagent import webrtc
from consoleagent.webrtc import WebRtcHub
from remoteplay.media import webrtc_control


class _FakeDataChannel:
    def __init__(self, label='locaplay-controls', *, emit_close_on_close=False):
        self.label = label
        self.readyState = 'open'
        self.bufferedAmount = 0
        self.callbacks = {}
        self.sent = []
        self.close_calls = 0
        self._emit_close_on_close = emit_close_on_close

    def on(self, event):
        def register(callback):
            self.callbacks.setdefault(event, []).append(callback)
            return callback
        return register

    def emit(self, event, *args):
        for callback in list(self.callbacks.get(event, ())):
            callback(*args)

    def send(self, payload):
        self.sent.append(payload)

    def close(self):
        self.close_calls += 1
        self.readyState = 'closed'
        if self._emit_close_on_close:
            self.emit('close')


async def _setup_peer_entry(monkeypatch, *, robust_enabled=False):
    control = Mock(stop=AsyncMock(return_value=None), submit=Mock(return_value=True))
    control.closed = False
    control.on_failure = None
    control.start.return_value = control
    monkeypatch.setattr(webrtc_control, 'ControlChannel', lambda *args, **kwargs: control)
    monkeypatch.setattr(webrtc, 'make_link_video_track', lambda *args, **kwargs: (_ for _ in ()).throw(ValueError('stop')))
    hub = WebRtcHub(ice_servers=[])
    with pytest.raises(ValueError, match='stop'):
        await hub._answer('c1', 's1', {}, SimpleNamespace(controls_robust_enabled=robust_enabled), on_input=lambda _: None)
    return hub, hub.peers['c1'], control


@pytest.mark.asyncio
@pytest.mark.parametrize('robust_enabled', [False, True])
async def test_duplicate_control_channel_is_rejected_without_stopping_controller(monkeypatch, robust_enabled):
    hub, entry, control = await _setup_peer_entry(monkeypatch, robust_enabled=robust_enabled)
    primary = _FakeDataChannel('locaplay-controls')
    duplicate = _FakeDataChannel('locaplay-controls', emit_close_on_close=True)
    other = _FakeDataChannel('outro-canal', emit_close_on_close=True)

    try:
        entry['pc'].emit('datachannel', primary)
        assert entry['control_channel'] is primary
        if robust_enabled:
            assert control.on_failure == primary.close

        entry['pc'].emit('datachannel', duplicate)
        assert duplicate.close_calls == 1
        assert duplicate.callbacks == {}
        assert entry['control_channel'] is primary
        if robust_enabled:
            assert control.on_failure == primary.close

        # Fechar o canal extra não pode disparar stop() do controlador compartilhado.
        duplicate.emit('close')
        await asyncio.sleep(0)
        assert 'control_stop_task' not in entry
        assert control.stop.await_count == 0

        # Canal de outro rótulo continua rejeitado sem tocar no controlador.
        entry['pc'].emit('datachannel', other)
        assert other.close_calls == 1
        assert entry['control_channel'] is primary
        assert control.stop.await_count == 0

        # Mensagens e ping no canal primário continuam funcionando normalmente.
        primary.emit('message', 'ping:12345')
        assert [json.loads(item) for item in primary.sent] == [{'pong': 12345}]
        primary.emit('message', '{"type":"button","name":"cross","pressed":true}')
        control.submit.assert_called_once_with('{"type":"button","name":"cross","pressed":true}')

        # Somente o fechamento do canal primário para o controlador e limpa a referência do canal.
        primary.emit('close')
        await asyncio.sleep(0)
        assert entry['control_channel'] is None
        assert entry['control_channel_closed'] is True
        assert 'control_stop_task' in entry
        assert control.stop.await_count == 1

        # Novo canal no mesmo peer já encerrado continua rejeitado sem anexar handlers.
        after_close = _FakeDataChannel('locaplay-controls', emit_close_on_close=True)
        entry['pc'].emit('datachannel', after_close)
        assert after_close.close_calls == 1
        assert after_close.callbacks == {}
        assert entry['control_channel'] is None
        assert control.stop.await_count == 1
    finally:
        await hub.confirm_closed('c1')
