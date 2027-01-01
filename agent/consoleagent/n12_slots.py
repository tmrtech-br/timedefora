"""Contador local de reservas de encoder para política N12.

Cada 720p60 ocupa dois slots de 720p30. A contagem é apenas por processo:
ela não detecta uso de NVENC por outros processos.
"""
import threading
import weakref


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
        """Reserva para encoder legado sob o mesmo teto do N12."""
        return self.try_acquire(fps)

    def _release(self, slot):
        with self._lock:
            if slot._released:
                return
            slot._released = True
            self._used -= slot._cost

    @property
    def capacity(self):
        with self._lock:
            return self._capacity

    def set_capacity(self, capacity):
        """Atualiza o teto sem interromper reservas já ativas."""
        if type(capacity) is not int or capacity < 1:
            raise ValueError('capacidade deve ser inteira e positiva')
        with self._lock:
            self._capacity = capacity

    def has_free(self):
        with self._lock:
            return self._used < self._capacity

    def used(self):
        with self._lock:
            return self._used


class NvencSlot:
    def __init__(self, owner, cost):
        self._owner = owner
        self._cost = cost
        self._released = False
        self._claimant = None
        self.shrink_pending = False  # saída já em 30: o ponto extra sai quando o encoder reabrir

    @property
    def cost(self):
        return self._cost

    @property
    def released(self):
        return self._released

    def claim(self, encoder):
        with self._owner._lock:
            current = self._claimant() if self._claimant is not None else None
            if self._released or (current is not None and current is not encoder):
                return False
            self._claimant = weakref.ref(encoder)
            return True

    def shrink_unclaimed(self):
        """Nenhum encoder aberto com esta reserva: o ponto extra de 60 FPS pode voltar já."""
        with self._owner._lock:
            open_encoder = self._claimant is not None and self._claimant() is not None
        if not open_encoder:
            self.resize(30)

    def resize(self, fps):
        """Troca o custo da reserva sem soltá-la; subir só se houver sobra."""
        cost = 2 if fps == 60 else 1
        owner = self._owner
        with owner._lock:
            if self._released or (cost > self._cost and owner._used - self._cost + cost > owner._capacity):
                return False
            owner._used += cost - self._cost
            self._cost = cost
            self.shrink_pending = False
            return True

    def release(self):
        self._owner._release(self)


NVENC_SLOTS = NvencSlots()
