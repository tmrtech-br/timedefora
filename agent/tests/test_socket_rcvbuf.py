import asyncio
import socket
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from consoleagent.video_quality import resolve_console_flag
from pyremoteplay.stream import RPStream


@pytest.mark.parametrize('value,platform,is_test,reason', [
    (2097152, 'PS5', True, 'is_test'),
    (2097152, 'PS4', False, 'tipo'),
    (1, 'PS5', False, 'valor_invalido'),
    (2097152.0, 'PS5', False, 'valor_invalido'),
])
def test_positive_request_reports_skip_reason(caplog, value, platform, is_test, reason):
    sock = Mock()
    with caplog.at_level('INFO'):
        make_stream(value, platform, is_test)._configure_socket(sock)
    assert f'socket_rcvbuf ignorado motivo={reason}' in caplog.text
    sock.setsockopt.assert_not_called()
    sock.getsockopt.assert_not_called()


@pytest.mark.parametrize('value', [0, None, -1, True, '2097152'])
def test_no_positive_numeric_request_is_silent(caplog, value):
    with caplog.at_level('INFO'):
        make_stream(value)._configure_socket(Mock())
    assert 'socket_rcvbuf' not in caplog.text


@pytest.mark.parametrize('capable', [False, True])
def test_receiver_configuration_reports_positive_request(caplog, capable):
    from consoleagent.links import DirectLink
    link = DirectLink()
    link.socket_rcvbuf_bytes = 2097152
    link.receiver = NS(socket_rcvbuf_bytes=0) if capable else NS()
    with caplog.at_level('INFO'):
        link._configure_receiver_socket()
    assert f'socket_rcvbuf receiver pedido=2097152 capacidade={capable}' in caplog.text
    assert getattr(link.receiver, 'socket_rcvbuf_bytes', None) == (2097152 if capable else None)


def test_receiver_configuration_off_is_silent(caplog):
    from consoleagent.links import DirectLink
    link = DirectLink()
    link.receiver = NS(socket_rcvbuf_bytes=0)
    with caplog.at_level('INFO'):
        link._configure_receiver_socket()
    assert 'socket_rcvbuf' not in caplog.text


@pytest.mark.parametrize('value,expected', [(0, 0), (262144, 262144), (8388608, 8388608),
    (2097152, 2097152), (262143, 0), (8388609, 0), (True, 0), ('2097152', 0), (2.0, 0)])
def test_console_integer_flag(value, expected):
    cfg = NS(consoles={'uuid': {'socket_rcvbuf_bytes': value}})
    assert resolve_console_flag(cfg, 'uuid', {}, 'socket_rcvbuf_bytes') == expected


def test_resolution_priority_and_unique_name():
    cfg = NS(consoles={'uuid': {'socket_rcvbuf_bytes': 0},
        'transport': {'socket_rcvbuf_bytes': 2097152},
        'lab': {'socket_rcvbuf_bytes': 4194304}})
    body = {'target': {'console_identifier': 'transport', 'console_name': 'lab'}}
    assert resolve_console_flag(cfg, 'uuid', body, 'socket_rcvbuf_bytes') == 0
    assert resolve_console_flag(cfg, 'other', body, 'socket_rcvbuf_bytes') == 2097152
    del cfg.consoles['transport']
    assert resolve_console_flag(cfg, 'other', body, 'socket_rcvbuf_bytes') == 0
    body['target']['console_name_unique'] = True
    assert resolve_console_flag(cfg, 'other', body, 'socket_rcvbuf_bytes') == 4194304
    assert resolve_console_flag(cfg, 'other', {'socket_rcvbuf_bytes': 4194304}, 'socket_rcvbuf_bytes') == 0


def make_stream(value=0, platform='PS5', is_test=False):
    session = NS(host='127.0.0.1', type=platform,
        receiver=NS(socket_rcvbuf_bytes=value))
    stream = RPStream(session, asyncio.Event(), is_test=is_test)
    stream._send_init = Mock()
    return stream


@pytest.mark.parametrize('value', [0, None, -1, 262143, 8388609, True, '2097152'])
def test_disabled_or_invalid_never_touches_socket(value):
    sock = Mock()
    make_stream(value)._configure_socket(sock)
    sock.setsockopt.assert_not_called()
    sock.getsockopt.assert_not_called()


