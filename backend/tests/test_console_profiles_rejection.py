"""MEL-0045: recusa versionada, privacidade e reenvio (banco descartável)."""
import pytest

from app.migrate import MIGRATIONS_DIR
from app.core.db import one, tx
from app.services import notifications
from conftest import admin_api, make_user
from test_console_profiles import owned, owner_api, propose
from test_console_profiles_c1 import material, operational


REASON = 'Corrija o nome na barra do console <antes> de reenviar.'


def payload(profile, **changes):
    return {'profile_id': str(profile['id']), 'version': profile['version'],
            'action': 'recusar', 'reason': REASON, **changes}


def test_rejection_migration_can_be_reapplied_without_losing_metadata(owned):
    profile = propose(owned)
    admin, _ = admin_api('migration_reject')
    path = f"/admin/consoles/{owned['console']['id']}/profile/review"
    response = admin.post(path, json=payload(profile))
    assert response.status_code == 200, response.text
    migration = (MIGRATIONS_DIR / '072_console_profile_rejection.sql').read_text(encoding='utf-8')
    with tx() as conn:
        before = one(conn, 'select * from console_profiles where id=%s', (profile['id'],))
        for _ in range(2):
            conn.execute(migration)
        assert one(conn, 'select * from console_profiles where id=%s', (profile['id'],)) == before
        assert one(conn, "select count(*) n from notification_templates where code='profile_rejected'")['n'] == 2


def test_reject_notifies_only_owner_preserves_material_and_allows_resubmission(owned):
    profile = propose(owned)
    material(owned)
    api = owner_api(owned)
    admin, actor = admin_api('reject_admin')
    path = f"/admin/consoles/{owned['console']['id']}/profile/review"
    with tx() as conn:
        before = one(conn, 'select * from console_connection_configs where console_id=%s', (owned['console']['id'],))
        device = one(conn, 'select * from physical_console_devices where id=%s', (owned['console']['physical_device_id'],))
        materials = operational(conn)
    response = admin.post(path, json=payload(profile, reason='  ' + REASON + '  '))
    assert response.status_code == 200, response.text
    rejected = response.json()
    assert rejected['state'] == 'recusado' and rejected['rejection_reason'] == REASON
    assert rejected['version'] == profile['version'] and rejected['rejected_by'] == str(actor['id'])
    assert rejected['rejected_at'] and rejected['is_current']
    owner_path = f"/owner/consoles/{owned['console']['id']}/profile"
    assert api.get(owner_path).json()['profile'] == rejected
    foreign = owner_api({**owned, 'owner': make_user('foreign_reject', roles=('owner',))})
    assert foreign.get(owner_path).status_code == 404
    with tx() as conn:
        assert one(conn, 'select * from console_connection_configs where console_id=%s', (owned['console']['id'],)) == before
        assert operational(conn) == materials
        after = one(conn, 'select * from physical_console_devices where id=%s', (device['id'],))
        for key in ('profile_version', 'profile_deadline', 'profile_required_since', 'profile_expired_at'):
            assert after[key] == device[key]
        audit = one(conn, "select * from audit_logs where action='profile.recusar'")
        assert audit['actor_user_id'] == actor['id'] and audit['reason'] == REASON
        assert audit['details']['version'] == profile['version']
        delivery = one(conn, "select * from notification_deliveries where event_code='profile_rejected'")
        assert delivery['user_id'] == owned['owner']['id']
        assert delivery['payload']['motivo'] == REASON
        template = one(conn, "select * from notification_templates where code='profile_rejected' and channel='email'")
        rendered = notifications.render(template['body_html'], delivery['payload'], True)
        assert '&lt;antes&gt;' in rendered and '<antes>' not in rendered and 'TIME DE FORA' in rendered
        assert 'expected_account' not in str(delivery['payload'])
    assert notifications.process_deliveries(only_id=str(delivery['id']))['sent'] == 1
    with tx() as conn:
        mail = one(conn, 'select * from dev_mailbox where to_address=%s order by created_at desc limit 1',
                   (owned['owner']['email'],))
        assert REASON in mail['body_text'] and '&lt;antes&gt;' in mail['body_html']
        assert 'TIME DE FORA' in mail['body_html']
    assert admin.post(path, json=payload(profile)).status_code == 409
    next_profile = propose(owned, version=profile['version'])
    assert next_profile['version'] == profile['version'] + 1 and next_profile['state'] == 'proposto'
    assert next_profile['rejection_reason'] is None
    with tx() as conn:
        history = one(conn, 'select * from console_profiles where id=%s', (profile['id'],))
        assert history['rejection_reason'] == REASON and history['rejected_by'] == actor['id']
        assert not history['is_current']
        assert one(conn, "select count(*) n from notification_deliveries where event_code='profile_rejected'")['n'] == 1


@pytest.mark.parametrize('reason', [None, '', '   ', 'curto', 'x' * 1001])
def test_rejection_requires_reason_without_mutation(owned, reason):
    profile = propose(owned)
    admin, _ = admin_api('reason_admin')
    body = payload(profile, reason=reason)
    if reason is None:
        del body['reason']
    response = admin.post(f"/admin/consoles/{owned['console']['id']}/profile/review", json=body)
    assert response.status_code == 422, response.text
    with tx() as conn:
        assert one(conn, 'select state from console_profiles')['state'] == 'proposto'
        assert not one(conn, "select 1 from notification_deliveries where event_code='profile_rejected'")


def test_rejection_refuses_stale_version_and_non_admin(owned):
    old = propose(owned)
    current = propose(owned, version=old['version'])
    admin, _ = admin_api('stale_reject')
    path = f"/admin/consoles/{owned['console']['id']}/profile/review"
    assert admin.post(path, json=payload(old)).status_code == 409
    assert admin.post(path, json=payload(current, version=old['version'])).status_code == 409
    assert owner_api(owned).post(path, json=payload(current)).status_code == 403
    operator, _ = admin_api('operator_reject', role='operator')
    assert operator.post(path, json=payload(current)).status_code == 403
    assert admin.post(path, json=payload(current)).status_code == 200


def test_approved_proposal_cannot_be_rejected(owned):
    profile = propose(owned)
    admin, _ = admin_api('approved_reject')
    path = f"/admin/consoles/{owned['console']['id']}/profile/review"
    assert admin.post(path, json=payload(profile, action='aprovar', reason=None)).status_code == 200
    assert admin.post(path, json=payload(profile)).status_code == 409
