"""Contador local de reservas de encoder para política N12.

Cada 720p60 ocupa dois slots de 720p30. A contagem é apenas por processo:
ela não detecta uso de NVENC por outros processos.
"""
import threading


class NvencSlots:
    def __init__(self, capacity=4):
        if type(capacity) is not int or capacity < 1:
            raise ValueError('capacidade deve ser inteira e positiva')
        self._capacity = capacity
        self._used = 0
        self._lock = threading.Lock()

    def try_acquire(self, fps):
        if fps not in (30, 60):
            raise ValueError('fps deve ser 30 ou 60')
        cost = 2 if fps == 60 else 1
        with self._lock:
            if self._used + cost > self._capacity:
                return None
            self._used += cost
        return NvencSlot(self, cost)

    def track_open(self, fps):
        """Registra o encoder legado sem limitar seu comportamento."""
        if fps not in (30, 60):
            raise ValueError('fps deve ser 30 ou 60')
        cost = 2 if fps == 60 else 1
        with self._lock:
            self._used += cost
        return NvencSlot(self, cost)

    def _release(self, slot):
        with self._lock:
            if slot._released:
                return
            slot._released = True
            self._used -= slot._cost

    def used(self):
        with self._lock:
            return self._used


class NvencSlot:
    def __init__(self, owner, cost):
        self._owner = owner
        self._cost = cost
        self._released = False

    def release(self):
        self._owner._release(self)


NVENC_SLOTS = NvencSlots()
