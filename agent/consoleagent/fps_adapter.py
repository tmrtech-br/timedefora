"""MEL-0135: escolhe 30 ou 60 FPS por jogador durante a partida.

Controlador puro (sem E/S): recebe REMB e relatórios de perda do navegador e
devolve a taxa desejada. Começa em 30; só sobe depois de banda confirmada por
um período; desce rápido; histerese e recuo contra oscilação.
"""
from __future__ import annotations

import time
from collections import deque

LOW_FPS, HIGH_FPS = 30, 60


class FpsController:
    def __init__(self, now=time.monotonic, *, down_bps=5_000_000, up_bps=7_500_000,
                 down_seconds=2.0, up_seconds=25.0, max_up_seconds=300.0,
                 loss_fraction=8, dwell_seconds=10.0, remb_stale_seconds=10.0,
                 healthy=None, relaxed_down_bps=3_500_000, relaxed_down_seconds=8.0):
        self._now = now
        # #363 stable_fps: so com evidencia de rota saudavel (healthy() verdadeiro) valem os limiares
        # relaxados; sem ela (ou se healthy falhar) valem sempre os limiares originais.
        self._healthy = healthy
        self.relaxed_down_bps, self.relaxed_down_seconds = relaxed_down_bps, relaxed_down_seconds
        self._relaxed_low_since = None
        self.down_bps, self.up_bps = down_bps, up_bps
        self.down_seconds, self.base_up_seconds = down_seconds, up_seconds
        self.up_seconds, self.max_up_seconds = up_seconds, max_up_seconds
        self.loss_fraction = loss_fraction            # fração /256 (8 ≈ 3%)
        self.dwell_seconds = dwell_seconds
        self.remb_stale_seconds = remb_stale_seconds
        self.fps = LOW_FPS
        self.switches = 0
        self.reason = 'inicio'
        t = now()
        self._changed = t
        self._last_up = None
        self._remb = deque()                          # (t, bps)
        self._losses = deque(maxlen=3)                # (t, lossy: bool)
        self._good_since = None                       # início da janela boa contínua
        self._low_since = None

    def on_remb(self, bps) -> int | None:
        t = self._now()
        self._remb.append((t, bps))
        while self._remb and t - self._remb[0][0] > max(self.up_seconds, self.max_up_seconds) + 1:
            self._remb.popleft()
        if self._healthy_now() and bps < self.relaxed_down_bps:
            if self._relaxed_low_since is None:
                self._relaxed_low_since = t
        else:
            self._relaxed_low_since = None
        if bps < self.down_bps:
            if self._low_since is None:
                self._low_since = t
        else:
            self._low_since = None
        if bps < self.up_bps:
            self._good_since = None
        elif self._good_since is None and not self._recent_loss(t):
            self._good_since = t
        return self.evaluate()

    def _healthy_now(self):
        try:
            return bool(self._healthy and self._healthy())
        except Exception:  # noqa: BLE001 - heuristica opcional nunca bloqueia a queda
            return False

    def on_loss(self, fraction_lost) -> int | None:
        t = self._now()
        lossy = fraction_lost >= self.loss_fraction
        self._losses.append((t, lossy))
        if lossy:
            self._good_since = None
        return self.evaluate()

    def _recent_loss(self, t):
        return any(lossy and t - when < self.up_seconds for when, lossy in self._losses)

    def evaluate(self) -> int | None:
        """Devolve a nova taxa se mudou; None caso contrário."""
        t = self._now()
        if self.fps == HIGH_FPS:
            lossy = sum(1 for _, bad in self._losses if bad)
            if self._healthy_now():
                if (self._relaxed_low_since is not None and self._low_since is not None
                        and t - self._relaxed_low_since >= self.relaxed_down_seconds):
                    return self._set(LOW_FPS, 'banda_baixa', t)
            elif self._low_since is not None and t - self._low_since >= self.down_seconds:
                return self._set(LOW_FPS, 'banda_baixa', t)
            if lossy >= 2:
                return self._set(LOW_FPS, 'perda', t)
            return None
        if t - self._changed < self.dwell_seconds:
            return None
        if not self._remb or t - self._remb[-1][0] > self.remb_stale_seconds:
            return None                               # sem REMB recente: fica em 30
        if self._good_since is not None and t - self._good_since >= self.up_seconds:
            return self._set(HIGH_FPS, 'banda_boa', t)
        return None

    def _set(self, fps, reason, t):
        if fps == LOW_FPS and self._last_up is not None and t - self._last_up < 60:
            self.up_seconds = min(self.max_up_seconds, self.up_seconds * 2)   # oscilou: recua mais
        if fps == HIGH_FPS:
            self._last_up = t
        self.fps, self.reason, self._changed = fps, reason, t
        self.switches += 1
        self._good_since = None
        self._low_since = None
        self._losses.clear()
        return fps

    def deny_up(self) -> None:
        """Sem ponto NVENC livre: segue em 30 e só tenta de novo após o período normal."""
        self.fps, self.reason = LOW_FPS, 'sem_vaga'
        self.switches -= 1
        self._last_up = None

    def snapshot(self) -> dict:
        return {'fps_alvo': self.fps, 'fps_trocas': self.switches, 'fps_motivo': self.reason}
