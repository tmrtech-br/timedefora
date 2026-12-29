"""Card 460: detecção confiável da API e agente no painel local (proxy, sessão 0, wrapper e cache)."""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import psutil
import pytest

from painel import services


@pytest.fixture(autouse=True)
def _limpar_estado_services():
    services._scan_cache.update(at=0.0, data={})
    services._procs.clear()
    services._history.clear()
    yield
    services._scan_cache.update(at=0.0, data={})
    services._procs.clear()
    services._history.clear()


class _FakeProc:
    def __init__(
        self,
        pid: int,
        name: str,
        cmdline: list[str] | Exception,
        *,
        ppid: int = 0,
        rss: int = 10 * 1048576,
        create_time: float = 1000.0,
        alive: bool = True,
    ):
        self.pid = pid
        self.info = {'name': name, 'pid': pid}
        self._name = name
        self._cmdline = cmdline
        self._ppid = ppid
        self._rss = rss
        self._create_time = create_time
        self._alive = alive

    def name(self) -> str:
        if not self._alive:
            raise psutil.NoSuchProcess(self.pid)
        return self._name

    def is_running(self) -> bool:
        return self._alive

    def cmdline(self) -> list[str]:
        if not self._alive:
            raise psutil.NoSuchProcess(self.pid)
        if isinstance(self._cmdline, Exception):
            raise self._cmdline
        return list(self._cmdline)

    def ppid(self) -> int:
        if not self._alive:
            raise psutil.NoSuchProcess(self.pid)
        return self._ppid

    def create_time(self) -> float:
        if not self._alive:
            raise psutil.NoSuchProcess(self.pid)
        return self._create_time

    def cpu_percent(self, interval=None) -> float:
        if not self._alive:
            raise psutil.NoSuchProcess(self.pid)
        return 0.0

    def memory_info(self):
        if not self._alive:
            raise psutil.NoSuchProcess(self.pid)
        return SimpleNamespace(rss=self._rss)


def _conn(ip: str, port: int, pid: int, status: str = psutil.CONN_LISTEN):
    return SimpleNamespace(status=status, laddr=SimpleNamespace(ip=ip, port=port), pid=pid)


def test_http_ok_ignores_system_and_env_proxy(monkeypatch):
    class _OkHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(('127.0.0.1', 0), _OkHandler)
    port = srv.server_address[1]
    assert port != services.API_PORT
    t = threading.Thread(target=srv.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    t.start()
    try:
        monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:1')
        monkeypatch.setenv('http_proxy', 'http://127.0.0.1:1')
        monkeypatch.delenv('NO_PROXY', raising=False)
        monkeypatch.delenv('no_proxy', raising=False)
        monkeypatch.setattr(urllib.request, 'getproxies', lambda: {'http': 'http://127.0.0.1:1'})

        ok, err = services._http_ok(f'http://127.0.0.1:{port}/health', timeout=2.0)
        assert ok is True and err == ''
    finally:
        srv.shutdown()
        srv.server_close()


def test_scan_detects_api_wrapper_cmdline(monkeypatch, tmp_path):
    api = _FakeProc(201, 'python.exe', ['python.exe', r'C:\Timedefora\uvicorn_egress.py'])
    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services.psutil, 'process_iter', lambda attrs: [api])
    monkeypatch.setattr(services.psutil, 'net_connections', lambda kind='tcp': [])

    found = services._scan()
    assert [p.pid for p in found['api']] == [201]


