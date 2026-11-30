import json
import logging
import os
import threading
import time

from PIL import Image

from consoleagent import resume_diagnostics as diagnostics


def screen():
    return diagnostics.ResumeScreen(Image.new('RGB', (1280, 720), 'blue'), 'Novidades',
                                    ['Novidades', 'Perfil Pessoa Teste', 'O aplicativo será fechado'])


def test_raw_frame_and_ocr_are_local_and_console_log_is_safe(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    snapshot = screen()
    diagnostics.log_anchor_failure(snapshot, 8, 'tela_nao_reconhecida')
    diagnostics.save_failure(snapshot, 8, 'tela_nao_reconhecida', tmp_path)
    folder, = tmp_path.glob('resume-*')
    with Image.open(folder / 'frame.png') as image:
        assert image.size == (1280, 720)
    data = json.loads((folder / 'ocr.json').read_text(encoding='utf-8'))
    assert data['lines'] == snapshot.lines and data['focus'] == snapshot.focus
    assert data['attempts'] == 8 and data['size'] == [1280, 720]
    assert 'Pessoa Teste' not in caplog.text
    assert 'attempts=8' in caplog.text and 'blocked=sera_fechado' in caplog.text


def test_capture_failure_does_not_escape_or_log_private_exception(tmp_path, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise OSError('caminho com dado pessoal')
    monkeypatch.setattr(Image.Image, 'save', fail)
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    diagnostics.save_failure(screen(), 8, 'tela_nao_reconhecida', tmp_path)
    assert 'result=failed' in caplog.text and 'dado pessoal' not in caplog.text
    assert not list(tmp_path.glob('resume-*'))


def test_count_and_age_retention_preserve_flow_and_other_files(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, 'MAX_CAPTURES', 2)
    flow = tmp_path / 'flow-20260101-010101'
    flow.mkdir()
    (flow / 'keep.png').write_bytes(b'preservar')
    for _ in range(4):
        diagnostics.save_failure(screen(), 8, 'tela_nao_reconhecida', tmp_path)
    folders = sorted(tmp_path.glob('resume-*'))
    assert len(folders) == 2
    old = folders[0]
    age = time.time() - diagnostics.MAX_AGE_SECONDS - 1
    os.utime(old, (age, age))
    diagnostics.save_failure(screen(), 8, 'tela_nao_reconhecida', tmp_path)
    assert not old.exists() and len(list(tmp_path.glob('resume-*'))) == 2
    assert (flow / 'keep.png').read_bytes() == b'preservar'
    outside = tmp_path.parent / 'resume-20260101-010101-000000-12345678'
    outside.mkdir(exist_ok=True)
    (outside / 'ocr.json').write_text('preservar')
    diagnostics._remove_capture(outside, tmp_path)
    assert (outside / 'ocr.json').read_text() == 'preservar'


def test_writer_queue_is_bounded_and_does_not_block_job(monkeypatch, caplog):
    entered, release = threading.Event(), threading.Event()
    def slow(*args):
        entered.set()
        assert release.wait(2)
    monkeypatch.setattr(diagnostics, 'save_failure', slow)
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    try:
        diagnostics.enqueue_failure(screen(), 1, 'tela_nao_reconhecida')
        assert entered.wait(1)
        for _ in range(3):
            diagnostics.enqueue_failure(screen(), 1, 'tela_nao_reconhecida')
        assert diagnostics._queue.qsize() == 2
        assert 'result=queue_full' in caplog.text
    finally:
        release.set()
        diagnostics._queue.join()


def test_writer_failure_isolated_and_next_capture_still_saves(monkeypatch, tmp_path, caplog):
    original = diagnostics.save_failure
    def fail(*args):
        raise RuntimeError('erro privado')
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    monkeypatch.setattr(diagnostics, 'save_failure', fail)
    diagnostics.enqueue_failure(screen(), 1, 'tela_nao_reconhecida')
    diagnostics._queue.join()
    assert 'result=failed' in caplog.text and 'erro privado' not in caplog.text
    monkeypatch.setattr(diagnostics, 'save_failure', original)
    diagnostics.enqueue_failure(screen(), 2, 'tela_nao_reconhecida')
    diagnostics._queue.join()
    assert len(list(diagnostics.LOG_ROOT.glob('resume-*'))) == 1
