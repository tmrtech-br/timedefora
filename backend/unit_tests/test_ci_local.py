"""Testes unitarios das protecoes e regras do ambiente de teste local (scripts/ci_local.py)."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / 'scripts' / 'ci_local.py'

_SPEC = importlib.util.spec_from_file_location('ci_local', SCRIPT_PATH)
assert _SPEC and _SPEC.loader
ci_local = importlib.util.module_from_spec(_SPEC)
sys.modules['ci_local'] = ci_local
_SPEC.loader.exec_module(ci_local)


class SafetyGuardsTests(unittest.TestCase):
    def test_forbidden_ports_are_rejected(self):
        for port in (8000, 8765, 8770, 5432, 5433):
            with self.assertRaises(ValueError):
                ci_local.validate_port(port)
        self.assertEqual(ci_local.validate_port(55495), 55495)

    def test_production_repo_and_tdf_dir_are_rejected_cross_platform(self):
        # Caminhos Windows (devem ser recusados tanto no Windows quanto no CI Linux)
        with self.assertRaises(RuntimeError):
            ci_local.assert_safe_paths(r'E:\LocadoraOnline\locaplay', r'C:\Temp\TimedeforaTest')
        with patch.dict('os.environ', {'LOCALAPPDATA': r'C:\Users\fake\AppData\Local'}):
            with self.assertRaises(RuntimeError):
                ci_local.assert_safe_paths(
                    r'E:\LocadoraOnline\_worktrees\teste',
                    r'C:\Users\fake\AppData\Local\Timedefora',
                )
            with self.assertRaises(RuntimeError):
                ci_local.assert_safe_paths(
                    r'E:\LocadoraOnline\_worktrees\teste',
                    r'C:\Users\fake\AppData\Local\Timedefora\sub',
                )
            ci_local.assert_safe_paths(
                r'E:\LocadoraOnline\_worktrees\teste',
                r'C:\Users\fake\AppData\Local\TimedeforaTest',
            )
        # Caminhos POSIX equivalentes
        with patch.dict('os.environ', {'LOCALAPPDATA': '/home/fake/.local/share'}):
            with self.assertRaises(RuntimeError):
                ci_local.assert_safe_paths('/srv/locaplay', '/tmp/timedefora-test')
            with self.assertRaises(RuntimeError):
                ci_local.assert_safe_paths('/srv/worktrees/t1', '/home/fake/.local/share/Timedefora/diag')
            ci_local.assert_safe_paths('/srv/worktrees/t1', '/home/fake/.local/share/TimedeforaTest')

    def test_sanitized_env_strips_secrets_and_redirects_appdata_to_run_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_env = Path(tmp) / 'run-env'
            fake_env = {
                'PATH': '/usr/bin',
                'LOCALAPPDATA': r'C:\Users\prod\AppData\Local',
                'APPDATA': r'C:\Users\prod\AppData\Roaming',
                'DATABASE_URL': 'postgresql://prod-secret',
                'SUPABASE_SERVICE_ROLE_KEY': 'secret-role',
                'MP_ACCESS_TOKEN': 'mp-secret',
                'SMTP_PASSWORD': 'mail-secret',
                'GH_TOKEN': 'gh-secret',
            }
            with patch.dict('os.environ', fake_env, clear=True):
                clean = ci_local.sanitized_base_env(
                    {'TEST_DATABASE_URL': 'postgresql://127.0.0.1:55495/locaplay_test'},
                    run_env_dir=run_env,
                )
            self.assertNotIn('DATABASE_URL', clean)
            self.assertNotIn('SUPABASE_SERVICE_ROLE_KEY', clean)
            self.assertNotIn('MP_ACCESS_TOKEN', clean)
            self.assertNotIn('SMTP_PASSWORD', clean)
            self.assertNotIn('GH_TOKEN', clean)
            self.assertNotIn('APP_ENV', clean)
            self.assertEqual(clean['LOCALAPPDATA'], str(run_env / 'localappdata'))
            self.assertEqual(clean['APPDATA'], str(run_env / 'appdata'))
            self.assertEqual(clean['TEMP'], str(run_env / 'tmp'))
            self.assertEqual(clean['TMP'], str(run_env / 'tmp'))
            self.assertTrue((run_env / 'localappdata').is_dir())
            self.assertTrue((run_env / 'appdata').is_dir())

    def test_linked_games_diag_writes_only_inside_redirected_run_dir(self):
        """Prova do critico #1: linked_games._save_diagnostic_frame nunca grava no LOCALAPPDATA real."""
        from PIL import Image
        from consoleagent import linked_games

        with tempfile.TemporaryDirectory() as tmp:
            real_prod = Path(tmp) / 'real-localappdata'
            run_env = Path(tmp) / 'run-env'
            real_diag = real_prod / 'Timedefora' / 'diag'
            real_diag.mkdir(parents=True)
            sentinel = real_diag / 'tela-nao-reconhecida-20260101-000000.png'
            sentinel.write_bytes(b'sentinel-producao')

            with patch.dict('os.environ', {'LOCALAPPDATA': str(real_prod)}, clear=False):
                isolated_env = ci_local.sanitized_base_env(run_env_dir=run_env)
            with patch.dict('os.environ', isolated_env, clear=True):
                linked_games._save_diagnostic_frame(Image.new('RGB', (4, 4), (1, 2, 3)))

            # Producao intacta; escrita ocorreu apenas na pasta da rodada
            self.assertEqual(list(real_diag.iterdir()), [sentinel])
            self.assertEqual(sentinel.read_bytes(), b'sentinel-producao')
            isolated_diag = run_env / 'localappdata' / 'Timedefora' / 'diag'
            self.assertEqual(len(list(isolated_diag.glob('tela-nao-reconhecida-*.png'))), 1)