def test_scan_session0_access_denied_falls_back_to_loopback_listener_and_state(monkeypatch, tmp_path):
    sup = _FakeProc(100, 'powershell.exe', psutil.AccessDenied(100), ppid=1)
    shim = _FakeProc(101, 'python.exe', psutil.AccessDenied(101), ppid=100)
    api = _FakeProc(102, 'python.exe', psutil.AccessDenied(102), ppid=101, rss=32 * 1048576)
    agent = _FakeProc(202, 'python.exe', psutil.AccessDenied(202), ppid=201, rss=16 * 1048576)
    other = _FakeProc(303, 'node.exe', psutil.AccessDenied(303), ppid=1)
    procs_by_pid = {p.pid: p for p in (sup, shim, api, agent, other)}

    state_dir = tmp_path / 'supervisor-state'
    state_dir.mkdir()
    (state_dir / 'owner.json').write_text(
        json.dumps({'supervisor_pid': 100, 'api_pid': 101, 'child_ticks': 1}),
        encoding='utf-8',
    )

    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services.psutil, 'process_iter', lambda attrs: list(procs_by_pid.values()))
    monkeypatch.setattr(services.psutil, 'Process', lambda pid: procs_by_pid[pid])
    monkeypatch.setattr(
        services.psutil,
        'net_connections',
        lambda kind='tcp': [
            _conn('127.0.0.1', services.API_PORT, 102),
            _conn('127.0.0.1', services.AGENT_PORT, 202),
            _conn('192.168.1.50', services.API_PORT, 303),
        ],
    )
    monkeypatch.setattr(services, '_http_ok', lambda url: (True, ''))

    state = services.service_state('api')
    assert state['estado'] == 'rodando'
    assert state['pids'] == [102]
    assert state['vigias'] == 1
    assert 'Sem vigia' not in state['detalhe']

    agent_state = services.service_state('agente')
    assert agent_state['estado'] == 'rodando'
    assert agent_state['pids'] == [202]


def test_scan_session0_api_transient_timeout_reports_sem_resposta_not_parado(monkeypatch, tmp_path):
    api = _FakeProc(102, 'python.exe', psutil.AccessDenied(102), ppid=101)
    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services.psutil, 'process_iter', lambda attrs: [api])
    monkeypatch.setattr(services.psutil, 'Process', lambda pid: api if pid == 102 else (_ for _ in ()).throw(psutil.NoSuchProcess(pid)))
    monkeypatch.setattr(services.psutil, 'net_connections', lambda kind='tcp': [_conn('127.0.0.1', services.API_PORT, 102)])
    monkeypatch.setattr(services, '_http_ok', lambda url: (False, 'TimeoutError'))

    state = services.service_state('api')
    assert state['estado'] == 'sem_resposta'
    assert state['pids'] == [102]


def test_scan_ignores_non_python_listener_and_unrelated_watcher_pid(monkeypatch, tmp_path):
    foreign_ps = _FakeProc(100, 'powershell.exe', psutil.AccessDenied(100), ppid=1)
    foreign_http = _FakeProc(404, 'node.exe', psutil.AccessDenied(404), ppid=1)
    api = _FakeProc(505, 'python.exe', ['python.exe', '-m', 'uvicorn', 'app.main:app'], ppid=999)
    procs = {p.pid: p for p in (foreign_ps, foreign_http, api)}

    state_dir = tmp_path / 'supervisor-state'
    state_dir.mkdir()
    (state_dir / 'owner.json').write_text(json.dumps({'supervisor_pid': 100, 'api_pid': 888}), encoding='utf-8')

    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services.psutil, 'process_iter', lambda attrs: [foreign_ps, foreign_http])
    monkeypatch.setattr(services.psutil, 'Process', lambda pid: procs[pid] if pid in procs else (_ for _ in ()).throw(psutil.NoSuchProcess(pid)))
    monkeypatch.setattr(services.psutil, 'net_connections', lambda kind='tcp': [_conn('127.0.0.1', services.API_PORT, 404)])

    found = services._scan()
    assert found['api'] == []
    assert found['vigias'] == []

    # Com API presente, mas sem vínculo de ancestralidade, o powershell alheio não conta como vigia.
    services._scan_cache.update(at=0.0, data={})
    monkeypatch.setattr(services.psutil, 'process_iter', lambda attrs: [foreign_ps, api])
    found2 = services._scan()
    assert [p.pid for p in found2['api']] == [505]
    assert found2['vigias'] == []


