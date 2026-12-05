"""Exercita a montagem AV sem console, rede ou decodificação."""
import hashlib
import random
import sys
from types import SimpleNamespace

import pytest

from pyremoteplay.av import AVStream
from pyremoteplay.const import FFMPEG_PADDING
from pyremoteplay.protobuf import ProtoHandler


@pytest.fixture(params=[AVStream.TYPE_AUDIO, AVStream.TYPE_VIDEO])
def kind(request):
    return request.param


def unit(frame, index, source=2, fec=0):
    data = b"\0\0" + frame.to_bytes(4, "big") + bytes([index + 1])
    return SimpleNamespace(
        frame_index=frame & 0xffff, unit_index=index, data=data,
        index=(2 * frame + index) & 0xffff, frame_size_audio=len(data),
        frame_length=source + fec, frame_length_src=source, frame_length_fec=fec,
        is_last_src=index == source - 1, is_last=index == source + fec - 1,
        is_fec=index >= source,
    )


def expected_payload(kind, frame, source):
    prefix = bytes(FFMPEG_PADDING) if kind == AVStream.TYPE_VIDEO else b""
    unit_prefix = b"" if kind == AVStream.TYPE_VIDEO else b"\0\0"
    frame_bytes = frame.to_bytes(4, "big")
    return prefix + b"".join(
        unit_prefix + frame_bytes + bytes([index + 1]) for index in range(source)
    )


def run(kind, packets, first=None):
    completed, notices = [], []
    stream = AVStream(kind, b"", completed.append, lambda *pair: notices.append(pair))
    if first is not None:
        stream._last_complete = (first - 1) & 0xffff
    for packet in packets:
        stream.handle(packet)
    return completed, notices


@pytest.mark.parametrize(("frames", "expected"), [
    ([65533, 65534, 65535, 65536, 65537, 65538], []),
    ([65533, 65534, 65536], [(65535, 0)]),
    ([65534, 65535, 65537], [(0, 1)]),
    ([65532, 65533, 65538], [(65534, 2)]),
    ([100, 101, 104, 105], [(102, 104)]),
])
def test_gap(kind, frames, expected):
    completed, notices = run(
        kind, (unit(frame, index) for frame in frames for index in range(2)), frames[0],
    )
    assert completed == [expected_payload(kind, frame, 2) for frame in frames]
    assert notices == expected


@pytest.mark.parametrize(("first", "expected"), [(1, []), (0, [(1, 0)]), (7, [(1, 7)])])
def test_first_frame_preserves_existing_behavior(kind, first, expected):
    completed, notices = run(kind, [unit(first, 0, source=1)])
    assert completed == [expected_payload(kind, first, 1)]
    assert notices == expected


def test_reordered_units_and_late_duplicates(kind):
    packets = [(65534, 0), (65534, 1), (65535, 1), (65536, 1),
               (65536, 1), (65535, 0), (65536, 0), (65535, 1), (65536, 0)]
    completed, notices = run(kind, (unit(*packet) for packet in packets), 65534)
    assert completed == [expected_payload(kind, frame, 2) for frame in range(65534, 65537)]
    assert notices == []


def test_incomplete_frame_at_wrap(kind):
    packets = [(65535, 0), (65535, 1), (65536, 0), (65537, 0),
               (65537, 1), (65538, 0), (65538, 1)]
    completed, notices = run(kind, (unit(*packet) for packet in packets), 65535)
    assert completed == [expected_payload(kind, frame, 2) for frame in (65535, 65537, 65538)]
    assert notices == [(0, 1)]


def test_fec_recovery_at_wrap_with_simulated_decoder(kind, monkeypatch):
    calls = []

    def decode(matrix, data, missing, size):
        calls.append('audio')
        assert matrix == ("cauchy", 2, 1, 8)
        assert missing == (0,)
        assert data == bytes(size) + unit(65536, 1).data + unit(65536, 2).data
        return unit(65536, 0).data.ljust(size, b"\0") + data[size:]

    def decode_video(units, k, m, size):
        calls.append('video')
        assert (k, m, size) == (2, 1, len(unit(65536, 1).data))
        assert units == [None, unit(65536, 1).data, unit(65536, 2).data]
        return [unit(65536, 0).data, units[1]]

    if kind == AVStream.TYPE_VIDEO:
        # Parity here is synthetic; intercept the current video decoder seam.
        monkeypatch.setattr('pyremoteplay.fec.decode', decode_video)
    else:
        monkeypatch.setitem(sys.modules, "pyjerasure", SimpleNamespace(
            Matrix=lambda *args: args, align_size=lambda matrix, size: size,
            decode_from_bytes=decode,
        ))
    packets = [unit(65535, 0), unit(65535, 1), unit(65536, 1, fec=1),
               unit(65536, 2, fec=1), unit(65537, 0), unit(65537, 1),
               unit(65538, 0), unit(65538, 1)]
    completed, notices = run(kind, packets, 65535)
    assert completed == [expected_payload(kind, frame, 2) for frame in range(65535, 65539)]
    assert notices == []
    assert calls == [kind]


def test_continuous_stream_over_three_wraps(kind):
    frames = range(1, 200001)
    completed, notices = run(kind, (unit(frame, 0, source=1) for frame in frames))
    assert completed == [expected_payload(kind, frame, 1) for frame in frames]
    print(f"{kind}: {len(completed)} quadros íntegros, {len(notices)} avisos")
    assert len(notices) == 0, notices


def test_seeded_losses_over_three_wraps(kind):
    rng = random.Random(65535)
    frame = 65520
    frames = []
    packets = []
    while frame < 200000:
        if frames and rng.randrange(40) == 0:
            frame += rng.randint(1, 8)
        frames.extend([frame, frame + 1])
        # O quadro antigo chega primeiro, mas só termina após uma unidade do novo.
        batch = [unit(frame, 1), unit(frame + 1, 0), unit(frame, 0), unit(frame + 1, 1)]
        if rng.randrange(3) == 0:
            batch.insert(2, batch[1])
            batch.append(batch[0])
        packets.extend(batch)
        frame += 2

    expected = [
        ((previous + 1) % 65536, current % 65536)
        for previous, current in zip(frames, frames[1:]) if current > previous + 1
    ]
    completed, notices = run(kind, packets, frames[0])
    assert completed == [expected_payload(kind, frame, 2) for frame in frames]
    digest = hashlib.sha256(b"".join(completed)).hexdigest()
    print(f"{kind}: {len(completed)} quadros, SHA-256 {digest}, "
          f"{len(notices)} avisos, {len(expected)} lacunas no modelo")
    assert notices == expected


@pytest.mark.parametrize(("start", "end"), [(0, 1), (65534, 65535), (65535, 0), (65536, 0)])
def test_corrupt_message_round_trip(start, end):
    message = ProtoHandler.message()
    message.ParseFromString(ProtoHandler.corrupt_frame(start, end))
    assert ProtoHandler.get_payload_type(message) == "CORRUPTFRAME"
    assert (message.corrupt_payload.start, message.corrupt_payload.end) == (start, end)
