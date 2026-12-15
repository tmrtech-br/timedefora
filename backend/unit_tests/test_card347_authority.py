"""The two-second media lease must not pay sequential authority round trips."""
from types import SimpleNamespace
import pytest

from app.services import spectator_authority as authority


def test_validation_uses_one_database_round_trip():
    grant = dict(id='grant', console_id='console', physical_device_id='device',
                 session_id='session', media_generation=1, broadcast_allowed=True)
    calls = []

    def execute(sql, params=None):
        calls.append((sql, params))
        return SimpleNamespace(fetchone=lambda: grant, fetchall=lambda: [
            {'key': 'spectator_console_ids', 'value': ['console']},
            {'key': 'screen_guard_enabled', 'value': True}])

    assert authority.validate(SimpleNamespace(execute=execute), 'viewer', 'queue', 'x' * 32)['id'] == 'grant'
    assert len(calls) == 1, 'Sequential DB latency consumes the two-second agent lease'


def test_recreated_console_prompts_admin_instead_of_inheriting_another_identity():
    from app.services.spectator_consoles import warning
    console = {'id': 'new', 'platform_code': 'PS5'}
    cfg = {'spectator_mode_enabled': True, 'spectator_console_ids': ['deleted']}
    assert 'superadministrador' in warning(console, cfg)
    assert 'não transfere' in warning(console, cfg)
    cfg['spectator_console_ids'] = ['new']
    assert warning(console, cfg) is None
    assert warning({'id': 'new', 'platform_code': 'PS4'}, cfg) is None


def test_denial_diagnostics_never_log_token_or_untrusted_database_content(caplog, monkeypatch):
    from app.services import spectator_transport
    from app.services.spectators import Denied
    denied = Denied('Spectator unavailable')
    def reject(*args): raise denied
    monkeypatch.setattr(authority, 'validate', reject)
    token = 'secret-spectator-token-should-never-appear'
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: {'reason': token}))
    with pytest.raises(Denied) as caught:
        spectator_transport._validate(conn, 'private-user', 'private-reservation', token, 'renew_antes')
    assert caught.value is denied
    assert 'motivo=diagnostico_indisponivel' in caplog.text
    assert token not in caplog.text and 'private-user' not in caplog.text
    assert 'private-reservation' not in caplog.text


def test_diagnostic_failure_preserves_the_original_denial(caplog, monkeypatch):
    from app.services import spectator_transport
    from app.services.spectators import Denied
    denied = Denied('Spectator unavailable')
    def reject(*args): raise denied
    def broken(*args): raise RuntimeError('secret-database-exception')
    monkeypatch.setattr(authority, 'validate', reject)
    monkeypatch.setattr(authority, 'denial_reason', broken)
    with pytest.raises(Denied) as caught:
        spectator_transport._validate(None, 'user', 'reservation', 'x'*32, 'renew_depois')
    assert caught.value is denied
    assert 'secret-database-exception' not in caplog.text


def test_successful_validation_does_not_query_diagnostics(monkeypatch):
    from app.services import spectator_transport
    grant = {'id': 'grant'}
    monkeypatch.setattr(authority, 'validate', lambda *args: grant)
    monkeypatch.setattr(authority, 'denial_reason', lambda *args: pytest.fail('Unexpected diagnostic query'))
    assert spectator_transport._validate(None, 'user', 'reservation', 'x'*32, 'renew_antes') is grant
