"""Reprodução isolada da virada do frame_index (16 bits). Sem rede, sem console.

Uso: python -B repro.py <pasta do agent>
"""
import logging
import sys
from types import SimpleNamespace

sys.path.insert(0, sys.argv[1])
logging.disable(logging.CRITICAL)
from pyremoteplay.av import AVStream  # noqa: E402


class Unit(SimpleNamespace):
    def __getitem__(self, key):          # o vídeo descarta os 2 primeiros bytes de cada unidade
        return self.data[key]


def run(kind, frames, units=2):
    """frames: lista de números de quadro, na ordem de chegada; cada um com `units` unidades sem FEC."""
    done, notices = [], []
    stream = AVStream(kind, b'', done.append, lambda a, b: notices.append((a, b)))
    stream._last_complete = (frames[0] - 1) & 0xffff      # sessão já em andamento
    for n, frame in enumerate(frames):
        for unit in range(units):
            data = b'\0\0' + frame.to_bytes(2, 'big') + bytes([unit])
            stream.handle(Unit(frame_index=frame, unit_index=unit, data=data, frame_length=units,
                               frame_length_src=units, frame_length_fec=0, frame_size_audio=len(data),
                               is_last_src=unit == units - 1, is_last=unit == units - 1, is_fec=False,
                               index=(n * units + unit) & 0xffff))
    return len(done), notices


CASES = [
    ('sem perda, longe da virada', [100, 101, 102, 103], 4, 'nenhum'),
    ('sem perda, na virada', [65533, 65534, 65535, 0, 1, 2], 6, 'nenhum'),
    ('perdeu o 65535', [65533, 65534, 0, 1, 2], 5, 'avisar'),
    ('perdeu o 0', [65534, 65535, 1, 2, 3], 5, 'avisar'),
    ('perdeu 65534..1', [65532, 65533, 2, 3, 4], 5, 'avisar'),
    ('perda longe da virada', [100, 101, 104, 105], 4, 'avisar'),
]
for kind in (AVStream.TYPE_AUDIO, AVStream.TYPE_VIDEO):
    for name, frames, expected, rule in CASES:
        got, notices = run(kind, frames)
        out_of_range = [x for pair in notices for x in pair if not 0 <= x <= 0xffff]
        ok = got == expected and not out_of_range and (not notices if rule == 'nenhum' else len(notices) == 1)
        print(f"{'OK   ' if ok else 'FALHA'} {kind:5} {name:28} entregues {got}/{expected} | avisos {notices}")
