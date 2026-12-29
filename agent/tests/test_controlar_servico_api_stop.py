"""Testes de isolamento de parada da API em agent/painel/Controlar-Servico.ps1.

Usa apenas ambientes descartáveis (PAINEL_HOME temporário, portas livres != 8000/8765/8770,
ASGI mínimo em pasta temporária) e encerra apenas os PIDs exatos iniciados pelo próprio teste.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'agent' / 'painel' / 'Controlar-Servico.ps1'
FORBIDDEN_PORTS = {8000, 8765, 8770}

MINI_ASGI = (
    "import os\n"
    "async def app(scope, receive, send):\n"
    "    if scope['type'] != 'http':\n"
    "        return\n"
    "    body = str(os.getpid()).encode()\n"
    "    await send({'type': 'http.response.start', 'status': 200, "
    "'headers': [(b'content-type', b'text/plain')]})\n"
    "    await send({'type': 'http.response.body', 'body': body})\n"
)


def _free_port(exclude: set[int] | None = None) -> int:
    blocked = set(FORBIDDEN_PORTS) | (exclude or set())
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        if port not in blocked:
            return port


def _clean_ps_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}
    if extra:
        env.update(extra)
    return env


def _http_pid(port: int, timeout: float = 1.0) -> int | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f'http://127.0.0.1:{port}/health', timeout=timeout) as resp:
            if resp.status == 200:
                return int(resp.read().decode().strip())
    except Exception:
        return None
    return None


def _wait_http_pid(port: int, timeout: float = 20.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pid = _http_pid(port)
        if pid is not None:
            return pid
        time.sleep(0.15)
    raise AssertionError(f'uvicorn descartavel nao respondeu na porta {port}')


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    res = subprocess.run(
        ['powershell.exe', '-NoProfile', '-Command',
         f'if (Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue) {{ exit 0 }} else {{ exit 1 }}'],
        env=_clean_ps_env(),
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


def _process_start_ticks(pid: int) -> int:
    res = subprocess.run(
        ['powershell.exe', '-NoProfile', '-Command',
         f'(Get-Process -Id {int(pid)}).StartTime.ToUniversalTime().Ticks'],
        env=_clean_ps_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    return int(res.stdout.strip())


def _stop_exact_pids(pids: set[int]) -> None:
    for pid in sorted(p for p in pids if p and p > 0):
        subprocess.run(
            ['powershell.exe', '-NoProfile', '-Command',
             f'Stop-Process -Id {int(pid)} -Force -ErrorAction SilentlyContinue'],
            env=_clean_ps_env(),
            capture_output=True,
            text=True,
        )


def _site_packages_for_uvicorn() -> str:
    import uvicorn  # noqa: PLC0415
    return str(Path(uvicorn.__file__).resolve().parent.parent)


class ControlarServicoStaticTest(unittest.TestCase):
    def test_script_nao_faz_busca_global_de_uvicorn_sem_escopo(self):
        text = SCRIPT.read_text(encoding='utf-8-sig')
        self.assertNotIn("Get-Proc 'python*' '*uvicorn*app.main*'", text)
        self.assertNotIn("Get-Proc 'python*' '*uvicorn_egress.py*'", text)
        self.assertIn('ApiPort', text)
        self.assertIn('api-venv', text)
        self.assertIn('owner.json', text)


@unittest.skipUnless(os.name == 'nt', 'PowerShell Windows necessario')
class ControlarServicoApiIsolationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tdf-ctrl-api-', ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        self.other_home = self.root / 'other-home'
        self.app_dir = self.root / 'mini_backend'
        (self.app_dir / 'app').mkdir(parents=True)
        (self.app_dir / 'app' / '__init__.py').write_text('', encoding='utf-8')
        (self.app_dir / 'app' / 'main.py').write_text(MINI_ASGI, encoding='utf-8')
        self.home.mkdir()
        self.other_home.mkdir()

        subprocess.run(
            [sys.executable, '-m', 'venv', '--system-site-packages', '--without-pip', str(self.home / 'api-venv')],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [sys.executable, '-m', 'venv', '--system-site-packages', '--without-pip', str(self.other_home / 'api-venv')],
            check=True,
            capture_output=True,
            text=True,
        )
        self.target_python = self.home / 'api-venv' / 'Scripts' / 'python.exe'
        self.other_python = self.other_home / 'api-venv' / 'Scripts' / 'python.exe'
        self.spawned_procs: list[subprocess.Popen] = []
        self.tracked_pids: set[int] = set()
        self.site_packages = _site_packages_for_uvicorn()

    def tearDown(self):
        for proc in self.spawned_procs:
            self.tracked_pids.add(proc.pid)
        _stop_exact_pids(self.tracked_pids)
        for proc in self.spawned_procs:
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        self.tmp.cleanup()

    def _start_uvicorn(self, python_exe: Path, port: int, *, egress_script: Path | None = None) -> tuple[subprocess.Popen, int]:
        env = _clean_ps_env({'PYTHONPATH': os.pathsep.join([str(self.app_dir), self.site_packages])})
        log = open(self.root / f'uvicorn-{port}.log', 'w', encoding='utf-8')
        self.addCleanup(log.close)
        if egress_script is not None:
            cmd = [str(python_exe), str(egress_script)]
        else:
            cmd = [str(python_exe), '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', str(port)]
        proc = subprocess.Popen(
            cmd,
            cwd=str(self.app_dir),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        self.spawned_procs.append(proc)
        self.tracked_pids.add(proc.pid)
        worker_pid = _wait_http_pid(port)
        self.tracked_pids.add(worker_pid)
        return proc, worker_pid

    def _run_control(self, action: str, port: int, *, home: Path | None = None) -> subprocess.CompletedProcess:
        assert port not in FORBIDDEN_PORTS
        return subprocess.run(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(SCRIPT),
             '-Servico', 'api', '-Acao', action, '-ApiPort', str(port)],
            env=_clean_ps_env({'PAINEL_HOME': str(home or self.home)}),
            capture_output=True,
            text=True,
            timeout=45,
        )

    def test_parar_api_derruba_apenas_alvo_e_preserva_outro_uvicorn(self):
        """Com 2 uvicorn descartaveis em portas/venvs distintos, parar encerra so o alvo."""
        target_port = _free_port()
        other_port = _free_port({target_port})
        target_proc, target_worker = self._start_uvicorn(self.target_python, target_port)
        other_proc, other_worker = self._start_uvicorn(self.other_python, other_port)

        res = self._run_control('parar', target_port)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn('API parada.', res.stdout)

        self.assertIsNone(_http_pid(target_port), 'Porta alvo ainda responde apos parar')
        self.assertFalse(_process_alive(target_worker), f'Worker alvo {target_worker} ainda vivo')
        self.assertFalse(_process_alive(target_proc.pid), f'Launcher alvo {target_proc.pid} ainda vivo')

        self.assertEqual(_http_pid(other_port), other_worker, 'Outro uvicorn foi derrubado indevidamente')
        self.assertTrue(_process_alive(other_worker), f'Outro worker {other_worker} morreu')
        self.assertTrue(_process_alive(other_proc.pid), f'Outro launcher {other_proc.pid} morreu')

    def test_parar_api_preserva_outro_uvicorn_mesmo_compartilhando_api_venv(self):
        """Mesmo compartilhando o api-venv, demo em outra porta nao pode ser encerrada."""
        target_port = _free_port()
        other_port = _free_port({target_port})
        target_proc, target_worker = self._start_uvicorn(self.target_python, target_port)
        other_proc, other_worker = self._start_uvicorn(self.target_python, other_port)

        res = self._run_control('parar', target_port)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)

        self.assertIsNone(_http_pid(target_port))
        self.assertFalse(_process_alive(target_worker))
        self.assertFalse(_process_alive(target_proc.pid))
        self.assertEqual(_http_pid(other_port), other_worker)
        self.assertTrue(_process_alive(other_worker))
        self.assertTrue(_process_alive(other_proc.pid))

    def test_parar_api_recusa_derrubar_uvicorn_de_outro_venv_na_porta_alvo(self):
        """Se a porta alvo estiver ocupada por uvicorn de outro venv, nao mata e falha fechado."""
        target_port = _free_port()
        foreign_proc, foreign_worker = self._start_uvicorn(self.other_python, target_port)

        res = self._run_control('parar', target_port)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertIn('continua em uso por outro processo', res.stderr)
        self.assertEqual(_http_pid(target_port), foreign_worker)
        self.assertTrue(_process_alive(foreign_worker))
        self.assertTrue(_process_alive(foreign_proc.pid))

    def test_parar_api_uvicorn_egress_com_owner_json_e_ignora_estado_obsoleto(self):
        """Suporta uvicorn_egress.py + owner.json e ignora child_ticks divergente."""
        target_port = _free_port()
        other_port = _free_port({target_port})
        egress = self.home / 'uvicorn_egress.py'
        egress.write_text(
            "import uvicorn\n"
            f"uvicorn.run('app.main:app', host='127.0.0.1', port={target_port}, workers=1)\n",
            encoding='utf-8',
        )
        target_proc, target_worker = self._start_uvicorn(self.target_python, target_port, egress_script=egress)
        other_proc, other_worker = self._start_uvicorn(self.other_python, other_port)

        state_dir = self.home / 'supervisor-state'
        state_dir.mkdir(exist_ok=True)
        (state_dir / 'owner.json').write_text(json.dumps({
            'nonce': 'test',
            'supervisor_pid': 0,
            'api_pid': target_proc.pid,
            'child_ticks': _process_start_ticks(target_proc.pid),
        }), encoding='utf-8')

        res = self._run_control('parar', target_port)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIsNone(_http_pid(target_port))
        self.assertFalse(_process_alive(target_worker))
        self.assertFalse(_process_alive(target_proc.pid))
        self.assertEqual(_http_pid(other_port), other_worker)

        # Estado obsoleto apontando para o outro processo com child_ticks diferente nao deve encerra-lo.
        (state_dir / 'owner.json').write_text(json.dumps({
            'nonce': 'stale',
            'supervisor_pid': 0,
            'api_pid': other_proc.pid,
            'child_ticks': 123456789,
        }), encoding='utf-8')
        res_stale = self._run_control('parar', target_port)
        self.assertEqual(res_stale.returncode, 0, res_stale.stderr + res_stale.stdout)
        self.assertEqual(_http_pid(other_port), other_worker)

    def test_sintaxe_valida_em_powershell_e_pwsh(self):
        for shell in ('powershell.exe', 'pwsh.exe'):
            if not shutil.which(shell):
                continue
            with self.subTest(shell=shell):
                res = subprocess.run(
                    [shell, '-NoProfile', '-Command',
                     f"$t=$null;$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}',[ref]$t,[ref]$e); if ($e.Count) {{ exit 1 }}"],
                    env=_clean_ps_env(),
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(res.returncode, 0, res.stderr + res.stdout)


if __name__ == '__main__':
    unittest.main()