class SessionGuardTests(unittest.TestCase):
    def test_idle_when_all_probes_clean(self):
        res = ci_local.check_active_game_session(
            http_probe=lambda url: True,
            nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
            proc_probe=lambda: {
                'available': True, 'streaming_processes': [], 'agent_pids': [123],
                'consoleagent_udp_sockets': 0, 'cmdline_readable': True, 'udp_inspected': True,
            },
            log_probe=lambda: {'available': True, 'active_log_sessions': 0, 'recent_video_metrics': False},
        )
        self.assertEqual(res.status, 'idle')
        self.assertTrue(res.prod_running)

    def test_real_agent_log_events_open_and_close_sessions(self):
        # Eventos reais emitidos por runtime.py e server.py
        active_tail = (
            '2026-12-20 12:00:01 INFO event=connection.requested console_id=c1 slug=jogo reservation=r1 session=s1 result=\n'
            '2026-12-20 12:00:05 INFO event=session.started console_id=c1 slug=jogo reservation=r1 session=s1 result=active\n'
        )
        consoles, has_vm = ci_local._parse_agent_log_events(active_tail)
        self.assertEqual(consoles, {'c1'})
        self.assertFalse(has_vm)

        closed_tail = (
            active_tail
            + '2026-12-20 12:30:00 INFO event=stop.finished console_id=c1 slug=jogo reservation=r1 session=s1 result=ok\n'
        )
        consoles2, _ = ci_local._parse_agent_log_events(closed_tail)
        self.assertEqual(consoles2, set())

        # stop.finished recusado NAO fecha a sessao
        refused_tail = (
            active_tail
            + '2026-12-20 12:30:00 INFO event=stop.finished console_id=c1 slug=jogo reservation=r1 session=s1 result=refused\n'
        )
        consoles3, _ = ci_local._parse_agent_log_events(refused_tail)
        self.assertEqual(consoles3, {'c1'})

    def test_fail_closed_unknown_when_cmdline_udp_or_logs_unavailable_with_agent_up(self):
        # 1) Agente responde em 8765, mas CommandLine/PID nao foi lido (nao pode dar idle!)
        res1 = ci_local.check_active_game_session(
            http_probe=lambda url: True,
            nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 0},
            proc_probe=lambda: {
                'available': True, 'streaming_processes': [], 'agent_pids': [],
                'consoleagent_udp_sockets': 0, 'cmdline_readable': False, 'udp_inspected': True,
            },
            log_probe=lambda: {'available': True, 'active_log_sessions': 0, 'recent_video_metrics': False},
        )
        self.assertEqual(res1.status, 'unknown')

        # 2) Agente ativo, NVENC=0 (passthrough!), mas logs indisponiveis -> DEVE ser unknown!
        res2 = ci_local.check_active_game_session(
            http_probe=lambda url: True,
            nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 0},
            proc_probe=lambda: {
                'available': True, 'streaming_processes': [], 'agent_pids': [99],
                'consoleagent_udp_sockets': 0, 'cmdline_readable': True, 'udp_inspected': True,
            },
            log_probe=lambda: {'available': False, 'reason': 'sem permissao'},
        )
        self.assertEqual(res2.status, 'unknown')

        # 3) Agente ativo, mas sockets UDP nao foram inspecionados -> DEVE ser unknown!
        res3 = ci_local.check_active_game_session(
            http_probe=lambda url: True,
            nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 0},
            proc_probe=lambda: {
                'available': True, 'streaming_processes': [], 'agent_pids': [99],
                'consoleagent_udp_sockets': 0, 'cmdline_readable': True, 'udp_inspected': False,
            },
            log_probe=lambda: {'available': True, 'active_log_sessions': 0, 'recent_video_metrics': False},
        )
        self.assertEqual(res3.status, 'unknown')

    def test_run_tracked_interrupts_only_own_subprocess_when_session_starts_mid_stage(self):
        tracker = ci_local.ProcessTracker()
        calls = {'n': 0}

        def checker():
            calls['n'] += 1
            if calls['n'] >= 2:
                return ci_local.SessionCheckResult('active', ['event=session.started (c1)'])
            return ci_local.SessionCheckResult('idle', [])

        out = ci_local.run_tracked(
            [sys.executable, '-c', 'import time; time.sleep(30)'],
            ROOT,
            ci_local.sanitized_base_env(),
            tracker,
            stage_label='integracao',
            checker=checker,
            during_poll_seconds=0.2,
        )
        self.assertEqual(out.interrupted_reason, 'active')
        self.assertIsNone(out.returncode)
        self.assertEqual(tracker._procs, [])

    def test_enforce_refuses_active_before_start_and_requires_confirmation_when_unknown(self):
        ok, _, st = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=lambda: ci_local.SessionCheckResult('active', ['session.started']),
        )
        self.assertFalse(ok)
        self.assertEqual(st, 'active')

        unknown = lambda: ci_local.SessionCheckResult('unknown', ['sem log'])
        ok2, _, st2 = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=unknown, is_tty=False,
        )
        self.assertFalse(ok2)
        self.assertEqual(st2, 'unknown')

        ok3, confirmed, _ = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=unknown, is_tty=True, input_fn=lambda _: 'CONFIRMAR',
        )
        self.assertTrue(ok3)
        self.assertTrue(confirmed)


