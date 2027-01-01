"""Bordas do prazo para repasses existentes e novas apurações."""
import pytest

from app import worker
from app.core.db import all_, one, tx
from app.services import owner_payouts
from conftest import admin_api, at, enrollment_payload, login, make_user, pay, reserve
from test_repasses import _console_do_dono, _real_sale


@pytest.fixture(autouse=True)
def preservar_politicas(clean):
    with tx() as conn:
        rows = all_(conn, "select id, is_current, requires_legal_review, published_at, body from policy_documents where kind in ('owner_terms','streamer_terms')")
    yield
    ids = [row['id'] for row in rows]
    with tx() as conn:
        conn.execute("update policy_documents set is_current=false where kind in ('owner_terms','streamer_terms') and is_current")
        conn.execute("delete from policy_acceptances where policy_id in (select id from policy_documents where kind in ('owner_terms','streamer_terms') and not (id = any(%s)))", (ids,))
        conn.execute("delete from policy_documents where kind in ('owner_terms','streamer_terms') and not (id = any(%s))", (ids,))
        for row in rows:
            conn.execute('update policy_documents set is_current=%s, requires_legal_review=%s, published_at=%s, body=%s where id=%s',
                         (row['is_current'], row['requires_legal_review'], row['published_at'], row['body'], row['id']))


def test_venda_antiga_pendente_adota_parametro_vigente(world, freeze):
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
        assert owner_payouts.dispatch(conn) == 0
        assert one(conn, 'select status from owner_payouts where id=%s', (payout['id'],))['status'] == 'scheduled'
    freeze(at(12, 8))
    with tx() as conn:
        assert owner_payouts.dispatch(conn) == 1
        assert one(conn, 'select status from owner_payouts where id=%s', (payout['id'],))['status'] == 'awaiting_manual'


