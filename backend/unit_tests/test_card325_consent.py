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
    from app.services import settings_store
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(object()))
    monkeypatch.setattr(play, 'one', lambda *a: {'user_id': 'owner'})
    monkeypatch.setattr(settings_store, 'get_settings', lambda conn: {'spectator_mode_enabled': True})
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


@pytest.mark.parametrize('required', [True, False])
@pytest.mark.parametrize('current', [True, False])
def test_media_authority_requires_explicit_consent_only_without_guard(monkeypatch, current, required):
    from app.services import spectator_authority as authority
    rows = iter([{'physical_device_id': 'device'}, {
        'console_id': 'console', 'physical_device_id': 'device', 'broadcast_allowed': True, 'media_generation': 0,
        'playing_reservation_id': 'r', 'playing_user_id': 'owner'}])
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: next(rows)))
    monkeypatch.setattr(authority, 'settings', lambda conn: {
        'spectator_mode_enabled': True, 'spectator_requires_screen_guard': required,
        'screen_guard_enabled': True, 'spectator_console_ids': ['console']})
    checked = []
    def consent(conn, reservation, owner, version):
        checked.append((reservation, owner, version))
        return current
    monkeypatch.setattr(authority, 'has_current_consent', consent)
    row, _ = authority.eligible(conn, 'viewer', 'queued')
    assert row['broadcast_allowed'] is (required or current)
    assert checked == ([] if required else [('r', 'owner', '2:unguarded')])


@pytest.mark.parametrize('required', [True, False])
@pytest.mark.parametrize('registered', [True, False])
def test_owner_api_four_flag_and_record_combinations(monkeypatch, required, registered):
    from contextlib import nullcontext
    from fastapi import Response
    from app.routers import play
    from app.services import settings_store
    details = {'allowed': True, 'consent_version': '2:unguarded'}
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda:
        {'details': details} if registered else None))
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(conn))
    monkeypatch.setattr(play, 'one', lambda *a: {'user_id': 'owner', 'spectator_broadcast_allowed': True})
    monkeypatch.setattr(settings_store, 'get_settings', lambda conn: {'spectator_mode_enabled': True, 'spectator_requires_screen_guard': required})
    result = play.spectator_preference_info('r', Response(), SimpleNamespace(user_id='owner'))
    assert result['broadcast_allowed'] is (required or registered)


def test_guarded_legacy_does_not_query_audit():
    assert spectators.has_current_consent(None, 'r', 'owner', '2:guard') is True


@pytest.mark.parametrize('required', [True, False])
def test_existing_optout_is_preserved_in_both_policies(monkeypatch, required):
    from contextlib import nullcontext
    from fastapi import Response
    from app.routers import play
    from app.services import settings_store
    monkeypatch.setattr(play, 'tx', lambda: nullcontext(None))
    monkeypatch.setattr(play, 'one', lambda *a: {'user_id': 'owner', 'spectator_broadcast_allowed': False})
    monkeypatch.setattr(settings_store, 'get_settings', lambda conn: {'spectator_mode_enabled': True, 'spectator_requires_screen_guard': required})
    assert play.spectator_preference_info('r', Response(), SimpleNamespace(user_id='owner'))['broadcast_allowed'] is False


def test_existing_grant_is_rejected_when_policy_requires_missing_consent(monkeypatch):
    from app.services import spectator_authority as authority
    monkeypatch.setattr(authority, 'eligible', lambda *a: ({'broadcast_allowed': False}, {}))
    conn = SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: {'id': 'grant'}))
    with pytest.raises(spectators.Denied):
        authority.validate(conn, 'viewer', 'queued', 't' * 32)
