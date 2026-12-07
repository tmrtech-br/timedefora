"""FEC contract, including an independent libJerasure encoder (optional locally)."""
import ctypes as C
import ctypes.util
import itertools
import os
import random
import statistics
import time
from types import SimpleNamespace as NS

import pytest

from pyremoteplay.av import AVStream


def multiply(a, b):
    """Slow polynomial reference, independent of the decoder's lookup tables."""
    result = 0
    while b:
        if b & 1:
            result ^= a
        b >>= 1
        a <<= 1
        if a & 256:
            a ^= 0x11d
    return result


def encode(data, m):
    k, size = len(data), len(data[0])
    parity = []
    for row in range(m):
        out = bytearray(size)
        for col, block in enumerate(data):
            divisor = row ^ (m + col)
            inverse = next(x for x in range(1, 256) if multiply(divisor, x) == 1)
            for i, byte in enumerate(block):
                out[i] ^= multiply(inverse, byte)
        parity.append(bytes(out))
    return data + parity


def decoder():
    from pyremoteplay.fec import decode
    return decode


def losses(n, m):
    for count in range(m + 1):
        yield from itertools.combinations(range(n), count)


@pytest.mark.parametrize('k,m', [(1, 1), (2, 2), (3, 3), (4, 2)])
def test_exhaustive(k, m):
    data = [random.Random(i).randbytes(41) for i in range(k)]
    blocks = encode(data, m)
    for missing in losses(k + m, m):
        damaged = [None if i in missing else b for i, b in enumerate(blocks)]
        assert decoder()(damaged, k, m, 41) == data, missing


def test_published_pyjerasure_cauchy_vector():
    # Fixed independent vector: https://pypi.org/project/pyjerasure/1.0.1/
    data = [b'hello', b'world', b'data-123', b'data-0123456789A']
    data = [b.ljust(16, b'\0') for b in data]
    parity = [bytes.fromhex('4d8aea012bb0de6d0f5dfa0ea9aa0d15'),
              bytes.fromhex('3289ef015250e38dc50d4a83c40e4957')]
    for missing in losses(6, 2):
        blocks = [None if i in missing else b for i, b in enumerate(data + parity)]
        assert decoder()(blocks, 4, 2, 16) == data


@pytest.fixture(scope='module')
def jerasure():
    name = ctypes.util.find_library('Jerasure') or ctypes.util.find_library('jerasure')
    if not name:
        if os.getenv('REQUIRE_JERASURE') == '1':
            pytest.fail('libJerasure required in Linux CI')
        pytest.skip('libJerasure not installed; Linux CI installs libjerasure-dev')
    lib = C.CDLL(name)
    ptr = C.POINTER(C.c_int)
    lib.cauchy_original_coding_matrix.argtypes = [C.c_int, C.c_int, C.c_int]
    lib.cauchy_original_coding_matrix.restype = ptr
    lib.jerasure_matrix_encode.argtypes = [C.c_int, C.c_int, C.c_int, ptr,
                                          C.POINTER(C.c_void_p), C.POINTER(C.c_void_p), C.c_int]
    lib.jerasure_matrix_encode.restype = None
    libc = C.CDLL(ctypes.util.find_library('c'))
    libc.free.argtypes = [C.c_void_p]
    def reference(data, m):
        k, size = len(data), len(data[0])
        buffers = [C.create_string_buffer(b, size) for b in data]
        parity = [C.create_string_buffer(size) for _ in range(m)]
        matrix = lib.cauchy_original_coding_matrix(k, m, 8)
        assert matrix
        try:
            lib.jerasure_matrix_encode(k, m, 8, matrix,
                (C.c_void_p * k)(*[C.addressof(b) for b in buffers]),
                (C.c_void_p * m)(*[C.addressof(b) for b in parity]), size)
            return data + [b.raw for b in parity]
        finally:
            libc.free(matrix)
    return reference


@pytest.mark.parametrize('k,m', [(1, 1), (2, 2), (3, 3), (4, 2), (32, 4), (64, 8), (128, 16), (240, 16)])
def test_ctypes_jerasure(jerasure, k, m):
    rng = random.Random(k)
    size = 1408
    data = [rng.randbytes(size) for _ in range(k)]
    blocks = jerasure(data, m)
    patterns = losses(k + m, m) if k <= 4 else (
        rng.sample(range(k + m), rng.randint(0, m)) for _ in range(40))
    for missing in patterns:
        assert decoder()([None if i in missing else b for i, b in enumerate(blocks)], k, m, size) == data


