"""Card 657 (pacote 1): regra única de reembolso no cancelamento pelo jogador."""
from datetime import timedelta

import pytest

from app.core import timeutil
from app.core.db import all_, insert, one, tx
from app.services import refund_policy
from app.services.settings_store import DEFAULTS

from conftest import Api, admin_api, at, login, make_user, pay, reserve


def _bought(world, freeze, name='jog657', days_ago=8, **extra):
    """Compra paga para 02/12 09:30 (horário marcado), com a aprovação `days_ago` dias atrás."""
    freeze(at(2, 7))
    api = login(make_user(name))
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9, 30), **extra)
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    assert pay(api, rid).status_code == 200
    _age_payment(rid, days_ago)
    return api, rid


def _age_payment(rid, days_ago):
    with tx() as conn:
        conn.execute('update payments set approved_at=%s where reservation_id=%s',
                     (timeutil.now() - timedelta(days=days_ago), rid))


def _refunded(rid):
    with tx() as conn:
        return one(conn, """select coalesce(sum(rf.amount_cents),0)::int s, count(*)::int n from refunds rf
                            where rf.reservation_id=%s and rf.status<>'failed'""", (rid,))


def _status(rid):
    with tx() as conn:
        return one(conn, 'select status from reservations where id=%s', (rid,))['status']


def _cancel(api, rid, **body):
    return api.post(f'/reservations/{rid}/cancel', json={'reason': 'Imprevisto', **body})


def _quote(api, rid):
    r = api.get(f'/reservations/{rid}')
    assert r.status_code == 200, r.text
    return r.json().get('refund_quote')


@pytest.mark.parametrize('age,hour,minute,band,refund', [
    (timedelta(days=7), 9, 29, 'withdrawal', 5000),                    # 7 dias exatos, 1 min antes
    (timedelta(days=7, seconds=1), 9, 29, 'late', 2500),
    (timedelta(days=8), 7, 30, 'early', 5000),                         # exatamente 120 min
    (timedelta(days=8), 7, 31, 'late', 2500),                          # 119 min
])
def test_bordas_de_sete_dias_e_120_minutos(world, freeze, age, hour, minute, band, refund):
    api, rid = _bought(world, freeze)
    freeze(at(2, hour, minute))
    with tx() as conn:
        conn.execute('update payments set approved_at=%s where reservation_id=%s', (timeutil.now() - age, rid))
    api = login_again(api)
    shown = _quote(api, rid)
    assert (shown['band'], shown['refund_cents'], shown['retained_cents']) == (band, refund, 5000 - refund)
    out = _cancel(api, rid, expected_refund_cents=shown['refund_cents'])
    assert out.status_code == 200, out.text
    assert out.json()['status'] == 'cancelled' and out.json()['refund_cents'] == refund
    assert _status(rid) == 'cancelled' and _refunded(rid) == {'s': refund, 'n': 1}
    # pedido repetido não devolve de novo
    assert _cancel(api, rid).status_code == 409
    assert _refunded(rid) == {'s': refund, 'n': 1}


def login_again(api):
    return api   # o relógio anda só algumas horas; a sessão de login continua válida


def test_valor_mudou_entre_a_consulta_e_a_confirmacao(world, freeze):
    api, rid = _bought(world, freeze)
    shown = _quote(api, rid)
    freeze(at(2, 8))
    out = _cancel(api, rid, expected_refund_cents=shown['refund_cents'])
    assert out.status_code == 409 and out.json()['code'] == 'refund_changed', out.text
    assert _status(rid) == 'confirmed' and _refunded(rid)['n'] == 0


def test_inicio_passado_nao_cai_na_faixa_com_retencao(world, freeze):
    api, rid = _bought(world, freeze)
    freeze(at(2, 9, 30))
    assert _quote(api, rid)['band'] == 'manual'
    out = _cancel(api, rid)
    assert out.status_code == 200 and out.json()['status'] == 'requested', out.text
    assert 'não dá direito a devolução' in out.json()['message']
    assert _refunded(rid)['n'] == 0


def test_fila_antecipada_pelo_sistema_conta_o_horario_comprado(world, freeze):
    freeze(at(2, 5))
    api = login(make_user('fila657'))
    r = reserve(api, world, 30)
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    assert pay(api, rid).status_code == 200
    _age_payment(rid, 8)
    with tx() as conn:   # o que a antecipação da fila faz: o horário comprado era 08:00
        conn.execute("""update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s""",
                     (at(2, 5, 30), at(2, 6), at(2, 6), rid))
    assert _quote(api, rid)['band'] == 'early'
    freeze(at(2, 6, 30))   # horário antecipado passou e faltam menos de 2 h do comprado: análise, sem retenção
    assert _quote(api, rid)['band'] == 'manual'


def test_retencao_arredonda_a_favor_do_cliente_e_usa_o_valor_pago(world, freeze):
    with tx() as conn:
        insert(conn, 'coupons', {'code': 'MENOS33', 'discount_type': 'percent', 'discount_value': 33})
    api, rid = _bought(world, freeze, coupon_code='MENOS33')
    with tx() as conn:
        paid = one(conn, 'select amount_cents from payments where reservation_id=%s', (rid,))['amount_cents']
    assert paid < 5000
    freeze(at(2, 8))
    out = _cancel(api, rid)
    assert out.status_code == 200, out.text
    assert out.json()['retained_cents'] == paid // 2
    assert _refunded(rid)['s'] == paid - paid // 2


