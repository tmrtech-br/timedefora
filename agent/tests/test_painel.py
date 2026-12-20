"""MEL-0030: painel local do Time de Fora (registro, estado dos serviços, segurança do servidor e ações)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime

import pytest

from painel import logs, server, services


@pytest.fixture(autouse=True)
def _sem_memoria_de_sessao():
    services._vistos.clear()
    services._players_cache.clear()
    yield
    services._vistos.clear()
    services._players_cache.clear()


# --- registro -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize('line,level', [
    ('07:16:00 [INFO] tudo certo', 'info'),
    ('07:16:00 [AVISO] console bloqueado', 'aviso'),
    ('07:16:00 [WARNING] algo', 'aviso'),
    ('07:16:00 [ERRO] falha', 'erro'),
    ('07:16:00 [ERROR] falha', 'erro'),
    ('Traceback (most recent call last):', 'erro'),
    ('WARNING:  Invalid HTTP request', 'aviso'),
    ('2026-12-06T07:01:00Z ERR Failed to dial', 'erro'),
    ('07:16:00 [DEBUG] detalhe', 'detalhe'),
])
def test_level_of(line, level):
    assert logs.level_of(line) == level


@pytest.mark.parametrize('text', [
    'cloudflared tunnel run --token eyJhIjoiZGVzY29uaGVjaWRvIiwidCI6IjEyMzQ1Njc4OTAifQ==',
    'Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345',
    'senha=minhaSenhaSecreta123',
    'api_key: "sk-12345-abcdef"',
    'jwt eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijk',
])
def test_redact_hides_secrets(text):
    out = logs.redact(text)
    assert '***' in out
    for secret in ('eyJhIjoi', 'abcdefghijklmnopqrstuvwxyz012345', 'minhaSenhaSecreta123', 'sk-12345', 'eyJzdWIi'):
        assert secret not in out


def test_redact_keeps_normal_lines():
    line = '07:16:00 [INFO] event=job.finished session=- result=cancelled'
    assert logs.redact(line) == line


def test_read_since_returns_only_new_text_and_restarts_on_shrink(tmp_path):
    f = tmp_path / 'a.log'
    f.write_bytes(b'um\ndois\n')
    text, size = logs.read_since(f, 0)
    assert text == 'um\ndois\n' and size == f.stat().st_size
    f.write_bytes(b'um\ndois\ntres\n')
    new, size2 = logs.read_since(f, size)
    assert new == 'tres\n' and size2 == f.stat().st_size
    assert logs.read_since(f, size2) == ('', size2)
    f.write_bytes(b'x\n')  # arquivo trocado/encolhido
    again, _ = logs.read_since(f, size2)
    assert again == 'x\n'


def test_read_tail_is_bounded(tmp_path):
    f = tmp_path / 'big.log'
    f.write_bytes(''.join(f'linha {i}\n' for i in range(50000)).encode())
    text, size = logs.read_tail(f, 4096)
    assert len(text.encode()) <= 4096 and text.endswith('linha 49999\n') and size == f.stat().st_size


def test_to_entries_limits_and_redacts():
    text = '\n'.join(['a'] * 700 + ['token=segredo123456'])
    entries = logs.to_entries(text, limit=600)
    assert len(entries) == 600 and 'segredo123456' not in entries[-1]['t']


def test_last_video_metrics_age_and_fields(tmp_path):
    f = tmp_path / 'agent-1.log'
    now = datetime(2026, 12, 6, 7, 10, 30)
    f.write_text(
        '07:10:00 [INFO] video_metrics {"fps_enviado": 29.9, "encoder": "libx264", "resolucao": [1280, 720], "outro": 1}\n'
        '07:10:20 [INFO] video_metrics {"fps_enviado": 30.1, "encoder": "libx264", "resolucao": [1280, 720], "outro": 2}\n'
        '07:10:25 [INFO] linha qualquer\n', encoding='utf-8')
    m = logs.last_video_metrics(f, now)
    assert m['age_s'] == 10 and m['dados']['fps_enviado'] == 30.1 and m['dados']['outro'] == 2
    assert logs.last_video_metrics(tmp_path / 'nao-existe.log', now) is None
    assert logs.last_video_metrics(None) is None


# --- estado dos serviços ---------------------------------------------------------------------------------------
def test_snapshot_reports_stopped_api_as_error(monkeypatch):
    monkeypatch.setattr(services, 'used_services', lambda: services.SERVICES)
    monkeypatch.setattr(services, 'find_processes', lambda s: [])
    monkeypatch.setattr(services, 'api_watchers', lambda: [])
    monkeypatch.setattr(services, '_http_ok', lambda _: (False, 'offline'))
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': False, 'medicao': None, 'ultima_medicao_s': None})
    snap = services.snapshot()
    by = {s['id']: s for s in snap['servicos']}
    assert snap['resumo']['nivel'] == 'erro' and 'API' in snap['resumo']['texto']
    assert all(s['estado'] == 'parado' and s['pids'] == [] for s in by.values())


def test_snapshot_ok_when_all_respond(monkeypatch):
    monkeypatch.setattr(services, 'used_services', lambda: services.SERVICES)
    class P:  # processo mínimo
        pid = 0
    monkeypatch.setattr(services, 'find_processes', lambda s: [])
    monkeypatch.setattr(services, 'service_state', lambda s: {'id': s, 'nome': s, 'uso': '', 'estado': 'rodando', 'detalhe': '', 'pids': [1], 'cpu_pct': 0, 'ram_mb': 1, 'uptime_s': 5})
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': False, 'medicao': None, 'ultima_medicao_s': None})
    snap = services.snapshot()
    assert snap['resumo'] == {'nivel': 'ok', 'texto': 'Tudo funcionando.'}


def test_unresponsive_service_is_warning_not_success(monkeypatch):
    monkeypatch.setattr(services, 'used_services', lambda: services.SERVICES)
    states = {'agente': 'sem_resposta', 'api': 'rodando', 'tunel': 'rodando'}
    monkeypatch.setattr(services, 'service_state', lambda s: {'id': s, 'nome': services.NAMES[s], 'uso': '', 'estado': states[s], 'detalhe': '', 'pids': [1], 'cpu_pct': 0, 'ram_mb': 1, 'uptime_s': 5})
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': False, 'medicao': None, 'ultima_medicao_s': None})
    snap = services.snapshot()
    assert snap['resumo']['nivel'] == 'aviso' and 'sem resposta' in snap['resumo']['texto']


# --- ações -----------------------------------------------------------------------------------------------------
def test_action_rejects_unknown_service_or_action():
    assert not services.run_action('banco', 'parar')['ok']
    assert not services.run_action('api', 'apagar')['ok']


@pytest.mark.parametrize('service', ['agente', 'api'])
@pytest.mark.parametrize('action', ['parar', 'reiniciar'])
def test_stop_or_restart_blocked_during_session_unless_forced(monkeypatch, service, action):
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': True, 'medicao': None, 'ultima_medicao_s': 1})
    called = []
    monkeypatch.setattr(services, '_run_script', lambda *a, **k: called.append(a) or type('R', (), {'returncode': 0, 'stdout': 'ok\n', 'stderr': ''})())
    blocked = services.run_action(service, action)
    assert not blocked['ok'] and blocked['sessao_ativa'] and not called
    forced = services.run_action(service, action, force=True)
    assert forced['ok'] and called


def test_start_is_allowed_during_session(monkeypatch):
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': True, 'medicao': None, 'ultima_medicao_s': 1})
    monkeypatch.setattr(services, '_run_script', lambda *a, **k: type('R', (), {'returncode': 0, 'stdout': 'Iniciado.\n', 'stderr': ''})())
    assert services.run_action('agente', 'iniciar')['ok']


def test_action_failure_returns_script_message_redacted(monkeypatch):
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': False, 'medicao': None, 'ultima_medicao_s': None})
    monkeypatch.setattr(services, '_run_script', lambda *a, **k: type('R', (), {'returncode': 1, 'stdout': '', 'stderr': 'falhou token=abc123456789\n'})())
    r = services.run_action('tunel', 'iniciar')
    assert not r['ok'] and 'abc123456789' not in r['mensagem']


def test_only_one_action_at_a_time(monkeypatch):
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': False, 'medicao': None, 'ultima_medicao_s': None})
    assert services._action_lock.acquire(blocking=False)
    try:
        r = services.run_action('agente', 'iniciar')
        assert not r['ok'] and 'andamento' in r['mensagem']
    finally:
        services._action_lock.release()


# --- servidor local: só quem tem o cookie, só Host/Origin do próprio painel ------------------------------------
@pytest.fixture()
def painel(monkeypatch, tmp_path):
    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services, 'LOGS_DIR', tmp_path / 'logs')
    monkeypatch.setattr(services, 'snapshot', lambda: {'em': '00:00:00', 'resumo': {'nivel': 'ok', 'texto': 'ok'}, 'servicos': []})
    srv = server.PainelServer(0, token='tok-de-teste')
    thread = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _get(srv, path, headers=None, data=None):
    req = urllib.request.Request(f'http://127.0.0.1:{srv.port}{path}', headers=headers or {}, data=data)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def test_api_requires_cookie(painel):
    assert _get(painel, '/api/estado')[0] == 403
    assert _get(painel, '/api/estado', {'Cookie': 'painel=errado'})[0] == 403
    status, body, _ = _get(painel, '/api/estado', {'Cookie': 'painel=tok-de-teste'})
    assert status == 200 and json.loads(body)['resumo']['nivel'] == 'ok'


def test_token_in_url_sets_httponly_samesite_cookie(painel):
    assert _get(painel, '/')[0] == 401
    status, _, headers = _get(painel, '/?t=tok-de-teste')
    assert status == 302 and 'HttpOnly' in headers['Set-Cookie'] and 'SameSite=Strict' in headers['Set-Cookie']
    assert _get(painel, '/?t=errado')[0] == 401
    status, body, _ = _get(painel, '/', {'Cookie': 'painel=tok-de-teste'})
    assert status == 200 and b'Painel' in body


def test_foreign_host_and_origin_are_refused(painel):
    ok = {'Cookie': 'painel=tok-de-teste'}
    assert _get(painel, '/api/estado', {**ok, 'Host': 'evil.example'})[0] == 403
    body = b'{"servico":"agente","acao":"iniciar"}'
    assert _get(painel, '/api/acao', {**ok, 'Origin': 'http://evil.example'}, body)[0] == 403
    assert _get(painel, '/api/acao', {}, body)[0] == 403


def test_log_endpoint_validates_service_and_reports_missing_file(painel):
    ok = {'Cookie': 'painel=tok-de-teste'}
    assert _get(painel, '/api/log?servico=banco', ok)[0] == 400
    status, body, _ = _get(painel, '/api/log?servico=agente', ok)
    data = json.loads(body)
    assert status == 200 and data['arquivo'] is None and data['linhas'] == []


def test_log_endpoint_masks_secrets(painel, tmp_path):
    (tmp_path / 'logs').mkdir()
    (tmp_path / 'logs' / 'agent-20261206-000000.log').write_text('00:00:01 [INFO] token=segredo-muito-secreto-123\n', encoding='utf-8')
    status, body, _ = _get(painel, '/api/log?servico=agente', {'Cookie': 'painel=tok-de-teste'})
    assert status == 200 and b'segredo-muito-secreto-123' not in body


def test_oversized_post_refused(painel):
    status, _, _ = _get(painel, '/api/acao', {'Cookie': 'painel=tok-de-teste', 'Content-Length': '999999'}, b'x')
    assert status in (400, 413, 403)


def test_rejected_post_drains_small_body_without_executing_action(painel, monkeypatch):
    called = []
    monkeypatch.setattr(services, 'run_action', lambda *args: called.append(args))
    body = b'{"servico":"api","acao":"iniciar"}'
    status, _, _ = _get(painel, '/api/acao', {'Cookie': 'painel=tok-de-teste',
                          'Origin': 'http://evil.example'}, body)
    assert status == 403 and not called
    status, _, _ = _get(painel, '/api/acao', {'Cookie': 'painel=tok-de-teste'}, b'x' * 5000)
    assert status == 413 and not called


# --- consoles e recursos ---------------------------------------------------------------------------------------

def test_session_state_per_console_and_linked(tmp_path, monkeypatch):
    log = tmp_path / 'agent-1.log'
    cfg = tmp_path / 'config.json'
    cfg.write_text('{"consoles": {"PS5-481": {"regist_key": "segredo"}, "d6a54485-d923-4e32-a83e-b663b6d47983": {}}}', encoding='utf-8')
    now = datetime.now()
    stamp = now.strftime('%H:%M:%S')
    log.write_text(
        f'{stamp} [INFO] video_metrics {{"console_id": "d6a54485-d923-4e32-a83e-b663b6d47983", "fps_enviado": 30, "stream_id": "s"}}\n'
        f'{stamp} [INFO] video_metrics {{"console_id": "outro-console", "fps_enviado": 28}}\n', encoding='utf-8')
    monkeypatch.setattr(services, 'CONFIG', cfg)
    monkeypatch.setattr(services, 'agent_log', lambda: log)
    s = services.session_state()
    assert s['ativa'] and s['em_sessao'] == 2 and s['total_vinculados'] == 2
    nomes = {x['nome']: x for x in s['sessoes']}
    assert nomes['d6a54485']['cadastrado'] and not nomes['outro-console']['cadastrado']
    assert [v['nome'] for v in s['vinculados']] == ['PS5-481', 'd6a54485']
    assert 'segredo' not in str(s)


def test_session_state_ignores_old_and_missing_config(tmp_path, monkeypatch):
    log = tmp_path / 'agent-1.log'
    log.write_text('00:00:01 [INFO] video_metrics {"console_id": "a", "fps_enviado": 30}\n', encoding='utf-8')
    monkeypatch.setattr(services, 'CONFIG', tmp_path / 'nao-existe.json')
    monkeypatch.setattr(services, 'agent_log', lambda: log)
    monkeypatch.setattr(logs, 'datetime', type('D', (), {'now': staticmethod(lambda: datetime(2026, 12, 6, 12, 0, 0))}))
    s = services.session_state()
    assert not s['ativa'] and s['em_sessao'] == 0 and s['total_vinculados'] == 0


def test_recursos_protected_names():
    from painel import recursos
    for nome in ('svchost.exe', 'python.exe', 'pythonw.exe', 'cloudflared.exe', 'chiaki.exe', 'explorer.exe', 'powershell.exe', 'claude.exe'):
        assert recursos._protegido(nome), nome
    assert not recursos._protegido('opera.exe') and not recursos._protegido('Spotify.exe')


def test_recursos_encerrar_refuses_wrong_or_protected(monkeypatch):
    import os
    import psutil
    from painel import recursos
    monkeypatch.setattr(recursos, '_pids_do_painel', lambda: {os.getpid()})
    me = psutil.Process()
    res = recursos.encerrar([{'pid': os.getpid(), 'criado': me.create_time()}, {'pid': 4, 'criado': 0}, {'pid': 'x'}, {'criado': 1}])
    assert res['fechados'] == 0 and res['recusados'] == 4
    assert psutil.pid_exists(os.getpid())


def test_recursos_encerrar_closes_matching_process(monkeypatch):
    import subprocess
    import sys
    import psutil
    from painel import recursos
    proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        p = psutil.Process(proc.pid)
        monkeypatch.setattr(recursos, '_protegido', lambda nome: False)
        monkeypatch.setattr(recursos, '_pids_do_painel', lambda: set())
        wrong = recursos.encerrar([{'pid': proc.pid, 'criado': p.create_time() + 50}])
        assert wrong['fechados'] == 0 and proc.poll() is None
        ok = recursos.encerrar([{'pid': proc.pid, 'criado': p.create_time()}])
        assert ok['fechados'] == 1
    finally:
        proc.kill()


def test_recursos_listar_hides_own_and_services(monkeypatch):
    import os
    from painel import recursos
    r = recursos.listar(espera=0.05)
    assert 'itens' in r and r['total_gb'] > 0
    assert all(os.getpid() not in [x['pid'] for x in g['processos']] for g in r['itens'])


def test_server_recursos_and_encerrar_routes(painel, monkeypatch):
    from painel import recursos
    ok = {'Cookie': 'painel=tok-de-teste'}
    monkeypatch.setattr(recursos, 'listar', lambda: {'itens': [], 'livre_gb': 1, 'total_gb': 8, 'liberavel_mb': 0, 'liberavel_cpu_pct': 0})
    assert _get(painel, '/api/recursos')[0] == 403
    status, body, _ = _get(painel, '/api/recursos', ok)
    assert status == 200 and json.loads(body)['total_gb'] == 8
    chamadas = []
    monkeypatch.setattr(recursos, 'encerrar', lambda itens: chamadas.append(itens) or {'ok': True, 'fechados': 0, 'recusados': 0, 'mensagem': 'x'})
    assert _get(painel, '/api/encerrar', {}, b'{"processos":[{"pid":1,"criado":1}]}')[0] == 403
    assert _get(painel, '/api/encerrar', {**ok, 'Origin': 'http://evil.example'}, b'{"processos":[]}')[0] == 403
    assert _get(painel, '/api/encerrar', ok, b'{"processos":[]}')[0] == 400
    assert _get(painel, '/api/encerrar', ok, b'{"processos":[{"pid":7,"criado":1.5},"lixo"]}')[0] == 200
    assert chamadas == [[{'pid': 7, 'criado': 1.5}]]


def test_agent_video_metrics_line_carries_console_id(monkeypatch, caplog):
    import asyncio
    import logging
    from types import SimpleNamespace
    from consoleagent import media_telemetry as mt

    async def run():
        calls = {'n': 0}
        clock = {'now': 100.0}

        async def sleep(interval):
            calls['n'] += 1
            clock['now'] += interval if interval else 1.0
            if calls['n'] > 1:
                raise asyncio.CancelledError

        monkeypatch.setattr(mt.asyncio, 'sleep', sleep)
        monkeypatch.setattr(mt.time, 'monotonic', lambda: clock['now'])
        monkeypatch.setattr(mt, 'ice_route', lambda _t: 'direto')
        metrics = SimpleNamespace(snapshot=lambda seconds: {'fps_enviado': 30.0})
        link = SimpleNamespace(receiver=SimpleNamespace(video_access_units=0, video_decoder=None))
        sender = SimpleNamespace(transport=SimpleNamespace(transport=None))
        with caplog.at_level(logging.INFO, logger=mt.log.name):
            try:
                await mt.report_video(metrics, sender, link, 'desktop', 'console-xyz', 'PS5-481')
            except asyncio.CancelledError:
                pass

    asyncio.run(run())
    lines = [r.getMessage() for r in caplog.records if 'video_metrics' in r.getMessage()]
    assert lines and '"console_id":"console-xyz"' in lines[0] and '"console_nome":"PS5-481"' in lines[0]


def test_session_state_uses_console_name_from_metrics(tmp_path, monkeypatch):
    log = tmp_path / 'agent-1.log'
    cfg = tmp_path / 'config.json'
    cfg.write_text('{"consoles": {"PS5-481": {}}}', encoding='utf-8')
    stamp = datetime.now().strftime('%H:%M:%S')
    row = {'console_id': 'd6a54485-d923-4e32-a83e-b663b6d47983', 'console_nome': 'PS5-481', 'fps_enviado': 30}
    log.write_text(f'{stamp} [INFO] video_metrics ' + json.dumps(row) + chr(10), encoding='utf-8')
    monkeypatch.setattr(services, 'CONFIG', cfg)
    monkeypatch.setattr(services, 'agent_log', lambda: log)
    s = services.session_state()
    assert s['sessoes'][0]['nome'] == 'PS5-481' and s['sessoes'][0]['cadastrado']
    assert 'console_nome' not in s['sessoes'][0]['dados']


def test_session_state_menu_lists_linked_and_unlinked(tmp_path, monkeypatch):
    log = tmp_path / 'agent-1.log'
    cfg = tmp_path / 'config.json'
    cfg.write_text('{"consoles": {"PS5-481": {}, "TESTE": {}}}', encoding='utf-8')
    stamp = datetime.now().strftime('%H:%M:%S')
    rows = [{'console_id': 'a', 'console_nome': 'PS5-481', 'fps_enviado': 20}, {'console_id': 'zz-outro', 'fps_enviado': 30}]
    log.write_text(''.join(f'{stamp} [INFO] video_metrics ' + json.dumps(r) + chr(10) for r in rows), encoding='utf-8')
    monkeypatch.setattr(services, 'CONFIG', cfg)
    monkeypatch.setattr(services, 'agent_log', lambda: log)
    menu = {m['nome']: m for m in services.session_state()['consoles']}
    assert set(menu) == {'PS5-481', 'TESTE', 'zz-outro'}
    assert menu['PS5-481']['estado'] == 'sessao' and menu['PS5-481']['alerta'] and menu['PS5-481']['cadastrado']
    assert menu['TESTE']['estado'] == 'livre' and menu['TESTE']['dados'] is None
    assert menu['zz-outro']['estado'] == 'sessao' and not menu['zz-outro']['cadastrado'] and not menu['zz-outro']['alerta']


def test_observe_detects_drop_return_restart_and_flapping(monkeypatch):
    monkeypatch.setattr(services, '_history', {})
    assert services.observe('x', 100.0, now=1000)['ultimo'] is None
    assert services.observe('x', 100.0, now=1010)['ultimo'] is None
    r = services.observe('x', None, now=1020)
    assert r['ultimo'] == {'tipo': 'queda', 'ha_s': 0}
    assert services.observe('x', 1030.0, now=1040)['ultimo']['tipo'] == 'volta'
    r = services.observe('x', 1100.0, now=1200)
    assert r['ultimo'] == {'tipo': 'reinicio', 'ha_s': 0} and r['recentes'] == 2 and not r['instavel']
    r = services.observe('x', 1300.0, now=1300)
    assert r['recentes'] == 3 and r['instavel']
    r = services.observe('x', 1300.0, now=1300 + services.FLAP_WINDOW_S + 5)
    assert r['recentes'] == 0 and not r['instavel'] and r['ultimo']['tipo'] == 'reinicio'


def test_observe_first_sight_of_stopped_service_is_not_an_event(monkeypatch):
    monkeypatch.setattr(services, '_history', {})
    assert services.observe('y', None, now=5)['ultimo'] is None
    assert services.observe('y', None, now=9)['ultimo'] is None


# --- MEL-0115: abertura maximizada, ícone da marca e alinhamento do Registro -----------------------------------
def test_open_window_starts_maximized(monkeypatch):
    from pathlib import Path
    launched = []
    monkeypatch.setattr(Path, 'is_file', lambda self: self.name in ('msedge.exe', 'chrome.exe'))
    monkeypatch.setattr(server.subprocess, 'Popen', lambda cmd, **kw: launched.append(cmd))
    server.open_window('http://127.0.0.1:8770/?t=teste')
    assert len(launched) == 1
    assert '--app=http://127.0.0.1:8770/?t=teste' in launched[0]
    assert '--start-maximized' in launched[0]
    assert not any(a.startswith('--window-size') for a in launched[0])


def test_server_serves_logo_and_favicon(painel, tmp_path, monkeypatch):
    ok = {'Cookie': 'painel=tok-de-teste'}
    status, body, headers = _get(painel, '/logo.svg', ok)
    assert status == 200 and 'image/svg+xml' in headers['Content-Type'] and b'#d75bff' in body
    # Sem painel.ico gerado ainda, /favicon.ico devolve o SVG de fallback; com painel.ico, devolve ICO.
    assets = tmp_path / 'assets'
    assets.mkdir()
    (assets / 'logo.svg').write_bytes(body)
    monkeypatch.setattr(server, 'ASSETS', assets)
    assert _get(painel, '/favicon.ico', ok)[0] == 200
    (assets / 'painel.ico').write_bytes(b'\x00\x00\x01\x00\x01\x00')
    st_ico, b_ico, h_ico = _get(painel, '/favicon.ico', ok)
    assert st_ico == 200 and h_ico['Content-Type'] == 'image/x-icon' and b_ico.startswith(b'\x00\x00\x01\x00')


def test_index_html_has_brand_icon_and_maximized_logs_layout():
    from pathlib import Path
    html = (Path(server.__file__).parent / 'static' / 'index.html').read_text(encoding='utf-8')
    assert 'href="/favicon.ico"' in html and 'href="/logo.svg"' in html
    # altura fixa na janela: o registro rola dentro do card em vez de esticar a página
    assert 'height: 100vh; min-height: 620px' in html
    assert 'window.resizeTo(screen.availWidth' in html
    assert '#vista-geral { grid-template-rows: auto auto auto minmax(90px, 1fr);' in html
    assert '.logs {' in html and 'height: 100%;' in html and 'overflow: hidden;' in html
    assert "['Jogador', [['jogador', 'Jogador'" in html


def test_session_state_fetches_player_name_and_falls_back_when_offline(tmp_path, monkeypatch):
    log = tmp_path / 'agent-1.log'
    cfg = tmp_path / 'config.json'
    cid = 'd6a54485-d923-4e32-a83e-b663b6d47983'
    cfg.write_text(json.dumps({
        'api_url': 'https://api.exemplo.com',
        'agent_token': 'tok-agente-123456',
        'consoles': {'PS5-481': {}},
    }), encoding='utf-8')
    stamp = datetime.now().strftime('%H:%M:%S')
    row = {'console_id': cid, 'console_nome': 'PS5-481', 'fps_enviado': 30, 'aparelho': 'desktop'}
    log.write_text(f'{stamp} [INFO] video_metrics ' + json.dumps(row) + '\n', encoding='utf-8')
    monkeypatch.setattr(services, 'CONFIG', cfg)
    monkeypatch.setattr(services, 'agent_log', lambda: log)

    calls = []

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1): return json.dumps({'players': {cid: 'PlayerAlpha'}}).encode('utf-8')

    def fake_urlopen(req, timeout=0):
        calls.append((req.full_url, req.get_header('Authorization')))
        return Resp()

    monkeypatch.setattr(services.urllib.request, 'urlopen', fake_urlopen)
    s = services.session_state()
    assert calls == [('https://api.exemplo.com/agents/active-players', 'Bearer tok-agente-123456')]
    assert s['sessoes'][0]['jogador'] == 'PlayerAlpha'
    assert s['sessoes'][0]['dados']['jogador'] == 'PlayerAlpha'
    assert s['consoles'][0]['jogador'] == 'PlayerAlpha'
    # Cache evita nova chamada imediata
    services.session_state()
    assert len(calls) == 1

    # Modo offline / erro da API: degrada para None sem falhar
    services._players_cache.clear()
    def fail_open(req, timeout=0):
        raise OSError('offline')
    monkeypatch.setattr(services.urllib.request, 'urlopen', fail_open)
    s_offline = services.session_state()
    assert s_offline['sessoes'][0]['jogador'] is None
    assert 'jogador' not in s_offline['sessoes'][0]['dados']


def test_gerar_icone_painel_creates_multisize_ico(tmp_path):
    import struct
    import gerar_icone_painel as gip
    assert gip.SIZES == [16, 24, 32, 48, 64, 128, 256]
    pytest.importorskip('PIL')
    out = gip.gerar_icone(tmp_path / 'painel.ico')
    data = out.read_bytes()
    reserved, img_type, count = struct.unpack('<HHH', data[:6])
    assert (reserved, img_type, count) == (0, 1, len(gip.SIZES))


def test_painel_ico_is_shipped_multisize():
    from pathlib import Path
    ico = Path(server.__file__).parent / 'assets' / 'painel.ico'
    assert ico.is_file() and ico.read_bytes()[:4] == b'\x00\x00\x01\x00'
    assert int.from_bytes(ico.read_bytes()[4:6], 'little') >= 6


def test_run_script_does_not_wait_for_background_children(tmp_path):
    """Script que deixa filho em segundo plano (como Iniciar) volta logo, sem esperar o filho fechar os pipes."""
    import sys
    import time
    code = ("import subprocess, sys; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)']); print('Iniciado.')")
    started = time.time()
    done = services._run_script([sys.executable, '-c', code], 15)
    assert done.returncode == 0 and done.stdout.strip() == 'Iniciado.'
    assert time.time() - started < 10
