import logging

import pytest

from consoleagent.standard_flow import resume_game
from test_job_isolation import runtime, target
from test_resume_budget import setup_resume
from test_safe_resume_flow import Menu


@pytest.mark.parametrize('missing', ['title_id', 'title'])
def test_missing_metadata_skips_before_ocr_and_releases_player(monkeypatch, caplog, missing):
    rt, link = runtime(monkeypatch)
    monkeypatch.setattr(rt, 'MONITOR_INTERVAL', 100)
    game = {'slug': 'a', 'reservation_id': 'paid', 'title_id': 'CUSA00001',
            'title': 'Far Cry 5', 'reconnect_timeout_seconds': 120}
    del game[missing]
    rt.start_job(target(), 'prepare', game)
    assert rt.start_session('s1')[0]
    calls = []
    monkeypatch.setattr(rt, '_focused_name', lambda: calls.append('ocr') or 'Novidades')
    monkeypatch.setattr(rt, '_screen_text', lambda: calls.append('screen') or ['Novidades', 'Iniciar'])
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    link.stop()
    try:
        job = rt.start_job(target(), 'connect')
        assert job.state == 'ok' and not job.reopening_game
        assert not calls
        assert rt.stream_status()['streaming']
        applied = []
        monkeypatch.setattr(rt.pad, 'apply', lambda command: applied.append(command), raising=False)
        rt.input('s1', {'type': 'button', 'name': 'cross', 'pressed': True})
        assert applied
        assert ('reason=sem_codigo' if missing == 'title_id' else 'reason=sem_nome') in caplog.text
    finally:
        rt.revoke('s1')


@pytest.mark.parametrize('elapsed,focus,reason', [
    (100, 'Novidades', 'tempo_insuficiente'),
    (30, 'Far Cry 5', 'tela_nao_reconhecida'),
])
def test_runtime_skip_logs_budget_or_public_focus(monkeypatch, caplog, elapsed, focus, reason):
    rt, job, _, _ = setup_resume(monkeypatch, elapsed=elapsed)
    monkeypatch.setattr(rt, '_focused_name', lambda image=None: focus)
    monkeypatch.setattr(rt, '_screen_text', lambda image=None: [focus])
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    rt._resume_game(target(), job)
    assert f'reason={reason}' in caplog.text
    if reason == 'tela_nao_reconhecida':
        assert 'focus=far_cry_5' in caplog.text


@pytest.mark.parametrize('kind,reason', [
    ('code', 'sem_codigo'), ('name', 'sem_nome'), ('unavailable', 'presenca_desconhecida'),
    ('unknown_presence', 'presenca_desconhecida'), ('offline', 'perfil_nao_confirmado'),
    ('other_app', 'outro_aplicativo'), ('screen', 'tela_nao_reconhecida'),
    ('stuck', 'foco_parado'), ('budget', 'tempo_insuficiente'),
    ('confirm', 'abertura_nao_confirmada'), ('confirm_unknown', 'presenca_desconhecida'), ('video', 'sem_video'),
    ('not_found', 'jogo_nao_encontrado'),
])
def test_each_false_exit_logs_one_reason(caplog, kind, reason):
    menu = Menu(['Novidades', 'Far Cry 5'])
    code, name, max_tiles = 'CUSA00001', 'Far Cry 5', 5
    frame_ok, budget = lambda: True, lambda minimum: True
    if kind == 'code': code = ''
    if kind == 'name': name = ''
    if kind == 'unavailable': menu.available = False
    if kind == 'unknown_presence': menu.online = None
    if kind == 'offline': menu.online = False
    if kind == 'other_app': menu.title = 'CUSA99999'
    if kind == 'screen': menu.lines = lambda: []
    if kind == 'stuck': menu.names = ['Novidades']
    if kind == 'budget': budget = lambda minimum: False
    if kind == 'confirm':
        original = menu.press
        def press(button, hold):
            original(button, hold)
            menu.title = ''
        menu.press = press
    if kind == 'confirm_unknown':
        original_read = menu.read
        menu.read = lambda: None if 'cross' in menu.pressed else original_read()
    if kind == 'video': frame_ok = lambda: False
    if kind == 'not_found':
        max_tiles = 1
        menu.names = ['Novidades'] + [f'Outro jogo {n}' for n in range(20)]
    caplog.set_level(logging.INFO, logger='consoleagent.lifecycle')
    assert not resume_game(menu, menu, frame_ok, code, target=name,
                           read_name=menu.name, read_screen=menu.lines, sleep=lambda _: None,
                           check=lambda: None, max_tiles=max_tiles, navigation_budget=budget)
    messages = [r.getMessage() for r in caplog.records if 'event=resume.skipped' in r.getMessage()]
    assert len(messages) == 1 and f'reason={reason}' in messages[0]


def test_diagnostics_reach_agent_file_without_unknown_ocr_text(tmp_path):
    from consoleagent.telemetry import configure_file_logging, resume_skipped
    handler = configure_file_logging(tmp_path)
    try:
        resume_skipped('tela_nao_reconhecida', focus='Novidades', expected='Far Cry 5')
        resume_skipped('tela_nao_reconhecida', focus='Perfil Pessoa Teste email@example.test', expected='Far Cry 5')
        handler.flush()
        # O log pode estar em fila (BUG-0101): espera as duas linhas chegarem ao arquivo.
        import time
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            handler.flush()
            text = (tmp_path / 'agent.log').read_text(encoding='utf-8')
            if text.count('reason=tela_nao_reconhecida') >= 2:
                break
            time.sleep(0.05)
        text = (tmp_path / 'agent.log').read_text(encoding='utf-8')
        assert 'reason=tela_nao_reconhecida focus=novidades' in text
        assert 'focus=nao_reconhecido' in text
        assert 'Pessoa' not in text and 'email@' not in text
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()
