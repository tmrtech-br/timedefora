"""Diagnóstico seguro no log; quadro/OCR bruto somente em pasta local com retenção."""
from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import queue
import re
import threading
import time
import uuid

from .telemetry import LOG, _label
from .vision import normalize, PS4_HOME_BLOCKED

LOG_ROOT = Path(__file__).resolve().parents[1] / 'logs'
MAX_CAPTURES = 10
MAX_AGE_SECONDS = 7 * 86400
_folder_pattern = re.compile(r'resume-\d{8}-\d{6}-\d{6}-[0-9a-f]{8}')
_queue = queue.Queue(maxsize=2)
_start_lock = threading.Lock()
_worker = None


@dataclass
class ResumeScreen:
    image: object = None
    focus: str = ''
    lines: list[str] = field(default_factory=list)
    token: object = None
    valid: bool = True


def observation(screen):
    text = {normalize(line) for line in screen.lines}
    name = normalize(screen.focus)
    markers = {
        'news': bool(text & {'novidades', 'what s new'}),
        'store': bool(text & {'store', 'playstation store'}),
        'post_prompt': 'o que voce anda fazendo' in text,
        'trends': 'tendencias' in text,
        'people': 'jogadores que voce talvez conheca' in text,
        'start': bool(text & {'iniciar', 'start'}),
        'overview': bool(text & {'visao geral', 'overview'}),
        'focus_anchor': name in {'novidades', 'what s new', 'playstation store'},
        'focus_in_full': bool(name and name in text),
    }
    blocked = next((term for term in PS4_HOME_BLOCKED if any(term in line for line in text)), '')
    return markers, blocked


def log_anchor_failure(screen, attempts, reason, seen=None, blockers=()):
    markers, blocked = observation(screen)
    width, height = screen.image.size if screen.image is not None else (0, 0)
    seen = seen or markers
    fixed_blockers = [_label(term.replace(' ', '_')) for term in PS4_HOME_BLOCKED if term in blockers]
    LOG.info('event=resume.anchor_failed reason=%s attempts=%d lines=%d width=%d height=%d blocked=%s %s seen_blocked=%s %s',
             _label(reason), attempts, len(screen.lines), width, height,
             _label(blocked.replace(' ', '_')), ' '.join(f'{key}={int(value)}' for key, value in markers.items()),
             ','.join(fixed_blockers) or '-', ' '.join(f'seen_{key}={int(bool(seen.get(key)))}' for key in markers))


def _remove_capture(folder, root):
    """Só remove arquivos conhecidos; nunca segue links nem apaga recursivamente."""
    if not _folder_pattern.fullmatch(folder.name) or folder.is_symlink() or folder.resolve().parent != root.resolve():
        return
    for name in ('frame.png', 'ocr.json', 'frame.tmp', 'ocr.tmp'):
        path = folder / name
        if path.is_symlink():
            return
        if path.exists() and path.resolve().parent == folder.resolve():
            path.unlink()
    folder.rmdir()  # arquivo alheio impede remoção, preservando seu conteúdo


def _prune(root):
    folders = sorted((p for p in root.iterdir() if _folder_pattern.fullmatch(p.name)
                      and p.is_dir() and not p.is_symlink()), key=lambda p: p.name, reverse=True)
    for index, folder in enumerate(folders):
        if index >= MAX_CAPTURES or time.time() - folder.stat().st_mtime > MAX_AGE_SECONDS:
            try:
                _remove_capture(folder, root)
            except OSError:
                LOG.info('event=resume.capture result=retention_failed')


def save_failure(screen, attempts, reason, root):
    """Chamado apenas pelo escritor; falha em disco nunca escapa para o job."""
    folder = None
    try:
        root = Path(root)
        if root.is_symlink():
            raise OSError('diagnostic_root_symlink')
        root.mkdir(parents=True, exist_ok=True)
        _prune(root)
        folder = root / ('resume-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '-' + uuid.uuid4().hex[:8])
        folder.mkdir()
        if screen.image is not None:
            screen.image.save(folder / 'frame.tmp', format='PNG')
            (folder / 'frame.tmp').replace(folder / 'frame.png')
        # Dados brutos autorizados pelo usuário: ficam só aqui, nunca no agent.log.
        payload = {'attempts': attempts, 'reason': reason, 'focus': screen.focus, 'lines': screen.lines,
                   'size': list(screen.image.size) if screen.image is not None else None}
        (folder / 'ocr.tmp').write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        (folder / 'ocr.tmp').replace(folder / 'ocr.json')
        _prune(root)
        LOG.info('event=resume.capture result=saved image=%d', int(screen.image is not None))
    except Exception:
        LOG.info('event=resume.capture result=failed')
        if folder is not None:
            try:
                _remove_capture(folder, Path(root))
            except OSError:
                pass


def _write_loop():
    while True:
        args = _queue.get()
        try:
            save_failure(*args)
        except Exception:
            LOG.info('event=resume.capture result=failed')
        finally:
            _queue.task_done()


def enqueue_failure(screen, attempts, reason):
    global _worker
    try:
        with _start_lock:
            if _worker is None or not _worker.is_alive():
                _worker = threading.Thread(target=_write_loop, daemon=True, name='resume-diagnostics')
                _worker.start()
        _queue.put_nowait((screen, attempts, reason, LOG_ROOT))
    except queue.Full:
        LOG.info('event=resume.capture result=queue_full')
    except Exception:
        LOG.info('event=resume.capture result=failed')