def video_units(k=3, m=2, size=43, frame=1, encoder=encode):
    payloads = [bytes([i + 1]) * (size - 5 - i) + b'\0\0' for i in range(k)]
    source = [(size - len(b) - 2).to_bytes(2, 'big') + b for b in payloads]
    blocks = encoder([b.ljust(size, b'\0') for b in source], m)
    packets = [NS(frame_index=frame, unit_index=i, data=b,
                  frame_length=k + m, frame_length_src=k, frame_length_fec=m,
                  is_last_src=i == k - 1, is_fec=i >= k, is_last=i == k + m - 1,
                  index=(frame * (k + m) + i) & 65535)
               for i, b in enumerate(source + blocks[k:])]
    return packets, b''.join(payloads)


def test_ctypes_jerasure_stream(jerasure):
    rng = random.Random(92)
    for frame in range(1, 21):
        packets, expected = video_units(k=32, m=4, size=1408, frame=frame, encoder=jerasure)
        missing = rng.sample(range(36), 4)
        remaining = [p for i, p in enumerate(packets) if i not in missing]
        rng.shuffle(remaining)
        out = []
        stream = AVStream('video', b'', out.append, lambda *_: None)
        for p in remaining:
            stream.handle(p)
        assert out == [stream._header + expected]


@pytest.mark.parametrize('k,m', [(32, 4), (64, 8), (128, 16), (240, 16)])
def test_realistic_loss_samples(k, m):
    rng = random.Random(k)
    data = [rng.randbytes(1400) for _ in range(k)]
    blocks = encode(data, m)
    for count in (0, 1, m // 2, m):
        for _ in range(10):
            missing = rng.sample(range(k + m), count)
            assert decoder()([None if i in missing else b for i, b in enumerate(blocks)], k, m, 1400) == data


def test_stream_all_loss_patterns_reorder_duplicate_and_last_packet():
    for missing in losses(5, 2):
        packets, expected = video_units()
        out = []
        stream = AVStream('video', b'', out.append, lambda *_: None)
        for p in reversed([p for i, p in enumerate(packets) if i not in missing]):
            stream.handle(p)
            stream.handle(p)
        assert len(out) == 1, missing
        assert out[0] == stream._header + expected, missing


def test_stream_frame_wrap_and_insufficient_parity():
    out = []
    notices = []
    stream = AVStream('video', b'', out.append, lambda *pair: notices.append(pair))
    stream._last_complete = 65534
    for frame in (65535, 0, 1):
        packets, expected = video_units(frame=frame)
        for p in (packets[0], packets[3], packets[4]):
            stream.handle(p)
        assert out[-1] == stream._header + expected
    assert notices == []
    packets, _ = video_units(frame=2)
    stream.handle(packets[0])
    packets, _ = video_units(frame=4)
    stream.handle(packets[0])
    assert len(out) == 3
    assert stream.fec_counters == dict(attempts=3, recovered=3, failed=0, insufficient_parity=1)


def test_disabled_fec_warns_once(caplog):
    stream = AVStream('video', b'', lambda _: pytest.fail('disabled FEC'), lambda *_: None, fec_enabled=False)
    for frame in (1, 3, 5):
        packets, _ = video_units(frame=frame)
        for p in (packets[0], packets[3], packets[4]):
            stream.handle(p)
    assert caplog.text.count('FEC disabled') == 1
    assert stream.fec_counters['attempts'] == 0


def test_beyond_parity_and_invalid_arguments():
    from pyremoteplay.fec import FECError
    with pytest.raises(FECError):
        decoder()([None, None, b'x'], 2, 1, 1)
    for args in [([b'x'], 1, 0, 1), ([b'x'] * 257, 256, 1, 1),
                 ([b'xx', None], 1, 1, 1), ([None, b''], 1, 1, 0)]:
        with pytest.raises(FECError):
            decoder()(*args)


def test_stream_beyond_parity_does_not_decode_or_deliver():
    out = []
    stream = AVStream('video', b'', out.append, lambda *_: None)
    for frame in (1, 3):
        packets, _ = video_units(frame=frame)
        stream.handle(packets[0])
        stream.handle(packets[3])
    assert out == []
    assert stream.fec_counters == dict(attempts=0, recovered=0, failed=0, insufficient_parity=1)


@pytest.mark.parametrize('bad', ['sizes', 'padding', 'dimensions'])
def test_stream_bad_fec_is_counted_without_exception(bad):
    packets, _ = video_units()
    if bad == 'sizes':
        packets[3].data = packets[3].data[:-1]
    elif bad == 'padding':
        packets[0].data = b'\xff\xff' + packets[0].data[2:]
    else:
        for p in packets:
            p.frame_length_src, p.frame_length_fec, p.frame_length = 1, 256, 257
        packets = [packets[3]]
    out = []
    stream = AVStream('video', b'', out.append, lambda *_: None)
    for p in (packets if bad == 'dimensions' else [packets[0], packets[3], packets[4]]):
        stream.handle(p)
    assert out == []
    assert stream.fec_counters['failed'] == 1


def test_bad_recovered_padding_fails(monkeypatch):
    stream = AVStream('video', b'', lambda _: pytest.fail('invalid padding delivered'), lambda *_: None)
    monkeypatch.setattr(stream, '_fec_decode', lambda *args: [b'\xff\xff' + bytes(41)] * 3)
    packets, _ = video_units()
    for p in (packets[0], packets[3], packets[4]):
        stream.handle(p)
    assert stream.fec_counters['failed'] == 1


def test_unavailable_warns_once_and_keeps_complete_video(monkeypatch, caplog):
    import builtins
    original = builtins.__import__
    def unavailable(name, *args, **kw):
        if name == 'fec':
            raise ImportError('synthetic unavailable decoder')
        return original(name, *args, **kw)
    monkeypatch.setattr(builtins, '__import__', unavailable)
    out = []
    stream = AVStream('video', b'', out.append, lambda *_: None)
    for frame in (1, 2):
        packets, expected = video_units(frame=frame)
        for p in packets[:3]:
            stream.handle(p)
        assert out[-1] == stream._header + expected
    assert len(out) == 2
    assert caplog.text.count('FEC unavailable') == 1


@pytest.mark.parametrize('enabled', [False, True])
def test_audio_reordering_duplicates_and_wrap_are_unchanged(enabled):
    out = []
    stream = AVStream('audio', b'', out.append, lambda *_: None, fec_enabled=enabled)
    for frame in (65535, 0, 1):
        packets = [NS(frame_index=frame, unit_index=i, data=bytes([65 + i]) + b'extra',
                      frame_length=3, frame_length_src=2, frame_length_fec=1,
                      frame_size_audio=1, is_last_src=i == 1, is_fec=i == 2,
                      is_last=i == 2, index=(frame * 3 + i) & 65535) for i in range(3)]
        for p in (packets[1], packets[1], packets[0], packets[2]):
            stream.handle(p)
    assert out == [b'AB'] * 3
    assert stream.fec_counters['attempts'] == 0


def test_optional_legacy_audio_fec_preserved(monkeypatch):
    import sys
    fake = NS(Matrix=lambda *args: None, align_size=lambda *args: 1,
              decode_from_bytes=lambda *args: b'ABP')
    monkeypatch.setitem(sys.modules, 'pyjerasure', fake)
    out = []
    stream = AVStream('audio', b'', out.append, lambda *_: None)
    for frame in (1, 3):
        for i in (0, 2):
            stream.handle(NS(frame_index=frame, unit_index=i, data=b'A' if i == 0 else b'P',
                             frame_length=3, frame_length_src=2, frame_length_fec=1,
                             frame_size_audio=1, is_last_src=False, is_fec=i == 2,
                             is_last=i == 2, index=frame * 3 + i))
    assert out == [b'AB']


@pytest.mark.parametrize('enabled', [False, True])
def test_config_reaches_video_stream(tmp_path, enabled):
    import json
    from consoleagent.config import AgentConfig, ConfigError, load
    from consoleagent.links import DirectLink, PsnLink, _make_receiver
    from pyremoteplay.av import AVHandler
    from pyremoteplay.receiver import AVReceiver
    assert AgentConfig('offline', 'synthetic', 'synthetic').remoteplay_fec_enabled is True
    path = tmp_path / 'config.json'
    raw = dict(api_url='offline', agent_token='synthetic', api_to_agent_token='synthetic',
               remoteplay_fec_enabled=enabled)
    path.write_text(json.dumps(raw))
    cfg = load(path)
    for link in (DirectLink(fec_enabled=cfg.remoteplay_fec_enabled), PsnLink(fec_enabled=cfg.remoteplay_fec_enabled)):
        receiver = _make_receiver(AVReceiver, fec_enabled=link._fec_enabled)
        handler = AVHandler(NS())
        handler._receiver = receiver
        receiver._get_audio_codec = lambda _: None
        handler.set_headers(b'', b'')
        assert handler._v_stream._fec_enabled is enabled
    for value in ('false', None, 0, 1):
        raw['remoteplay_fec_enabled'] = value
        path.write_text(json.dumps(raw))
        with pytest.raises(ConfigError, match='remoteplay_fec_enabled'):
            load(path)


@pytest.mark.parametrize('k,m,lost', [(32, 4, 4), (64, 8, 8), (128, 16, 16), (240, 16, 16)])
def test_decode_timing(k, m, lost):
    rng = random.Random(k)
    data = [rng.randbytes(1400) for _ in range(k)]
    blocks = encode(data, m)
    for i in range(lost):
        blocks[i] = None
    elapsed = []
    for _ in range(20):
        start = time.perf_counter()
        result = decoder()(blocks, k, m, 1400)
        elapsed.append((time.perf_counter() - start) * 1000)
        assert result == data
    print(f'FEC k={k} m={m} lost={lost} unit=1400 median={statistics.median(elapsed):.3f}ms max={max(elapsed):.3f}ms')
    assert statistics.median(elapsed) < 33
