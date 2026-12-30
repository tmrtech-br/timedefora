"""Bordas do prazo para repasses existentes e novas apurações."""
from app import worker
from app.core.db import one, tx
from app.services import owner_payouts
from conftest import admin_api, at, enrollment_payload, login, make_user, pay, reserve
from test_repasses import _console_do_dono, _real_sale


def test_proprietario_aprovacao_e_recalculo_do_pendente(world, freeze):
    owner = make_user('dono_card598', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('jogador_card598'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    _real_sale(rid)
    worker.tick()
    session = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{session['session_id']}/end").status_code == 200
    freeze(at(9, 7, 59))
    with tx() as conn:
        assert owner_payouts.schedule_due(conn) == 0
    freeze(at(9, 8))
    with tx() as conn:
        assert owner_payouts.schedule_due(conn) == 1
        payout = one(conn, 'select p.id from owner_payouts p join owner_settlements s on s.id=p.settlement_id where s.reservation_id=%s', (rid,))
    superadmin, _ = admin_api('super_pendencia598')
    assert superadmin.put('/admin/settings/payout_delay_days', json={'value': 10, 'reason': 'Prazo atualizado'}).status_code == 200
    with tx() as conn:
        assert one(conn, "select 1 from notifications where user_id=%s and event_code='payout_delay_changed'", (owner['id'],))
        assert one(conn, "select 1 from notification_deliveries where user_id=%s and event_code='payout_delay_changed'", (owner['id'],))
        assert owner_payouts.dispatch(conn) == 0
        assert one(conn, 'select status from owner_payouts where id=%s', (payout['id'],))['status'] == 'scheduled'
    freeze(at(12, 8))
    with tx() as conn:
        assert owner_payouts.dispatch(conn) == 1


def test_prazo_restrito_validado_e_auditado(world):
    admin, _ = admin_api('admin_prazo598', role='admin')
    superadmin, actor = admin_api('super_prazo598')
    body = {'value': 10, 'reason': 'Atualização do prazo'}
    assert admin.put('/admin/settings/payout_delay_days', json=body).status_code == 403
    for value in (0, 31, True, '7'):
        assert superadmin.put('/admin/settings/payout_delay_days', json={**body, 'value': value}).status_code == 422
    assert superadmin.put('/admin/settings/payout_delay_days', json=body).status_code == 200
    with tx() as conn:
        event = one(conn, "select actor_user_id, details, occurred_at from audit_logs where action='settings.changed' and record_id='payout_delay_days' order by occurred_at desc limit 1")
    assert event['actor_user_id'] == actor['id']
    assert event['details']['previous_value'] == 7
    assert event['details']['value'] == 10
    assert event['occurred_at'] is not None


def test_candidata_proprietario_exige_novo_aceite_apos_publicacao(world):
    from app.services import owner_terms
    from app.core.errors import AppError
    import pytest

    owner = make_user('dono_termos598', roles=('client', 'owner'))
    api = _console_do_dono(world, owner)
    with tx() as conn:
        candidate = one(conn, "select id, body, is_current, requires_legal_review from policy_documents where kind='owner_terms' and version='2.4'")
        assert candidate and not candidate['is_current'] and candidate['requires_legal_review']
        assert '{prazo_repasse_novo}' in candidate['body']
        conn.execute("update policy_documents set is_current=false where kind='owner_terms' and is_current")
        conn.execute("update policy_documents set is_current=true, requires_legal_review=false, published_at=now() where id=%s", (candidate['id'],))
    with tx() as conn:
        with pytest.raises(AppError) as exc:
            owner_terms.require_sale_acceptance(conn, owner['id'])
        assert exc.value.code == 'owner_terms_required'
    terms = api.get('/owner/program-terms').json()
    assert terms['version'] == '2.4' and terms['accepted_at'] is None
    assert api.post('/owner/terms/accept', json=enrollment_payload(terms)).status_code == 200
    with tx() as conn:
        owner_terms.require_sale_acceptance(conn, owner['id'])


def test_candidata_streamer_exige_novo_aceite_apos_publicacao(world):
    from test_card597_streamer_s1 import _accept, _linked
    from app.services import streamer_link

    admin, _ = admin_api('super_streamer_598')
    _, user, api = _linked(admin, 'streamer_card598')
    assert _accept(api).status_code == 200
    with tx() as conn:
        candidate = one(conn, "select id, is_current, requires_legal_review from policy_documents where kind='streamer_terms' and version='card598-v1'")
        assert candidate and not candidate['is_current'] and candidate['requires_legal_review']
        conn.execute("update policy_documents set is_current=false where kind='streamer_terms' and is_current")
        conn.execute("update policy_documents set is_current=true, requires_legal_review=false, published_at=now() where id=%s", (candidate['id'],))
        assert streamer_link.terms_pending(conn, user['id'])
    assert _accept(api).status_code == 200
    with tx() as conn:
        assert not streamer_link.terms_pending(conn, user['id'])
