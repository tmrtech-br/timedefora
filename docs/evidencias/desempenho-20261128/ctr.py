"""Bancada offline a 5,2 Mbps por fluxo, com pacotes de 1.400 bytes."""
import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from random import Random

from Cryptodome.Cipher import AES
from Cryptodome.Util.strxor import strxor

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'agent'))
from pyremoteplay.crypt import decrypt_ctr_native, decrypt_encrypt

PACKET = bytes(1400)
RATE = 5_200_000 / (8 * len(PACKET))


def run(mode, flows, seconds):
    start = time.perf_counter() + .2

    def worker(index):
        rng = Random(index)
        key, iv = rng.randbytes(16), rng.randbytes(16)
        positions = [rng.randrange(1 << 40) for _ in range(256)]
        cipher = AES.new(key, AES.MODE_ECB)
        base = int.from_bytes(iv, 'little')

        def ecb(key, iv, pos, data):
            offset, skip = divmod(pos, 16)
            first = base + offset + 1
            blocks = (len(data) + skip + 15) // 16
            counters = b''.join(((first + i) % (1 << 128)).to_bytes(16, 'little') for i in range(blocks))
            return strxor(data, cipher.encrypt(counters)[skip:skip + len(data)])

        func = {'reference': decrypt_encrypt, 'native': decrypt_ctr_native, 'ecb': ecb}[mode]
        initial = time.thread_time()
        function_seconds = 0.0
        for seq in range(round(RATE * seconds)):
            delay = start + seq / RATE - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            before = time.perf_counter()
            func(key, iv, positions[seq % len(positions)], PACKET)
            function_seconds += time.perf_counter() - before
        return time.thread_time() - initial, function_seconds

    with ThreadPoolExecutor(max_workers=flows) as pool:
        rows = list(pool.map(worker, range(flows)))
    return {'modo': mode, 'fluxos': flows, 'segundos': seconds,
            'threads_cpu': round(sum(row[0] for row in rows) / seconds, 3),
            'media_us_por_pacote': round(sum(row[1] for row in rows) * 1e6 / (flows * round(RATE * seconds)), 2)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('reference', 'native', 'ecb'))
    parser.add_argument('flows', type=int, choices=(1, 2))
    parser.add_argument('--seconds', type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(run(args.mode, args.flows, args.seconds)))
