"""Restart watcher tests (Windows). Fake processes, temp folders and throwaway ports only."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

OPS = Path(__file__).resolve().parent.parent
FILES = ['Api-Supervisor.ps1', 'Servicos.ps1', 'Vigia-Reinicio.ps1', 'Pedir-Reinicio.ps1']
FORBIDDEN = {8000, 8765, 8770}

SERVER = '''import http.server, os, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(str(os.getpid()).encode())
    def log_message(self, *a): pass
def serve(port):
    http.server.HTTPServer(('127.0.0.1', port), H).serve_forever()
'''

# Stands in for the real launcher: same file name and same Api-Supervisor, fake child and test mutex.
LAUNCHER = '''param([string]$BackendDirectory, [switch]$Watch)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Api-Supervisor.ps1')
Invoke-ApiSupervisor -Port {port} -MutexName '{mutex}' -Watch:$Watch -RecoverySeconds 1 -ConflictSeconds 2 -Initialize {{ }} -StartChild {{
    Start-Process -FilePath '{python}' -ArgumentList "`"$(Join-Path $PSScriptRoot 'fake_api.py')`"" -NoNewWindow -PassThru
}}
'''


def free_port():
    while True:
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        if port not in FORBIDDEN:
            return port


def environment():
    # Windows PowerShell started under pwsh must not inherit its module path.
    return {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}


def ps(script, *args):
    return ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script), *map(str, args)]


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tdf-restart-', ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name).resolve()
        for name in FILES:
            shutil.copy(OPS / name, self.root / name)
        tag = uuid.uuid4().hex
        self.module = f'tdf_fake_agent_{tag}'
        self.api_port, self.agent_port = free_port(), free_port()
        self.api_mutex = f'Local\\Timedefora.Test.Api.{tag}'
        self.watcher_mutex = f'Local\\Timedefora.Test.Watcher.{tag}'
        (self.root / 'fake_api.py').write_text(SERVER + f'serve({self.api_port})\n')
        (self.root / 'Iniciar-Api.ps1').write_text(
            LAUNCHER.format(port=self.api_port, mutex=self.api_mutex, python=sys.executable), encoding='utf-8-sig')
        self.agent_dir = self.root / 'agent'
        self.agent_dir.mkdir()
        (self.agent_dir / 'config.json').write_text('{}')
        (self.agent_dir / f'{self.module}.py').write_text(
            SERVER + f"import time\ntime.sleep(600) if '--idle' in sys.argv else serve({self.agent_port})\n")
        # A real venv: its python.exe is a launcher with a child, exactly like agent-venv.
        subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(self.root / 'venv')], check=True)
        self.agent_python = self.root / 'venv' / 'Scripts' / 'python.exe'
        self.requests = self.root / 'pedidos-reinicio'
        self.started = []

    def tearDown(self):
        for process in self.started:
            if process.poll() is None:
                process.kill()
                process.wait()
        # Only processes whose command line points at this temporary folder or unique module.
        for pid in self.own_pids():
            subprocess.run(['powershell.exe', '-NoProfile', '-Command',
                            f'Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue'], env=environment())
        time.sleep(.3)
        self.tmp.cleanup()

    def rows(self):
        script = ("Get-CimInstance Win32_Process -Filter \"Name LIKE 'p%'\" | "
                  "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
        out = subprocess.run(['powershell.exe', '-NoProfile', '-Command', script], capture_output=True,
                             text=True, check=True, env=environment()).stdout
        data = json.loads(out or '[]')
        return data if isinstance(data, list) else [data]

    def own_pids(self, needle=None):
        marks = [needle] if needle else [self.module, str(self.root)]
        # The watcher itself receives the module name as a parameter; it is not an agent.
        return [r['ProcessId'] for r in self.rows()
                if r['CommandLine'] and 'Get-CimInstance' not in r['CommandLine']
                and not (needle and 'Vigia-Reinicio.ps1' in r['CommandLine'])
                and any(m in r['CommandLine'] for m in marks)]

    def popen(self, command, **kw):
        log = open(self.root / f'out-{len(self.started)}.txt', 'w')
        self.addCleanup(log.close)
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=environment(), **kw)
        self.started.append(process)
        return process

    def watcher(self, cooldown=60):
        process = self.popen(ps(
            self.root / 'Vigia-Reinicio.ps1', '-ApiPort', self.api_port, '-AgentPort', self.agent_port,
            '-AgentModule', self.module, '-AgentDirectory', self.agent_dir, '-AgentPython', self.agent_python,
            '-BackendDirectory', self.root, '-MutexName', self.watcher_mutex, '-ApiMutexName', self.api_mutex,
            '-PollMilliseconds', 200, '-CooldownSeconds', cooldown))
        self.wait(lambda: 'ativo' in self.log(), 'watcher did not start')
        return process

    def api(self):
        return self.popen(ps(self.root / 'Iniciar-Api.ps1', '-BackendDirectory', self.root, '-Watch'))

    def agent(self):
        return self.popen([str(self.agent_python), '-m', self.module, '--config', '.\\config.json'], cwd=self.agent_dir)

    def log(self):
        path = self.root / 'logs' / 'reinicio.log'
        return path.read_text(encoding='utf-8-sig', errors='replace') if path.exists() else ''

    def serving(self, port):
        """PID that answers on the port, or None."""
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f'http://127.0.0.1:{port}/', timeout=1) as response:
                return int(response.read())
        except OSError:
            return None

    def wait(self, predicate, message='timed out', timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(.1)
        outputs = '\n'.join(p.read_text(errors='replace') for p in self.root.glob('out-*.txt'))
        self.fail(f'{message}\n{self.log()}\n{outputs}')

    def ask(self, target, port, *extra):
        return subprocess.run(ps(self.root / 'Pedir-Reinicio.ps1', '-Alvo', target, '-Pasta', self.root,
                                 '-Url', f'http://127.0.0.1:{port}/', '-HealthSeconds', 30, *extra),
                              capture_output=True, text=True, errors='replace', env=environment(), timeout=120)

    def test_restarts_only_the_api_and_keeps_a_single_instance(self):
        self.api()
        self.agent()
        api = self.wait(lambda: self.serving(self.api_port))
        agent = self.wait(lambda: self.serving(self.agent_port))
        self.watcher()
        done = self.ask('api', self.api_port)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr + self.log())
        self.assertNotEqual(self.serving(self.api_port), api)
        self.assertEqual(self.serving(self.agent_port), agent, 'agent must not be touched')
        self.assertEqual(len(self.own_pids('fake_api.py')), 1)
        launchers = self.own_pids(str(self.root / 'Iniciar-Api.ps1'))
        self.assertEqual(len(launchers), 1, f'{[r for r in self.rows() if r["ProcessId"] in launchers]}\n{self.log()}')

    def test_restarts_only_the_agent_including_the_venv_child(self):
        self.api()
        self.agent()
        api = self.wait(lambda: self.serving(self.api_port))
        agent = self.wait(lambda: self.serving(self.agent_port))
        self.watcher()
        done = self.ask('agente', self.agent_port)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr + self.log())
        self.assertNotIn(self.serving(self.agent_port), (None, agent))
        self.assertEqual(self.serving(self.api_port), api, 'API must not be touched')
        self.assertEqual(len(self.own_pids(self.module)), 2, 'venv launcher and its child, once')

    def test_starts_what_is_down(self):
        self.watcher()
        for target, port in (('api', self.api_port), ('agente', self.agent_port)):
            done = self.ask(target, port)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr + self.log())

    def test_refuses_a_port_held_by_someone_else(self):
        with socket.socket() as other:
            other.bind(('127.0.0.1', self.agent_port))
            other.listen()
            self.watcher()
            done = self.ask('agente', self.agent_port)
            self.assertEqual(done.returncode, 1)
            self.assertIn('porta_ocupada_por_outro', done.stderr)
        self.assertEqual(self.own_pids(self.module), [])

    def test_second_agent_process_refuses_without_stopping_the_running_one(self):
        self.agent()
        agent = self.wait(lambda: self.serving(self.agent_port))
        other = self.popen([str(self.agent_python), '-m', self.module, '--idle'], cwd=self.agent_dir)
        self.watcher()
        done = self.ask('agente', self.agent_port)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr + self.log())
        self.assertIn('outra_instancia', done.stderr)
        self.assertEqual(self.serving(self.agent_port), agent, 'running agent must stay up')
        self.assertIsNone(other.poll())
        self.assertNotIn('encerrado', self.log())

    def reused_pid(self, target, target_process):
        """Restart while the child listing names an unrelated process; returns that process and the output."""
        victim = self.popen([sys.executable, '-c', 'import time; time.sleep(600)', str(self.root)])
        done = subprocess.run(ps(OPS / 'tests' / 'pid_reuse.ps1', '-Root', self.root, '-Target', target,
                                 '-Victim', victim.pid, '-TargetId', target_process, '-AgentModule', self.module,
                                 '-AgentPort', self.agent_port, '-ApiPort', self.api_port,
                                 '-ApiMutexName', self.api_mutex),
                              capture_output=True, text=True, errors='replace', env=environment(), timeout=120)
        self.assertIsNone(victim.poll(), 'process that reused a PID was stopped\n' + done.stdout + done.stderr)
        return done.stdout + done.stderr

    def test_reused_pid_in_agent_tree_is_not_stopped(self):
        self.agent()
        serving = self.wait(lambda: self.serving(self.agent_port))
        # The fake listing hangs under the real python process (child of the venv launcher).
        output = self.reused_pid('agente', serving)
        self.assertIn('RESULT iniciado', output)
        self.assertIsNone(self.serving(self.agent_port))

    def test_reused_pid_among_supervisor_children_is_not_stopped(self):
        supervisor = self.api()
        self.wait(lambda: self.serving(self.api_port))
        output = self.reused_pid('api', supervisor.pid)
        self.assertIn('RESULT falha_ao_iniciar', output)  # the fake start does nothing
        self.assertIsNotNone(supervisor.poll())
        self.assertIsNone(self.serving(self.api_port))

    def test_cooldown_prevents_a_restart_loop(self):
        self.watcher()
        self.assertEqual(self.ask('agente', self.agent_port).returncode, 0)
        agent = self.serving(self.agent_port)
        again = self.ask('agente', self.agent_port)
        self.assertEqual(again.returncode, 1)
        self.assertIn('intervalo_minimo', again.stderr)
        self.assertEqual(self.serving(self.agent_port), agent)

    def test_discards_invalid_and_old_requests_without_using_their_content(self):
        self.requests.mkdir()
        (self.requests / 'api.pedido').write_bytes(b'')  # left over from before the watcher started
        os.utime(self.requests / 'api.pedido', (time.time() - 3600,) * 2)
        self.watcher()
        marker = self.root / 'executed'
        (self.requests / 'agente.pedido').write_text(f'New-Item "{marker}"')
        (self.requests / 'tunel.pedido').write_bytes(b'')
        old = self.requests / 'old.tmp'
        old.write_bytes(b'')
        os.utime(old, (time.time() - 3600,) * 2)
        self.wait(lambda: not list(self.requests.iterdir()), 'requests were not discarded')
        time.sleep(1)
        self.assertNotIn('reinicio pedido', self.log())
        self.assertNotIn(str(marker), self.log())
        self.assertFalse(marker.exists())
        self.assertEqual(self.own_pids(self.module) + self.own_pids('fake_api.py'), [])

    def test_request_folder_is_private_and_watcher_is_single(self):
        first = self.watcher()
        second = self.popen(ps(self.root / 'Vigia-Reinicio.ps1', '-MutexName', self.watcher_mutex))
        self.assertEqual(second.wait(timeout=30), 0)
        self.assertIsNone(first.poll())
        script = (f"$a = (Get-Item -LiteralPath '{self.requests}').GetAccessControl('Access'); "
                  "\"$($a.AreAccessRulesProtected)\"; "
                  "$a.Access | ForEach-Object { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value }; "
                  "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
        out = subprocess.run(['powershell.exe', '-NoProfile', '-Command', script], capture_output=True,
                             text=True, check=True, env=environment()).stdout.split()
        self.assertEqual(out[0], 'True')
        self.assertEqual(len(out), 3)
        self.assertEqual(out[1], out[2])

    def test_reports_when_the_watcher_is_not_running(self):
        self.assertEqual(self.ask('api', self.api_port).returncode, 2)
        self.requests.mkdir()
        done = self.ask('api', self.api_port, '-PickupSeconds', 2)
        self.assertEqual(done.returncode, 2)
        self.assertEqual(list(self.requests.iterdir()), [], 'unanswered request must not linger')


if __name__ == '__main__':
    unittest.main()
