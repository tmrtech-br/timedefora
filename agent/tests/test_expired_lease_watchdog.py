"""Executa o watchdog real sem carregar drivers/transportes opcionais do agente."""
import ast
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def load_function(name, namespace):
    tree = ast.parse((Path(__file__).parents[1] / 'consoleagent/server.py').read_text(encoding='utf-8'))
    app = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'create_app')
    function = next(node for node in app.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), '<lease-cleanup>', 'exec'), namespace)
    return namespace[name]


@pytest.mark.parametrize('failure', ['exception', 'unconfirmed'])
@pytest.mark.parametrize('failures', [0, 1, 8])
def test_expired_watchdog_retries_until_confirmed_and_keeps_fence(failure, failures):
    calls = []
    sleeps = []
    slots = {'console': object()}
    tasks = {'console': object()}
    lock_held = False
    report = Mock()

    async def sleep(delay):
        sleeps.append(delay)
        assert len(sleeps) <= 2 * failures + 1, 'watchdog repetiu limpeza após confirmação'
        assert not lock_held, 'espera de recuperação bloqueou comandos de limpeza'

    async def expire(console_id):
        calls.append(console_id)
        if len(calls) <= failures:
            if failure == 'exception':
                raise OSError('transporte indisponível')
            return False
        return True

    @asynccontextmanager
    async def lock(physical_key):
        nonlocal lock_held
        assert physical_key == 'physical-id'
        lock_held = True
        try:
            yield
        finally:
            lock_held = False

    namespace = dict(time=SimpleNamespace(monotonic=lambda: 0), RENEW_INTERVAL_SECONDS=10,
                     asyncio=SimpleNamespace(sleep=sleep), lease_guard=SimpleNamespace(slots=slots, live=lambda cid: False),
                     lease_command_lock=lock, expire_operation=expire, lease_tasks=tasks, log=Mock(),
                     report_retention=report)
    asyncio.run(load_function('watch_lease', namespace)('console', 'physical-id'))
    assert calls == ['console'] * (failures + 1), 'limpeza pendente precisa de nova tentativa'
    assert [delay for delay in sleeps if delay != 0.25] == [min(2 ** attempt, 60) for attempt in range(failures)]
    assert namespace['log'].warning.call_count == bool(failures), 'registrar pendência apenas uma vez'
    assert 'console' in slots, 'expiração não substitui recibo de limpeza'
    assert not tasks
    assert [c.args[1] for c in report.call_args_list] == (
        ['expiracao_local'] * failures + ['aguardando_pedido_backend'])


@pytest.mark.parametrize('stopped', [False, True])
def test_expire_operation_reports_transport_confirmation(stopped):
    import threading
    runtime = SimpleNamespace(_lock=threading.RLock(), job=None, revoke=Mock(), disconnect_if_idle=lambda: stopped)
    closed = []

    async def threadpool(callback):
        return callback()

    async def confirm_closed(console_id):
        closed.append(console_id)

    namespace = dict(runtimes={'console': runtime, 'alias': runtime}, run_in_threadpool=threadpool,
                     hub=SimpleNamespace(close=confirm_closed, confirm_closed=confirm_closed))
    result = asyncio.run(load_function('expire_operation', namespace)('console'))
    assert result is stopped
    assert 'console' in closed and 'alias' in closed


def test_expire_operation_does_not_confirm_pending_media():
    import threading
    runtime = SimpleNamespace(_lock=threading.RLock(), job=None, revoke=Mock(), disconnect_if_idle=lambda: True)

    async def threadpool(callback):
        return callback()

    async def close(console_id):
        pass

    async def confirm_closed(console_id):
        raise OSError('fechamento WebRTC pendente')

    namespace = dict(runtimes={'console': runtime}, run_in_threadpool=threadpool,
                     hub=SimpleNamespace(close=close, confirm_closed=confirm_closed))
    with pytest.raises(OSError):
        asyncio.run(load_function('expire_operation', namespace)('console'))
