"""E4: feedback offline, sem console ou rede."""
import asyncio
import logging
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from Cryptodome.Cipher import AES
from pyremoteplay.av import AVHandler, AVStream
from pyremoteplay.stream_packets import CongestionPacket


def test_gmac_reference_fixed_vector():
    # Chave/nonce artificiais; referência PyCryptodome independente do serializer.
    key, nonce = bytes(range(16)), bytes(range(12))
    reference = bytes.fromhex('050000123400020000000000000000')
    aes = AES.new(key, AES.MODE_GCM, nonce=nonce)
    aes.update(reference)
    tag = aes.digest()[:4]
    assert tag.hex() == '748bc845'
    def mac(data):
        assert data == reference
        aes = AES.new(key, AES.MODE_GCM, nonce=nonce)
        aes.update(data)
        return aes.digest()[:4]
    cipher = NS(key_pos=0x12345678, get_gmac=mac, advance_key_pos=Mock())
    packet = CongestionPacket(received=0x1234, lost=2).bytes(cipher)
    assert packet[:7] == reference[:7]
    assert packet[7:11] == tag
    assert packet[11:] == bytes.fromhex('12345678')
    cipher.advance_key_pos.assert_called_once_with(15)


@pytest.mark.parametrize('received,lost,expected', [(100000, 90000, (65535, 65535)), (-1, -2, (0, 0))])
def test_packet_clamp(received, lost, expected):
    packet = CongestionPacket(received=received, lost=lost).bytes()
    assert (int.from_bytes(packet[3:5], 'big'), int.from_bytes(packet[5:7], 'big')) == expected


def test_source_complete_missing_parity_is_not_loss():
    stream = AVStream('video', b'', Mock(), Mock(), fec_enabled=False)
    sample = NS(frame_length=4, frame_length_src=2, frame_length_fec=2, frame_index=1)
    units = {i: NS(data=b'\0\0x') for i in range(2)}
    stream._flush_video(units, sample, True)
    assert (stream.received, stream.lost) == (2, 0)
    assert stream.take_counters() == (2, 0)
    assert stream.take_counters() == (0, 0)
    sample.frame_index = 2
    stream._flush_video({0: units[0]}, sample, False)
    assert stream.take_counters() == (1, 1)


def handler(enabled=True, platform='PS5'):
    loop = Mock()
    session = NS(type=platform, is_stopped=False, loop=loop,
                 stream=NS(send_congestion=Mock(), send_corrupt=Mock()))
    session._sync_run_io = lambda fn, *args: fn(*args)
    av = AVHandler(session)
    av._receiver = NS(ps5_congestion_feedback=enabled, handle_video_data=Mock(),
                      handle_audio_data=Mock(), _get_audio_codec=Mock())
    av.set_headers(b'', b'')
    return av


@pytest.mark.parametrize('enabled,platform', [(False, 'PS5'), (True, 'PS4'), ('true', 'PS5')])
def test_disabled_has_no_schedule_or_packets(enabled, platform):
    av = handler(enabled, platform)
    av._session.loop.call_later.assert_not_called()
    av._send_congestion()
    av._session.stream.send_congestion.assert_not_called()


def test_cadence_reset_clamp_and_telemetry(monkeypatch):
    monkeypatch.setattr('pyremoteplay.av.time.monotonic', lambda: 100.)
    av = handler()
    assert av._session.loop.call_later.call_args.args[0] == pytest.approx(.2)
    av._v_stream._received = 100000
    av._send_congestion()
    av._session.stream.send_congestion.assert_called_once_with(65535, 0)
    assert av._v_stream.take_counters() == (0, 0)
    assert av.congestion_counters == dict(congestion_sent_n=1, congestion_received_sum=65535, congestion_lost_sum=0)


def test_loss_kill_switch_consecutive_and_session_latched(caplog):
    av = handler()
    with caplog.at_level(logging.INFO):
        for lost in (6, 6, 0, 6, 6, 6, 0):
            av._v_stream._received, av._v_stream._lost = 100, lost
            av._send_congestion()
    assert av._session.stream.send_congestion.call_count == 5
    assert 'congestion_parado motivo=perda' in caplog.text


def test_send_error_stops_without_leaking_exception(caplog):
    av = handler()
    av._session.stream.send_congestion.side_effect = OSError('secret-synthetic')
    with caplog.at_level(logging.INFO):
        av._send_congestion()
        av._send_congestion()
    assert av._session.stream.send_congestion.call_count == 1
    assert 'congestion_parado motivo=erro_envio' in caplog.text
    assert 'secret-synthetic' not in caplog.text


@pytest.mark.parametrize('value', [1, 0, 'true', None, [], {}])
def test_config_requires_real_console_bool(tmp_path, value):
    import json
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'local.json'
    path.write_text(json.dumps(dict(api_url='http://offline', agent_token='fake',
        api_to_agent_token='fake', consoles={'test': {'ps5_congestion_feedback': value}})))
    with pytest.raises(ConfigError, match='ps5_congestion_feedback'):
        load(path)


