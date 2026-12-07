"""P8: validação de entrada e registro da conferência, sem banco."""
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from app.core.errors import AppError
from app.services import console_profiles as profiles


NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


@pytest.mark.parametrize('attested', [False, True])
def test_review_records_only_explicit_attestation(monkeypatch, attested):
    row = dict(is_current=True, version=2, profile_version=2, state='proposto',
               account_status='linked', actual_account='42', expected_account_enc='cipher')
    monkeypatch.setattr(profiles, 'device_for_console', lambda *a: {'id': 'device'})
    monkeypatch.setattr(profiles, 'lock_idle', lambda *a: None)
    monkeypatch.setattr(profiles, 'one', Mock(side_effect=[row, row]))
    monkeypatch.setattr(profiles.security, 'decrypt', lambda value: '42')
    monkeypatch.setattr(profiles.timeutil, 'now', lambda: NOW)
    audit = Mock()
    monkeypatch.setattr(profiles, 'audit_event', audit)
    conn = Mock()
    profiles.review(conn, 'console', 'profile', 2, 'authenticated-admin', 'aprovar', name_unique_attested=attested)
    sql, params = conn.execute.call_args.args
    assert 'name_unique_attested_by' in sql and 'name_unique_attested_version' in sql
    assert params == ('authenticated-admin', NOW, 'authenticated-admin' if attested else None,
                      NOW if attested else None, 2 if attested else None, 'profile')
    assert audit.call_args.kwargs['details'] == {'version': 2, 'name_unique_attested': attested}


@pytest.mark.parametrize('action,attested', [('aprovar', 'true'), ('aprovar', 1),
    ('retirar', True), ('suspender', True), ('recusar', True)])
def test_invalid_attestation_cannot_write(action, attested):
    conn = Mock()
    with pytest.raises(AppError) as exc:
        profiles.review(conn, 'console', 'profile', 2, 'admin', action, name_unique_attested=attested)
    assert exc.value.code == 'profile_attestation'
    conn.execute.assert_not_called()


@pytest.mark.parametrize('value', ['true', 1, None])
def test_api_attestation_requires_boolean(value):
    from pydantic import ValidationError
    from app.routers.console_profiles import ReviewIn
    with pytest.raises(ValidationError):
        ReviewIn(profile_id='00000000-0000-4000-8000-000000000001', version=2,
                 action='aprovar', name_unique_attested=value)


def test_api_cannot_choose_attesting_actor_or_time():
    from pydantic import ValidationError
    from app.routers.console_profiles import ReviewIn
    with pytest.raises(ValidationError):
        ReviewIn(profile_id='00000000-0000-4000-8000-000000000001', version=2, action='aprovar',
                 name_unique_attested=True, name_unique_attested_by='someone-else')
