"""P8: integração preparada para PostgreSQL descartável; não executar em produção."""
import pytest

from app.core.db import one, tx
from app.services import profile_guard
from conftest import admin_api
from test_console_profiles import owned, propose, review  # noqa: F401


def test_admin_attestation_is_bound_to_actor_time_and_version(owned):
    profile = propose(owned)
    api, actor = admin_api('attestation_admin')
    response = api.post(f"/admin/consoles/{owned['console']['id']}/profile/review", json={
        'profile_id': str(profile['id']), 'version': profile['version'], 'action': 'aprovar',
        'name_unique_attested': True})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['name_unique_attested_by'] == str(actor['id'])
    assert data['name_unique_attested_at'] == data['approved_at']
    assert data['name_unique_attested_version'] == profile['version']
    assert 'expected_account_enc' not in data and 'expected_account_id' not in data
    with tx() as conn:
        row = one(conn, 'select *,version profile_version from console_profiles where id=%s', (profile['id'],))
    assert profile_guard.profile_target(row)['profile_name_unique'] is True


def test_generic_approval_has_no_name_attestation(owned):
    profile = review(owned, propose(owned))
    assert profile['name_unique_attested_by'] is None
    assert profile['name_unique_attested_at'] is None
    assert profile['name_unique_attested_version'] is None


@pytest.mark.parametrize('change', ['proposal', 'account', 'suspend', 'name'])
def test_replacement_invalidates_attestation(owned, change):
    profile = propose(owned)
    review(owned, profile, name_unique_attested=True)
    if change == 'proposal':
        replacement = propose(owned, profile['version'], 'Novo nome')
        assert replacement['name_unique_attested_by'] is None
    elif change == 'suspend':
        review(owned, profile, 'suspender')
    else:
        with tx() as conn:
            if change == 'account':
                conn.execute("update psn_accounts set account_id='43' where id=%s", (owned['account']['id'],))
            else:
                conn.execute("update console_profiles set display_name='Nome alterado' where id=%s", (profile['id'],))
    with tx() as conn:
        row = one(conn, 'select *,version profile_version from console_profiles where id=%s', (profile['id'],))
    assert row['name_unique_attested_by'] is None
    assert row['name_unique_attested_at'] is None
    assert row['name_unique_attested_version'] is None
    assert profile_guard.profile_target(row)['profile_name_unique'] is False