def test_service_state_refreshes_stale_cache_after_external_restart(monkeypatch, tmp_path):
    old_api = _FakeProc(10, 'python.exe', ['python.exe', '-m', 'uvicorn', 'app.main:app'], create_time=100.0)
    new_api = _FakeProc(20, 'python.exe', ['python.exe', '-m', 'uvicorn', 'app.main:app'], create_time=200.0)
    current = [old_api]

    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services.psutil, 'process_iter', lambda attrs: list(current))
    monkeypatch.setattr(services.psutil, 'net_connections', lambda kind='tcp': [])
    monkeypatch.setattr(services, '_http_ok', lambda url: (True, ''))

    first = services.service_state('api')
    assert first['estado'] == 'rodando' and first['pids'] == [10]

    # Simula reinício externo dentro da janela de 1,5 s do cache: processo antigo morre e sobe o novo.
    old_api._alive = False
    current[:] = [new_api]
    second = services.service_state('api')
    assert second['estado'] == 'rodando' and second['pids'] == [20]

    # Simula cache vazio ([]) enquanto o serviço já voltou a responder HTTP.
    services._scan_cache.update(at=time.monotonic(), data={'agente': [], 'api': [], 'tunel': [], 'vigias': []})
    third = services.service_state('api')
    assert third['estado'] == 'rodando' and third['pids'] == [20]


def test_cached_handles_stale_dead_process_on_pid_reuse():
    dead = _FakeProc(77, 'python.exe', ['python.exe'], create_time=100.0, alive=False)
    reused = _FakeProc(77, 'python.exe', ['python.exe'], create_time=200.0, alive=True)
    services._procs[77] = dead
    assert services._cached(reused) is reused
    assert services._procs[77] is reused


def test_agent_service_state_refreshes_cache_after_restart_and_accepts_http_fallback(monkeypatch, tmp_path):
    old_ag = _FakeProc(30, 'python.exe', ['python.exe', '-m', 'consoleagent'], create_time=100.0)
    new_ag = _FakeProc(40, 'python.exe', ['python.exe', '-m', 'consoleagent'], create_time=200.0)
    current = [old_ag]

    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services.psutil, 'process_iter', lambda attrs: list(current))
    monkeypatch.setattr(services.psutil, 'net_connections', lambda kind='tcp': [])
    monkeypatch.setattr(services, '_http_ok', lambda url: (True, ''))

    assert services.service_state('agente')['pids'] == [30]
    old_ag._alive = False
    current[:] = [new_ag]
    after = services.service_state('agente')
    assert after['estado'] == 'rodando' and after['pids'] == [40]

    # Mesmo sem processo visível no psutil, resposta HTTP local mantém estado rodando.
    current[:] = []
    services._scan_cache.update(at=0.0, data={})
    http_only = services.service_state('agente')
    assert http_only['estado'] == 'rodando' and http_only['respondendo'] is True


def test_scan_ignores_demo_uvicorn_on_other_port_and_keeps_session0_fallback(monkeypatch, tmp_path):
    demo = _FakeProc(337, 'python.exe', ['python.exe', '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '3370'])
    prod_s0 = _FakeProc(102, 'python.exe', psutil.AccessDenied(102), ppid=101)
    procs = {p.pid: p for p in (demo, prod_s0)}

    monkeypatch.setattr(services, 'HOME', tmp_path)
    monkeypatch.setattr(services.psutil, 'process_iter', lambda attrs: [demo, prod_s0])
    monkeypatch.setattr(services.psutil, 'Process', lambda pid: procs[pid])
    monkeypatch.setattr(services.psutil, 'net_connections', lambda kind='tcp': [_conn('127.0.0.1', services.API_PORT, 102)])

    assert services._is_api_cmdline('python.exe -m uvicorn app.main:app --port 3370') is False
    assert services._is_api_cmdline('python.exe -m uvicorn app.main:app --port 8000') is True
    found = services._scan()
    assert [p.pid for p in found['api']] == [102]
