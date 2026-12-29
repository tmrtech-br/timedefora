"""Testes de isolamento de parada/reinício da API em agent/painel/Controlar-Servico.ps1.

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
        self.assertIn('Test-ApiInaccessible', text)


@unittest.skipUnless(os.name == 'nt', 'PowerShell Windows necessario')
class ControlarServicoApiIsolationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._class_tmp = tempfile.TemporaryDirectory(prefix='tdf-ctrl-api-', ignore_cleanup_errors=True)
        cls.root = Path(cls._class_tmp.name).resolve()
        cls.home = cls.root / 'home'
        cls.other_home = cls.root / 'other-home'
        cls.app_dir = cls.root / 'mini_backend'
        (cls.app_dir / 'app').mkdir(parents=True)
        (cls.app_dir / 'app' / '__init__.py').write_text('', encoding='utf-8')
        (cls.app_dir / 'app' / 'main.py').write_text(MINI_ASGI, encoding='utf-8')
        cls.home.mkdir()
        cls.other_home.mkdir()

        subprocess.run(
            [sys.executable, '-m', 'venv', '--system-site-packages', '--without-pip', str(cls.home / 'api-venv')],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [sys.executable, '-m', 'venv', '--system-site-packages', '--without-pip', str(cls.other_home / 'api-venv')],
            check=True,
            capture_output=True,
            text=True,
        )
        cls.target_python = cls.home / 'api-venv' / 'Scripts' / 'python.exe'
        cls.other_python = cls.other_home / 'api-venv' / 'Scripts' / 'python.exe'
        cls.site_packages = _site_packages_for_uvicorn()

    @classmethod
    def tearDownClass(cls):
        cls._class_tmp.cleanup()

    def setUp(self):
        self.spawned_procs: list[subprocess.Popen] = []
        self.tracked_pids: set[int] = set()
        self._clean_home_state()

    def tearDown(self):
        # Coleta eventual filho vivo anotado em owner.json antes de encerrar os PIDs deste teste.
        state_file = self.home / 'supervisor-state' / 'owner.json'
        if state_file.is_file():
            try:
                data = json.loads(state_file.read_text(encoding='utf-8-sig'))
                for key in ('supervisor_pid', 'api_pid'):
                    val = data.get(key)
                    if isinstance(val, int) and val > 0:
                        self.tracked_pids.add(val)
            except (OSError, ValueError):
                pass
        for proc in self.spawned_procs:
            self.tracked_pids.add(proc.pid)
        _stop_exact_pids(self.tracked_pids)
        for proc in self.spawned_procs:
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        self._clean_home_state()

    def _clean_home_state(self):
        for rel in ('supervisor-state', 'uvicorn_egress.py', 'Iniciar-Api.ps1', 'db-password.dpapi', 'logs'):
            target = self.home / rel
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.exists():
                try:
                    target.unlink()
                except OSError:
                    pass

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
        cmd = [
            'powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(SCRIPT),
            '-Servico', 'api', '-Acao', action, '-ApiPort', str(port),
        ]
        # Arquivos temporarios em vez de pipes: Api-Iniciar sobe vigia em segundo plano que herda handles.
        with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=out_f,
                stderr=err_f,
                env=_clean_ps_env({'PAINEL_HOME': str(home or self.home)}),
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            try:
                proc.wait(timeout=45)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
            out_f.seek(0)
            err_f.seek(0)
            return subprocess.CompletedProcess(
                cmd,
                proc.returncode,
                out_f.read().decode('utf-8', 'replace'),
                err_f.read().decode('utf-8', 'replace'),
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
        """Se a porta alvo estiver ocupada por uvicorn de outro venv, nao mata nem o vigia nem o uvicorn."""
        target_port = _free_port()
        foreign_proc, foreign_worker = self._start_uvicorn(self.other_python, target_port)
        fake_watcher_script = self.home / 'Iniciar-Api.ps1'
        fake_watcher_script.write_text('param([string]$BackendDirectory, [switch]$Watch)\nStart-Sleep -Seconds 120\n', encoding='utf-8')
        watcher_proc = subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(fake_watcher_script), '-Watch'],
            cwd=str(self.home),
            env=_clean_ps_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        self.spawned_procs.append(watcher_proc)
        self.tracked_pids.add(watcher_proc.pid)
        time.sleep(0.6)
        self.assertTrue(_process_alive(watcher_proc.pid), 'Vigia descartavel nao subiu')

        res = self._run_control('parar', target_port)
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertTrue(_process_alive(watcher_proc.pid), 'Vigia foi encerrado antes de identificar o uvicorn alvo')
        self.assertIn('continua em uso por outro processo', res.stderr)
        self.assertIn('nada foi encerrado', res.stderr)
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

    def test_vigia_relativo_e_reiniciar_real_preservam_outro_uvicorn(self):
        """Vigia aberto com caminho relativo e reinicio real reiniciam so o alvo e preservam outra porta."""
        target_port = _free_port()
        other_port = _free_port({target_port})
        other_proc, other_worker = self._start_uvicorn(self.other_python, other_port)

        # Vigia descartavel leve (mesmo contrato de owner.json), iniciado com caminho relativo .\Iniciar-Api.ps1.
        watcher_script = self.home / 'Iniciar-Api.ps1'
        watcher_script.write_text(f'''
param([string]$BackendDirectory, [switch]$Watch)
$ErrorActionPreference = 'Stop'
$stateDir = Join-Path $PSScriptRoot 'supervisor-state'
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
$statePath = Join-Path $stateDir 'owner.json'
$py = Join-Path $PSScriptRoot 'api-venv\\Scripts\\python.exe'
$env:PYTHONPATH = '{os.pathsep.join([str(self.app_dir), self.site_packages])}'
while ($true) {{
    $child = Start-Process -FilePath $py -ArgumentList '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '{target_port}' -WorkingDirectory '{self.app_dir}' -WindowStyle Hidden -PassThru
    $null = $child.Handle
    $state = @{{ nonce = 'test'; supervisor_pid = $PID; api_pid = $child.Id; child_ticks = $child.StartTime.ToUniversalTime().Ticks }}
    [IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Compress))
    while (-not $child.WaitForExit(150)) {{ }}
    $child.Dispose()
    Start-Sleep -Milliseconds 300
}}
''', encoding='utf-8')

        watcher_proc = subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', '.\\Iniciar-Api.ps1', '-Watch'],
            cwd=str(self.home),
            env=_clean_ps_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        self.spawned_procs.append(watcher_proc)
        self.tracked_pids.add(watcher_proc.pid)
        first_worker = _wait_http_pid(target_port)
        self.tracked_pids.add(first_worker)

        # 1) Reiniciar real: o vigia permanece vivo e sobe novo worker; demo em outra porta intacta.
        res_restart = self._run_control('reiniciar', target_port)
        self.assertEqual(res_restart.returncode, 0, res_restart.stderr + res_restart.stdout)
        self.assertIn('API reiniciada pelo vigia.', res_restart.stdout)
        second_worker = _wait_http_pid(target_port)
        self.tracked_pids.add(second_worker)
        self.assertNotEqual(second_worker, first_worker, 'Worker alvo deveria ter sido substituido no reinicio')
        self.assertTrue(_process_alive(watcher_proc.pid), 'Vigia deveria permanecer vivo no reinicio')
        self.assertEqual(_http_pid(other_port), other_worker, 'Outro uvicorn foi afetado pelo reinicio')

        # 2) Parar real com vigia de caminho relativo: encerra vigia + alvo e preserva demo.
        res_stop = self._run_control('parar', target_port)
        self.assertEqual(res_stop.returncode, 0, res_stop.stderr + res_stop.stdout)
        self.assertIn('API parada.', res_stop.stdout)
        self.assertFalse(_process_alive(watcher_proc.pid), 'Vigia aberto com caminho relativo nao foi encerrado')
        self.assertIsNone(_http_pid(target_port))
        self.assertFalse(_process_alive(second_worker))
        self.assertEqual(_http_pid(other_port), other_worker, 'Outro uvicorn morreu ao parar a API')
        self.assertTrue(_process_alive(other_proc.pid))

    def test_sessao0_inacessivel_falha_seguro_sem_matar_outro_uvicorn_nem_declarar_parada(self):
        """Quando a API esta inacessivel (Sessao 0 sem elevacao), falha claro e nada e encerrado."""
        harness = self.root / 'session0_harness.ps1'
        harness.write_text(r'''
param([string]$ScriptPath)
$ErrorActionPreference = 'Stop'
$here = 'C:\Timedefora'
$ApiPort = 8000
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($ScriptPath, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Sintaxe invalida' }
foreach ($fn in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    Invoke-Expression $fn.Extent.Text
}
$global:stopped = @()
$global:failed = @()
function Fail($msg) { $global:failed += $msg; throw "FAIL:$msg" }
function Stop-All($procs) { $global:stopped += @($procs | ForEach-Object ProcessId) }
function Get-ApiListenPids { @(45640) }
function Get-ListenPortsByPid { @{ 45640 = [System.Collections.Generic.HashSet[int]]::new([int[]]@(8000)); 33701 = [System.Collections.Generic.HashSet[int]]::new([int[]]@(3370)) } }
function Get-ApiStatePid { $null }
function Get-ApiState { $null }
function Api-Escuta { $true }
function Api-Vigias($knownUvicorn = $null) { @([pscustomobject]@{ ProcessId = 200 }) }
function Get-ProcessRow([int]$id) {
    if ($id -eq 45640) {
        return [pscustomobject]@{ ProcessId = 45640; Name = 'svchost.exe'; CommandLine = $null; ExecutablePath = $null }
    }
    return $null
}
function Get-PythonProcs {
    $t0 = Get-Date '2026-12-01T10:00:00Z'
    @(
        [pscustomobject]@{ ProcessId = 45640; ParentProcessId = 100; Name = 'python.exe'; ExecutablePath = $null; CommandLine = $null; CreationDate = $t0 },
        [pscustomobject]@{ ProcessId = 33701; ParentProcessId = 1; Name = 'python.exe'; ExecutablePath = 'C:\Timedefora\api-venv\Scripts\python.exe'; CommandLine = '"C:\Timedefora\api-venv\Scripts\python.exe" -m uvicorn app.main:app --port 3370'; CreationDate = $t0 }
    )
}
# Caso A: porta 8000 ocupada por processo inacessivel (Sessao 0) + demo visivel na 3370.
try { Api-Parar; throw 'Deveria ter falhado' } catch { if ($_.Exception.Message -notlike 'FAIL:*') { throw } }
if ($global:stopped.Count -ne 0) { throw "Encerrou processos indevidamente: $($global:stopped -join ',')" }
if ($global:failed[-1] -notlike '*Sessão 0*' -or $global:failed[-1] -notlike '*nada foi encerrado*') { throw "Mensagem inesperada: $($global:failed[-1])" }

# Caso B: janela sem escuta na porta, mas owner.json aponta para processo inacessivel (Sessao 0).
# Testa o ramo REAL de Test-ApiInaccessible (sem mockar Test-ApiInaccessible).
function Api-Escuta { $false }
function Get-ApiListenPids { @() }
function Get-PythonProcs { @() }
function Get-ProcessStartTime([int]$id) { return $null }

# B1: owner.json velho cujo PID foi reusado por processo invisivel de outro nome (svchost.exe) -> ignorado (nao Sessao 0).
function Get-ApiState { [pscustomobject]@{ api_pid = 9001; supervisor_pid = 9002; child_ticks = 12345 } }
function Get-ProcessRow([int]$id) {
    if ($id -eq 9001 -or $id -eq 9002) {
        return [pscustomobject]@{ ProcessId = $id; Name = 'svchost.exe'; CommandLine = $null; ExecutablePath = $null }
    }
    return $null
}
if (Test-ApiInaccessible) { throw 'Falso positivo de Sessao 0 para svchost.exe em owner.json velho' }

# B2: owner.json aponta para python.exe invisivel (Sessao 0 real) -> falha seguro sem declarar parada.
function Get-ProcessRow([int]$id) {
    if ($id -eq 9001) {
        return [pscustomobject]@{ ProcessId = $id; Name = 'python.exe'; CommandLine = $null; ExecutablePath = $null }
    }
    return $null
}
try { Api-Parar; throw 'Deveria ter falhado sem declarar parada (python.exe Sessao 0)' } catch { if ($_.Exception.Message -notlike 'FAIL:*') { throw } }
if ($global:stopped.Count -ne 0) { throw "Encerrou processos no caso B2: $($global:stopped -join ',')" }
if ($global:failed[-1] -notlike '*Sessão 0*' -or $global:failed[-1] -notlike '*nada foi encerrado*') { throw "Mensagem inesperada no caso B2: $($global:failed[-1])" }

# B3: owner.json aponta para powershell.exe invisivel (vigia Sessao 0 real) -> falha seguro.
function Get-ProcessRow([int]$id) {
    if ($id -eq 9002) {
        return [pscustomobject]@{ ProcessId = $id; Name = 'powershell.exe'; CommandLine = $null; ExecutablePath = $null }
    }
    return $null
}
try { Api-Parar; throw 'Deveria ter falhado sem declarar parada (powershell.exe Sessao 0)' } catch { if ($_.Exception.Message -notlike 'FAIL:*') { throw } }
if ($global:failed[-1] -notlike '*Sessão 0*') { throw "Mensagem inesperada no caso B3: $($global:failed[-1])" }

# B4: owner.json aponta para python.exe invisivel mas StartTime legivel com child_ticks divergente (PID reusado) -> ignorado.
function Get-ProcessRow([int]$id) {
    if ($id -eq 9001) {
        return [pscustomobject]@{ ProcessId = $id; Name = 'python.exe'; CommandLine = $null; ExecutablePath = $null }
    }
    return $null
}
function Get-ProcessStartTime([int]$id) { return (Get-Date '2026-12-29T10:00:00Z') }
if (Test-ApiInaccessible) { throw 'Falso positivo quando StartTime legivel diverge de child_ticks' }

# Caso C (BAIXO #3): janela de partida sem owner.json e sem escuta -> identifica alvo --port 8000 e ignora --port 3370.
function Get-ApiState { $null }
function Get-PythonProcs {
    $t0 = Get-Date '2026-12-01T10:00:00Z'
    @(
        [pscustomobject]@{ ProcessId = 8001; ParentProcessId = 1; Name = 'python.exe'; ExecutablePath = 'C:\Timedefora\api-venv\Scripts\python.exe'; CommandLine = '"C:\Timedefora\api-venv\Scripts\python.exe" -m uvicorn app.main:app --port 8000'; CreationDate = $t0 },
        [pscustomobject]@{ ProcessId = 33701; ParentProcessId = 1; Name = 'python.exe'; ExecutablePath = 'C:\Timedefora\api-venv\Scripts\python.exe'; CommandLine = '"C:\Timedefora\api-venv\Scripts\python.exe" -m uvicorn app.main:app --port 3370'; CreationDate = $t0 }
    )
}
$startupFound = @(Api-Uvicorn | ForEach-Object { [int]$_.ProcessId })
if (($startupFound -notcontains 8001) -or ($startupFound -contains 33701)) { throw "Selecao de partida incorreta: $($startupFound -join ',')" }
'OK'
''', encoding='utf-8-sig')

        res = subprocess.run(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(harness), '-ScriptPath', str(SCRIPT)],
            env=_clean_ps_env(),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn('OK', res.stdout)

    def test_owner_json_velho_com_pid_reusado_por_processo_invisivel_nao_bloqueia_parar_nem_reiniciar(self):
        """owner.json velho com PID reusado por processo invisivel de outro nome + API desligada => parar e reiniciar funcionam."""
        # Encontra um processo invisivel real do Windows com nome != python*/powershell*/pwsh* (somente leitura; nunca e encerrado).
        probe = subprocess.run(
            ['powershell.exe', '-NoProfile', '-Command',
             "$r = Get-CimInstance Win32_Process -Filter \"Name='svchost.exe'\" | Where-Object { [string]::IsNullOrWhiteSpace([string]$_.CommandLine) -and [string]::IsNullOrWhiteSpace([string]$_.ExecutablePath) } | Select-Object -First 1; if ($r) { $r.ProcessId }"],
            env=_clean_ps_env(),
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        inaccessible_pid = int(probe.stdout.strip())
        self.assertGreater(inaccessible_pid, 0)

        target_port = _free_port()
        state_dir = self.home / 'supervisor-state'
        state_dir.mkdir(exist_ok=True)
        (state_dir / 'owner.json').write_text(json.dumps({
            'nonce': 'stale-reboot',
            'supervisor_pid': inaccessible_pid,
            'api_pid': inaccessible_pid,
            'child_ticks': 123456789,
        }), encoding='utf-8')

        # 1) API desligada + owner.json velho apontando para svchost.exe invisivel -> parar funciona.
        res_stop = self._run_control('parar', target_port)
        self.assertEqual(res_stop.returncode, 0, res_stop.stderr + res_stop.stdout)
        self.assertIn('API parada.', res_stop.stdout)

        # 2) Reiniciar com API desligada e mesmo owner.json velho -> sobe o vigia/uvicorn descartavel normalmente.
        (self.home / 'db-password.dpapi').write_text('dummy', encoding='utf-8')
        watcher_script = self.home / 'Iniciar-Api.ps1'
        watcher_script.write_text(f'''
param([string]$BackendDirectory, [switch]$Watch)
$ErrorActionPreference = 'Stop'
$stateDir = Join-Path $PSScriptRoot 'supervisor-state'
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
$statePath = Join-Path $stateDir 'owner.json'
$py = Join-Path $PSScriptRoot 'api-venv\\Scripts\\python.exe'
$env:PYTHONPATH = '{os.pathsep.join([str(self.app_dir), self.site_packages])}'
while ($true) {{
    $child = Start-Process -FilePath $py -ArgumentList '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '{target_port}' -WorkingDirectory '{self.app_dir}' -WindowStyle Hidden -PassThru
    $null = $child.Handle
    $state = @{{ nonce = 'restarted'; supervisor_pid = $PID; api_pid = $child.Id; child_ticks = $child.StartTime.ToUniversalTime().Ticks }}
    [IO.File]::WriteAllText($statePath, ($state | ConvertTo-Json -Compress))
    while (-not $child.WaitForExit(150)) {{ }}
    $child.Dispose()
    Start-Sleep -Milliseconds 300
}}
''', encoding='utf-8')

        res_restart = self._run_control('reiniciar', target_port)
        self.assertEqual(res_restart.returncode, 0, res_restart.stderr + res_restart.stdout)
        self.assertIn('API iniciada com vigia e respondendo.', res_restart.stdout)
        started_worker = _wait_http_pid(target_port)
        self.tracked_pids.add(started_worker)

        # Encerra o vigia + worker descartaveis criados por este teste.
        res_cleanup = self._run_control('parar', target_port)
        self.assertEqual(res_cleanup.returncode, 0, res_cleanup.stderr + res_cleanup.stdout)
        self.assertIsNone(_http_pid(target_port))
        self.assertTrue(_process_alive(inaccessible_pid))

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
