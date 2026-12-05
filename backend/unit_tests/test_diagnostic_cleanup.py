"""BUG-0078: finalização e recuperação com transporte e banco isolados."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import diagnostic_worker as worker
from app.core.errors import conflict
from app.gamebridge.contract import AdapterError
from app.services import operational_leases as leases


@pytest.fixture
def claimed(monkeypatch):
    job = dict(id='run', console_id='console', requested_by='actor', pairing_code_enc=None, test_type=None)
    conn = Mock()

    @contextmanager
    def tx(*args):
        yield conn

    monkeypatch.setattr(worker, 'tx', tx)
    monkeypatch.setattr(worker, '_claim', lambda: job)
    monkeypatch.setattr(worker, '_principal', lambda *a: object())
    monkeypatch.setattr(worker, 'one', lambda *a: {'status': 'completed'})
    monkeypatch.setattr(worker, 'audit_event', Mock())
    cleanup = Mock()
    monkeypatch.setattr(leases, 'cleanup_diagnostic', cleanup, raising=False)
    return job, cleanup


@pytest.mark.parametrize('error', [None, conflict('failed', 'falha'), conflict('diagnostic_cancelled', 'cancelado'), RuntimeError('reinício')])
def test_worker_always_cleans_its_exact_run(monkeypatch, claimed, error):
    job, cleanup = claimed

    def batch(*args, **kwargs):
        if error:
            raise error

    monkeypatch.setattr(worker, 'run_diagnostic_batch', batch)
    assert worker.process_one()
    cleanup.assert_called_once_with(job['id'])


@pytest.fixture
def pending(monkeypatch):
    from app.gamebridge import registry
    from app.services import consoles
    grant = dict(generation=7, console_id='console', agent_id='agent', binding='opaque', resources=[], expires_at=0)
    row = dict(grant, expires_at=SimpleNamespace(timestamp=lambda: 0))
    ref = SimpleNamespace(method='remote_play_native', settings={'central_exclusion_generation': 99})
    conn = Mock()

    @contextmanager
    def tx(*args):
        yield conn

    monkeypatch.setattr(leases, 'tx', tx)
    monkeypatch.setattr(leases, 'one', lambda c, sql, args=(): {'ledger': True} if 'to_regclass' in sql
                        else row if 'operational_leases' in sql else None)
    monkeypatch.setattr(consoles, 'console_ref', lambda *args: ref)
    adapter = Mock()
    adapter.disconnect.return_value = SimpleNamespace(ok=True)
    monkeypatch.setattr(registry, 'get_adapter', lambda method: adapter)
    return ref, adapter


def test_expired_diagnostic_cleanup_uses_original_generation(monkeypatch, pending):
    ref, adapter = pending
    assert leases.cleanup_diagnostic('run')
    assert ref.settings['central_exclusion_generation'] == 7
    adapter.disconnect.assert_called_once_with(ref, diagnostic_only=True)


def test_offline_agent_keeps_cleanup_pending(monkeypatch, pending):
    ref, adapter = pending
    adapter.disconnect.side_effect = AdapterError('agent_unreachable', 'offline')
    release = Mock()
    monkeypatch.setattr(leases, 'release', release)
    assert not leases.cleanup_diagnostic('run')
    release.assert_not_called()


def test_player_or_preparation_is_never_disconnected(monkeypatch, pending):
    ref, adapter = pending
    monkeypatch.setattr(leases, 'one', lambda c, sql, args=(): {'ledger': True} if 'to_regclass' in sql
                        else {'busy': True} if 'game_sessions' in sql else {'generation': 7, 'console_id': 'console'})
    assert not leases.cleanup_diagnostic('run')
    adapter.disconnect.assert_not_called()


def test_recovery_retries_preexisting_finished_diagnostic(monkeypatch, pending):
    ref, adapter = pending
    adapter.disconnect.side_effect = [AdapterError('agent_unreachable', 'offline'), SimpleNamespace(ok=True)]
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = [{'diagnostic_run_id': 'old-run'}]

    @contextmanager
    def tx(*args):
        yield conn

    monkeypatch.setattr(leases, 'tx', tx)
    assert not leases.recover_diagnostics('console')
    assert leases.recover_diagnostics('console')
    assert adapter.disconnect.call_count == 2