def test_enabled_reads_effective_and_reports(caplog):
    sock = Mock()
    sock.getsockopt.return_value = 1048576
    with caplog.at_level('INFO'):
        make_stream(2097152)._configure_socket(sock)
    sock.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_RCVBUF, 2097152)
    sock.getsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_RCVBUF)
    assert 'socket_rcvbuf aplicado=True pedido=2097152 efetivo=1048576' in caplog.text


@pytest.mark.parametrize('method', ['setsockopt', 'getsockopt'])
def test_socket_error_is_nonfatal(method, caplog):
    sock = Mock()
    getattr(sock, method).side_effect = OSError('synthetic')
    with caplog.at_level('INFO'):
        make_stream(2097152)._configure_socket(sock)
    assert 'socket_rcvbuf aplicado=' in caplog.text


@pytest.mark.parametrize('platform,is_test', [('PS4', False), ('PS5', True)])
def test_not_ps5_media(platform, is_test):
    sock = Mock()
    make_stream(2097152, platform, is_test)._configure_socket(sock)
    sock.setsockopt.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('negotiated', [False, True])
async def test_async_connection_applies_before_init(negotiated):
    stream = make_stream(2097152)
    sock = Mock()
    transport = Mock()
    transport.get_extra_info.return_value = sock
    loop = Mock()
    async def endpoint(factory, **kwargs):
        protocol = factory()
        protocol.connection_made(transport)
        return transport, protocol
    loop.create_datagram_endpoint = endpoint
    stream._session.loop = loop
    stream._send_init.side_effect = lambda: sock.setsockopt.assert_called_once()
    await stream.async_connect(transport if negotiated else None, ('127.0.0.1', 9296))
    stream._send_init.assert_called_once()


def test_sync_connection_applies_before_worker(monkeypatch):
    stream = make_stream(2097152)
    sock = Mock()
    monkeypatch.setattr('pyremoteplay.stream.socket.socket', lambda *args: sock)
    worker = Mock()
    worker.start.side_effect = lambda: sock.setsockopt.assert_called_once()
    monkeypatch.setattr('pyremoteplay.stream.threading.Thread', lambda **kwargs: worker)
    stream.connect()
    stream._send_init.assert_called_once()


@pytest.mark.parametrize('receiver', [None, object(), NS()])
@pytest.mark.parametrize('requested', [0, 2097152])
def test_receiver_without_optional_capability_is_untouched(receiver, requested):
    from consoleagent.links import DirectLink
    link = DirectLink()
    link.receiver = receiver
    link.socket_rcvbuf_bytes = requested
    link._configure_receiver_socket()
    assert not hasattr(receiver, 'socket_rcvbuf_bytes')


@pytest.mark.parametrize('requested', [0, 2097152, 4194304])
def test_real_receiver_accepts_option(requested):
    from consoleagent.links import DirectLink, _make_receiver
    from pyremoteplay.receiver import AVReceiver
    link = DirectLink()
    link.receiver = _make_receiver(AVReceiver)
    assert link.receiver.socket_rcvbuf_bytes == 0
    link.socket_rcvbuf_bytes = requested
    link._configure_receiver_socket()
    assert link.receiver.socket_rcvbuf_bytes == requested


@pytest.mark.parametrize('requested', [True, False, None, 'secret-value', 1.0, -1, 262143, 8388609])
def test_invalid_option_warns_without_value_or_identity(requested, caplog):
    cfg = NS(consoles={'secret-console': {'socket_rcvbuf_bytes': requested}})
    assert resolve_console_flag(cfg, 'secret-console', {}, 'socket_rcvbuf_bytes') == 0
    assert [r.getMessage() for r in caplog.records] == ['socket_rcvbuf_bytes']
    assert all(r.levelname == 'WARNING' for r in caplog.records)


@pytest.mark.parametrize('local', [{}, {'socket_rcvbuf_bytes': 0}, {'socket_rcvbuf_bytes': 2097152}])
def test_disabled_or_valid_option_does_not_warn(local, caplog):
    resolve_console_flag(NS(consoles={'uuid': local}), 'uuid', {}, 'socket_rcvbuf_bytes')
    assert not caplog.records
