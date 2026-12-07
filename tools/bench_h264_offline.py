"""MEL-0078: bancada sintética, sem captura, rede ou configuração do agente.

Use o Python do agente (PyAV, numpy e aiortc já instalados):
python tools/bench_h264_offline.py --output output/mel0078.json
"""
import argparse
import hashlib
import json
import platform
from pathlib import Path
import sys
import time
from fractions import Fraction

import av
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'agent'))
from consoleagent.video_encoder import PresetH264


def synthetic(index):
    """Cena determinística 900p: pan, grades finas, diagonais e objeto móvel."""
    y, x = np.indices((900, 1600))
    x = x + index * 7
    y = y + index * 3
    fine = ((x // 3 + y // 3) % 2) * 48
    luma = 40 + fine + (x % 251) // 3 + (y % 127) // 4
    luma[(x % 101 < 2) | (y % 79 < 2)] = 230
    luma[((x - y) % 173) < 3] = 20
    luma[((x - index * 13) % 1600 < 160) & (y % 900 < 130)] = 210
    rgb = np.stack([luma, luma, luma], axis=2).astype(np.uint8)
    return av.VideoFrame.from_ndarray(rgb, format='rgb24')


def resize(frame, width, height):
    return frame.reformat(width=width, height=height, format='yuv420p',
                          interpolation='BILINEAR')


def luma(frame):
    plane = frame.planes[0]
    return np.frombuffer(plane, np.uint8).reshape(plane.height, plane.line_size)[:, :frame.width].copy()


def metrics(reference, actual):
    # SSIM local: blocos 8x8 não sobrepostos, população, sem borda parcial.
    # Faixas de 8 linhas limitam memória sem mudar a definição matemática.
    h, w = reference.shape
    def blocks(v):
        return v[:, :w//8*8].reshape(8, w//8, 8).transpose(1, 0, 2).reshape(-1, 64)
    squared, ssim, count = 0.0, 0.0, 0
    for y in range(0, h, 8):
        a = reference[y:y+8].astype(np.float64)
        b = actual[y:y+8].astype(np.float64)
        squared += float(np.sum((a-b)**2))
        if a.shape[0] != 8:
            continue
        a, b = blocks(a), blocks(b)
        ma, mb = a.mean(1), b.mean(1)
        va, vb = a.var(1), b.var(1)
        cov = ((a - ma[:, None]) * (b - mb[:, None])).mean(1)
        values = ((2*ma*mb + 6.5025)*(2*cov + 58.5225) /
                  ((ma*ma + mb*mb + 6.5025)*(va + vb + 58.5225)))
        ssim += float(values.sum())
        count += len(values)
    mse = squared / reference.size
    return (float(10*np.log10(255**2/mse)) if mse else None), ssim/count


def encode(frames, preset, vbv, kbps):
    encoder = PresetH264(kbps, preset, vbv)
    context = encoder._open(frames[0], kbps * 1000)
    packets, elapsed = [], []
    for i, source in enumerate(frames):
        frame = source.reformat(format='yuv420p')
        frame.pts, frame.time_base = i, Fraction(1, 30)
        frame.pict_type = av.video.frame.PictureType.I if i == 0 else av.video.frame.PictureType.NONE
        start = time.perf_counter_ns()
        packets.extend(context.encode(frame))
        elapsed.append((time.perf_counter_ns() - start) / 1e6)
    start = time.perf_counter_ns()
    packets.extend(context.encode(None))
    flush_ms = (time.perf_counter_ns() - start) / 1e6
    decoder = av.CodecContext.create('h264', 'r')
    decoded = [f for packet in packets for f in decoder.decode(packet)]
    decoded.extend(decoder.decode(None))
    if len(decoded) != len(frames):
        raise RuntimeError(f'Contagem divergente: {len(decoded)} != {len(frames)}')
    return decoded, dict(mean_ms=float(np.mean(elapsed)), p95_ms=float(np.percentile(elapsed, 95)),
                         flush_ms=flush_ms, actual_kbps=sum(p.size for p in packets)*8*30/len(frames)/1000)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frames', type=int, default=90)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--output', type=Path, default=Path('output/mel0078.json'))
    parser.add_argument('--resume', action='store_true', help='Retoma somente casos ausentes do JSON compatível')
    args = parser.parse_args()
    if args.frames < 30 or args.repeats < 1:
        parser.error('Use frames >= 30 e repeats >= 1')
    # Fonte ideal 900p -> 720p -> primeira geração H.264 sintética, fixa.
    ideal = [synthetic(i) for i in range(args.frames)]
    source720 = [resize(f, 1280, 720) for f in ideal]
    source720, _ = encode(source720, 'medium', False, 6000)
    reference720 = [luma(f) for f in source720]
    reference900 = [luma(resize(f, 1600, 900)) for f in source720]
    del ideal
    before900 = [resize(f, 1600, 900) for f in source720]
    result = dict(environment=dict(python=sys.version, platform=platform.platform(), cpu=platform.processor(),
                                  av=av.__version__, libraries={k: list(v) for k, v in av.library_versions.items()}),
                  frames=args.frames, repeats=args.repeats,
                  encoder_sha256=hashlib.sha256((ROOT/'agent/consoleagent/video_encoder.py').read_bytes()).hexdigest(),
                  source_sha256=hashlib.sha256(b''.join(v.tobytes() for v in reference720)).hexdigest(), rows=[])
    if args.resume:
        previous = json.loads(args.output.read_text(encoding='utf-8'))
        for field in ('frames', 'repeats', 'encoder_sha256', 'source_sha256', 'environment'):
            if previous[field] != result[field]:
                raise RuntimeError(f'Retomada incompatível: {field}')
        result['rows'] = previous['rows']
    # Uma rodada de aquecimento; ordem alternada por repetição para reduzir viés térmico.
    encode(source720[:5], 'medium', False, 4000)
    cases = [(p, v, b, scale) for p in ('veryfast', 'fast', 'medium')
             for v in (False, True) for b in (3500, 4000, 4500) for scale in ('post', 'pre')]
    for repeat in range(args.repeats):
        for preset, vbv, kbps, scale in (cases if repeat % 2 == 0 else list(reversed(cases))):
            if any((r['repeat'], r['preset'], r['vbv'], r['kbps'], r['scale']) ==
                   (repeat, preset, vbv, kbps, scale) for r in result['rows']):
                continue
            frames = source720 if scale == 'post' else before900
            decoded, row = encode(frames, preset, vbv, kbps)
            displayed = [luma(resize(f, 1600, 900)) for f in decoded]
            scores = [metrics(a, b) for a, b in zip(reference900, displayed)]
            row.update(preset=preset, vbv=vbv, kbps=kbps, scale=scale, repeat=repeat,
                       psnr900_db=float(np.mean([s[0] for s in scores])),
                       ssim900=float(np.mean([s[1] for s in scores])))
            row['metric_implementation'] = 'ssim8x8_stripes'
            if scale == 'post':
                native = [metrics(a, luma(b)) for a, b in zip(reference720, decoded)]
                row.update(psnr720_db=float(np.mean([s[0] for s in native])),
                           ssim720=float(np.mean([s[1] for s in native])))
            result['rows'].append(row)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2), encoding='utf-8')
            print(f'{repeat+1}/{args.repeats} {preset} VBV={vbv} {kbps} {scale}: '
                  f'{row["psnr900_db"]:.2f} dB {row["ssim900"]:.4f} {row["mean_ms"]:.2f} ms', flush=True)


if __name__ == '__main__':
    main()
