"""The two-second media lease must not pay sequential authority round trips."""
from types import SimpleNamespace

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