def test_reposicao_cancelada_estorna_a_venda_original(world, freeze):
    api, rid = _bought(world, freeze)
    with tx() as conn:
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
    new = api.post(f'/reservations/{rid}/reschedule', json={})
    assert new.status_code in (200, 201), new.text
    with tx() as conn:
        new_id = str(one(conn, 'select id from reservations where rescheduled_from=%s', (rid,))['id'])
        conn.execute('update reservations set starts_at=%s, ends_at=%s, blocked_until=%s where id=%s',
                     (at(2, 9), at(2, 9, 30), at(2, 9, 30), new_id))
    freeze(at(2, 8, 30))
    assert _quote(api, new_id)['band'] == 'platform'
    out = _cancel(api, new_id)
    assert out.status_code == 200, out.text
    with tx() as conn:
        rows = all_(conn, '''select rf.amount_cents, p.reservation_id from refunds rf
                             join payments p on p.id=rf.payment_id''')
    assert [(x['amount_cents'], str(x['reservation_id'])) for x in rows] == [(5000, rid)]


def test_console_preparado_tem_a_sessao_encerrada(world, freeze):
    api, rid = _bought(world, freeze)
    freeze(at(2, 9, 27))
    with tx() as conn:
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        from app.services import sessions
        session = sessions.prepare_session(conn, r)
    out = _cancel(api, rid)
    assert out.status_code == 200, out.text
    with tx() as conn:
        assert one(conn, 'select status from game_sessions where id=%s', (session['id'],))['status'] == 'ended'
    assert _status(rid) == 'cancelled' and _refunded(rid)['s'] == 2500


def test_quem_ja_se_conectou_vai_para_analise(world, freeze):
    api, rid = _bought(world, freeze)
    freeze(at(2, 9, 27))
    with tx() as conn:
        from app.services import sessions
        session = sessions.prepare_session(conn, one(conn, 'select * from reservations where id=%s', (rid,)))
        conn.execute('update game_sessions set first_connected_at=%s where id=%s', (timeutil.now(), session['id']))
    assert _cancel(api, rid).json()['status'] == 'requested'
    assert _refunded(rid)['n'] == 0


def test_aprovacao_da_equipe_devolve_so_o_saldo(world, freeze):
    api, rid = _bought(world, freeze)
    freeze(at(2, 9, 31))
    assert _cancel(api, rid).json()['status'] == 'requested'
    admin, _ = admin_api()
    with tx() as conn:
        p = one(conn, 'select id from payments where reservation_id=%s', (rid,))
        crid = one(conn, 'select id from cancellation_requests where reservation_id=%s', (rid,))['id']
    partial = admin.post(f"/admin/payments/{p['id']}/refund",
                         json={'amount_cents': 2500, 'reason': 'Metade devolvida antes'})
    assert partial.status_code == 200, partial.text
    listed = next(x for x in admin.get('/admin/cancellation-requests').json() if x['id'] == str(crid))
    assert listed['refundable_cents'] == 2500 and listed['policy_refund_cents'] == 0
    out = admin.post(f'/admin/cancellation-requests/{crid}/decide', json={'approve': True, 'notes': 'Exceção aprovada'})
    assert out.status_code == 200, out.text
    assert _refunded(rid)['s'] == 5000


def test_pedido_antigo_em_analise_e_resolvido_pelo_cancelamento_automatico(world, freeze):
    api, rid = _bought(world, freeze)
    with tx() as conn:
        r = one(conn, 'select user_id from reservations where id=%s', (rid,))
        insert(conn, 'cancellation_requests', {'reservation_id': rid, 'user_id': r['user_id'], 'reason': 'Pedido antigo'})
    freeze(at(2, 8))
    assert _cancel(api, rid).status_code == 200
    with tx() as conn:
        rows = all_(conn, 'select status, refund_cents from cancellation_requests where reservation_id=%s', (rid,))
    assert [(x['status'], x['refund_cents']) for x in rows] == [('approved', 2500)]


def test_percentual_e_critico_e_validado(world):
    admin, _ = admin_api('adm657', role='admin')
    body = {'value': 30, 'reason': 'Ajuste da política'}
    assert admin.put('/admin/settings/cancel_late_retention_pct', json=body).status_code == 403
    boss, _ = admin_api('sup657')
    assert boss.put('/admin/settings/cancel_late_retention_pct', json={**body, 'value': 101}).status_code == 422
    assert boss.put('/admin/settings/cancel_late_retention_pct', json=body).status_code == 200


def test_sem_valor_pago_apenas_cancela():
    now = at(2, 8)
    facts = refund_policy.Facts(None, 0, now - timedelta(days=30), now + timedelta(minutes=30), False)
    q = refund_policy.evaluate({'status': 'confirmed', 'starts_at': now + timedelta(minutes=30)}, facts, now, DEFAULTS)
    assert (q.band, q.refund_cents, q.retained_cents, q.automatic) == ('late', 0, 0, True)