def test_console_resolution_defaults_and_explicit_false():
    from consoleagent.config import AgentConfig
    from consoleagent.video_quality import resolve_console_flag
    cfg = AgentConfig('http://offline', 'fake', 'fake')
    assert cfg.ps5_congestion_feedback is False
    body = {'target': {'console_identifier': 'transport', 'console_name': 'name', 'console_name_unique': True}}
    option = 'ps5_congestion_feedback'
    assert resolve_console_flag(cfg, 'uuid', body, option) is False
    for key in ('uuid', 'transport', 'name'):
        cfg.consoles = {key: {option: True}}
        assert resolve_console_flag(cfg, 'uuid', body, option) is True
    cfg.consoles = {'uuid': {option: False}, 'transport': {option: True}}
    assert resolve_console_flag(cfg, 'uuid', body, option) is False
    cfg.consoles = {'name': {option: True}}
    body['target']['console_name_unique'] = False
    assert resolve_console_flag(cfg, 'uuid', body, option) is False


def test_wholly_missing_au_and_audio_remain_counted():
    av = handler()
    v = av._v_stream
    for frame in (1, 3):
        sample = NS(frame_length=1, frame_length_src=1, frame_index=frame)
        v._flush_video({0: NS(data=b'\0\0x')}, sample, True)
    assert v.take_counters() == (2, 1)
    av._a_stream._received, av._a_stream._lost = 20, 1
    av._send_congestion()
    av._session.stream.send_congestion.assert_called_once_with(20, 1)
    assert av._a_stream.take_counters() == (0, 0)


def test_shutdown_no_reschedule_and_headers_log_once(caplog):
    with caplog.at_level(logging.INFO):
        av = handler()
        av.set_headers(b'', b'')
    assert caplog.text.count('ps5_congestion aplicado=true') == 1
    av._session.loop.reset_mock()
    av._session.is_stopped = True
    av._send_congestion()
    av._schedule_congestion()
    av._session.stream.send_congestion.assert_not_called()
    av._session.loop.call_later.assert_not_called()


def test_async_executor_failure_latches_switch():
    av = handler()
    failed = Mock()
    failed.cancelled.return_value = False
    failed.exception.return_value = RuntimeError('synthetic')
    av._congestion_done(failed)
    av._send_congestion()
    av._session.stream.send_congestion.assert_not_called()


def test_perf_summary_congestion_window_and_flags(tmp_path):
    from consoleagent.perf_diagnostics import PerformanceDiagnostics
    perf = PerformanceDiagnostics(tmp_path, 'ps5', flags={'ps5_congestion_feedback': True})
    av = handler()
    perf._receiver = NS(_session=NS(stream=NS(_av_handler=av)))
    process = NS(cpu_times=lambda: NS(user=0, system=0), threads=lambda: [], num_threads=lambda: 1)
    net = NS(bytes_recv=0, bytes_sent=0)
    psutil = NS(cpu_count=lambda: 1, cpu_percent=lambda: 0, net_io_counters=lambda: net)
    previous = (0, 0, {}, net)
    av._v_stream._received = 123
    av._send_congestion()
    row, previous = perf._sample(process, psutil, previous, 1)
    assert row['congestion_sent_n'] == 1
    assert row['congestion_received_sum'] == 123
    assert row['congestion_lost_sum'] == 0
    assert '"ps5_congestion_feedback": true' in row['flags']
    row, _ = perf._sample(process, psutil, previous, 2)
    assert row['congestion_sent_n'] == row['congestion_received_sum'] == row['congestion_lost_sum'] == 0


@pytest.mark.asyncio
async def test_real_executor_keeps_packet_on_owner_loop(monkeypatch):
    import threading
    from pyremoteplay.session import Session
    from pyremoteplay.stream import RPStream
    session = Session('127.0.0.1', {}, loop=asyncio.get_running_loop())
    session._type = 'PS5'
    session._stop_event = asyncio.Event()
    session._state = Session.State.RUNNING
    stream = RPStream(session, session.stop_event)
    session._stream = stream
    owner = threading.get_ident()
    calls = []
    class Packet:
        def __init__(self, **kwargs):
            calls.append(('build', threading.get_ident()))
        def bytes(self, *args):
            return b'fake'
    monkeypatch.setattr('pyremoteplay.stream.CongestionPacket', Packet)
    transport = Mock()
    transport.is_closing.return_value = False
    transport.sendto.side_effect = lambda *args: calls.append(('write', threading.get_ident()))
    stream._protocol = RPStream.Protocol(stream)
    stream._protocol.connection_made(transport)
    av = AVHandler(session)
    av._congestion_enabled = True
    av._v_stream = AVStream('video', b'', Mock(), Mock(), fec_enabled=False)
    av._a_stream = AVStream('audio', b'', Mock(), Mock())
    av._last_congestion = __import__('time').monotonic()
    av._schedule_congestion = Mock()
    try:
        av._send_congestion()
        for _ in range(100):
            if av.congestion_counters['congestion_sent_n']:
                break
            await asyncio.sleep(.01)
        assert calls == [('build', owner), ('write', owner)]
        assert av.congestion_counters['congestion_sent_n'] == 1
    finally:
        executor = session._thread_executor
        session.stop()
        await asyncio.to_thread(executor.shutdown, wait=True)
