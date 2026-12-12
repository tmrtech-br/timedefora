"""#269/#289: encoder configuration only; never open a GPU session."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from consoleagent import video_encoder as ve


@pytest.mark.parametrize('width,height,fps,level', [
    (1280, 720, 30, '3.1'), (1280, 720, 60, '3.2'),
    (1920, 1080, 30, '4.0'),
    (720, 1280, 60, '3.2'),
])
def test_nvenc_level_matches_frame_limits(monkeypatch, width, height, fps, level):
    context = SimpleNamespace(open=Mock())
    monkeypatch.setattr(ve.av, 'CodecContext', SimpleNamespace(create=Mock(return_value=context)))
    encoder = ve.HardwareH264(8000, None, 'nvenc')
    encoder.frame_rate_source = lambda: fps
    encoder._open_hardware(SimpleNamespace(width=width, height=height), 4_000_000)
    assert context.options['level'] == level
    assert context.framerate == fps
    assert context.max_b_frames == 0
    context.open.assert_called_once()


def test_nvenc_1080p60_disabled_until_sdp_and_receiver_validation(monkeypatch):
    create = Mock()
    monkeypatch.setattr(ve.av, 'CodecContext', SimpleNamespace(create=create))
    encoder = ve.HardwareH264(8000, None, 'nvenc')
    encoder.frame_rate_source = lambda: 60
    assert ve.nvenc_level(1920, 1080, 60, 4_000_000) == '4.2'
    with pytest.raises(ValueError, match='SDP'):
        encoder._open_hardware(SimpleNamespace(width=1920, height=1080), 4_000_000)
    create.assert_not_called()


def test_fallback_visible_and_retry_forces_keyframe(monkeypatch, caplog):
    encoder = ve.HardwareH264(8000, None, 'nvenc')
    frame = SimpleNamespace(width=1920, height=1080)
    encoder.frame_rate_source = lambda: 60
    calls = []

    def encode(self, frame, force_keyframe):
        calls.append(force_keyframe)
        if self.hardware:
            raise ValueError('invalid level')
        yield b'packet'

    monkeypatch.setattr(ve.PresetH264, '_encode_frame', encode)
    monkeypatch.setattr(encoder, 'reset', Mock())
    assert list(encoder._encode_frame(frame, False)) == [b'packet']
    assert calls == [False, True]
    assert encoder.hardware is None
    assert '1920x1080' in caplog.text
    assert '60fps' in caplog.text
    assert 'ValueError' in caplog.text
    assert 'libx264' in caplog.text


@pytest.mark.parametrize('preset,expected', [('p1', 'p1'), ('p7', 'p7'), ('bad', 'p4')])
def test_preset_opt_in(monkeypatch, preset, expected):
    monkeypatch.setenv('CONSOLEAGENT_NVENC_PRESET', preset)
    context = SimpleNamespace(open=Mock())
    monkeypatch.setattr(ve.av, 'CodecContext', SimpleNamespace(create=Mock(return_value=context)))
    encoder = ve.HardwareH264(8000, None, 'nvenc')
    encoder._open_hardware(SimpleNamespace(width=1280, height=720), 4_000_000)
    assert context.options['preset'] == expected


def test_default_preset_and_level_boundaries(monkeypatch):
    monkeypatch.delenv('CONSOLEAGENT_NVENC_PRESET', raising=False)
    assert ve.HardwareH264(8000, None, 'nvenc').nvenc_preset == 'p4'
    assert ve.nvenc_level(1920, 1080, 30, 25_000_000) == '4.1'
    with pytest.raises(ValueError):
        ve.nvenc_level(3840, 2160, 60, 8_000_000)


def test_software_retry_failure_propagates(monkeypatch):
    encoder = ve.HardwareH264(8000, None, 'nvenc')
    def fail(*args):
        raise ValueError('codec unavailable')
        yield
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', fail)
    monkeypatch.setattr(encoder, 'reset', Mock())
    with pytest.raises(ValueError, match='codec unavailable'):
        list(encoder._encode_frame(SimpleNamespace(width=1920, height=1080), False))


def test_qsv_options_unchanged(monkeypatch):
    context = SimpleNamespace(open=Mock())
    monkeypatch.setattr(ve.av, 'CodecContext', SimpleNamespace(create=Mock(return_value=context)))
    encoder = ve.HardwareH264(8000, None, 'qsv')
    encoder.frame_rate_source = lambda: 60
    encoder._open_hardware(SimpleNamespace(width=1280, height=720), 4_000_000)
    assert context.options['level'] == '32'
    assert context.options['preset'] == 'veryfast'


@pytest.mark.parametrize('width,height,fps,error_class', [
    (3840, 2160, 30, 'ValueError'),
    (1920, 1080, 120, 'ValueError'),
    (1920, 1080, 60, 'NVENCLevel42Disabled'),
])
def test_unsupported_mode_falls_back_visibly_without_escaping_error(
        monkeypatch, caplog, width, height, fps, error_class):
    # Exercise the real _encode_frame -> _open -> _open_hardware -> fallback
    # chain; only the external codec context is mocked, never the decision.
    software = SimpleNamespace(open=Mock(), encode=Mock(return_value=[b'encoded']))
    create = Mock(return_value=software)
    monkeypatch.setattr(ve.av, 'CodecContext', SimpleNamespace(create=create))
    encoder = ve.HardwareH264(8000, None, 'nvenc')
    monkeypatch.setattr(encoder, '_frame_rate', lambda: fps)
    monkeypatch.setattr(encoder, '_split_bitstream', lambda data: iter([data]))
    frame = SimpleNamespace(width=width, height=height,
                            format=SimpleNamespace(name='yuv420p'))

    assert list(encoder._encode_frame(frame, False)) == [b'encoded']
    assert encoder.hardware is None
    assert encoder.codec is software
    create.assert_called_once_with('libx264', 'w')
    software.open.assert_called_once()
    software.encode.assert_called_once_with(frame)
    assert frame.pict_type == ve.av.video.frame.PictureType.I
    assert f'{width}x{height}' in caplog.text
    assert f'{fps}fps' in caplog.text
    assert error_class in caplog.text
    assert 'fallback libx264' in caplog.text
