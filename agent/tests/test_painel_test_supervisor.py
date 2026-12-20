"""Testes unitários do supervisor de testes locais do painel (card 451)."""
from __future__ import annotations

import io
import json
import threading
import time
from pathlib import Path

import pytest

from painel.test_supervisor import (
    EXIT_ACTIVE_SESSION,
    EXIT_UNVERIFIED_SESSION,
    MAX_LOG_LINES,
    STAGES,
    GuardResult,
    TestSupervisor,
    validate_worktree,
)


def _make_worktree(tmp_path: Path, name: str = 'wt-card451') -> Path:
    wt = tmp_path / '_worktrees' / name
    (wt / 'scripts').mkdir(parents=True)
    (wt / '.git').write_text('gitdir: ../.git/worktrees/' + name, encoding='utf-8')
    (wt / 'scripts' / 'ci_local.py').write_text('# stub\n', encoding='utf-8')
    return wt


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


def test_validate_worktree_rejects_production_and_invalid_paths(tmp_path):
    prod = tmp_path / 'locaplay'
    (prod / 'scripts').mkdir(parents=True)
    (prod / '.git').mkdir()
    (prod / 'scripts' / 'ci_local.py').write_text('# prod\n', encoding='utf-8')

    with pytest.raises(ValueError, match='produção'):
        validate_worktree(prod)
    with pytest.raises(ValueError, match='absoluto'):
        validate_worktree('relativo/wt')
    with pytest.raises(ValueError, match='não encontrado'):
        validate_worktree(tmp_path / 'inexistente')

    wt = _make_worktree(tmp_path)
    assert validate_worktree(wt) == wt.resolve()


@pytest.mark.parametrize('guard_fn,expected_state', [
    (lambda: GuardResult('active', ['NVENC ativo (1 sessao)']), 'bloqueado_sessao'),
    (lambda: GuardResult('unknown', ['inspecao de processos indisponivel']), 'bloqueado_indisponivel'),
    (lambda: (_ for _ in ()).throw(RuntimeError('falha de sensor')), 'bloqueado_indisponivel'),
])
def test_start_blocks_fail_closed_without_override(tmp_path, guard_fn, expected_state):
    wt = _make_worktree(tmp_path)
    spawned = []
    sup = TestSupervisor(
        default_repo_root=wt,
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
    wt = _make_worktree(tmp_path)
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
    # Segredos redigidos na saída
    assert all('segredoSuperSecreto123' not in item['t'] for item in snap['linhas'])
    # Histórico e consulta de aprovação por commit
    assert sup.last_approved_run(wt, 'deadbeef') is not None
    assert sup.last_approved_run(wt, 'outrocommit') is None


def test_exclusivity_blocks_double_click_and_cooperative_pause_between_stages(tmp_path):
    wt = _make_worktree(tmp_path)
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
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult(guard_status['status'], ['sessão'] if guard_status['status'] != 'idle' else []),
        popen_fn=popen,
        during_poll_seconds=10.0,
        git_head_fn=lambda _: 'commit1',
    )
    assert sup.start()['ok']
    assert started_stage1.wait(timeout=3.0)

    # Duplo clique / concorrência bloqueada
    second = sup.start()
    assert not second['ok'] and 'andamento' in second['mensagem']

    # Pausa cooperativa: NÃO mata o subprocesso da etapa 1
    p_res = sup.pause()
    assert p_res['ok']
    assert sup.snapshot()['estado'] == 'pausando'
    assert not procs[0].terminated

    # Libera etapa 1 -> deve pausar antes da etapa 2
    gate_stage1.set()
    _wait_until(lambda: sup.snapshot()['estado'] == 'pausado')
    assert len(procs) == 1
    assert sup.snapshot()['etapas'][0]['estado'] == 'passou'
    assert sup.snapshot()['etapas'][1]['estado'] == 'pendente'

    # Retomar com sessão ativa deve falhar (revalidação obrigatória)
    guard_status['status'] = 'active'
    r_blocked = sup.resume()
    assert not r_blocked['ok'] and r_blocked['bloqueado']
    assert sup.snapshot()['estado'] == 'pausado'

    # Quando ocioso, retoma e conclui as 3 etapas restantes
    guard_status['status'] = 'idle'
    assert sup.resume()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'aprovado')
    assert len(procs) == len(STAGES)


