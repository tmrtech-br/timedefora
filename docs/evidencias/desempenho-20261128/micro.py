"""Microteste offline dos trechos por pacote do agente. Uso: python -B micro.py <pasta do agent>"""
import os
import sys
import threading
import time
from collections import deque

sys.path.append(sys.argv[1])
from Cryptodome.Cipher import AES  # noqa: E402
from Cryptodome.Util.strxor import strxor  # noqa: E402

from pyremoteplay import crypt  # noqa: E402
from remoteplay.media.encoded_h264 import EncodedH264Buffer  # noqa: E402


def idle(label, wait, seconds=8):
    """Thread consumidora sem pacote nenhum: quanto custa só esperar."""
    stop, n = threading.Event(), [0]

    def run():
        while not stop.is_set():
            wait()
            n[0] += 1

    t = threading.Thread(target=run)
    c0 = time.process_time()
    t.start()
    time.sleep(seconds)
    stop.set()
    t.join()
    print(f'{label:34} {(time.process_time() - c0) / seconds:5.3f} thread de CPU | {n[0] / seconds:7.0f} despertares/s')


q = deque()


def current():
    try:
        q.popleft()
    except IndexError:
        time.sleep(0.0001)


ev = threading.Event()
idle('espera atual (sleep 100 us)', current)
idle('espera por evento (timeout 100 ms)', lambda: ev.wait(0.1))

# descriptografia por pacote
key, iv = os.urandom(16), os.urandom(16)
data = os.urandom(1400)
positions = [i * 1408 + 5 for i in range(4000)]


def native(pos):
    from Cryptodome.Util import Counter
    pad = pos % 16
    first = (int.from_bytes(iv, 'little') + pos // 16 + 1) % (1 << 128)   # contador do protocolo é little-endian
    c = AES.new(key, AES.MODE_CTR, counter=Counter.new(128, initial_value=first, little_endian=True, allow_wraparound=True))
    return strxor(data, c.encrypt(bytes(pad + len(data)))[pad:])


def counter_matches(pos):
    return crypt.decrypt_encrypt(key, iv, pos, data) == native(pos)


for label, fn in (('descriptografia atual', lambda p: crypt.decrypt_encrypt(key, iv, p, data)),
                  ('AES-CTR nativo (candidato)', native)):
    c0 = time.process_time()
    for p in positions * 3:
        fn(p)
    us = (time.process_time() - c0) / (len(positions) * 3) * 1e6
    pps = 5.2e6 / 8 / 1400
    print(f'{label:34} {us:6.1f} us/pacote | a {pps:.0f} pacotes/s (5,2 Mbps) = {us * pps / 1e6:5.3f} thread')

# o contador nativo só soma em 128 bits; counter_add pode usar outra ordem de bytes: conferir a equivalência
ok = sum(counter_matches(p) for p in positions[:500])
print(f'AES-CTR nativo idêntico ao atual em {ok}/500 posições')

# buffer do repasse (alimentado mesmo com o repasse desligado)
buf = EncodedH264Buffer()
buf.push(b'\x00\x00\x01\x67' + b'a' * 20 + b'\x00\x00\x01\x68' + b'b' * 8 + b'\x00\x00\x01\x65' + b'\x11' * 100)
frame = b'\x00\x00\x00\x01\x41' + bytes(b or 1 for b in os.urandom(21000))
c0 = time.process_time()
for _ in range(2000):
    buf.push(frame)
ms = (time.process_time() - c0) / 2000 * 1000
print(f"{'buffer do repasse (quadro 21 KB)':34} {ms:6.3f} ms/quadro | a 30 fps = {ms * 30 / 1000:5.3f} thread")
