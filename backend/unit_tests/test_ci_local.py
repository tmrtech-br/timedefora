"""Testes unitarios das protecoes e regras do ambiente de teste local (scripts/ci_local.py)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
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

    def test_production_repo_and_tdf_dir_are_rejected(self):
        with self.assertRaises(RuntimeError):
            ci_local.assert_safe_paths(Path(r'E:\LocadoraOnline\locaplay'), Path(r'C:\Temp\TimedeforaTest'))
        with patch.dict('os.environ', {'LOCALAPPDATA': r'C:\Users\fake\AppData\Local'}):
            with self.assertRaises(RuntimeError):
                ci_local.assert_safe_paths(
                    Path(r'E:\LocadoraOnline\_worktrees\teste'),
                    Path(r'C:\Users\fake\AppData\Local\Timedefora'),
                )
            with self.assertRaises(RuntimeError):
                ci_local.assert_safe_paths(
                    Path(r'E:\LocadoraOnline\_worktrees\teste'),
                    Path(r'C:\Users\fake\AppData\Local\Timedefora\sub'),
                )
            # Caminho isolado valido nao levanta erro
            ci_local.assert_safe_paths(
                Path(r'E:\LocadoraOnline\_worktrees\teste'),
                Path(r'C:\Users\fake\AppData\Local\TimedeforaTest'),
            )

    def test_sanitized_env_strips_production_secrets(self):
        fake_env = {
            'PATH': '/usr/bin',
            'DATABASE_URL': 'postgresql://prod-secret',
            'SUPABASE_SERVICE_ROLE_KEY': 'secret-role',
            'MP_ACCESS_TOKEN': 'mp-secret',
            'SMTP_PASSWORD': 'mail-secret',
            'GH_TOKEN': 'gh-secret',
        }
        with patch.dict('os.environ', fake_env, clear=True):
            clean = ci_local.sanitized_base_env({'TEST_DATABASE_URL': 'postgresql://127.0.0.1:55495/locaplay_test'})
        self.assertNotIn('DATABASE_URL', clean)
        self.assertNotIn('MP_ACCESS_TOKEN', clean)
        self.assertNotIn('SMTP_PASSWORD', clean)
        self.assertNotIn('GH_TOKEN', clean)
        self.assertEqual(clean['SUPABASE_SERVICE_ROLE_KEY'], '')
        self.assertEqual(clean['PAYMENT_PROVIDER'], 'simulated')
        self.assertEqual(clean['TEST_DATABASE_URL'], 'postgresql://127.0.0.1:55495/locaplay_test')


class SessionGuardTests(unittest.TestCase):
    def test_idle_when_all_probes_clean(self):
        res = ci_local.check_active_game_session(
            http_probe=lambda url: True,
            nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
            proc_probe=lambda: {'available': True, 'streaming_processes': [], 'agent_pids': [123], 'consoleagent_udp_sockets': 0},
            log_probe=lambda: {'available': True, 'active_log_sessions': 0},
        )
        self.assertEqual(res.status, 'idle')
        self.assertTrue(res.prod_running)

    def test_active_when_nvenc_or_streaming_or_log_or_udp_active(self):
        cases = [
            (
                {'available': True, 'nvenc_sessions': 1, 'nvenc_util_pct': 20.0},
                {'available': True, 'streaming_processes': [], 'agent_pids': [123], 'consoleagent_udp_sockets': 0},
                {'available': True, 'active_log_sessions': 0},
            ),
            (
                {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
                {'available': True, 'streaming_processes': [{'pid': 9, 'name': 'chiaki.exe'}], 'agent_pids': [], 'consoleagent_udp_sockets': 0},
                {'available': True, 'active_log_sessions': 0},
            ),
            (
                {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
                {'available': True, 'streaming_processes': [], 'agent_pids': [123], 'consoleagent_udp_sockets': 2},
                {'available': True, 'active_log_sessions': 0},
            ),
            (
                {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
                {'available': True, 'streaming_processes': [], 'agent_pids': [123], 'consoleagent_udp_sockets': 0},
                {'available': True, 'active_log_sessions': 1},
            ),
        ]
        for gpu, proc, logs in cases:
            res = ci_local.check_active_game_session(
                http_probe=lambda url: True,
                nvidia_probe=lambda g=gpu: g,
                proc_probe=lambda p=proc: p,
                log_probe=lambda l=logs: l,
            )
            self.assertEqual(res.status, 'active')
            self.assertTrue(res.reasons)

    def test_unknown_when_verification_impossible(self):
        # Producao rodando, mas nvidia-smi e logs indisponiveis
        res = ci_local.check_active_game_session(
            http_probe=lambda url: True,
            nvidia_probe=lambda: {'available': False, 'reason': 'ausente'},
            proc_probe=lambda: {'available': True, 'streaming_processes': [], 'agent_pids': [10], 'consoleagent_udp_sockets': 0},
            log_probe=lambda: {'available': False, 'reason': 'sem permissao'},
        )
        self.assertEqual(res.status, 'unknown')

        # Inspecao de processos falhou
        res2 = ci_local.check_active_game_session(
            http_probe=lambda url: False,
            nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 0},
            proc_probe=lambda: {'available': False, 'reason': 'erro'},
            log_probe=lambda: {'available': False, 'reason': 'ausente'},
        )
        self.assertEqual(res2.status, 'unknown')

    def test_enforce_refuses_active_before_start_and_pauses_between_stages(self):
        ok, _ = ci_local.enforce_session_guard(
            stage_label='inicio',
            before_start=True,
            confirm_unverified=False,
            allow_pause=False,
            checker=lambda: ci_local.SessionCheckResult('active', ['NVENC ativo']),
        )
        self.assertFalse(ok)

        states = iter([
            ci_local.SessionCheckResult('active', ['NVENC ativo']),
            ci_local.SessionCheckResult('idle', []),
        ])
        sleeps = []
        ok_pause, _ = ci_local.enforce_session_guard(
            stage_label='integracao',
            before_start=False,
            confirm_unverified=False,
            allow_pause=True,
            pause_poll_seconds=1,
            pause_timeout_seconds=10,
            checker=lambda: next(states),
            sleep_fn=sleeps.append,
        )
        self.assertTrue(ok_pause)
        self.assertEqual(sleeps, [1])

    def test_enforce_requires_explicit_confirmation_when_unknown(self):
        unknown = lambda: ci_local.SessionCheckResult('unknown', ['sem nvidia-smi'])
        # Nao interativo sem flag: recusa
        ok, _ = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=unknown, is_tty=False,
        )
        self.assertFalse(ok)
        # Interativo com resposta diferente de CONFIRMAR: recusa
        ok2, _ = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=unknown, is_tty=True, input_fn=lambda _: 'sim',
        )
        self.assertFalse(ok2)
        # Interativo digitando CONFIRMAR: aceita
        ok3, confirmed = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=unknown, is_tty=True, input_fn=lambda _: 'CONFIRMAR',
        )
        self.assertTrue(ok3)
        self.assertTrue(confirmed)
        # Flag explicita: aceita
        ok4, _ = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=True, allow_pause=False,
            checker=unknown, is_tty=False,
        )
        self.assertTrue(ok4)


class RequirementsShardsAndSummaryTests(unittest.TestCase):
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

    def test_sanitize_pip_freeze_strips_urls(self):
        raw = 'pycryptodomex==3.23.0\nsecret-pkg @ https://user:pass@example.com/pkg.whl\npytest==8.3.4\n'
        self.assertEqual(ci_local.sanitize_pip_freeze(raw), 'pycryptodomex==3.23.0\npytest==8.3.4\n')

    def test_summary_never_marks_not_covered_as_passed_and_returns_expected_codes(self):
        results_ok = [
            ci_local.StageResult('unit', 'Unitarios', ci_local.STATUS_PASS, 10.0, tests_total=50, tests_failed=0, tests_skipped=2),
            ci_local.StageResult('fec_jerasure', 'FEC libJerasure', ci_local.STATUS_NOT_COVERED, 0.0, detail='Linux only'),
        ]
        self.assertEqual(ci_local.print_summary(results_ok, 10.0, 55495), ci_local.EXIT_OK)

        results_fail = [
            *results_ok,
            ci_local.StageResult('frontend_build', 'Frontend build', ci_local.STATUS_FAIL, 5.0),
        ]
        self.assertEqual(ci_local.print_summary(results_fail, 15.0, 55495), ci_local.EXIT_TEST_FAILED)


if __name__ == '__main__':
    unittest.main()