def test_session_during_stage_interrupts_only_own_proc_and_allows_safe_resume(tmp_path):
    wt = _make_worktree(tmp_path)
    gate = threading.Event()
    guard_state = {'status': 'idle'}
    procs: list[FakeProc] = []
    calls = {'n': 0}

    def checker():
        calls['n'] += 1
        return GuardResult(guard_state['status'], ['NVENC ativo'] if guard_state['status'] == 'active' else [])

    def popen(cmd, cwd, env):
        if not procs:
            p = FakeProc(lines=['etapa 1\n'], rc=0, gate=gate)
            procs.append(p)
            # Simula sessão iniciando durante a etapa 1
            guard_state['status'] = 'active'
            return p
        p = FakeProc(lines=['ok\n'], rc=0)
        procs.append(p)
        return p

    sup = TestSupervisor(
        default_repo_root=wt,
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

    # Libera sessão e retoma -> reexecuta etapa incompleta e conclui
    guard_state['status'] = 'idle'
    assert sup.resume()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'aprovado')
    assert sup.snapshot()['aprovado'] is True


@pytest.mark.parametrize('rc,expected', [
    (EXIT_ACTIVE_SESSION, 'interrompido_sessao'),
    (EXIT_UNVERIFIED_SESSION, 'interrompido_indisponivel'),
])
def test_runner_exit_codes_for_session_interruption_are_reported(tmp_path, rc, expected):
    wt = _make_worktree(tmp_path)
    sup = TestSupervisor(
        default_repo_root=wt,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult('idle'),
        popen_fn=lambda cmd, cwd, env: FakeProc(lines=['interrompido\n'], rc=rc),
        git_head_fn=lambda _: 'commit3',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == expected)
    assert sup.snapshot()['etapas'][0]['estado'] == 'interrompido'


def test_stop_terminates_own_proc_and_marks_cancelled(tmp_path):
    wt = _make_worktree(tmp_path)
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


def test_panel_restart_recovers_lost_supervision(tmp_path):
    wt = _make_worktree(tmp_path)
    state_dir = tmp_path / 'state'
    state_dir.mkdir()
    (state_dir / 'state.json').write_text(json.dumps({
        'owner_pid': 999999,
        'run_id': 'run-antiga',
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
    }), encoding='utf-8')

    sup = TestSupervisor(
        default_repo_root=wt,
        state_dir=state_dir,
        session_checker=lambda: GuardResult('idle'),
        git_head_fn=lambda _: 'abc',
    )
    snap = sup.snapshot()
    assert snap['estado'] == 'supervisao_perdida'
    assert snap['etapas'][1]['estado'] == 'interrompido'
    assert snap['pode_iniciar'] is True
    assert snap['historico'][0]['run_id'] == 'run-antiga'


def test_log_buffer_is_bounded(tmp_path):
    wt = _make_worktree(tmp_path)
    many_lines = [f'linha {i}\n' for i in range(MAX_LOG_LINES + 200)]
    sup = TestSupervisor(
        default_repo_root=wt,
        state_dir=tmp_path / 'state',
        session_checker=lambda: GuardResult('idle'),
        popen_fn=lambda cmd, cwd, env: FakeProc(lines=many_lines, rc=0),
        git_head_fn=lambda _: 'c5',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'aprovado')
    assert len(sup.snapshot()['linhas']) <= MAX_LOG_LINES


def test_failed_stage_marks_run_failed_and_not_approved(tmp_path):
    wt = _make_worktree(tmp_path)

    def popen(cmd, cwd, env):
        stage = cmd[cmd.index('--only') + 1]
        return FakeProc(lines=[f'{stage}\n'], rc=1 if stage == 'integration' else 0)

    sup = TestSupervisor(
        default_repo_root=wt,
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
    wt = _make_worktree(tmp_path)
    calls = {'n': 0}
    spawned = []

    def checker():
        calls['n'] += 1
        if calls['n'] == 1:
            return GuardResult('idle')
        return GuardResult('active', ['sessao iniciou antes do spawn'])

    sup = TestSupervisor(
        default_repo_root=wt,
        state_dir=tmp_path / 'state',
        session_checker=checker,
        popen_fn=lambda cmd, cwd, env: spawned.append(cmd) or FakeProc(),
        git_head_fn=lambda _: 'c7',
    )
    assert sup.start()['ok']
    _wait_until(lambda: sup.snapshot()['estado'] == 'interrompido_sessao')
    assert spawned == []