class PostgresVersionShaAndCliTests(unittest.TestCase):
    def test_pg_major_requires_16(self):
        self.assertEqual(ci_local.parse_pg_major('postgres (PostgreSQL) 16.11'), 16)
        self.assertEqual(ci_local.parse_pg_major('postgres (PostgreSQL) 18.1'), 18)
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / 'pg18'
            fake_bin.mkdir()
            with patch.object(ci_local, '_is_valid_pg_bin', return_value=True), \
                    patch.object(ci_local, '_pg_version_of', return_value='postgres (PostgreSQL) 18.1'):
                with self.assertRaisesRegex(RuntimeError, 'PostgreSQL 16 obrigatorio'):
                    ci_local.find_or_install_pg_bin(Path(tmp), explicit=str(fake_bin), allow_download=False)

    def test_verify_sha256_file_accepts_match_and_rejects_tamper(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / 'pg.zip'
            payload = b'fake-postgres-archive'
            f.write_bytes(payload)
            good = hashlib.sha256(payload).hexdigest()
            self.assertEqual(ci_local.verify_sha256_file(f, good), good)
            with self.assertRaisesRegex(RuntimeError, 'SHA-256 divergente'):
                ci_local.verify_sha256_file(f, '0' * 64)

    def test_only_empty_or_commas_is_rejected(self):
        with self.assertRaises(ValueError):
            ci_local.parse_only_groups(',')
        with self.assertRaises(ValueError):
            ci_local.parse_only_groups(' , , ')
        with self.assertRaises(ValueError):
            ci_local.parse_only_groups('invalido')
        self.assertEqual(ci_local.parse_only_groups('unit, frontend'), {'unit', 'frontend'})

    def test_integration_shards_partition_all_files_without_gaps(self):
        all_files = sorted(
            str(p.relative_to(ROOT).as_posix())
            for p in (ROOT / 'backend' / 'tests').glob('test_*.py')
        )
        combined = []
        for shard in (1, 2, 3):
            combined.extend(ci_local.select_integration_shards(ROOT, shard, 3))
        self.assertEqual(sorted(combined), all_files)
        self.assertEqual(len(combined), len(set(combined)))

    def test_filter_agent_requirements_keeps_cryptodome_and_drops_windows_drivers(self):
        filtered = ci_local.filter_agent_requirements(ROOT / 'agent' / 'requirements.txt')
        self.assertIn('pycryptodomex', filtered)
        self.assertNotIn('vgamepad', filtered)
        self.assertNotIn('pycaw', filtered)

    def test_summary_distinguishes_ctrl_c_from_active_session_and_unverified(self):
        self.assertEqual(
            ci_local.print_summary(
                [ci_local.StageResult('interrupted', 'Ctrl+C', ci_local.STATUS_INTERRUPTED)], 1.0, None
            ),
            ci_local.EXIT_INTERRUPTED,
        )
        self.assertEqual(
            ci_local.print_summary(
                [ci_local.StageResult('unit', 'Unitarios', ci_local.STATUS_CANCELLED, detail='sessao ativa')], 1.0, None
            ),
            ci_local.EXIT_ACTIVE_SESSION,
        )
        self.assertEqual(
            ci_local.print_summary(
                [ci_local.StageResult('unit', 'Unitarios', ci_local.STATUS_CANCELLED, detail='verificacao indisponivel')], 1.0, None
            ),
            ci_local.EXIT_UNVERIFIED_SESSION,
        )


if __name__ == '__main__':
    unittest.main()
