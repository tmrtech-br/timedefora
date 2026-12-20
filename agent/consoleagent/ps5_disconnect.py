"""Eventos de perda de vídeo PS5 e coleta local opcional, sem envio de imagens."""
from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)
RETENTION_SECONDS = 3600


class DisconnectObserver:
    def __init__(self, enabled, capture, *, root=None):
        self.enabled = enabled is True
        self.capture = capture is True and self.enabled
        self.root = Path(root) if root is not None else Path(tempfile.gettempdir()) / 'locaplay-ps5-capturas'
        self.last = None
        self.down = False
        self.pending_capture = False
        self.directory = None
        self.timer = None
        if self.capture:
            try:
                self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
                self._cleanup_old()
            except OSError:
                self.capture = False
                log.warning('ps5_capture.directory_unavailable')

    def _cleanup_old(self):
        now = time.time()
        for directory in self.root.glob('evento-*'):
            try:
                if not directory.is_symlink() and directory.is_dir() and now - directory.stat().st_mtime > RETENTION_SECONDS:
                    shutil.rmtree(directory)
            except OSError:
                log.warning('ps5_capture.cleanup_failed')

    def _frame(self, get_frame):
        try:
            frame = get_frame()
            return frame.image.copy() if frame and frame.ok and frame.image is not None else None
        except Exception:
            log.warning('ps5_capture.frame_unavailable')
            return None

    def _save(self, image, name):
        if image is None or self.directory is None:
            return
        try:
            image.save(self.directory / name, format='PNG')
        except (OSError, ValueError):
            log.warning('ps5_capture.save_failed')

    def observe(self, streaming, get_frame):
        if not self.enabled:
            return None
        if streaming:
            reconnected = self.down
            if reconnected:
                self.down = False
                self.pending_capture = self.capture
            if self.capture:
                image = self._frame(get_frame)
                if self.pending_capture and image is not None:
                    self._save(image, 'depois.png')
                    self.pending_capture = False
                self.last = image
            return 'reconnected' if reconnected else None
        if self.down:
            return None
        self.down = True
        self.pending_capture = False
        if self.capture:
            try:
                self.directory = Path(tempfile.mkdtemp(prefix='evento-', dir=self.root))
                directory = self.directory
                self.timer = threading.Timer(RETENTION_SECONDS, shutil.rmtree, args=(directory,), kwargs={'ignore_errors': True})
                self.timer.daemon = True
                self.timer.start()
                self._save(self.last, 'antes.png')
                log.info('ps5_capture.saved local=%s', directory)
            except OSError:
                log.warning('ps5_capture.directory_unavailable')
            finally:
                self.last = None
        return 'disconnected'

    def close(self):
        self.last = None
        if self.timer:
            self.timer.cancel()
        if self.directory:
            shutil.rmtree(self.directory, ignore_errors=True)
            self.directory = None
