"""Testes unitarios das protecoes e regras do ambiente de teste local (scripts/ci_local.py)."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import time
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
    def test_windows_socket_owner_without_command_line(self):
        from types import SimpleNamespace

        def runner(args, **kwargs):
            if args[-1] == 'TCP':
                out = ' TCP 127.0.0.1:8765 0.0.0.0:0 LISTENING 42\n'
            else:
                out = ' UDP 0.0.0.0:55555 *:* 42\n UDP 0.0.0.0:9999 *:* 43\n'
            return SimpleNamespace(returncode=0, stdout=out)

        self.assertEqual(ci_local._windows_agent_sockets(runner),
                         {'available': True, 'pid': 42, 'udp': 1})

    def test_windows_socket_owner_ambiguous_fails_closed(self):
        from types import SimpleNamespace
        def runner(args, **kwargs):
            return SimpleNamespace(returncode=0, stdout=(
                ' TCP 127.0.0.1:8765 0.0.0.0:0 LISTENING 42\n'
                ' TCP [::1]:8765 [::]:0 LISTENING 43\n' if args[-1] == 'TCP' else ''))
        self.assertFalse(ci_local._windows_agent_sockets(runner)['available'])

    def test_windows_socket_failure_keeps_agent_unidentified(self):
        from types import SimpleNamespace
        def runner(args, **kwargs):
            return SimpleNamespace(returncode=1, stdout='')
        self.assertFalse(ci_local._windows_agent_sockets(runner)['available'])

    def test_listener_pid_requires_confirmed_agent_identity(self):
        proc = {'available': True, 'streaming_processes': [], 'agent_pids': [42],
                'consoleagent_udp_sockets': 0, 'cmdline_readable': False,
                'udp_inspected': True, 'agent_pid_source': 'listener'}
        kwargs = dict(http_probe=lambda url: True, nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 0},
                      proc_probe=lambda: proc,
                      log_probe=lambda: {'available': True, 'active_log_sessions': 0})
        self.assertEqual(ci_local.check_active_game_session(**kwargs, identity_probe=lambda: False).status, 'unknown')
        self.assertEqual(ci_local.check_active_game_session(**kwargs, identity_probe=lambda: True).status, 'idle')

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

    def test_active_when_nvenc_or_streaming_or_log_or_udp_active(self):
        base_proc = {
            'available': True, 'streaming_processes': [], 'agent_pids': [123],
            'consoleagent_udp_sockets': 0, 'cmdline_readable': True, 'udp_inspected': True,
        }
        cases = [
            (
                {'available': True, 'nvenc_sessions': 1, 'nvenc_util_pct': 20.0},
                dict(base_proc),
                {'available': True, 'active_log_sessions': 0, 'recent_video_metrics': False},
            ),
            (
                {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
                {**base_proc, 'streaming_processes': [{'pid': 9, 'name': 'chiaki.exe'}]},
                {'available': True, 'active_log_sessions': 0, 'recent_video_metrics': False},
            ),
            (
                {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
                {**base_proc, 'consoleagent_udp_sockets': 2},
                {'available': True, 'active_log_sessions': 0, 'recent_video_metrics': False},
            ),
            (
                {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
                dict(base_proc),
                {'available': True, 'active_log_sessions': 1, 'active_consoles': ['c1'], 'recent_video_metrics': False},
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

        # Uma resposta atrasada da sessao antiga nunca encerra a nova no verificador.
        stale = (active_tail.replace('session=s1', 'session=s2')
                 + 'event=stop.finished console_id=c1 session=s1 result=ok\n')
        self.assertEqual(ci_local._parse_agent_log_events(stale)[0], {'c1'})
        unknown_close = (active_tail + 'event=stop.finished console_id=c1 session=- result=ok\n')
        self.assertEqual(ci_local._parse_agent_log_events(unknown_close)[0], {'c1'})

    def test_agent_log_scan_reads_entire_file_past_500_lines_and_rotated_backups(self):
        """Ressalva B: sessao aberta antes de >500 linhas, >6h ou em arquivo rotacionado (.1/.2) nao pode sumir."""
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            filler = '2026-12-20 12:10:00 INFO heartbeat ok\n' * 800
            rot2 = log_dir / 'agent-20261220-100000.log.2'
            rot1 = log_dir / 'agent-20261220-100000.log.1'
            cur = log_dir / 'agent-20261220-100000.log'
            rot2.write_text(
                '2026-12-20 10:01:00 INFO event=session.started console_id=c_rot slug=jogo reservation=r1 session=s1 result=active\n'
                + filler,
                encoding='utf-8',
            )
            rot1.write_text(filler, encoding='utf-8')
            cur.write_text(filler, encoding='utf-8')
            # Simula log sem escrita ha mais de 7 horas (nao pode declarar ocioso por idade)
            old_ts = time.time() - 7 * 3600
            for p in (rot2, rot1, cur):
                os.utime(p, (old_ts, old_ts))

            res = ci_local._probe_agent_logs_readonly(log_dir)
            self.assertTrue(res['available'])
            self.assertEqual(res['active_log_sessions'], 1)
            self.assertEqual(res['active_consoles'], ['c_rot'])
            self.assertEqual(res['log_files_scanned'], [rot2.name, rot1.name, cur.name])

            # Ao fechar a sessao no log atual, volta a 0
            with cur.open('a', encoding='utf-8') as fh:
                fh.write('2026-12-20 18:00:00 INFO event=stop.finished console_id=c_rot slug=jogo reservation=r1 session=s1 result=ok\n')
            res2 = ci_local._probe_agent_logs_readonly(log_dir)
            self.assertEqual(res2['active_log_sessions'], 0)
            self.assertEqual(res2['active_consoles'], [])

    def test_metrics_use_line_time_not_file_modification(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'agent-20261220-100000.log'
            old = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() - 120))
            recent = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(time.time() - 3))
            log.write_text(f'{old} INFO video_metrics antigos\n', encoding='utf-8')
            self.assertFalse(ci_local._probe_agent_logs_readonly(Path(tmp))['recent_video_metrics'])
            log.write_text(f'{recent} INFO video_metrics recentes\n', encoding='utf-8')
            self.assertTrue(ci_local._probe_agent_logs_readonly(Path(tmp))['recent_video_metrics'])
            log.write_text('INFO video_metrics sem horario\n', encoding='utf-8')
            self.assertTrue(ci_local._probe_agent_logs_readonly(Path(tmp))['recent_video_metrics'])
            log.write_text('2026-99-99 99:00:00 INFO video_metrics invalido\n', encoding='utf-8')
            self.assertTrue(ci_local._probe_agent_logs_readonly(Path(tmp))['recent_video_metrics'])

    def test_time_only_metrics_require_unambiguous_current_log_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = time.strftime('%H:%M:%S', time.localtime(time.time() - 120))
            today = time.strftime('%Y%m%d')
            log = Path(tmp) / f'agent-{today}-000000.log'
            log.write_text(f'{old} [INFO] video_metrics antigo\n', encoding='utf-8')
            # Em virada de dia o horário parece futuro: continua fechado.
            expected = old > time.strftime('%H:%M:%S')
            self.assertEqual(ci_local._probe_agent_logs_readonly(Path(tmp))['recent_video_metrics'], expected)
            log.rename(Path(tmp) / 'agent-20000101-000000.log')
            self.assertTrue(ci_local._probe_agent_logs_readonly(Path(tmp))['recent_video_metrics'])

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

    def test_enforce_refuses_active_before_start_and_pauses_between_stages(self):
        ok, _, st = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=lambda: ci_local.SessionCheckResult('active', ['session.started']),
        )
        self.assertFalse(ok)
        self.assertEqual(st, 'active')

        states = iter([
            ci_local.SessionCheckResult('active', ['NVENC ativo']),
            ci_local.SessionCheckResult('idle', []),
        ])
        sleeps = []
        ok_pause, _, st_pause = ci_local.enforce_session_guard(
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
        self.assertEqual(st_pause, 'idle')
        self.assertEqual(sleeps, [1])

    def test_enforce_requires_explicit_confirmation_when_unknown(self):
        unknown = lambda: ci_local.SessionCheckResult('unknown', ['sem log'])
        # Nao interativo sem flag: recusa
        ok, _, st = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=unknown, is_tty=False,
        )
        self.assertFalse(ok)
        self.assertEqual(st, 'unknown')
        # Interativo com resposta diferente de CONFIRMAR: recusa
        ok2, _, st2 = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=unknown, is_tty=True, input_fn=lambda _: 'sim',
        )
        self.assertFalse(ok2)
        self.assertEqual(st2, 'unknown')
        # Interativo digitando CONFIRMAR: aceita
        ok3, confirmed, _ = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=False, allow_pause=False,
            checker=unknown, is_tty=True, input_fn=lambda _: 'CONFIRMAR',
        )
        self.assertTrue(ok3)
        self.assertTrue(confirmed)
        # Flag explicita: aceita
        ok4, confirmed4, _ = ci_local.enforce_session_guard(
            stage_label='inicio', before_start=True, confirm_unverified=True, allow_pause=False,
            checker=unknown, is_tty=False,
        )
        self.assertTrue(ok4)
        self.assertTrue(confirmed4)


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

    def test_sanitize_pip_freeze_strips_urls(self):
        raw = 'pycryptodomex==3.23.0\nsecret-pkg @ https://user:pass@example.com/pkg.whl\npytest==8.3.4\n'
        self.assertEqual(ci_local.sanitize_pip_freeze(raw), 'pycryptodomex==3.23.0\npytest==8.3.4\n')

    def test_summary_never_marks_not_covered_as_passed_and_returns_expected_codes(self):
        results_ok = [
            ci_local.StageResult('unit', 'Unitarios', ci_local.STATUS_PASS, 10.0, tests_total=50, tests_failed=0, tests_skipped=2),
            ci_local.StageResult('fec_jerasure', 'FEC libJerasure', ci_local.STATUS_NOT_COVERED, 0.0, detail='Linux only'),
        ]
        buf = io.StringIO()
        with patch('sys.stdout', buf):
            code_ok = ci_local.print_summary(results_ok, 10.0, 55495)
        self.assertEqual(code_ok, ci_local.EXIT_OK)
        out_text = buf.getvalue()
        self.assertIn('NAO COBERTA', out_text)
        self.assertIn('Passou: 1 | Falhou: 0 | Nao coberta: 1', out_text)

        results_fail = [
            *results_ok,
            ci_local.StageResult('frontend_build', 'Frontend build', ci_local.STATUS_FAIL, 5.0),
        ]
        self.assertEqual(ci_local.print_summary(results_fail, 15.0, 55495), ci_local.EXIT_TEST_FAILED)

        # Falha real seguida de cancelamento por sessao ativa ainda sai como EXIT_TEST_FAILED (1)
        results_fail_and_cancel = [
            ci_local.StageResult('unit', 'Unitarios', ci_local.STATUS_FAIL, 10.0),
            ci_local.StageResult('integration_1', 'Integracao', ci_local.STATUS_CANCELLED, 0.0, detail='sessao ativa'),
        ]
        self.assertEqual(ci_local.print_summary(results_fail_and_cancel, 10.0, 55495), ci_local.EXIT_TEST_FAILED)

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
