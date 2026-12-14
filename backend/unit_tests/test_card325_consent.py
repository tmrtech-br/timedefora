"""Consent policy without database, network or physical console."""
from types import SimpleNamespace

import pytest

from app.services import spectators


@pytest.mark.parametrize('required', [True, False])
def test_policy_matches_effective_requirement(monkeypatch, required):
    from app.services import settings_store
    monkeypatch.setattr(settings_store, 'get_settings', lambda conn: {
        'spectator_requires_screen_guard': required})
    policy = spectators.consent_policy(None)
    assert policy['requires_screen_guard'] is required
    assert policy['consent_version'] == f'2:{"guard" if required else "unguarded"}'
    if required:
        assert 'exigida' in policy['message']
        assert 'pode falhar' in policy['message']
    else:
        for term in ('menus', 'avisos', 'dados pessoais'):
            assert term in policy['message']
        assert 'não é exigida' in policy['message']


def test_legacy_consent_is_not_current_and_audit_is_bound_to_owner():
    calls = []
    class Conn:
        def execute(self, sql, args):
            calls.append((sql, args))
            return SimpleNamespace(fetchone=lambda: None)
    assert spectators.has_current_consent(Conn(), 'reservation', 'owner', '2:unguarded') is False
    sql, args = calls[0]
    assert 'actor_user_id' in sql and 'record_id' in sql
    assert args == ('reservation', 'owner')


@pytest.mark.parametrize('details,expected', [
    ({'allowed': True}, False),
    ({'allowed': True, 'consent_version': '2:guard'}, False),
    ({'allowed': False, 'consent_version': '2:unguarded'}, False),
    ({'allowed': True, 'consent_version': '2:unguarded'}, True),
])
def test_only_matching_affirmative_version_authorizes(details, expected):
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: {'details': details}))
    assert spectators.has_current_consent(conn, 'r', 'u', '2:unguarded') is expected


@pytest.mark.parametrize('version', [None, '1', '2:guard'])
def test_endpoint_rejects_old_or_changed_consent_before_writes(monkeypatch, version):
    from contextlib import nullcontext
    from fastapi import BackgroundTasks, Response
    from app.core.errors import AppError
    from app.routers import play
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play, 'one', lambda *a: {'user_id': 'owner'})
    monkeypatch.setattr(spectators, 'consent_policy', lambda conn: {
        'consent_version': '2:unguarded', 'requires_screen_guard': False})
    monkeypatch.setattr(spectators, 'set_preference', lambda *a: pytest.fail('must not write'))
    with pytest.raises(AppError) as exc:
        play.spectator_preference('r', play.SpectatorPreferenceIn(allowed=True, consent_version=version),
                                  Response(), BackgroundTasks(), SimpleNamespace(user_id='owner'))
    assert exc.value.code == 'spectator_consent_changed'


def test_public_policy_is_owner_only_and_not_cached(monkeypatch):
    from contextlib import nullcontext
    from fastapi import Response
    from app.core.errors import AppError
    from app.routers import play
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play, 'one', lambda *a: {'user_id': 'owner'})
    response = Response()
    with pytest.raises(AppError) as exc:
        play.spectator_preference_info('r', response, SimpleNamespace(user_id='viewer'))
    assert exc.value.status == 404
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('current', [True, False])
def test_media_authority_requires_current_consent(monkeypatch, current):
    from app.services import spectator_authority as authority
    rows = iter([{'physical_device_id': 'device'}, {
        'console_id': 'console', 'broadcast_allowed': True,
        'playing_reservation_id': 'r', 'playing_user_id': 'owner'}])
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: next(rows)))
    monkeypatch.setattr(authority, 'settings', lambda conn: {
        'spectator_mode_enabled': True, 'spectator_requires_screen_guard': False,
        'screen_guard_enabled': False, 'spectator_console_ids': ['console']})
    monkeypatch.setattr(authority, 'consent_policy', lambda conn: {'consent_version': '2:unguarded'})
    checked = []
    def consent(conn, reservation, owner, version):
        checked.append((reservation, owner, version))
        return current
    monkeypatch.setattr(authority, 'has_current_consent', consent)
    row, _ = authority.eligible(conn, 'viewer', 'queued')
    assert row['broadcast_allowed'] is current
    assert checked == [('r', 'owner', '2:unguarded')]
