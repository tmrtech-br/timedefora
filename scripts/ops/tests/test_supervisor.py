"""Run with python -m unittest discover -s scripts/ops/tests -v (Windows)."""
import ctypes
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tdf-supervisor-')
        self.root = Path(self.tmp.name)
        self.processes = []
        self.output = []
        self.third_party = socket.socket()
        self.third_party.bind(('127.0.0.1', 0))
        self.port = self.third_party.getsockname()[1]
        assert self.port != 8000

    def launch(self, *args):
        out = open(self.root / f'process-{len(self.processes)}.txt', 'w')
        self.output.append(out)
        proc = subprocess.Popen([
            'powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
            '-File', str(HERE / 'harness.ps1'), '-Root', str(self.root),
            '-Python', sys.executable, '-Port', str(self.port), *map(str, args)
        ], stdout=out, stderr=subprocess.STDOUT)
        self.processes.append(proc)
        return proc

    def events(self):
        result = []
        for path in (self.root / 'logs').glob('*.jsonl'):
            for line in path.read_text(encoding='utf-8').splitlines():
                try:
                    result.append(json.loads(line))
                except json.JSONDecodeError:
                    pass  # Concurrent append: retry on next sample.
        return result

    def wait(self, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.05)
        diagnostics = '\n'.join(p.read_text(errors='replace') for p in self.root.glob('process-*.txt'))
        self.fail('Timed out: ' + diagnostics)

    def starts(self):
        return [e for e in self.events() if e['event'] == 'api_start']

    def release_port(self):
        self.third_party.close()

    def tearDown(self):
        for p in self.processes:
            if p.poll() is None:
                p.kill()
            p.wait()
        # Only fixture children whose PID was recorded in this test's private directory.
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        fixture_pids = self.root / 'fixture-pids'
        pids = set(map(int, fixture_pids.read_text().splitlines())) if fixture_pids.exists() else set()
        for child_pid in pids:
            handle = kernel.OpenProcess(1, False, child_pid)
            if handle:
                kernel.TerminateProcess(handle, 0)
                kernel.CloseHandle(handle)
        for out in self.output:
            out.close()
        self.third_party.close()
        self.tmp.cleanup()

    def test_second_launch_during_recovery_does_not_initialize(self):
        self.release_port()
        first = self.launch('-Watch', '-Mode', 'fail', '-Lifetime', .2, '-Recovery', 4)
        self.wait(lambda: any(e['event'] == 'api_exit' for e in self.events()))
        second = self.launch('-Watch')
        self.assertEqual(second.wait(timeout=6), 0)
        self.assertIsNone(first.poll())
        self.assertEqual(len((self.root / 'initialized').read_text().splitlines()), 1)
        self.assertEqual(len(self.starts()), 1)

    def test_busy_third_party_is_never_killed_and_backs_off(self):
        self.third_party.listen()
        p = self.launch('-Watch', '-Conflict', 4)
        self.wait(lambda: any(e['event'] == 'conflict' for e in self.events()))
        time.sleep(.8)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.starts(), [])
        self.assertIsNone(p.poll())
        self.assertGreater(self.third_party.fileno(), 0)

    def test_normal_exit_has_pid_parent_utc_decimal_hex(self):
        self.release_port()
        p = self.launch('-Mode', 'exit', '-Lifetime', .2)
        self.assertEqual(p.wait(timeout=8), 0)
        events = self.events()
        self.assertEqual([e['event'] for e in events], ['api_start', 'api_exit'])
        end = events[-1]
        self.assertEqual(end['reason'], 'normal_exit')
        self.assertEqual(end['parent_pid'], p.pid)
        self.assertEqual(end['exit_decimal'], 0)
        self.assertEqual(end['exit_hex'], '0x00000000')
        self.assertTrue(end['utc'].endswith('Z'))
        self.assertEqual(set(end), {'utc', 'event', 'reason', 'supervisor_pid', 'api_pid', 'parent_pid', 'exit_decimal', 'exit_hex'})

    def test_bind_race_uses_conflict_delay(self):
        p = self.launch('-Watch', '-StartDelay', 1, '-Conflict', 4, '-Recovery', .1)
        self.wait(lambda: (self.root / 'starting').exists())
        self.third_party.listen()
        self.wait(lambda: any(e['event'] == 'api_exit' for e in self.events()))
        time.sleep(.6)
        self.assertIsNone(p.poll())
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual([e['reason'] for e in self.events() if e['event'] == 'api_exit'], ['bind_occupied'])

    def test_startup_code_three_without_listener_uses_short_recovery(self):
        self.release_port()
        self.launch('-Watch', '-Mode', 'startupfail', '-Lifetime', .1, '-Conflict', 4, '-Recovery', .1)
        self.wait(lambda: any(e['event'] == 'api_exit' for e in self.events()))
        self.wait(lambda: len(self.starts()) >= 2, timeout=2)
        self.assertTrue(all(e['reason'] == 'startup_failure' for e in self.events() if e['event'] == 'api_exit'))

    def assert_fixture_keeps_serving(self, proc):
        self.wait(lambda: (self.root / 'fixture-pids').exists())
        time.sleep(.5)  # Allow the supervisor to attempt the failing event write.
        self.assertIsNone(proc.poll(), 'Log failure terminated supervisor')
        with socket.create_connection(('127.0.0.1', self.port), timeout=1):
            pass  # Only the isolated fixture port; proves the child remains listening.
        candidate = self.launch('-Watch')
        self.assertEqual(candidate.wait(timeout=5), 0)
        self.assertIsNone(proc.poll())
        self.assertEqual(len((self.root / 'fixture-pids').read_text().splitlines()), 1)

    def test_unwritable_log_directory_does_not_stop_supervisor_or_api(self):
        self.release_port()
        (self.root / 'logs').write_text('file instead of directory')
        proc = self.launch('-Watch')
        self.assert_fixture_keeps_serving(proc)

    def test_unwritable_event_file_does_not_stop_supervisor_or_api(self):
        self.release_port()
        (self.root / 'logs').mkdir()
        proc = self.launch('-Watch', '-InitializeDelay', 1)
        # Directory in place of this writer's event file makes AppendAllText fail.
        (self.root / 'logs' / f'supervisor-{proc.pid}.jsonl').mkdir()
        self.assert_fixture_keeps_serving(proc)

    def test_rotation_failure_does_not_escape_logger(self):
        command = (
            "$ErrorActionPreference = 'Stop'; "
            f". '{HERE.parent / 'Api-Supervisor.ps1'}'; "
            f"$dir = '{self.root / 'logs'}'; [IO.Directory]::CreateDirectory($dir) | Out-Null; "
            "$path = Join-Path $dir ('supervisor-' + $PID + '.jsonl'); "
            "[IO.File]::WriteAllText($path, 'rotate'); "
            "$locked = [IO.File]::Open($path, 'Open', 'ReadWrite', 'None'); "
            "try { Write-ApiSupervisorEvent -Directory $dir -Event api_exit "
            "-Reason normal_exit -MaxBytes 1 } finally { $locked.Dispose() }; "
            "[IO.File]::WriteAllText((Join-Path $dir 'survived'), 'yes')"
        )
        subprocess.run(['powershell.exe', '-NoProfile', '-Command', command], check=True, capture_output=True)
        self.assertEqual((self.root / 'logs' / 'survived').read_text(), 'yes')

    def test_rotation_and_negative_exit_code(self):
        command = (
            f". '{HERE.parent / 'Api-Supervisor.ps1'}'; "
            f"1..8 | ForEach-Object {{ Write-ApiSupervisorEvent -Directory '{self.root / 'logs'}' "
            "-Event api_exit -Reason unexpected_exit -ChildId 123 -ExitCode -1073740791 -MaxBytes 1 }"
        )
        subprocess.run(['powershell.exe', '-NoProfile', '-Command', command], check=True, capture_output=True)
        files = list((self.root / 'logs').glob('*'))
        self.assertEqual(len(files), 4)
        for path in files:
            row = json.loads(path.read_text())
            self.assertEqual(row['exit_hex'], '0xC0000409')
            self.assertEqual(row['exit_decimal'], -1073740791)

    def test_abrupt_supervisor_exit_releases_mutex_without_killing_orphan(self):
        self.release_port()
        first = self.launch('-Watch')
        self.wait(lambda: len(self.starts()) == 1)
        time.sleep(.3)
        first.kill(); first.wait()
        second = self.launch('-Watch', '-Conflict', 4)
        self.wait(lambda: any(e['event'] == 'conflict' for e in self.events()))
        self.assertIsNone(second.poll())
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(len((self.root / 'initialized').read_text().splitlines()), 2)

    def test_authorized_replacement_releases_then_transfers_ownership(self):
        self.release_port()
        first = self.launch('-Watch')
        self.wait(lambda: len(self.starts()) == 1)
        second = self.launch('-Watch', '-ReplaceProcessId', self.starts()[0]['api_pid'])
        self.wait(lambda: len(self.starts()) == 2)
        self.assertEqual(first.wait(timeout=5), 0)
        self.assertIsNone(second.poll())
        self.assertEqual([e['reason'] for e in self.events() if e['event'] == 'api_exit'], ['replacement'])

    def test_wrong_replacement_target_does_not_stop_legitimate_child(self):
        self.release_port()
        first = self.launch('-Watch')
        self.wait(lambda: len(self.starts()) == 1)
        candidate = self.launch('-Watch', '-ReplaceProcessId', 2147483647)
        self.assertNotEqual(candidate.wait(timeout=6), 0)
        self.assertIsNone(first.poll())
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(len((self.root / 'initialized').read_text().splitlines()), 1)
        self.assertFalse(any(e['event'] == 'api_exit' for e in self.events()))

    def test_owner_exists_before_initialization_finishes(self):
        self.release_port()
        first = self.launch('-Watch', '-InitializeDelay', 3)
        self.wait(lambda: (self.root / 'initialized').exists())
        candidate = self.launch('-Watch')
        self.assertEqual(candidate.wait(timeout=6), 0)
        self.assertIsNone(first.poll())
        self.assertEqual(len((self.root / 'initialized').read_text().splitlines()), 1)


if __name__ == '__main__':
    unittest.main()
