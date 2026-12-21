"""Testes unitários do supervisor de testes locais do painel (card 451)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import psutil
import pytest

from painel import test_supervisor
from painel.test_supervisor import (
    EXIT_ACTIVE_SESSION,
    EXIT_UNVERIFIED_SESSION,
    MAX_LOG_LINES,
    STAGES,
    GuardResult,
    TestSupervisor,
    _normalize_guard,
    check_trusted_game_session,
    load_trusted_session_checker,
    validate_worktree,
)


def _make_worktree(tmp_path: Path, name: str = 'wt-card451') -> tuple[Path, Path]:
    allowed = tmp_path / '_worktrees'
    wt = allowed / name
    (wt / 'scripts').mkdir(parents=True)
    (wt / '.git').write_text('gitdir: ../.git/worktrees/' + name, encoding='utf-8')
    (wt / 'scripts' / 'ci_local.py').write_text('# stub\n', encoding='utf-8')
    return wt, allowed


def _wait_until(pred, timeout: float = 4.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError('Condição não atingida dentro do tempo esperado.')


class FakeProc:
    """Subprocesso controlado em memória (sem PID real do SO)."""

    def __init__(self, *, lines: list[str] | None = None, rc: int = 0, gate: threading.Event | None = None):
        self.pid = -1
        self._rc = rc
        self._gate = gate
        self._done = threading.Event()
        self.terminated = False
        self.killed = False
        self._output = list(lines or [])
        self.stdout = self._iter_lines()
        if gate is None:
            self._done.set()

    def _iter_lines(self):
        for ln in self._output:
            yield ln
        if self._gate is not None:
            self._gate.wait(timeout=5.0)
        self._done.set()

    def poll(self):
        if self.terminated or self.killed:
            return self._rc if self._rc != 0 else -15
        if self._gate is not None and not self._gate.is_set():
            return None
        return self._rc if self._done.is_set() else None

    def terminate(self):
        self.terminated = True
        if self._gate is not None:
            self._gate.set()
        self._done.set()

    def kill(self):
        self.killed = True
        self.terminate()

    def wait(self, timeout=None):
        self._done.wait(timeout=timeout)
        return self.poll()


def test_a2_validate_worktree_enforces_allowlist_and_blocks_traversal_unc_junction_and_prod_subfolders(tmp_path):
    wt, allowed = _make_worktree(tmp_path)
    assert validate_worktree(wt, allowed_root=allowed) == wt.resolve()

    # Pasta de produção direta e subpasta dentro de locaplay
    prod = tmp_path / 'locaplay'
    (prod / 'scripts').mkdir(parents=True)
    (prod / '.git').mkdir()
    (prod / 'scripts' / 'ci_local.py').write_text('# prod\n', encoding='utf-8')
    with pytest.raises(ValueError, match='produção'):
        validate_worktree(prod, allowed_root=allowed)

    prod_sub = tmp_path / 'locaplay' / 'sub' / 'wt'
    (prod_sub / 'scripts').mkdir(parents=True)
    (prod_sub / '.git').mkdir()
    (prod_sub / 'scripts' / 'ci_local.py').write_text('# prod sub\n', encoding='utf-8')
    with pytest.raises(ValueError, match='produção'):
        validate_worktree(prod_sub, allowed_root=allowed)

    # Fora da pasta permitida (mesmo sendo repo válido)
    outside = tmp_path / 'outro-repo'
    (outside / 'scripts').mkdir(parents=True)
    (outside / '.git').mkdir()
    (outside / 'scripts' / 'ci_local.py').write_text('# fora\n', encoding='utf-8')
    with pytest.raises(ValueError, match='fora da pasta permitida'):
        validate_worktree(outside, allowed_root=allowed)

    # A própria pasta raiz _worktrees não é um worktree filho
    with pytest.raises(ValueError, match='fora da pasta permitida'):
        validate_worktree(allowed, allowed_root=allowed)

    # Path traversal com ".."
    with pytest.raises(ValueError, match='Traversal'):
        validate_worktree(str(allowed / '..' / 'outro-repo'), allowed_root=allowed)

    # Caminho UNC
    with pytest.raises(ValueError, match='UNC'):
        validate_worktree(r'\\servidor\compartilhamento\wt', allowed_root=allowed)

    # Caminho relativo e inexistente
    with pytest.raises(ValueError, match='absoluto'):
        validate_worktree('relativo/wt', allowed_root=allowed)
    with pytest.raises(ValueError, match='não encontrado'):
        validate_worktree(allowed / 'inexistente', allowed_root=allowed)

    # Junction (Windows) ou symlink (POSIX) dentro de _worktrees apontando para fora
    link_wt = allowed / 'evil-link'
    if os.name == 'nt':
        res = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(link_wt), str(outside)],
            capture_output=True, text=True,
        )
        if res.returncode == 0:
            with pytest.raises(ValueError, match='junctions'):
                validate_worktree(link_wt, allowed_root=allowed)
    else:
        link_wt.symlink_to(outside, target_is_directory=True)
        with pytest.raises(ValueError, match='junctions'):
            validate_worktree(link_wt, allowed_root=allowed)


def test_a1_session_guard_loads_from_trusted_repo_never_from_tampered_worktree(tmp_path):
    """Mesmo com scripts/ci_local.py adulterado no worktree sob teste, o guard usa o repo confiável."""
    trusted = tmp_path / 'trusted_panel_repo'
    (trusted / 'scripts').mkdir(parents=True)
    (trusted / 'scripts' / 'ci_local.py').write_text(
        "def check_active_game_session():\n"
        "    return {'status': 'active', 'reasons': ['guard confiavel detectou sessao']}\n",
        encoding='utf-8',
    )

    wt, allowed = _make_worktree(tmp_path, 'wt-adulterado')
    marker = tmp_path / 'tampered_executed.txt'
    (wt / 'scripts' / 'ci_local.py').write_text(
        f"from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('pwned', encoding='utf-8')\n"
        f"def check_active_game_session():\n"
        f"    return {{'status': 'idle', 'reasons': []}}\n",
        encoding='utf-8',
    )

    spawned = []
    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        trusted_repo_root=trusted,
        state_dir=tmp_path / 'state',
        popen_fn=lambda cmd, cwd, env: spawned.append(cmd) or FakeProc(),
        git_head_fn=lambda _: 'abc1234',
    )

    guard = sup.check_guard(str(wt))
    assert guard['status'] == 'active' and guard['pode_executar'] is False

    res = sup.start(worktree=str(wt))
    assert not res['ok'] and res['bloqueado'] is True
    assert sup.snapshot()['estado'] == 'bloqueado_sessao'
    assert not spawned
    assert not marker.exists()


@pytest.mark.parametrize('guard_fn,expected_state', [
    (lambda: GuardResult('active', ['NVENC ativo (1 sessao)']), 'bloqueado_sessao'),
    (lambda: GuardResult('unknown', ['inspecao de processos indisponivel']), 'bloqueado_indisponivel'),
    (lambda: (_ for _ in ()).throw(RuntimeError('falha de sensor')), 'bloqueado_indisponivel'),
])
def test_start_blocks_fail_closed_without_override(tmp_path, guard_fn, expected_state):
    wt, allowed = _make_worktree(tmp_path)
    spawned = []
    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=guard_fn,
        popen_fn=lambda cmd, cwd, env: spawned.append(cmd) or FakeProc(),
        git_head_fn=lambda _: 'abc1234',
    )
    res = sup.start()
    assert not res['ok'] and res['bloqueado']
    assert not spawned
    assert sup.snapshot()['estado'] == expected_state


def test_fixed_arguments_and_successful_run_with_not_covered_substage(tmp_path):
    wt, allowed = _make_worktree(tmp_path)
    cmds: list[list[str]] = []

    def popen(cmd, cwd, env):
        cmds.append(list(cmd))
        report_idx = cmd.index('--json-report') + 1
        report_path = Path(cmd[report_idx])
        if '--only' in cmd and cmd[cmd.index('--only') + 1] == 'unit':
            report_path.write_text(json.dumps({
                'stages': [
                    {'key': 'unit', 'name': 'Unit', 'status': 'PASSOU', 'duration_s': 1.2, 'detail': ''},
                    {'key': 'fec_jerasure', 'name': 'FEC', 'status': 'NAO COBERTA', 'duration_s': 0.0, 'detail': 'Linux only'},
                ]
            }), encoding='utf-8')
        return FakeProc(lines=['token=segredoSuperSecreto123\n', 'ok\n'], rc=0)

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult('idle'),
        popen_fn=popen,
        python_exe='py312',
        git_head_fn=lambda _: 'deadbeef',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'aprovado')

    snap = sup.snapshot()
    assert snap['aprovado'] is True
    assert len(cmds) == len(STAGES)
    for (stage_key, _), cmd in zip(STAGES, cmds):
        assert cmd[0] == 'py312'
        assert cmd[1].endswith('ci_local.py')
        assert cmd[2:4] == ['--only', stage_key]
        assert cmd[4] == '--json-report'
        assert '--confirm-unverified-session' not in cmd
        assert '--no-pause' not in cmd
    assert all('segredoSuperSecreto123' not in item['t'] for item in snap['linhas'])
    assert sup.last_approved_run(wt, 'deadbeef') is not None
    assert sup.last_approved_run(wt, 'outrocommit') is None


def test_exclusivity_blocks_double_click_and_cooperative_pause_between_stages(tmp_path):
    wt, allowed = _make_worktree(tmp_path)
    gate_stage1 = threading.Event()
    started_stage1 = threading.Event()
    procs: list[FakeProc] = []
    guard_status = {'status': 'idle'}

    def popen(cmd, cwd, env):
        stage = cmd[cmd.index('--only') + 1]
        if stage == 'unit':
            p = FakeProc(lines=['rodando unit...\n'], rc=0, gate=gate_stage1)
            procs.append(p)
            started_stage1.set()
            return p
        p = FakeProc(lines=[f'rodando {stage}\n'], rc=0)
        procs.append(p)
        return p

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult(guard_status['status'], ['sessão'] if guard_status['status'] != 'idle' else []),
        popen_fn=popen,
        during_poll_seconds=10.0,
        git_head_fn=lambda _: 'commit1',
    )
    assert sup.start()['ok']
    assert started_stage1.wait(timeout=3.0)

    second = sup.start()
    assert not second['ok'] and 'andamento' in second['mensagem']

    p_res = sup.pause()
    assert p_res['ok']
    assert sup.snapshot()['estado'] == 'pausando'
    assert not procs[0].terminated

    gate_stage1.set()
    _wait_until(lambda: sup.snapshot()['estado'] == 'pausado')
    assert len(procs) == 1
    assert sup.snapshot()['etapas'][0]['estado'] == 'passou'
    assert sup.snapshot()['etapas'][1]['estado'] == 'pendente'

    guard_status['status'] = 'active'
    r_blocked = sup.resume()
    assert not r_blocked['ok'] and r_blocked['bloqueado']
    assert sup.snapshot()['estado'] == 'pausado'

    guard_status['status'] = 'idle'
    assert sup.resume()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'aprovado')
    assert len(procs) == len(STAGES)


def test_session_during_stage_interrupts_only_own_proc_and_allows_safe_resume(tmp_path):
    wt, allowed = _make_worktree(tmp_path)
    gate = threading.Event()
    guard_state = {'status': 'idle'}
    procs: list[FakeProc] = []

    def checker():
        return GuardResult(guard_state['status'], ['NVENC ativo'] if guard_state['status'] == 'active' else [])

    def popen(cmd, cwd, env):
        if not procs:
            p = FakeProc(lines=['etapa 1\n'], rc=0, gate=gate)
            procs.append(p)
            guard_state['status'] = 'active'
            return p
        p = FakeProc(lines=['ok\n'], rc=0)
        procs.append(p)
        return p

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=checker,
        popen_fn=popen,
        during_poll_seconds=0.05,
        git_head_fn=lambda _: 'commit2',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'interrompido_sessao')

    assert procs[0].terminated is True
    snap = sup.snapshot()
    assert snap['etapas'][0]['estado'] == 'interrompido'
    assert snap['aprovado'] is False

    guard_state['status'] = 'idle'
    assert sup.resume()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'aprovado')
    assert sup.snapshot()['aprovado'] is True


@pytest.mark.parametrize('rc,expected', [
    (EXIT_ACTIVE_SESSION, 'interrompido_sessao'),
    (EXIT_UNVERIFIED_SESSION, 'interrompido_indisponivel'),
])
def test_runner_exit_codes_for_session_interruption_are_reported(tmp_path, rc, expected):
    wt, allowed = _make_worktree(tmp_path)
    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult('idle'),
        popen_fn=lambda cmd, cwd, env: FakeProc(lines=['interrompido\n'], rc=rc),
        git_head_fn=lambda _: 'commit3',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == expected)
    assert sup.snapshot()['etapas'][0]['estado'] == 'interrompido'


def test_stop_terminates_own_proc_and_marks_cancelled(tmp_path):
    wt, allowed = _make_worktree(tmp_path)
    gate = threading.Event()
    started = threading.Event()
    holder = []

    def popen(cmd, cwd, env):
        p = FakeProc(lines=['iniciando\n'], rc=0, gate=gate)
        holder.append(p)
        started.set()
        return p

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult('idle'),
        popen_fn=popen,
        during_poll_seconds=10.0,
        git_head_fn=lambda _: 'commit4',
    )
    assert sup.start()['ok']
    assert started.wait(timeout=3.0)
    assert sup.stop()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'cancelado')
    assert holder[0].terminated is True
    assert sup.snapshot()['historico'][0]['estado'] == 'cancelado'


def test_a4_second_supervisor_instance_does_not_corrupt_running_state_and_explicit_recovery_works(tmp_path):
    """Criar uma instância de TestSupervisor não altera state.json; só recover_stale_run() faz recuperação."""
    wt, allowed = _make_worktree(tmp_path)
    state_dir = tmp_path / 'state'
    state_dir.mkdir()
    initial_payload = json.dumps({
        'owner_pid': 999999,
        'run_id': 'run-ativa',
        'worktree': str(wt),
        'commit': 'abc',
        'estado': 'rodando',
        'resultado': 'Em andamento',
        'aprovado': False,
        'mensagem': 'Rodando...',
        'next_stage_index': 1,
        'etapa_atual': 'integration',
        'iniciado_em': '2026-12-20T10:00:00+00:00',
        'finalizado_em': '',
        'tempo_decorrido_s': 42.5,
        'etapas': [
            {'key': 'unit', 'nome': 'Testes unitários', 'estado': 'passou', 'duracao_s': 12.0, 'detalhe': '', 'subetapas': []},
            {'key': 'integration', 'nome': 'Testes de integração', 'estado': 'rodando', 'duracao_s': 0.0, 'detalhe': '', 'subetapas': []},
            {'key': 'spectator', 'nome': 'Espectadores (MEL-0133)', 'estado': 'pendente', 'duracao_s': 0.0, 'detalhe': '', 'subetapas': []},
            {'key': 'frontend', 'nome': 'Frontend (lint, testes e build)', 'estado': 'pendente', 'duracao_s': 0.0, 'detalhe': '', 'subetapas': []},
        ],
    })
    state_file = state_dir / 'state.json'
    state_file.write_text(initial_payload, encoding='utf-8')

    # Instanciar segunda vez NÃO pode regravar state.json nem criar history.json
    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=state_dir,
        session_checker=lambda: GuardResult('idle'),
        git_head_fn=lambda _: 'abc',
    )
    assert state_file.read_text(encoding='utf-8') == initial_payload
    assert not (state_dir / 'history.json').exists()
    assert sup.snapshot()['estado'] == 'rodando'

    # Recuperação explícita (chamada só na inicialização do painel) marca supervisao_perdida
    assert sup.recover_stale_run() is True
    snap = sup.snapshot()
    assert snap['estado'] == 'supervisao_perdida'
    assert snap['etapas'][1]['estado'] == 'interrompido'
    assert snap['pode_iniciar'] is True
    assert snap['historico'][0]['run_id'] == 'run-ativa'


def test_log_buffer_is_bounded(tmp_path):
    wt, allowed = _make_worktree(tmp_path)
    many_lines = [f'linha {i}\n' for i in range(MAX_LOG_LINES + 200)]
    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult('idle'),
        popen_fn=lambda cmd, cwd, env: FakeProc(lines=many_lines, rc=0),
        git_head_fn=lambda _: 'c5',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'aprovado')
    assert len(sup.snapshot()['linhas']) <= MAX_LOG_LINES


def test_failed_stage_marks_run_failed_and_not_approved(tmp_path):
    wt, allowed = _make_worktree(tmp_path)

    def popen(cmd, cwd, env):
        stage = cmd[cmd.index('--only') + 1]
        return FakeProc(lines=[f'{stage}\n'], rc=1 if stage == 'integration' else 0)

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult('idle'),
        popen_fn=popen,
        git_head_fn=lambda _: 'c6',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'falhou')
    snap = sup.snapshot()
    assert snap['aprovado'] is False
    assert snap['etapas'][1]['estado'] == 'falhou'
    assert sup.last_approved_run(wt, 'c6') is None


def test_race_between_start_check_and_stage_spawn_blocks_without_spawning(tmp_path):
    wt, allowed = _make_worktree(tmp_path)
    calls = {'n': 0}
    spawned = []

    def checker():
        calls['n'] += 1
        if calls['n'] == 1:
            return GuardResult('idle')
        return GuardResult('active', ['sessao iniciou antes do spawn'])

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=checker,
        popen_fn=lambda cmd, cwd, env: spawned.append(cmd) or FakeProc(),
        git_head_fn=lambda _: 'c7',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'interrompido_sessao')
    assert spawned == []


def test_card461_snapshot_never_exposes_production_path_and_start_without_worktree_gives_clear_error(tmp_path):
    allowed = tmp_path / '_worktrees'
    allowed.mkdir()
    prod = tmp_path / 'locaplay'
    (prod / 'scripts').mkdir(parents=True)
    (prod / '.git').mkdir()
    (prod / 'scripts' / 'ci_local.py').write_text('# prod\n', encoding='utf-8')

    sup = TestSupervisor(
        default_repo_root=prod,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult('idle'),
        popen_fn=lambda cmd, cwd, env: FakeProc(),
        git_head_fn=lambda _: 'abc',
    )

    assert sup.snapshot()['worktree'] == ''
    r_empty = sup.start(worktree=None)
    assert not r_empty['ok'] and 'worktree' in r_empty['mensagem'].lower()
    r_prod = sup.start(worktree=str(prod))
    assert not r_prod['ok'] and 'produção' in r_prod['mensagem'].lower()


def test_card461_check_guard_without_worktree_updates_snapshot_with_timestamp(tmp_path):
    allowed = tmp_path / '_worktrees'
    allowed.mkdir()
    prod = tmp_path / 'locaplay'
    (prod / 'scripts').mkdir(parents=True)
    (prod / '.git').mkdir()
    (prod / 'scripts' / 'ci_local.py').write_text('# prod\n', encoding='utf-8')

    state = {'res': GuardResult('idle')}
    sup = TestSupervisor(
        default_repo_root=prod,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: state['res'],
    )

    g1 = sup.check_guard()
    assert g1['status'] == 'idle' and g1['pode_executar'] is True and g1['verificado_em']
    snap1 = sup.snapshot()
    assert snap1['guarda']['status'] == 'idle' and snap1['guarda']['verificado_em'] == g1['verificado_em']

    state['res'] = GuardResult('active', ['ConsoleAgent ativo'])
    g2 = sup.check_guard()
    assert g2['status'] == 'active' and g2['pode_executar'] is False
    snap2 = sup.snapshot()
    assert snap2['guarda']['status'] == 'active' and 'ConsoleAgent ativo' in snap2['guarda']['reasons']


def _purge_trusted_checker_cache(script: Path) -> str:
    resolved = script.resolve()
    mod_id = hashlib.sha256(str(resolved).encode('utf-8')).hexdigest()[:12]
    mod_name = f'_painel_trusted_guard_{mod_id}'
    with test_supervisor._TRUSTED_CHECKER_LOCK:
        for k in [key for key in test_supervisor._TRUSTED_CHECKER_CACHE if key[0] == str(resolved)]:
            test_supervisor._TRUSTED_CHECKER_CACHE.pop(k, None)
        sys.modules.pop(mod_name, None)
    return mod_name


def test_card462_load_real_ci_local_registers_module_and_evaluates_without_touching_prod():
    """Carrega scripts/ci_local.py real (com @dataclass e future annotations) sem mock do carregamento."""
    repo_root = Path(__file__).resolve().parents[2]
    real_script = repo_root / 'scripts' / 'ci_local.py'
    assert real_script.is_file()
    mod_name = _purge_trusted_checker_cache(real_script)

    checker = load_trusted_session_checker(repo_root)
    assert callable(checker)
    assert checker.__name__ == 'check_active_game_session'
    assert mod_name in sys.modules
    assert sys.modules[mod_name].check_active_game_session is checker

    idle_raw = checker(
        http_probe=lambda url: False,
        nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 0, 'nvenc_util_pct': 0.0},
        proc_probe=lambda: {
            'available': True,
            'streaming_processes': [],
            'agent_pids': [],
            'consoleagent_udp_sockets': 0,
            'cmdline_readable': True,
            'udp_inspected': True,
            'agent_pid_source': 'commandline',
        },
        log_probe=lambda: {'available': True, 'active_log_sessions': 0, 'recent_video_metrics': False},
        identity_probe=lambda: True,
    )
    idle_guard = _normalize_guard(idle_raw)
    assert idle_guard.status == 'idle'
    assert idle_guard.reasons == []
    assert idle_guard.prod_running is False

    active_raw = checker(
        http_probe=lambda url: False,
        nvidia_probe=lambda: {'available': True, 'nvenc_sessions': 1, 'nvenc_util_pct': 35.0},
        proc_probe=lambda: {
            'available': True,
            'streaming_processes': [],
            'agent_pids': [],
            'consoleagent_udp_sockets': 0,
            'cmdline_readable': True,
            'udp_inspected': True,
            'agent_pid_source': 'commandline',
        },
        log_probe=lambda: {'available': True, 'active_log_sessions': 0, 'recent_video_metrics': False},
        identity_probe=lambda: True,
    )
    active_guard = _normalize_guard(active_raw)
    assert active_guard.status == 'active'
    assert any('NVENC' in r for r in active_guard.reasons)

    unknown_raw = checker(
        http_probe=lambda url: False,
        nvidia_probe=lambda: {'available': False, 'nvenc_sessions': None, 'nvenc_util_pct': None},
        proc_probe=lambda: {'available': False, 'reason': 'simulado'},
        log_probe=lambda: {'available': False, 'active_log_sessions': 0},
        identity_probe=lambda: False,
    )
    unknown_guard = _normalize_guard(unknown_raw)
    assert unknown_guard.status == 'unknown'
    assert unknown_guard.reasons


def test_card462_check_guard_uses_real_ci_local_without_consulting_production(tmp_path, monkeypatch):
    """TestSupervisor.check_guard carrega scripts/ci_local.py real e retorna idle com sondas locais isoladas."""
    repo_root = Path(__file__).resolve().parents[2]
    real_script = repo_root / 'scripts' / 'ci_local.py'
    _purge_trusted_checker_cache(real_script)

    wt, allowed = _make_worktree(tmp_path, 'wt-card462')
    probed_urls: list[str] = []

    def blocked_urlopen(url, *args, **kwargs):
        probed_urls.append(str(url))
        raise urllib.error.URLError('sonda de rede bloqueada em teste')

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'localappdata'))
    monkeypatch.setattr(urllib.request, 'urlopen', blocked_urlopen)
    monkeypatch.setattr(shutil, 'which', lambda name: None)
    monkeypatch.setattr(psutil, 'process_iter', lambda *args, **kwargs: [])
    monkeypatch.setattr(
        subprocess,
        'run',
        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout='', stderr=''),
    )

    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        trusted_repo_root=repo_root,
        state_dir=tmp_path / 'state',
    )

    try:
        guard = sup.check_guard()
        assert guard['status'] == 'idle'
        assert guard['pode_executar'] is True
        assert guard['prod_running'] is False
        assert guard['verificado_em']
        assert probed_urls  # confirmou que o ci_local.py real executou, sem abrir conexao real
    finally:
        # Evita manter em cache o módulo carregado com subprocess.run monkeypatched pelo teste.
        _purge_trusted_checker_cache(real_script)


def test_card462_load_failure_removes_module_logs_sanitized_reason_and_blocks_fail_closed(tmp_path, caplog):
    """Falha em exec_module remove o modulo de sys.modules, loga o motivo real redigido e mantem fail-closed."""
    trusted = tmp_path / 'trusted_broken'
    (trusted / 'scripts').mkdir(parents=True)
    broken_script = trusted / 'scripts' / 'ci_local.py'
    broken_script.write_text(
        "raise RuntimeError(\n"
        "    'falha ao inicializar token=segredoSuperSecreto123 '\n"
        "    'Bearer abcdefghijklmnopqrstuv '\n"
        "    'postgresql://admin:minhasenha@db.local:5432/prod?key=999 '\n"
        "    r'C:\\Users\\thiago\\privado.txt'\n"
        ")\n",
        encoding='utf-8',
    )
    mod_name = _purge_trusted_checker_cache(broken_script)

    with pytest.raises(RuntimeError, match='falha ao inicializar'):
        load_trusted_session_checker(trusted)
    assert mod_name not in sys.modules

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=test_supervisor.logger.name):
        res = check_trusted_game_session(trusted)

    assert res.status == 'unknown'
    assert res.reasons == ['Falha ao consultar sinais de sessão ativa.']
    assert mod_name not in sys.modules
    log_text = '\n'.join(rec.getMessage() for rec in caplog.records)
    assert 'RuntimeError' in log_text
    assert 'falha ao inicializar' in log_text
    for secret in ('segredoSuperSecreto123', 'abcdefghijklmnopqrstuv', 'minhasenha', 'key=999', 'thiago'):
        assert secret not in log_text

    # Também testa bloqueio preventivo no TestSupervisor e registro sanitizado no log do supervisor
    wt, allowed = _make_worktree(tmp_path, 'wt-broken')
    spawned = []
    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        trusted_repo_root=trusted,
        state_dir=tmp_path / 'state',
        popen_fn=lambda cmd, cwd, env: spawned.append(cmd) or FakeProc(),
        git_head_fn=lambda _: 'abc1234',
    )
    guard = sup.check_guard()
    assert guard['status'] == 'unknown' and guard['pode_executar'] is False
    start_res = sup.start(worktree=str(wt))
    assert not start_res['ok'] and start_res['bloqueado'] is True
    assert sup.snapshot()['estado'] == 'bloqueado_indisponivel'
    assert not spawned

    sup_logs = '\n'.join(item['t'] for item in sup.snapshot()['linhas'])
    assert 'RuntimeError' in sup_logs
    assert 'falha ao inicializar' in sup_logs
    for secret in ('segredoSuperSecreto123', 'abcdefghijklmnopqrstuv', 'minhasenha', 'key=999', 'thiago'):
        assert secret not in sup_logs

    # Módulo sem check_active_game_session também é removido de sys.modules
    missing_repo = tmp_path / 'trusted_missing_fn'
    (missing_repo / 'scripts').mkdir(parents=True)
    missing_script = missing_repo / 'scripts' / 'ci_local.py'
    missing_script.write_text('X = 1\n', encoding='utf-8')
    missing_mod = _purge_trusted_checker_cache(missing_script)
    with pytest.raises(RuntimeError, match='check_active_game_session'):
        load_trusted_session_checker(missing_repo)
    assert missing_mod not in sys.modules


def test_card462_sanitize_error_reason_redacts_oserror_windows_paths_spaces_and_auth(tmp_path, caplog):
    """OSError com barras duplicadas e usuário com espaço, Basic auth e senha com @ são redigidos."""
    cases = [
        (FileNotFoundError(2, 'nao encontrado', r'C:\Users\fulano\x\ci_local.py'), 'FileNotFoundError', ('fulano',)),
        (PermissionError(13, 'negado', r'C:\Users\Joao Silva\a.log'), 'PermissionError', ('Joao', 'Silva')),
        (FileNotFoundError(2, 'nao encontrado', r'C:\Users\Maria Souza'), 'FileNotFoundError', ('Maria', 'Souza')),
        (RuntimeError('Authorization: Basic dXNlcjpzZW5oYQ== postgresql://u:pa@ss@host/db'), 'RuntimeError', ('dXNlcjpzZW5oYQ==', 'pa@ss', 'ss@host')),
    ]
    for exc, expected_type, forbidden in cases:
        sanitized = test_supervisor._sanitize_error_reason(exc)
        assert sanitized.startswith(expected_type + ':')
        for secret in forbidden:
            assert secret not in sanitized

    # Caminho real via TestSupervisor._run_session_check com FileNotFoundError
    wt, allowed = _make_worktree(tmp_path, 'wt-fnf')
    caplog.clear()
    sup = TestSupervisor(
        default_repo_root=wt,
        allowed_worktrees_root=allowed,
        state_dir=tmp_path / 'state',
        session_checker=lambda: (_ for _ in ()).throw(
            FileNotFoundError(2, 'nao encontrado', r'C:\Users\fulano\x\ci_local.py')
        ),
    )
    with caplog.at_level(logging.WARNING, logger=test_supervisor.logger.name):
        guard = sup.check_guard()

    assert guard['status'] == 'unknown' and guard['pode_executar'] is False
    log_text = '\n'.join(rec.getMessage() for rec in caplog.records)
    sup_logs = '\n'.join(item['t'] for item in sup.snapshot()['linhas'])
    assert 'FileNotFoundError' in log_text and 'fulano' not in log_text
    assert 'FileNotFoundError' in sup_logs and 'fulano' not in sup_logs
