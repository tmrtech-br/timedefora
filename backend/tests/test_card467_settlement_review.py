"""Card 467: revisão administrativa de apurações retidas (liberar / rejeitar) em banco descartável."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app import worker
from app.core.db import all_, insert, one, tx
from app.services import account_deletion, owner_payouts, owner_settlements
from conftest import admin_api, at, login, make_user, pay, reserve
from test_repasses import _console_do_dono, _real_sale


def _make_held_real_session(world, freeze, name: str, *, end_reason: str = 'failure',
                            mark_real: bool = True, full_coupon: bool = False,
                            coupon_adapter: str = 'local_bridge', coupon_after_cutoff: bool = True):
    owner = make_user(f'dono_{name}', roles=('client', 'owner'))
    owner_api = _console_do_dono(world, owner)
    freeze(at(2, 8, 0))
    player = login(make_user(f'jogador_{name}'))
    if full_coupon:
        with tx() as conn:
            code = f'CUP100_{name[:12]}'.upper()
            insert(conn, 'coupons', {'code': code, 'discount_type': 'percent', 'discount_value': 100})
            # Cupom integral inserido direto na reserva/sessão: reserva sem pagamento algum.
            conn.execute("""insert into global_settings(key,value) values ('payments_real_since',%s)
                on conflict (key) do update set value=excluded.value""",
                (Jsonb(at(2, 7 if coupon_after_cutoff else 9).isoformat()),))
            r = insert(conn, 'reservations', {
                'code': f'LP-{uuid4().hex[:6].upper()}',
                'user_id': player.get('/me').json()['id'],
                'owner_user_id': owner['id'],
                'console_id': world['console']['id'],
                'game_id': world['game']['id'],
                'assignment_id': world['assignment']['id'],
                'starts_at': at(2, 8, 0),
                'ends_at': at(2, 8, 10),
                'blocked_until': at(2, 8, 10),
                'mode': 'scheduled',
                'minutes': 10,
                'price_cents': 1000,
                'discount_cents': 1000,
                'total_cents': 0,
                'owner_share_bps': 3000,
                'coupon_id': one(conn, 'select id from coupons where code=%s', (code,))['id'],
                'status': 'completed',
                'created_at': at(2, 8, 0),
            })
            insert(conn, 'game_sessions', {
                'reservation_id': r['id'],
                'console_id': world['console']['id'],
                'user_id': r['user_id'],
                'status': 'ended',
                'adapter_method': coupon_adapter,
                'contract_starts_at': at(2, 8, 0),
                'contract_ends_at': at(2, 8, 10),
                'ended_at': at(2, 8, 5),
                'end_reason': 'time_up',
            })
            owner_settlements.refresh(conn, r['id'])
            st = one(conn, 'select * from owner_settlements where reservation_id=%s', (r['id'],))
        return owner, owner_api, r['id'], st

    rid = reserve(player, world, 10).json()['id']
    assert pay(player, rid).status_code == 200
    if mark_real:
        _real_sale(rid)
    worker.tick()
    joined = player.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    freeze(at(2, 8, 5))
    assert player.post(f"/sessions/{joined['session_id']}/end").status_code == 200
    with tx() as conn:
        conn.execute('update game_sessions set end_reason=%s where id=%s', (end_reason, joined['session_id']))
        owner_settlements.refresh(conn, rid)
        st = one(conn, 'select * from owner_settlements where reservation_id=%s', (rid,))
    return owner, owner_api, rid, st


def test_authorization_requires_admin(world, freeze):
    owner, owner_api, _, st = _make_held_real_session(world, freeze, 'c467_auth')
    operator = login(make_user('op_c467', roles=('operator',)))
    client = login(make_user('cli_c467'))
    payload = {'reason': 'Teste', 'expected_version': st['version'], 'idempotency_key': str(uuid4())}
    for api in (owner_api, operator, client):
        assert api.get('/admin/owner-payouts/review').status_code == 403
        assert api.get('/admin/owner-payouts/review/decisions').status_code == 403
        assert api.post(f"/admin/owner-payouts/review/{st['id']}/release", json=payload).status_code == 403
        assert api.post(f"/admin/owner-payouts/review/{st['id']}/reject", json={**payload, 'confirm_definitive': True}).status_code == 403


def test_release_real_held_settlement_schedules_normally_without_sending_money(world, freeze):
    owner, owner_api, rid, st = _make_held_real_session(world, freeze, 'c467_rel')
    assert st['status'] == 'held' and st['version'] >= 1 and st['owner_cents'] > 0
    v0 = st['version']
    admin, admin_user = admin_api('adm_c467_rel', role='admin')

    # Listagem mostra causa, origem real e permissão de liberar.
    reviews = admin.get('/admin/owner-payouts/review').json()
    item = next(x for x in reviews if x['id'] == str(st['id']))
    assert item['origin'] == 'real'
    assert item['cause'] == 'session_end_review'
    assert item['can_release'] is True and item['can_reject'] is True
    assert item['version'] == v0

    # Motivo obrigatório e chave de idempotência obrigatória.
    assert admin.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': '   ', 'expected_version': v0, 'idempotency_key': str(uuid4()),
    }).status_code == 422
    assert admin.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': 'Sessão confirmada com o jogador', 'expected_version': v0,
    }).status_code == 422

    # Liberação válida.
    key = str(uuid4())
    internal_reason = 'Sessão validada nos logs internos; falha foi apenas no fechamento'
    res = admin.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': internal_reason,
        'expected_version': v0,
        'expected_owner_cents': st['owner_cents'],
        'expected_cause': 'session_end_review',
        'idempotency_key': key,
    })
    assert res.status_code == 200, res.text
    body = res.json()
    assert body['ok'] is True and body['idempotent'] is False
    assert body['settlement']['status'] == 'eligible'
    assert body['settlement']['version'] == v0 + 1

    # Liberar NÃO envia dinheiro nem cria/paga repasse imediatamente.
    with tx() as conn:
        assert one(conn, 'select count(*) n from owner_payouts where settlement_id=%s', (st['id'],))['n'] == 0
        dec = one(conn, 'select * from owner_settlement_decisions where settlement_id=%s', (st['id'],))
        assert dec['action'] == 'release'
        assert str(dec['actor_user_id']) == str(admin_user['id'])
        assert dec['reason'] == internal_reason
        assert dec['origin_classification'] == 'real'
        assert dec['decided_cause'] == 'session_end_review'
        assert dec['status_before'] == 'held' and dec['status_after'] == 'eligible'
        audit = one(conn, "select * from audit_logs where action='owner.settlement_released' and record_id=%s", (str(st['id']),))
        assert audit is not None and audit['reason'] == internal_reason
        assert one(conn, "select audit_retention_days('owner_settlements','owner.settlement_released',null) d")['d'] == 90
        # Recálculo posterior não desfaz a liberação sem novo bloqueio.
        owner_settlements.refresh(conn, rid)
        assert one(conn, 'select status, version from owner_settlements where id=%s', (st['id'],)) == {
            'status': 'eligible', 'version': v0 + 1,
        }
        # Exclusão continua bloqueada enquanto há saldo pendente.
        codes = {b['code'] for b in account_deletion.impediments(conn, str(owner['id']))}
        assert 'settlements' in codes

    # Portal do proprietário mantém pendente e nunca vaza motivo interno.
    assert owner_api.get('/owner/dashboard').json()['totals']['pending_cents'] == st['owner_cents']
    owner_st = owner_api.get(f"/owner/settlements/{st['id']}").json()
    assert owner_st['status'] == 'eligible'
    assert internal_reason not in str(owner_st)

    # Histórico de decisões no admin lista a decisão.
    decs = admin.get('/admin/owner-payouts/review/decisions').json()
    assert any(d['settlement_id'] == str(st['id']) and d['action'] == 'release' for d in decs)

    # Após 24h, o fluxo normal agenda o repasse (sem pagar automaticamente no provedor manual).
    freeze(at(3, 8, 6))
    worker.tick()
    with tx() as conn:
        po = one(conn, 'select * from owner_payouts where settlement_id=%s', (st['id'],))
        assert po is not None and po['status'] == 'awaiting_manual' and po['amount_cents'] == st['owner_cents']

    # Novo incidente após liberação volta a reter e cancela o repasse não pago.
    with tx() as conn:
        insert(conn, 'service_incidents', {
            'reservation_id': rid,
            'console_id': world['console']['id'],
            'kind': 'stream_failure',
            'description': 'Incidente aberto depois da liberação',
            'created_by': admin_user['id'],
        })
        owner_settlements.refresh(conn, rid)
        assert one(conn, 'select status from owner_settlements where id=%s', (st['id'],))['status'] == 'held'
        assert one(conn, 'select status from owner_payouts where id=%s', (po['id'],))['status'] == 'cancelled'


@pytest.mark.parametrize('blocker,expected_code', [
    ('incident', 'open_incident_blocks_release'),
    ('cancel', 'pending_refund_or_cancel_blocks_release'),
    ('refund', 'pending_refund_or_cancel_blocks_release'),
    ('test_origin', 'origin_test_blocks_release'),
    ('coupon_simulated', 'origin_test_blocks_release'),
    ('coupon_before_cutoff', 'origin_check_blocks_release'),
    ('coupon_incident', 'open_incident_blocks_release'),
    ('coupon_cancel', 'pending_refund_or_cancel_blocks_release'),
    ('missing_payment', 'origin_check_blocks_release'),
])
def test_release_blocked_by_incident_refund_cancel_and_non_real_origins(world, freeze, blocker, expected_code):
    admin, admin_user = admin_api(f'adm_{blocker[-12:]}', role='admin')
    _, _, rid, st = _make_held_real_session(
        world, freeze, f'c467_{blocker[-8:]}', mark_real=blocker != 'test_origin',
        full_coupon=blocker.startswith('coupon'),
        coupon_adapter='simulated' if blocker == 'coupon_simulated' else 'local_bridge',
        coupon_after_cutoff=blocker != 'coupon_before_cutoff')
    blocker = blocker.replace('coupon_', '')
    with tx() as conn:
        if blocker == 'incident':
            insert(conn, 'service_incidents', {
                'reservation_id': rid, 'console_id': world['console']['id'],
                'kind': 'stream_failure', 'description': 'Aberto', 'created_by': admin_user['id'],
            })
        elif blocker == 'cancel':
            player_id = one(conn, 'select user_id from reservations where id=%s', (rid,))['user_id']
            insert(conn, 'cancellation_requests', {
                'reservation_id': rid, 'user_id': player_id, 'status': 'requested', 'reason': 'Solicitado',
            })
        elif blocker == 'refund':
            pm = one(conn, 'select id from payments where reservation_id=%s', (rid,))
            insert(conn, 'refunds', {
                'payment_id': pm['id'], 'reservation_id': rid, 'amount_cents': 100,
                'status': 'processing', 'reason': 'Estorno em curso',
            })
        elif blocker == 'missing_payment':
            conn.execute("update payments set status='rejected' where reservation_id=%s", (rid,))
        if blocker in ('incident', 'cancel', 'missing_payment'):
            owner_settlements.refresh(conn, rid)
        st = one(conn, 'select * from owner_settlements where id=%s', (st['id'],))
    assert st['status'] == 'held'
    r = admin.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': 'Tentando liberar com bloqueio', 'expected_version': st['version'],
        'idempotency_key': str(uuid4()),
    })
    assert r.status_code == 409 and r.json()['code'] == expected_code, r.text
    with tx() as conn:
        assert one(conn, 'select count(*) n from owner_settlement_decisions where settlement_id=%s', (st['id'],))['n'] == 0


def test_release_full_coupon_is_platform_funded_and_never_marked_real(world, freeze):
    owner, owner_api, rid, st = _make_held_real_session(world, freeze, 'c467_cpn', full_coupon=True)
    admin, _ = admin_api('adm_c467_cpn', role='admin')
    assert (st['status'], st['base_cents'], st['owner_cents']) == ('held', 1000, 300)  # sobre o preço cheio
    item = next(x for x in admin.get('/admin/owner-payouts/review').json() if x['id'] == str(st['id']))
    assert (item['origin'], item['cause'], item['can_release']) == ('coupon', 'full_coupon', True)

    url = f"/admin/owner-payouts/review/{st['id']}/release"
    assert admin.post(url, json={'reason': '  ', 'expected_version': st['version'],
                                 'idempotency_key': str(uuid4())}).status_code == 422
    res = admin.post(url, json={'reason': 'Cortesia custeada pela plataforma', 'expected_version': st['version'],
                                'expected_cause': 'full_coupon', 'idempotency_key': str(uuid4())})
    assert res.status_code == 200, res.text
    assert res.json()['settlement']['status'] == 'eligible'

    with tx() as conn:
        dec = one(conn, 'select * from owner_settlement_decisions where settlement_id=%s', (st['id'],))
        assert (dec['origin_classification'], dec['amount_cents']) == ('coupon', 300)
        assert one(conn, "select reason from audit_logs where action='owner.settlement_released' and record_id=%s",
                   (str(st['id']),))['reason'] == 'Cortesia custeada pela plataforma'
        # Nenhum pagamento de provedor é criado: a venda não vira pagamento real.
        assert one(conn, 'select count(*) n from payments where reservation_id=%s', (rid,))['n'] == 0
        real = one(conn, f'select ({owner_payouts.REAL_SETTLEMENT}) r from owner_settlements st where st.id=%s', (st['id'],))
        assert real['r'] is False
        owner_settlements.refresh(conn, rid)                       # recálculo não volta a reter
        assert one(conn, 'select status from owner_settlements where id=%s', (st['id'],))['status'] == 'eligible'
    assert all(x['id'] != str(st['id']) for x in admin.get('/admin/owner-payouts/review').json())

    freeze(at(3, 8, 6))
    worker.tick()
    with tx() as conn:
        po = one(conn, 'select * from owner_payouts where settlement_id=%s', (st['id'],))
    assert (po['status'], po['amount_cents']) == ('awaiting_manual', 300)
    admin, _ = admin_api('adm_c467_cpn2', role='admin')            # sessão nova após avançar o relógio
    listed = admin.get('/admin/owner-payouts').json()
    assert [(p['id'], p['platform_funded']) for p in listed] == [(str(po['id']), True)]
    assert admin.get('/admin/owner-payouts?view=check').json() == []
    paid = admin.post(f"/admin/owner-payouts/{po['id']}/mark-paid", json={'notes': 'Pix enviado pela plataforma'})
    assert paid.status_code == 200, paid.text


def test_released_full_coupon_is_held_again_by_new_incident(world, freeze):
    _, _, rid, st = _make_held_real_session(world, freeze, 'c467_cpi', full_coupon=True)
    admin, admin_user = admin_api('adm_c467_cpi', role='admin')
    assert admin.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': 'Cortesia', 'expected_version': st['version'], 'idempotency_key': str(uuid4()),
    }).status_code == 200
    freeze(at(3, 8, 6))
    worker.tick()
    with tx() as conn:
        po = one(conn, 'select id from owner_payouts where settlement_id=%s', (st['id'],))
        insert(conn, 'service_incidents', {
            'reservation_id': rid, 'console_id': world['console']['id'], 'kind': 'stream_failure',
            'description': 'Aberto depois', 'created_by': admin_user['id']})
        owner_settlements.refresh(conn, rid)
        assert one(conn, 'select status from owner_settlements where id=%s', (st['id'],))['status'] == 'held'
        assert one(conn, 'select status from owner_payouts where id=%s', (po['id'],))['status'] == 'cancelled'


@pytest.mark.parametrize('origin', ['simulated_payment', 'coupon_simulated'])
def test_test_or_simulated_origin_never_becomes_a_real_payout(world, freeze, origin):
    coupon = origin == 'coupon_simulated'
    _, _, _, st = _make_held_real_session(world, freeze, f'c467_{origin[:3]}', mark_real=False,
                                          full_coupon=coupon, coupon_adapter='simulated')
    with tx() as conn:
        # Mesmo forçada a "eligible" por fora da revisão, a origem de teste não gera repasse.
        conn.execute("update owner_settlements set status='eligible' where id=%s", (st['id'],))
    freeze(at(3, 8, 6))
    worker.tick()
    with tx() as conn:
        assert one(conn, 'select count(*) n from owner_payouts where settlement_id=%s', (st['id'],))['n'] == 0


def test_reject_is_definitive_preserves_history_hides_value_and_neutral_message(world, freeze):
    owner, owner_api, rid, st = _make_held_real_session(world, freeze, 'c467_rej', full_coupon=True)
    admin, _ = admin_api('adm_c467_rej', role='admin')

    # Cria um repasse ainda não enviado (awaiting_manual) para comprovar cancelamento transacional na rejeição.
    with tx() as conn:
        po = insert(conn, 'owner_payouts', {
            'settlement_id': st['id'], 'owner_user_id': owner['id'],
            'amount_cents': st['owner_cents'], 'status': 'awaiting_manual', 'scheduled_for': at(2, 8, 5),
        })

    # Sem confirmação expressa -> 422.
    assert admin.post(f"/admin/owner-payouts/review/{st['id']}/reject", json={
        'reason': 'Cupom de cortesia interna', 'expected_version': st['version'],
        'confirm_definitive': False, 'idempotency_key': str(uuid4()),
    }).status_code == 422

    internal_secret_reason = 'MOTIVO_INTERNO_CONFIDENCIAL_AUDITORIA_467'
    res = admin.post(f"/admin/owner-payouts/review/{st['id']}/reject", json={
        'reason': internal_secret_reason,
        'expected_version': st['version'],
        'expected_owner_cents': st['owner_cents'],
        'expected_cause': 'full_coupon',
        'confirm_definitive': True,
        'idempotency_key': str(uuid4()),
    })
    assert res.status_code == 200, res.text
    assert res.json()['settlement']['status'] == 'rejected'
    assert str(po['id']) in res.json()['cancelled_payout_ids']

    # Histórico preservado no banco; repasse cancelado; auditoria registrada.
    with tx() as conn:
        after = one(conn, 'select * from owner_settlements where id=%s', (st['id'],))
        assert after['status'] == 'rejected'
        assert after['owner_cents'] == st['owner_cents']  # histórico preservado!
        assert after['base_cents'] == st['base_cents']
        assert one(conn, 'select status from owner_payouts where id=%s', (po['id'],))['status'] == 'cancelled'
        assert one(conn, "select audit_retention_days('owner_settlements','owner.settlement_rejected',null) d")['d'] == 90
        # refresh() não reabre rejeitada.
        owner_settlements.refresh(conn, rid)
        assert one(conn, 'select status from owner_settlements where id=%s', (st['id'],))['status'] == 'rejected'
        # Exclusão de conta não é mais bloqueada por esta apuração rejeitada.
        codes = {b['code'] for b in account_deletion.impediments(conn, str(owner['id']))}
        assert not ({'settlements', 'payouts'} & codes)
        # Notificação neutra ao proprietário, sem o motivo interno.
        notif = one(conn, "select title, body from notifications where user_id=%s and event_code='owner_settlement_rejected'", (owner['id'],))
        assert notif is not None
        assert internal_secret_reason not in notif['body']
        assert internal_secret_reason not in notif['title']
        assert 'encerrada sem repasse' in notif['body']

    # Rejeitada nunca pode ser reaberta via API.
    reopen = admin.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': 'Tentando reabrir', 'expected_version': after['version'], 'idempotency_key': str(uuid4()),
    })
    assert reopen.status_code == 409 and reopen.json()['code'] == 'settlement_already_rejected'

    # Trigger de banco impede reabrir ou adulterar valor histórico diretamente.
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute("update owner_settlements set status='eligible' where id=%s", (st['id'],))

    # Portal do proprietário: valor some do pendente, dos repasses e do relatório; mensagem neutra sem motivo interno.
    dash = owner_api.get('/owner/dashboard').json()
    assert dash['totals']['pending_cents'] == 0 and dash['totals']['paid_cents'] == 0
    owner_payouts_list = owner_api.get('/owner/payouts').json()
    assert owner_payouts_list == []
    owner_st = owner_api.get(f"/owner/settlements/{st['id']}").json()
    assert owner_st['status'] == 'rejected'
    assert owner_st['owner_cents'] == 0
    assert owner_st['status_message'] == 'Apuração encerrada sem repasse após revisão.'
    assert internal_secret_reason not in str(owner_st)
    assert 'Cupom integral' not in str(owner_st)
    report = owner_api.get(f"/owner/report?date_from=2026-12-01&date_to=2026-12-10").json()
    rep_row = next(r for r in report['rows'] if r['settlement_status'] == 'rejected')
    assert rep_row['owner_cents'] is None
    assert rep_row['settlement_notice'] == 'Apuração encerrada sem repasse após revisão.'
    assert internal_secret_reason not in str(rep_row)


@pytest.mark.parametrize('payout_status,tag', [('processing', 'proc'), ('paid', 'paid')])
def test_cannot_reject_when_payout_processing_or_paid(world, freeze, payout_status, tag):
    owner, _, _, st = _make_held_real_session(world, freeze, f'c467_{tag}')
    admin, _ = admin_api(f'adm_c467_{tag}', role='admin')
    with tx() as conn:
        insert(conn, 'owner_payouts', {
            'settlement_id': st['id'], 'owner_user_id': owner['id'],
            'amount_cents': st['owner_cents'], 'status': payout_status, 'scheduled_for': at(2, 8, 5),
        })
    r = admin.post(f"/admin/owner-payouts/review/{st['id']}/reject", json={
        'reason': 'Tentando rejeitar envio em andamento/pago',
        'expected_version': st['version'],
        'confirm_definitive': True,
        'idempotency_key': str(uuid4()),
    })
    assert r.status_code == 409 and r.json()['code'] == 'payout_in_progress_or_paid'
    with tx() as conn:
        assert one(conn, 'select status from owner_settlements where id=%s', (st['id'],))['status'] == 'held'


def test_idempotency_version_conflict_concurrency_and_immutability(world, freeze):
    _, _, _, st = _make_held_real_session(world, freeze, 'c467_conc')
    v0 = st['version']
    admin_a, _ = admin_api('adm_c467_a', role='admin')
    admin_b, _ = admin_api('adm_c467_b', role='admin')

    # Versão errada -> 409.
    r_ver = admin_a.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': 'Versão antiga', 'expected_version': v0 + 9, 'idempotency_key': str(uuid4()),
    })
    assert r_ver.status_code == 409 and r_ver.json()['code'] == 'settlement_version_conflict'

    # Valor esperado divergente -> 409.
    r_val = admin_a.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': 'Valor diferente', 'expected_version': v0, 'expected_owner_cents': st['owner_cents'] + 100,
        'idempotency_key': str(uuid4()),
    })
    assert r_val.status_code == 409 and r_val.json()['code'] == 'settlement_value_changed'

    # Causa esperada divergente -> 409.
    r_cause = admin_a.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
        'reason': 'Causa diferente', 'expected_version': v0, 'expected_cause': 'full_coupon',
        'idempotency_key': str(uuid4()),
    })
    assert r_cause.status_code == 409 and r_cause.json()['code'] == 'settlement_cause_changed'

    # Concorrência real: duas decisões simultâneas na mesma versão -> exatamente uma vence (200) e outra falha (409).
    key_a, key_b = str(uuid4()), str(uuid4())

    def do_release():
        return admin_a.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
            'reason': 'Liberação concorrente A', 'expected_version': v0, 'idempotency_key': key_a,
        })

    def do_reject():
        return admin_b.post(f"/admin/owner-payouts/review/{st['id']}/reject", json={
            'reason': 'Rejeição concorrente B', 'expected_version': v0, 'confirm_definitive': True, 'idempotency_key': key_b,
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa, fb = pool.submit(do_release), pool.submit(do_reject)
        ra, rb = fa.result(), fb.result()

    statuses = sorted([ra.status_code, rb.status_code])
    assert statuses == [200, 409], (ra.status_code, ra.text, rb.status_code, rb.text)

    # Retry idempotente da requisição vencedora devolve 200 idempotent=True sem duplicar linha.
    if ra.status_code == 200:
        retry = do_release()
        conflict_key = admin_a.post(f"/admin/owner-payouts/review/{st['id']}/release", json={
            'reason': 'Outro motivo mesma chave', 'expected_version': v0, 'idempotency_key': key_a,
        })
    else:
        retry = do_reject()
        conflict_key = admin_b.post(f"/admin/owner-payouts/review/{st['id']}/reject", json={
            'reason': 'Outro motivo mesma chave', 'expected_version': v0, 'confirm_definitive': True, 'idempotency_key': key_b,
        })
    assert retry.status_code == 200 and retry.json()['idempotent'] is True
    assert conflict_key.status_code == 409 and conflict_key.json()['code'] == 'idempotency_conflict'

    with tx() as conn:
        rows = all_(conn, 'select * from owner_settlement_decisions where settlement_id=%s', (st['id'],))
        assert len(rows) == 1
        # Imutabilidade da tabela de decisões e RLS ativa sem políticas abertas.
        rls = one(conn, """
            select c.relrowsecurity,
                   (select count(*) from pg_policy where polrelid=c.oid) policies
            from pg_class c where c.oid='public.owner_settlement_decisions'::regclass
        """)
        assert rls['relrowsecurity'] is True and rls['policies'] == 0

    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute("update owner_settlement_decisions set reason='adulterado' where settlement_id=%s", (st['id'],))
    with pytest.raises(psycopg.errors.CheckViolation):
        with tx() as conn:
            conn.execute('delete from owner_settlement_decisions where settlement_id=%s', (st['id'],))


def test_relatorio_do_proprietario_marca_reserva_de_teste(world, freeze):
    """Card 503 (O1): a tela tira do faturamento o que também não gera ganho (pagamento só de teste)."""
    _, owner_api, rid, _ = _make_held_real_session(world, freeze, 'c503_teste')
    url = '/owner/report?date_from=2026-12-01&date_to=2026-12-10'
    assert [row['test_only'] for row in owner_api.get(url).json()['rows']] == [False]
    with tx() as conn:
        conn.execute("update payments set provider='simulated' where reservation_id=%s", (rid,))
    assert [row['test_only'] for row in owner_api.get(url).json()['rows']] == [True]
