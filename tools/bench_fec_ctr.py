"""Pure offline CPU microbench: synthetic erasures and native AES-CTR."""
import argparse
import json
import math
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent'))
from pyremoteplay import fec
from pyremoteplay.crypt import decrypt_ctr_native


def erasures(k, m, size, losses):
    source = [bytes((i * 17 + j) % 256 for j in range(size)) for i in range(k)]
    matrix = fec._matrix(k, m)
    parity = []
    for row in matrix:
        total = 0
        for col, block in enumerate(source):
            total ^= int.from_bytes(block.translate(fec._MUL[row[col]]), 'little')
        parity.append(total.to_bytes(size, 'little'))
    units = source + parity
    for i in range(losses):
        units[i] = None
    assert fec.decode(units, k, m, size) == source
    return units


def measure(call, seconds, byte_count, packets):
    start, cpu_start, count = time.perf_counter(), time.process_time(), 0
    while time.perf_counter() - start < seconds:
        call()
        count += 1
    wall, cpu = time.perf_counter() - start, time.process_time() - cpu_start
    return dict(iteracoes_n=count, parede_MB_s=count * byte_count / wall / 1e6,
                cpu_MB_s=count * byte_count / cpu / 1e6 if cpu else None,
                parede_us_pacote=wall * 1e6 / count / packets,
                cpu_us_pacote=cpu * 1e6 / count / packets)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=.1, help='duration per case')
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error('seconds deve ser finito e positivo')
    rows = []
    for size in (1024, 1400):
        for k, m in ((8, 2), (32, 4), (64, 8)):
            for losses in (1, m):
                units = erasures(k, m, size, losses)
                rows.append(dict(tipo='fec', k=k, m=m, perdas_n=losses, pacote_bytes=size,
                    denominador='k pacotes fonte por decode',
                    **measure(lambda: fec.decode(units, k, m, size), args.seconds, k * size, k)))
        payload = bytes(size)
        rows.append(dict(tipo='aes_ctr', pacote_bytes=size,
            **measure(lambda: decrypt_ctr_native(bytes(16), bytes(16), 7, payload), args.seconds, size, 1)))
    print(json.dumps(dict(schema_version=1, rows=rows), indent=2))


if __name__ == '__main__':
    main()
