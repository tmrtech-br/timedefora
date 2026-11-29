"""Benchmark com clipe de jogo local. Cada execução usa um encoder e o mesmo perfil."""
import argparse
import json
import math
import sys
import time
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from aiortc.codecs.h264 import h264_depayload
from aiortc.codecs.vpx import vp8_depayload
from aiortc.rtcrtpparameters import RTCRtpCodecParameters

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'agent'))
from consoleagent.video_encoder import encoder_for

MODES = ('vp8', 'medium', 'veryfast', 'superfast', 'ultrafast', 'nvenc', 'qsv')
FPS = 30


def source_frames(source, count):
    frames = []
    with av.open(str(source)) as clip:
        first = None
        for frame in clip.decode(video=0):
            if frame.time is None:
                raise ValueError('O vídeo de referência precisa de timestamps.')
            if first is None:
                first = frame.time
            rgb = None
            while len(frames) < count and frame.time - first + 1e-6 >= len(frames) / FPS:
                if rgb is None:
                    rgb = frame.reformat(width=1280, height=720, format='yuv420p').to_ndarray()
                frames.append(rgb)
            if len(frames) == count:
                break
    if len(frames) < count:
        raise ValueError(f'O vídeo precisa ter pelo menos {count / FPS:.1f} s.')
    return frames


def make_encoder(mode, kbps):
    codec = RTCRtpCodecParameters(mimeType='video/VP8' if mode == 'vp8' else 'video/H264', clockRate=90000)
    encoder = encoder_for(codec, kbps, preset=mode if mode in MODES[1:5] else None,
                          hardware=mode if mode in MODES[-2:] else None)
    encoder.target_bitrate = kbps * 1000
    return encoder


def encode_sample(encoder, data, index):
    frame = av.VideoFrame.from_ndarray(data, format='yuv420p')
    frame.pts, frame.time_base = index, Fraction(1, FPS)
    return encoder.encode(frame, index == 0)


def p95(values):
    return round(sorted(values)[math.ceil(len(values) * .95) - 1], 3) if values else None


def run(source, mode, kbps):
    encoder = make_encoder(mode, kbps)
    encoded, delays = [], []
    start, cpu_start = time.perf_counter(), time.process_time()
    for index, data in enumerate(source):
        frame_start = time.perf_counter()
        payloads, timestamp = encode_sample(encoder, data, index)
        delays.append((time.perf_counter() - frame_start) * 1000)
        if payloads:
            encoded.append((payloads, timestamp))
    cpu = time.process_time() - cpu_start
    elapsed = time.perf_counter() - start

    decoder = av.CodecContext.create('vp8' if mode == 'vp8' else 'h264', 'r')
    depay = vp8_depayload if mode == 'vp8' else h264_depayload
    errors = []
    for payloads, timestamp in encoded:
        packet = av.Packet(b''.join(depay(payload) for payload in payloads))
        packet.pts, packet.time_base = timestamp, Fraction(1, 90000)
        for decoded in decoder.decode(packet):
            actual = decoded.to_ndarray(format='yuv420p')[:720].astype(np.float32)
            index = round(decoded.pts * FPS / 90000)
            reference = source[index][:720]
            errors.append(np.mean((actual - reference) ** 2))
    mean_error = float(np.mean(errors)) if errors else None
    return {
        'tipo': 'bancada com arquivo, sem console ou WebRTC', 'modo': mode,
        'encoder_efetivo': encoder.codec.name if encoder.codec else None,
        'bitrate_alvo_kbps': kbps,
        'bitrate_payload_kbps': round(sum(len(p) for packets, _ in encoded for p in packets) * 8
                                      * FPS / (1000 * len(source)), 2),
        'cpu_s': round(cpu, 3), 'cpu_threads_equivalentes_a_30fps': round(cpu * FPS / len(source), 3),
        'tempo_s': round(elapsed, 3), 'encode_p95_ms': p95(delays),
        'quadros_entrada': len(source), 'quadros_produzidos': len(encoded),
        'quadros_comparados': len(errors),
        'psnr_y_db': round(10 * math.log10(255 ** 2 / mean_error), 2) if mean_error else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('mode', choices=MODES)
    parser.add_argument('--kbps', type=int, default=4000)
    parser.add_argument('--frames', type=int, choices=range(30, 301), metavar='30–300', default=120)
    args = parser.parse_args()
    row = run(source_frames(args.source, args.frames), args.mode, args.kbps)
    print(json.dumps(row, ensure_ascii=False))
    if args.mode in MODES[-2:] and row['encoder_efetivo'] != f'h264_{args.mode}':
        raise SystemExit('Encoder de hardware não sustentou a rodada.')


if __name__ == '__main__':
    main()