def test_repasse_manual_imaturo_nao_expoe_chave_nem_acao(world, freeze):
    owner = make_user('dono_imaturidade598', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('jogador_imaturidade598'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    _real_sale(rid)
    worker.tick()
    session = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{session['session_id']}/end").status_code == 200
    freeze(at(3, 9))
    with tx() as conn:
        conn.execute('update reservations set owner_payout_days=7 where id=%s', (rid,))
        st = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
        payout = one(conn, """insert into owner_payouts(settlement_id,owner_user_id,amount_cents,
                     destination_kind,destination_masked,status,scheduled_for)
                     values (%s,%s,%s,'pix','***','awaiting_manual',%s) returning id""",
                     (st['id'], owner['id'], st['owner_cents'], at(3, 9)))
    admin, _ = admin_api('super_imaturidade598')
    assert not any(row['id'] == str(payout['id']) for row in admin.get('/admin/owner-payouts').json())
    response = admin.post(f"/admin/owner-payouts/{payout['id']}/mark-paid", json={})
    assert response.status_code == 409 and response.json()['code'] == 'payout_unavailable'
    freeze(at(9, 8))
    admin, _ = admin_api('super_imaturo598_depois')
    rows = admin.get('/admin/owner-payouts').json()
    assert any(row['id'] == str(payout['id']) and row['destination'] for row in rows)


def test_prazo_restrito_validado_e_auditado(world):
    admin, _ = admin_api('admin_prazo598', role='admin')
    superadmin, actor = admin_api('super_prazo598')
    body = {'value': 10, 'reason': 'Atualização do prazo'}
    assert admin.put('/admin/settings/payout_delay_days', json=body).status_code == 403
    assert superadmin.put('/admin/settings/payout_delay_days', json={'value': 10, 'reason': ''}).status_code == 422
    for value in (0, 31, True, '7'):
        assert superadmin.put('/admin/settings/payout_delay_days', json={**body, 'value': value}).status_code == 422
    assert superadmin.put('/admin/settings/payout_delay_days', json=body).status_code == 200
    with tx() as conn:
        event = one(conn, "select actor_user_id, details, occurred_at from audit_logs where action='owner.payout_delay_changed' and record_id='payout_delay_days' order by occurred_at desc limit 1")
    assert event['actor_user_id'] == actor['id']
    assert event['details']['previous_value'] == 7
    assert event['details']['value'] == 10
    assert event['occurred_at'] is not None


def test_candidata_proprietario_exige_novo_aceite_apos_publicacao(world):
    from app.services import owner_terms
    owner = make_user('dono_termos598', roles=('client', 'owner'))
    api = _console_do_dono(world, owner)
    with tx() as conn:
        candidate = one(conn, "select id, body, is_current, requires_legal_review from policy_documents where kind='owner_terms' and version='2.4'")
        assert candidate and not candidate['is_current'] and candidate['requires_legal_review']
        assert '{prazo_repasse_novo}' in candidate['body']
        conn.execute("update policy_documents set is_current=false where kind='owner_terms' and is_current")
        conn.execute("update policy_documents set is_current=true, requires_legal_review=false, published_at=now() where id=%s", (candidate['id'],))
    with tx() as conn:
        owner_terms.require_sale_acceptance(conn, owner['id'])  # termo novo não bloqueia a venda
    assert api.get('/owner/payouts').status_code == 200
    assert api.get('/owner/payout-destination').status_code == 200
    assert api.put('/owner/payout-destination', json={'kind':'pix', 'pix_key':'dono@exemplo.com', 'current_password':'SenhaForte123'}).status_code == 200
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
        candidate = one(conn, """select id, body, is_current, requires_legal_review, requires_reacceptance, published_at
            from policy_documents where kind='streamer_terms' and not is_current and body like %s""",
            ('%Este prazo se aplica a novas vendas após o aceite deste termo.%',))
        assert candidate and not candidate['is_current'] and candidate['requires_legal_review']
        assert candidate['requires_reacceptance'] and candidate['published_at'] is None
        assert 'A parceria é exclusiva para pessoas com 18 anos ou mais.' in candidate['body']
        conn.execute("update policy_documents set is_current=false where kind='streamer_terms' and is_current")
        conn.execute("update policy_documents set is_current=true, requires_legal_review=false, published_at=now() where id=%s", (candidate['id'],))
        assert streamer_link.terms_pending(conn, user['id'])
    assert _accept(api).status_code == 200
    with tx() as conn:
        assert not streamer_link.terms_pending(conn, user['id'])


def test_venda_nova_congela_aceite_mesmo_apos_mudar_parametro(world, freeze):
    from app.services import payout_deadline
    owner = make_user('dono_snapshot598', roles=('client', 'owner'))
    api = _console_do_dono(world, owner)
    with tx() as conn:
        candidate = one(conn, "select id,body from policy_documents where kind='owner_terms' and version='2.4'")
        body = payout_deadline.freeze_policy_body(conn, 'owner_terms', '2.4', candidate['body'])
        conn.execute("update policy_documents set is_current=false where kind='owner_terms' and is_current")
        conn.execute("update policy_documents set is_current=true, requires_legal_review=false, published_at=now(), body=%s where id=%s", (body, candidate['id']))
    terms = api.get('/owner/program-terms').json()
    assert api.post('/owner/terms/accept', json=enrollment_payload(terms)).status_code == 200
    freeze(at(2, 8))
    first = reserve(login(make_user('snapshot_598_a')), world, 10).json()['id']
    admin, _ = admin_api('super_snapshot598')
    assert admin.put('/admin/settings/payout_delay_days', json={'value': 30, 'reason': 'Novo prazo proposto'}).status_code == 200
    second = reserve(login(make_user('snapshot_598_b')), world, 10).json()['id']
    with tx() as conn:
        rows = all_(conn, 'select id, owner_payout_days from reservations where id = any(%s)', ([first, second],))
        assert {row['owner_payout_days'] for row in rows} == {7}
        draft = one(conn, "select is_current, requires_legal_review, body from policy_documents where kind='owner_terms' and version='2.5'")
        assert draft and not draft['is_current'] and draft['requires_legal_review']
        assert '{prazo_repasse_novo}' in draft['body']


def test_venda_mantem_ultimo_prazo_aceito_apos_publicacao_posterior(world):
    from psycopg.types.json import Jsonb
    from app.services import payout_deadline
    owner = make_user('dono_vig598', roles=('client', 'owner'))
    streamer = make_user('stream_vig598')
    with tx() as conn:
        for kind, context, user, clause in (
            ('owner_terms', 'owner_enrollment', owner, payout_deadline.OWNER_PAYOUT_CLAUSE),
            ('streamer_terms', 'streamer_enrollment', streamer, payout_deadline.STREAMER_PAYOUT_CLAUSE),
        ):
            conn.execute('update policy_documents set is_current=false where kind=%s and is_current', (kind,))
            prior_body = clause + ' 7 dias após a aprovação do pagamento.'
            prior = one(conn, """insert into policy_documents(kind,version,title,body,is_current,requires_legal_review,published_at)
                values (%s,'99.1','Anterior',%s,false,false,now()) returning id""", (kind, prior_body))
            conn.execute("""insert into policy_acceptances(user_id,policy_id,context,details) values (%s,%s,%s,%s)""",
                (user['id'], prior['id'], context, Jsonb({'body': prior_body})))
            later_body = clause + ' 10 dias após a aprovação do pagamento.'
            one(conn, """insert into policy_documents(kind,version,title,body,is_current,requires_legal_review,published_at)
                values (%s,'99.2','Novo',%s,true,false,now()) returning id""", (kind, later_body))
        assert payout_deadline.sale_snapshot(conn, owner['id'], streamer['id']) == {
            'owner_payout_days': 7, 'streamer_payout_days': 7}
        for kind, context, user in (('owner_terms', 'owner_enrollment', owner),
                                    ('streamer_terms', 'streamer_enrollment', streamer)):
            current = one(conn, 'select id, body from policy_documents where kind=%s and is_current', (kind,))
            conn.execute("""insert into policy_acceptances(user_id,policy_id,context,details,accepted_at)
                values (%s,%s,%s,%s,now() + interval '1 second')""",
                (user['id'], current['id'], context, Jsonb({'body': current['body']})))
        assert payout_deadline.sale_snapshot(conn, owner['id'], streamer['id']) == {
            'owner_payout_days': 10, 'streamer_payout_days': 10}


def test_revisao_data_aprovacao_exige_superadmin_e_auditoria(world, freeze):
    owner = make_user('dono_revisao665', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('jogador_revisao665'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    _real_sale(rid)
    worker.tick()
    session = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{session['session_id']}/end").status_code == 200
    with tx() as conn:
        payment = one(conn, "select id from payments where reservation_id=%s and status='approved'", (rid,))
        conn.execute('update payments set approved_at=null where id=%s', (payment['id'],))
    freeze(at(9, 8, 6))
    with tx() as conn:
        assert owner_payouts.schedule_due(conn) == 0
    admin, _ = admin_api('admin_revisao665', role='admin')
    superadmin, actor = admin_api('super_revisao665')
    mfa_pending, pending_actor = admin_api('super_revisao665_mfa')
    with tx() as conn:
        conn.execute('update auth_sessions set mfa_verified_at=null where user_id=%s', (pending_actor['id'],))
    body = {'approved_at': at(2, 8).isoformat(), 'reason': 'Comprovante conferido no provedor'}
    url = f"/admin/payouts/missing-approval/{payment['id']}"
    assert any(row['id'] == str(payment['id']) for row in superadmin.get('/admin/payouts/missing-approval').json())
    assert admin.post(url, json=body).status_code == 403
    pending_response = mfa_pending.post(url, json=body)
    assert pending_response.status_code == 403 and pending_response.json()['code'] == 'mfa_required'
    with tx() as conn:
        assert one(conn, 'select approved_at from payments where id=%s', (payment['id'],))['approved_at'] is None
        assert not one(conn, "select 1 from audit_logs where action='payment.approval_date_verified' and record_id=%s", (str(payment['id']),))
    assert superadmin.post(url, json={**body, 'approved_at': at(1, 8).isoformat()}).status_code == 422
    assert superadmin.post(url, json={**body, 'approved_at': at(10, 8).isoformat()}).status_code == 422
    assert superadmin.post(url, json={**body, 'approved_at': '2026-12-02T08:00:00'}).status_code == 422
    assert superadmin.post(url, json={**body, 'reason': '     '}).status_code == 422
    assert superadmin.post(url, json={**body, 'extra': True}).status_code == 422
    with tx() as conn:
        st = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
        po = one(conn, """insert into owner_payouts(settlement_id, owner_user_id, amount_cents, status, scheduled_for)
            values (%s,%s,%s,'scheduled',%s) returning id""", (st['id'], owner['id'], st['owner_cents'], at(2, 8, 5)))
    assert superadmin.post(url, json=body).status_code == 409
    assert all(row['id'] != str(payment['id']) for row in superadmin.get('/admin/payouts/missing-approval').json())
    with tx() as conn:
        conn.execute("update owner_payouts set status='cancelled' where id=%s", (po['id'],))
    assert superadmin.post(url, json=body).status_code == 200
    assert superadmin.post(url, json=body).status_code == 409
    with tx() as conn:
        row = one(conn, 'select approved_at from payments where id=%s', (payment['id'],))
        event = one(conn, "select actor_user_id, reason from audit_logs where action='payment.approval_date_verified' and record_id=%s", (str(payment['id']),))
    assert row['approved_at'] == at(2, 8)
    assert event['actor_user_id'] == actor['id']
    assert event['reason'] == body['reason']


def test_prazo_repasse_serializa_agendamento_com_alteracao(world):
    with tx() as scheduling_conn, tx() as settings_conn:
        owner_payouts.schedule_due(scheduling_conn)
        row = one(settings_conn, 'select pg_try_advisory_xact_lock(%s) as acquired', (598071,))
        assert not row['acquired']
    with tx() as settings_conn:
        row = one(settings_conn, 'select pg_try_advisory_xact_lock(%s) as acquired', (598071,))
        assert row['acquired']


def test_prazo_bloqueado_exibe_venda_de_envio_pendente(world, freeze):
    freeze(at(2, 8))
    player = login(make_user('jogador_envio665'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    with tx() as conn:
        payment = one(conn, "select id from payments where reservation_id=%s and status='approved'", (rid,))
        conn.execute("""insert into stripe_transfers(payment_id, owner_cents, streamer_cents, status)
                         values (%s, 1, 0, 'sending')""", (payment['id'],))
    admin, _ = admin_api('super_envio665')
    response = admin.put('/admin/settings/payout_delay_days', json={'value': 8, 'reason': 'Alteração solicitada'})
    assert response.status_code == 409
    assert response.json()['code'] == 'payout_in_progress'
    assert str(payment['id']) in response.text


def test_lote_stripe_legado_usa_somente_repasse_pendente_da_parcela(world, freeze):
    from datetime import timedelta
    from uuid import uuid4
    from app.services import stripe_payouts

    owner = make_user('dono_lote665', roles=('client', 'owner'))
    _console_do_dono(world, owner)
    freeze(at(2, 8))
    player = login(make_user('jogador_lote665'))
    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    worker.tick()
    session = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{session['session_id']}/end").status_code == 200
    base = at(2, 8, 5)
    with tx() as conn:
        payment = one(conn, "select id from payments where reservation_id=%s and status='approved'", (rid,))
        settlement = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
        conn.execute("update payments set provider='stripe', approved_at=null where id=%s", (payment['id'],))
        conn.execute("""insert into stripe_splits(payment_id,total_cents,refunded_cents,owner_cents,streamer_cents,platform_cents)
                        values (%s,1000,0,500,0,500)""", (payment['id'],))
        conn.execute("""insert into owner_payouts(settlement_id,owner_user_id,amount_cents,status,scheduled_for,created_at)
                        values (%s,%s,%s,'scheduled',%s,%s)""", (settlement['id'], owner['id'], settlement['owner_cents'], base, base))
        batch = uuid4()
        due = base + timedelta(days=7)
        def candidates(moment):
            return {row['id'] for row in stripe_payouts._candidates(conn, batch, moment, moment)}
        assert payment['id'] not in candidates(due - timedelta(microseconds=1))
        assert payment['id'] in candidates(due)
        conn.execute("update owner_payouts set status='cancelled' where settlement_id=%s", (settlement['id'],))
        assert payment['id'] not in candidates(due + timedelta(days=1))
        conn.execute("update owner_payouts set status='scheduled' where settlement_id=%s", (settlement['id'],))
        conn.execute('update stripe_splits set owner_cents=0, streamer_cents=500 where payment_id=%s', (payment['id'],))
        assert payment['id'] not in candidates(due + timedelta(days=1))
