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
MAX_CAPTURE_EVENTS = 3


def cleanup_old_captures(root=None):
    root = Path(root) if root is not None else Path(tempfile.gettempdir()) / 'locaplay-ps5-capturas'
    try:
        if not root.is_dir() or root.is_symlink():
            return
        entries = list(root.glob('evento-*'))
    except OSError:
        log.warning('ps5_capture.cleanup_failed')
        return
    for directory in entries:
        try:
            if not directory.is_symlink() and directory.is_dir() and time.time() - directory.stat().st_mtime > RETENTION_SECONDS:
                shutil.rmtree(directory)
        except OSError:
            log.warning('ps5_capture.cleanup_failed')


def start_cleanup_worker(root=None):
    """Uma única varredura periódica para pastas de sessões interrompidas."""
    root = Path(root) if root is not None else Path(tempfile.gettempdir()) / 'locaplay-ps5-capturas'
    stop = threading.Event()
    def run():
        while not stop.wait(60):
            cleanup_old_captures(root)
    worker = threading.Thread(target=run, name='ps5-capture-cleanup', daemon=True)
    worker.start()
    return stop


class DisconnectObserver:
    def __init__(self, enabled, capture, *, root=None, memory_frames=False):
        self.enabled = enabled is True
        self.capture = capture is True and self.enabled
        self.root = Path(root) if root is not None else Path(tempfile.gettempdir()) / 'locaplay-ps5-capturas'
        self.last = None
        self.memory_frames = memory_frames is True and self.enabled
        self.event_frame = None
        self.down = False
        self.pending_capture = False
        self.directory = None
        self.directories = []
        self.timer = None
        self.closed = False
        self._lock = threading.RLock()
        if self.capture:
            try:
                self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
                if self.root.is_symlink():
                    raise OSError('diretório de coleta inválido')
                cleanup_old_captures(self.root)
            except OSError:
                self.capture = False
                log.warning('ps5_capture.directory_unavailable')

    def _frame(self, get_frame):
        try:
            frame = get_frame()
            return frame.image if frame and frame.ok and frame.image is not None else None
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
        with self._lock:
            if not self.enabled or self.closed:
                return None
            if streaming:
                reconnected = self.down
                if reconnected:
                    self.down = False
                    self.pending_capture = self.capture and self.directory is not None
                if self.capture or self.memory_frames:
                    image = self._frame(get_frame)
                    if self.pending_capture and image is not None:
                        self._save(image, 'depois.png')
                        self.pending_capture = False
                    self.last = image
                return 'reconnected' if reconnected else None
            if self.down:
                return None
            self.down = True
            self.event_frame = self.last if self.memory_frames else None
            self.pending_capture = False
            self.directory = None
            if self.capture and len(self.directories) < MAX_CAPTURE_EVENTS:
                try:
                    self.directory = Path(tempfile.mkdtemp(prefix='evento-', dir=self.root))
                    self.directories.append(self.directory)
                    if self.timer is None:
                        self.timer = threading.Timer(RETENTION_SECONDS, self.expire)
                        self.timer.daemon = True
                        self.timer.start()
                    self._save(self.last, 'antes.png')
                    log.info('ps5_capture.created')
                except OSError:
                    log.warning('ps5_capture.directory_unavailable')
                finally:
                    self.last = None
            self.last = None
            return 'disconnected'

    def take_event_frame(self):
        with self._lock:
            image, self.event_frame = self.event_frame, None
            return image

    def _remove_captures(self):
        self.last = None
        self.event_frame = None
        self.capture = False
        self.pending_capture = False
        if self.timer:
            self.timer.cancel()
        for directory in self.directories:
            try:
                shutil.rmtree(directory)
            except FileNotFoundError:
                pass
            except OSError:
                log.warning('ps5_capture.cleanup_failed')
        self.directories.clear()
        self.directory = None

    def expire(self):
        with self._lock:
            self._remove_captures()

    def close(self):
        with self._lock:
            self.closed = True
            self._remove_captures()
