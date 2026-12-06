"""MEL-0030: painel local do Time de Fora (registro, estado dos serviços, segurança do servidor e ações)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime

import pytest

from painel import logs, server, services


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
    assert m['age_s'] == 10 and m['dados']['fps_enviado'] == 30.1 and 'outro' not in m['dados']
    assert logs.last_video_metrics(tmp_path / 'nao-existe.log', now) is None
    assert logs.last_video_metrics(None) is None


# --- estado dos serviços ---------------------------------------------------------------------------------------
def test_snapshot_reports_stopped_api_as_error(monkeypatch):
    monkeypatch.setattr(services, 'find_processes', lambda s: [])
    monkeypatch.setattr(services, 'api_watchers', lambda: [])
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': False, 'medicao': None, 'ultima_medicao_s': None})
    snap = services.snapshot()
    by = {s['id']: s for s in snap['servicos']}
    assert snap['resumo']['nivel'] == 'erro' and 'API' in snap['resumo']['texto']
    assert all(s['estado'] == 'parado' and s['pids'] == [] for s in by.values())


def test_snapshot_ok_when_all_respond(monkeypatch):
    class P:  # processo mínimo
        pid = 0
    monkeypatch.setattr(services, 'find_processes', lambda s: [])
    monkeypatch.setattr(services, 'service_state', lambda s: {'id': s, 'nome': s, 'uso': '', 'estado': 'rodando', 'detalhe': '', 'pids': [1], 'cpu_pct': 0, 'ram_mb': 1, 'uptime_s': 5})
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': False, 'medicao': None, 'ultima_medicao_s': None})
    snap = services.snapshot()
    assert snap['resumo'] == {'nivel': 'ok', 'texto': 'Tudo funcionando.'}


def test_unresponsive_service_is_warning_not_success(monkeypatch):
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
    monkeypatch.setattr(services.subprocess, 'run', lambda *a, **k: called.append(a) or type('R', (), {'returncode': 0, 'stdout': 'ok\n', 'stderr': ''})())
    blocked = services.run_action(service, action)
    assert not blocked['ok'] and blocked['sessao_ativa'] and not called
    forced = services.run_action(service, action, force=True)
    assert forced['ok'] and called


def test_start_is_allowed_during_session(monkeypatch):
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': True, 'medicao': None, 'ultima_medicao_s': 1})
    monkeypatch.setattr(services.subprocess, 'run', lambda *a, **k: type('R', (), {'returncode': 0, 'stdout': 'Iniciado.\n', 'stderr': ''})())
    assert services.run_action('agente', 'iniciar')['ok']


def test_action_failure_returns_script_message_redacted(monkeypatch):
    monkeypatch.setattr(services, 'session_state', lambda: {'ativa': False, 'medicao': None, 'ultima_medicao_s': None})
    monkeypatch.setattr(services.subprocess, 'run', lambda *a, **k: type('R', (), {'returncode': 1, 'stdout': '', 'stderr': 'falhou token=abc123456789\n'})())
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
