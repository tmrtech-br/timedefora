"""Owner deletion must clean spectator permissions in the deletion transaction."""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4


def test_owner_deletion_prunes_before_commit_and_releases_agent_after(monkeypatch):
    from app.routers import owner
    from app.services import psapp_cleanup, spectator_consoles
    events = []
    conn = SimpleNamespace(execute=lambda sql, *args: events.append(
        'deleted' if 'update consoles set deleted_at' in sql else 'sql'))

    @contextmanager
    def transaction(*args):
        events.append('begin')
        yield conn
        events.append('commit')

    monkeypatch.setattr(owner, 'tx', transaction)
    monkeypatch.setattr(owner, 'owned_console', lambda *a, **k: None)
    monkeypatch.setattr(owner, 'one', lambda *a: None)
    monkeypatch.setattr(owner, 'console_ref', lambda *a: object())
    monkeypatch.setattr(owner, 'audit_event', lambda *a, **k: None)
    monkeypatch.setattr(owner.admin, '_release_agent_connection', lambda *a: events.append('release'))
    monkeypatch.setattr(spectator_consoles, 'prune_deleted', lambda c: events.append('prune') if c is conn else None)
    monkeypatch.setattr(psapp_cleanup, 'linked_accounts', lambda *a: {'conta'})
    monkeypatch.setattr(psapp_cleanup, 'release_unused', lambda *a: events.append('psapp'))
    assert owner.delete_console(uuid4(), owner.DeleteIn(reason='Console removido'),
                                SimpleNamespace(user_id=str(uuid4()))) == {'ok': True}
    assert 'prune' in events
    assert events.index('deleted') < events.index('psapp') < events.index('commit')
    assert events.index('deleted') < events.index('prune') < events.index('commit') < events.index('release')
