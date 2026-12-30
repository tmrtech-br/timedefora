from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.routers import admin


def test_recovery_dispatch_is_audited_and_uses_internal_authority(monkeypatch):
    ref = SimpleNamespace(platform_code='PS5', method='remote_play_native',
                          settings={'network_route': 'internet_psn', 'central_exclusion_enabled': True})
    audit, dispatched = [], []
    @contextmanager
    def tx(*args):
        yield object()
    def one(conn, sql, params):
        return {'id': 'console'} if 'select id from consoles' in sql else None
    def connect(value):
        dispatched.append(value.settings.copy())
        return SimpleNamespace(ok=False, data={'running': True})
    monkeypatch.setattr(admin, 'tx', tx)
    monkeypatch.setattr(admin, 'one', one)
    monkeypatch.setattr(admin, '_deny_owner_console', lambda *args: None)
    monkeypatch.setattr(admin, 'console_ref', lambda *args: ref)
    monkeypatch.setattr(admin, 'audit_event', lambda *args, **kwargs: audit.append((args, kwargs)))
    monkeypatch.setattr(admin, 'get_adapter', lambda *_: SimpleNamespace(connect=connect))
    result = admin.recover_multiplayer_gate('console', admin.ReleaseConsoleIn(reason='Verificação operacional concluída'),
                                            SimpleNamespace(user_id='admin'))
    assert result['ok'] is True
    assert dispatched[0]['_mel0049_gate_recovery'] is True
    assert [item[0][1] for item in audit] == [
        'console.multiplayer_gate_recovery_requested', 'console.multiplayer_gate_recovery_result']
    assert audit[1][1]['details']['result'] == 'started'


def test_recovery_rejects_active_session_before_dispatch(monkeypatch):
    @contextmanager
    def tx(*args):
        yield object()
    monkeypatch.setattr(admin, 'tx', tx)
    monkeypatch.setattr(admin, 'one', lambda *args: {'id': 'exists'})
    monkeypatch.setattr(admin, '_deny_owner_console', lambda *args: None)
    monkeypatch.setattr(admin, 'get_adapter', lambda *_: pytest.fail('Não deve despachar'))
    with pytest.raises(AppError) as error:
        admin.recover_multiplayer_gate('console', admin.ReleaseConsoleIn(reason='Verificação operacional concluída'),
                                       SimpleNamespace(user_id='admin'))
    assert error.value.code == 'active_session'
