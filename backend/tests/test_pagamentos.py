"""Checkout, webhooks Mercado Pago (assinatura, duplicidade, fora de ordem), pagamento tardio, reembolso."""
import hashlib
import hmac
import time

import pytest

from app import worker
from app.config import settings
from app.core.db import one, tx
from app.services import payment_providers
from app.services.payment_providers import ProviderPayment
from conftest import Api, admin_api, at, login, make_user, pay, reserve


def sign(data_id, request_id='req-1', secret='whsec-test', ts=None):
    ts = ts or int(time.time())
    v1 = hmac.new(secret.encode(), f'id:{data_id};request-id:{request_id};ts:{ts};'.encode(), hashlib.sha256).hexdigest()
    return {'x-signature': f'ts={ts},v1={v1}', 'x-request-id': request_id}


@pytest.fixture
def mp(monkeypatch):
    """Mercado Pago com consulta server-to-server simulada por monkeypatch (sem rede)."""
    store = {}
    monkeypatch.setattr(settings, 'mp_webhook_secret', 'whsec-test')
    monkeypatch.setattr(payment_providers.MercadoPagoProvider, 'get_payment', lambda self, pid: store.get(pid))
    monkeypatch.setattr(payment_providers.MercadoPagoProvider, 'refund', lambda self, pid, amt, key: f'rf-{pid}')
    return store


def _mp_payment(reservation_api, world):
    r = reserve(reservation_api, world, 30).json()
    co = reservation_api.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()
    with tx() as conn:  # simula que o pagamento foi criado no Mercado Pago
        conn.execute("update payments set provider='mercadopago' where id=%s", (co['payment_id'],))
    return r, co['payment_id']


def test_checkout_simulado_confirma_e_notifica(world, freeze):
    freeze(at(2, 8))
    api = login(make_user())
    r = reserve(api, world, 30).json()
    co = api.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()
    assert co['simulated'] and co['checkout_url'].startswith('/checkout/simulado/')
    again = api.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()
    assert again['payment_id'] == co['payment_id']                 # idempotente
    assert api.get(f"/reservations/{r['id']}").json()['status'] == 'pending_payment'   # não confirma por callback do navegador
    api.post(f"/payments/simulated/{co['payment_id']}/notify", json={'outcome': 'approved'})
    v = api.get(f"/reservations/{r['id']}").json()
    assert v['status'] == 'confirmed' and v['queue']['position'] == 1
    titles = [n['title'] for n in api.get('/me/notifications').json()]
    assert any('Pagamento aprovado' in t for t in titles)


def test_checkout_chama_provedor_depois_de_commit(world, monkeypatch):
    api = login(make_user())
    rid = reserve(api, world, 30, 'scheduled', at(2, 9)).json()['id']
    original = payment_providers.SimulatedProvider.create_checkout

    def create(provider, payment, *args):
        with tx() as conn:
            assert one(conn, 'select status from payments where id=%s', (payment['id'],)) == {'status': 'created'}
            assert one(conn, 'select pg_try_advisory_xact_lock(50502026) as acquired')['acquired']
        return original(provider, payment, *args)

    monkeypatch.setattr(payment_providers.SimulatedProvider, 'create_checkout', create)
    assert api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).status_code == 200


def test_nova_reserva_preserva_checkout_em_andamento(world, monkeypatch):
    user = make_user()
    api, other = login(user), login(user)
    rid = reserve(api, world, 30, 'scheduled', at(2, 8)).json()['id']
    original = payment_providers.SimulatedProvider.create_checkout

    def create(provider, payment, *args):
        duplicate = other.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
        assert duplicate.status_code == 409 and duplicate.json()['code'] == 'checkout_in_progress'
        reserve(other, world, 30, 'scheduled', at(2, 9))
        return original(provider, payment, *args)

    monkeypatch.setattr(payment_providers.SimulatedProvider, 'create_checkout', create)
    assert api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).status_code == 200


def test_checkout_reutiliza_a_intencao_apos_resposta_perdida(world, monkeypatch):
    from app.core.errors import AppError

    player = login(make_user())
    rid = reserve(player, world, 30, 'scheduled', at(2, 9)).json()['id']
    original = payment_providers.SimulatedProvider.create_checkout
    attempts = []

    def create(provider, payment, *args):
        attempts.append((str(payment['id']), payment['idempotency_key']))
        if len(attempts) == 1:
            raise AppError(502, 'mp_unreachable', 'Resposta de teste perdida')
        return original(provider, payment, *args)

    monkeypatch.setattr(payment_providers.SimulatedProvider, 'create_checkout', create)
    endpoint = f'/reservations/{rid}/checkout'
    assert player.post(endpoint, json={'method': 'pix'}).status_code == 502
    recovered = player.post(endpoint, json={'method': 'pix'})
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()['payment_id'] == attempts[0][0]
    assert len(attempts) == 2 and attempts[0] == attempts[1]


def test_pagamento_na_fila_espera_contencao_sem_perder_tempo(world, freeze):
    from concurrent.futures import ThreadPoolExecutor

    freeze(at(2, 8))
    player, other = login(make_user('primeiro')), login(make_user('segundo'))
    before = reserve(player, world, 10)
    after = reserve(other, world, 10)
    assert before.status_code == after.status_code == 201
    rid, successor = before.json()['id'], after.json()['id']
    assert pay(other, successor).status_code == 200
    checkout = player.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).json()
    freeze(at(2, 8, 1))
    with ThreadPoolExecutor(1) as pool:
        with tx() as conn:
            conn.execute('select id from reservations where id=%s for update', (successor,))
            notification = pool.submit(player.post, f"/payments/simulated/{checkout['payment_id']}/notify",
                                       json={'outcome': 'approved'})
            with pytest.raises(TimeoutError):
                notification.result(timeout=0.6)
        assert notification.result(timeout=10).status_code == 200
    with tx() as conn:
        assert one(conn, 'select starts_at from reservations where id=%s', (rid,))['starts_at'] == at(2, 8, 1)


def test_historico_filtra_por_reserva_jogo_meio_status_e_data_local(world, freeze):
    freeze(at(2, 8))
    api = login(make_user())
    reservation = reserve(api, world, 30).json()
    payment_id = api.post(f"/reservations/{reservation['id']}/checkout", json={'method': 'pix'}).json()['payment_id']
    assert api.post(f'/payments/simulated/{payment_id}/notify', json={'outcome': 'approved'}).status_code == 200
    with tx() as conn:
        conn.execute('update payments set created_at=%s where id=%s', (at(2, 23, 30), payment_id))

    url = '/me/payments'
    filters = {'q': reservation['code'].lower(), 'method': 'pix', 'status': 'approved',
               'date_from': '2026-12-02', 'date_to': '2026-12-02'}
    response = api.get(url, params=filters)
    assert response.status_code == 200, response.text
    assert [row['id'] for row in response.json()] == [payment_id]
    assert [row['id'] for row in api.get(url, params={'q': 'gta vi'}).json()] == [payment_id]
    for override in ({'method': 'card'}, {'status': 'refunded'}, {'date_from': '2026-12-03', 'date_to': '2026-12-03'}):
        assert api.get(url, params={**filters, **override}).json() == []
    assert api.get(url, params={**filters, 'date_from': '2026-12-03'}).status_code == 422
    assert login(make_user('outro_pagante')).get(url, params=filters).json() == []


def test_webhook_assinatura_invalida_recusado(world, freeze, mp):
    freeze(at(2, 8))
    api = login(make_user())
    r, pid = _mp_payment(api, world)
    mp['123'] = ProviderPayment('123', 'approved', 'accredited', pid, 5000, 'pix')
    h = sign('123', secret='errado')
    res = Api().post('/webhooks/mercadopago?data.id=123&type=payment', json={'type': 'payment', 'data': {'id': '123'}}, headers=h)
    assert res.status_code == 401
    assert api.get(f"/reservations/{r['id']}").json()['status'] == 'pending_payment'
    old = sign('123', ts=int(time.time()) - 3600)                    # antirreplay
    assert Api().post('/webhooks/mercadopago?data.id=123&type=payment', json={'data': {'id': '123'}}, headers=old).status_code == 401


def test_webhook_valido_duplicado_e_fora_de_ordem(world, freeze, mp, monkeypatch):
    from test_energia_console import _calls
    calls = _calls(monkeypatch)
    freeze(at(2, 8))
    api = login(make_user())
    r, pid = _mp_payment(api, world)
    assert calls['connect'] == 0
    mp['555'] = ProviderPayment('555', 'approved', 'accredited', pid, 5000, 'pix')
    body = {'type': 'payment', 'action': 'payment.updated', 'data': {'id': '555'}}
    res = Api().post('/webhooks/mercadopago?data.id=555&type=payment', json=body, headers=sign('555'))
    assert res.status_code == 200 and res.json()['status'] == 'approved'
    dup = Api().post('/webhooks/mercadopago?data.id=555&type=payment', json=body, headers=sign('555'))
    assert dup.json()['status'] == 'duplicate'
    # notificação antiga "pending" chegando depois não regride o status
    mp['555'] = ProviderPayment('555', 'pending', '', pid, 5000, 'pix')
    Api().post('/webhooks/mercadopago?data.id=555&type=payment', json={**body, 'action': 'old'}, headers=sign('555', 'req-2'))
    assert api.get(f"/reservations/{r['id']}").json()['status'] == 'confirmed'
    assert calls['connect'] == 1
    with tx() as conn:
        assert one(conn, 'select status from payments where id=%s', (pid,))['status'] == 'approved'


def test_valor_divergente_nao_confirma(world, freeze, mp):
    freeze(at(2, 8))
    api = login(make_user())
    r, pid = _mp_payment(api, world)
    mp['777'] = ProviderPayment('777', 'approved', '', pid, 100, 'pix')   # pagou R$ 1,00
    Api().post('/webhooks/mercadopago?data.id=777&type=payment', json={'data': {'id': '777'}}, headers=sign('777'))
    assert api.get(f"/reservations/{r['id']}").json()['status'] == 'pending_payment'


def test_webhook_mp_nao_aprova_pagamento_simulado(world, freeze, mp):
    freeze(at(2, 8))
    api = login(make_user('origem_diferente'))
    reservation = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    checkout = api.post(f"/reservations/{reservation['id']}/checkout", json={'method': 'pix'}).json()
    with tx() as conn:
        amount = one(conn, 'select amount_cents from payments where id=%s', (checkout['payment_id'],))['amount_cents']
    mp['771'] = ProviderPayment('771', 'approved', 'accredited', checkout['payment_id'], amount, 'pix')
    response = Api().post('/webhooks/mercadopago?data.id=771&type=payment',
                          json={'type': 'payment', 'data': {'id': '771'}}, headers=sign('771'))
    assert response.status_code == 503
    assert api.get(f"/reservations/{reservation['id']}").json()['status'] == 'pending_payment'


def test_pagamento_tardio_com_horario_livre_reconfirma(world, freeze):
    freeze(at(2, 8))
    api = login(make_user())
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9)).json()
    co = api.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()
    freeze(at(2, 8, 10))                            # hold expirou
    api.post(f"/payments/simulated/{co['payment_id']}/notify", json={'outcome': 'approved'})
    assert api.get(f"/reservations/{r['id']}").json()['status'] == 'confirmed'


def test_pagamento_tardio_sem_horario_nao_fura_fila_e_reembolsa(world, freeze):
    freeze(at(2, 8))
    a = login(make_user('alice'))
    r = reserve(a, world, 30, mode='scheduled', start_at=at(2, 9)).json()
    co = a.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()
    freeze(at(2, 8, 10))
    b = login(make_user('bruno'))
    rb = reserve(b, world, 30, mode='scheduled', start_at=at(2, 9)).json()   # pega o horário liberado
    pay(b, rb['id'])
    a.post(f"/payments/simulated/{co['payment_id']}/notify", json={'outcome': 'approved'})
    v = a.get(f"/reservations/{r['id']}").json()
    assert v['status'] == 'refunded'
    assert b.get(f"/reservations/{rb['id']}").json()['status'] == 'confirmed'
    with tx() as conn:
        assert one(conn, "select status from refunds")['status'] == 'completed'
        assert one(conn, "select count(*) n from audit_logs where action='reservation.needs_resolution'")['n'] == 1


def test_cancelamento_com_antecedencia_reembolsa_automaticamente(world, freeze):
    freeze(at(2, 6))
    with tx() as conn:
        conn.execute("update console_game_assignments set starts_at=%s", (at(2, 6),))
    api = login(make_user())
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9)).json()
    pay(api, r['id'])
    res = api.post(f"/reservations/{r['id']}/cancel", json={'reason': 'Não poderei jogar'})
    assert res.json()['status'] == 'cancelled'
    pays = api.get('/me/payments').json()
    assert pays[0]['refunded_cents'] == 5000


def test_pagamento_recusado_permite_nova_tentativa(world, freeze):
    freeze(at(2, 8))
    api = login(make_user())
    r = reserve(api, world, 10).json()
    pay(api, r['id'], 'rejected')
    assert api.get(f"/reservations/{r['id']}").json()['status'] == 'pending_payment'
    assert pay(api, r['id']).json()['status'] == 'approved'


def test_simulado_bloqueado_quando_provedor_real(world, freeze, monkeypatch):
    freeze(at(2, 8))
    api = login(make_user())
    r = reserve(api, world, 10).json()
    co = api.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'}).json()
    with tx() as conn:   # o interruptor "Pagamentos reais" é quem define o provedor
        conn.execute("insert into global_settings(key, value) values ('payments_live', 'true')")
    assert api.post(f"/payments/simulated/{co['payment_id']}/notify", json={'outcome': 'approved'}).status_code == 403


def test_cartao_desligado_por_padrao(world, freeze):
    freeze(at(2, 8, 0))
    u = login(make_user('so_pix'))
    rid = reserve(u, world, 10).json()['id']
    r = u.post(f'/reservations/{rid}/checkout', json={'method': 'card'})
    assert r.status_code == 400 and r.json()['code'] == 'card_disabled'
    assert u.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).status_code == 200


def test_aviso_atrasado_usa_horario_de_aprovacao(world, freeze):
    """Fila paga às 08:01 (aprovação no provedor), aviso chega às 08:04: a vez começa às 08:01."""
    from datetime import timedelta
    from app.services import payments
    freeze(at(2, 8, 0))
    u = login(make_user('aviso_atrasado'))
    rid = reserve(u, world, 10).json()['id']
    pid = u.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).json()['payment_id']
    freeze(at(2, 8, 4))
    with tx() as conn:
        payments.apply_status(conn, pid, 'approved', 'webhook', {}, 'mp-1', None, 'pix', approved_at=at(2, 8, 1))
        r = one(conn, 'select status, starts_at, ends_at from reservations where id=%s', (rid,))
    assert r['status'] == 'confirmed' and r['starts_at'] == at(2, 8, 1) and r['ends_at'] == at(2, 8, 11)


def test_webhook_processa_pagamento_durante_manutencao(world, freeze, mp):
    from conftest import admin_api

    admin, _ = admin_api()
    api = login(make_user())
    r = reserve(api, world, 30, 'scheduled', at(2, 9)).json()
    checkout = api.post(f"/reservations/{r['id']}/checkout", json={'method': 'pix'})
    assert checkout.status_code == 200, checkout.text
    pid = checkout.json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago' where id=%s", (pid,))
    scheduled = admin.put('/admin/maintenance', json={
        'starts_at': at(2, 7, 1).isoformat(), 'ends_at': at(2, 7, 30).isoformat(),
    })
    assert scheduled.status_code == 200, scheduled.text

    freeze(at(2, 7, 2))
    assert api.get('/me').status_code == 503
    mp['228'] = ProviderPayment('228', 'approved', 'accredited', pid, 5000, 'pix')
    payload = {'type': 'payment', 'data': {'id': '228'}}
    response = Api().post('/webhooks/mercadopago?data.id=228&type=payment', json=payload, headers=sign('228'))
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'approved'
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (r['id'],))['status'] == 'confirmed'


def test_webhook_em_manutencao_atrasada_nao_confirma_reserva(world, freeze, mp, monkeypatch):
    from conftest import admin_api

    admin, _ = admin_api()
    api = login(make_user())
    reservation = reserve(api, world, 30, 'scheduled', at(2, 9))
    assert reservation.status_code == 201, reservation.text
    rid = reservation.json()['id']
    checkout = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert checkout.status_code == 200, checkout.text
    pid = checkout.json()['payment_id']
    with tx() as conn:
        conn.execute("update payments set provider='mercadopago' where id=%s", (pid,))
    assert admin.put('/admin/maintenance', json={'ends_at': at(2, 8).isoformat()}).status_code == 200

    freeze(at(2, 8, 30))
    original = payment_providers.SimulatedProvider.refund

    def refund(provider, provider_id, amount, key):
        with tx() as conn:
            assert one(conn, 'select status from refunds where payment_id=%s', (pid,))['status'] == 'processing'
            assert one(conn, 'select pg_try_advisory_xact_lock(50502026) as acquired')['acquired']
        return original(provider, provider_id, amount, key)

    monkeypatch.setattr(payment_providers.MercadoPagoProvider, 'refund', refund)
    mp['229'] = ProviderPayment('229', 'approved', 'accredited', pid, 5000, 'pix', approved_at=at(2, 7, 1))
    response = Api().post('/webhooks/mercadopago?data.id=229&type=payment',
                          json={'type': 'payment', 'data': {'id': '229'}}, headers=sign('229'))
    assert response.status_code == 200, response.text
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'refunded'
        assert one(conn, 'select id from game_sessions where reservation_id=%s', (rid,)) is None


def test_estorno_retomado_apos_falha_no_callback(world, monkeypatch, caplog):
    from app.services import payments

    player = login(make_user())
    rid = reserve(player, world, 30, 'scheduled', at(2, 9)).json()['id']
    assert pay(player, rid).status_code == 200
    original = payments._dispatch_refund

    def fail(refund_id):
        raise RuntimeError('segredo de teste')

    monkeypatch.setattr(payments, '_dispatch_refund', fail)
    with tx() as conn:
        p = one(conn, 'select id, amount_cents from payments where reservation_id=%s', (rid,))
        result = payments.create_refund(conn, p['id'], p['amount_cents'], 'Estorno de teste', None)
    assert result['status'] == 'requested'
    assert str(result['id']) in caplog.text
    assert 'segredo de teste' not in caplog.text
    monkeypatch.setattr(payments, '_dispatch_refund', original)
    assert payments.dispatch_refunds(p['id']) == 1
    assert payments.dispatch_refunds(p['id']) == 0
    with tx() as conn:
        assert one(conn, 'select status from refunds where id=%s', (result['id'],))['status'] == 'completed'


def test_estorno_com_resposta_perdida_reutiliza_a_mesma_chave(world, monkeypatch):
    from app.core.errors import AppError
    from app.services import payments

    player = login(make_user())
    rid = reserve(player, world, 30, 'scheduled', at(2, 9)).json()['id']
    assert pay(player, rid).status_code == 200
    keys = []

    def refund(provider, provider_id, amount, key):
        keys.append(key)
        if len(keys) == 1:
            raise AppError(502, 'mp_unreachable', 'Resposta de teste perdida')
        return 'refund-test'

    monkeypatch.setattr(payment_providers.SimulatedProvider, 'refund', refund)
    with tx() as conn:
        p = one(conn, 'select id, amount_cents from payments where reservation_id=%s', (rid,))
        result = payments.create_refund(conn, p['id'], p['amount_cents'], 'Estorno de teste', None)
    assert result['status'] == 'processing'
    assert payments.dispatch_refunds(p['id']) == 0
    with tx() as conn:
        conn.execute("update refunds set attempt_until=clock_timestamp() - interval '1 second' where id=%s", (result['id'],))
    assert payments.dispatch_refunds(p['id']) == 1
    assert payments.dispatch_refunds(p['id']) == 0
    assert keys == [f"refund-{result['id']}"] * 2


def test_repetir_estorno_parcial_nao_cria_segundo_estorno(world, monkeypatch):
    from app.services import payments

    player = login(make_user())
    rid = reserve(player, world, 30, 'scheduled', at(2, 9)).json()['id']
    assert pay(player, rid).status_code == 200
    keys = []

    def refund(provider, provider_id, amount, key):
        keys.append(key)
        return 'refund-test'

    monkeypatch.setattr(payment_providers.SimulatedProvider, 'refund', refund)
    with tx() as conn:
        payment = one(conn, 'select id from payments where reservation_id=%s', (rid,))
        first = payments.create_refund(conn, payment['id'], 100, 'Estorno de teste', None)
    with tx() as conn:
        repeated = payments.create_refund(conn, payment['id'], 100, 'Estorno de teste', None)
    assert repeated['id'] != first['id']
    assert keys == [f"refund-{first['id']}", f"refund-{repeated['id']}"]


def test_mesma_intencao_de_estorno_continua_idempotente_apos_conclusao(world):
    import uuid
    from conftest import admin_api

    admin, _ = admin_api()
    player = login(make_user())
    rid = reserve(player, world, 30, 'scheduled', at(2, 9)).json()['id']
    assert pay(player, rid).status_code == 200
    with tx() as conn:
        payment = one(conn, 'select id from payments where reservation_id=%s', (rid,))
    body = {'amount_cents': 100, 'reason': 'Estorno parcial de teste', 'intent_id': str(uuid.uuid4())}
    first = admin.post(f"/admin/payments/{payment['id']}/refund", json=body)
    repeated = admin.post(f"/admin/payments/{payment['id']}/refund", json=body)
    assert first.status_code == repeated.status_code == 200
    assert first.json()['id'] == repeated.json()['id']
    changed = admin.post(f"/admin/payments/{payment['id']}/refund", json={**body, 'amount_cents': 101})
    assert changed.status_code == 409


@pytest.mark.parametrize('operation', ['checkout', 'refund', 'end'])
def test_chamada_lenta_nao_bloqueia_manutencao_reserva_ou_webhook(world, freeze, monkeypatch, mp, operation):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from conftest import admin_api
    from app.gamebridge.simulated import SimulatedAdapter

    admin, _ = admin_api()
    first = login(make_user('primeiro'))
    second = login(make_user('segundo'))
    third = login(make_user('terceiro'))
    rid = reserve(first, world, 10, 'scheduled', at(2, 8, 30)).json()['id']
    if operation != 'checkout':
        assert pay(first, rid).status_code == 200
    if operation == 'end':
        freeze(at(2, 8, 30))
        joined = first.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
        assert joined.status_code == 200, joined.text
        session_id = joined.json()['session_id']
    pending = reserve(second, world, 10, 'scheduled', at(2, 9)).json()['id']
    checkout = second.post(f'/reservations/{pending}/checkout', json={'method': 'pix'}).json()
    with tx() as conn:
        payment = one(conn, 'select id, amount_cents from payments where reservation_id=%s', (rid,))
        pending_amount = one(conn, 'select amount_cents from payments where id=%s', (checkout['payment_id'],))['amount_cents']
        conn.execute("update payments set provider='mercadopago' where id=%s", (checkout['payment_id'],))
    mp['230'] = ProviderPayment('230', 'approved', 'accredited', checkout['payment_id'], pending_amount, 'pix')
    started, release = Event(), Event()

    def delayed(original):
        def call(*args, **kwargs):
            started.set()
            assert release.wait(20)
            return original(*args, **kwargs)
        return call

    if operation == 'checkout':
        provider = payment_providers.SimulatedProvider
        monkeypatch.setattr(provider, 'create_checkout', delayed(provider.create_checkout))
        client, path, payload = first, f'/reservations/{rid}/checkout', {'method': 'pix'}
    elif operation == 'refund':
        provider = payment_providers.SimulatedProvider
        monkeypatch.setattr(provider, 'refund', delayed(provider.refund))
        client, path = admin, f"/admin/payments/{payment['id']}/refund"
        payload = {'amount_cents': payment['amount_cents'], 'reason': 'Estorno de teste'}
    else:
        monkeypatch.setattr(SimulatedAdapter, 'revoke_input', delayed(SimulatedAdapter.revoke_input))
        client, path, payload = first, f'/sessions/{session_id}/end', {}

    with ThreadPoolExecutor(2) as pool:
        in_flight = pool.submit(client.post, path, json=payload)
        try:
            assert started.wait(8)
            saved = pool.submit(admin.put, '/admin/maintenance', json={
                'starts_at': at(2, 10).isoformat(), 'ends_at': at(2, 11).isoformat(),
            }).result(timeout=5)
            assert saved.status_code == 200, saved.text
            booked = pool.submit(reserve, third, world, 10, 'scheduled', at(2, 9, 30)).result(timeout=5)
            assert booked.status_code == 201, booked.text
            webhook = pool.submit(Api().post, '/webhooks/mercadopago?data.id=230&type=payment',
                                  json={'type': 'payment', 'data': {'id': '230'}}, headers=sign('230')).result(timeout=5)
            assert webhook.status_code == 200 and webhook.json()['status'] == 'approved'
        finally:
            release.set()
        response = in_flight.result(timeout=8)
        assert response.status_code == 200, response.text
        if operation == 'refund':
            assert response.json()['status'] == 'completed'


def test_segundo_pagamento_aprovado_gera_estorno_e_preserva_reserva(world, freeze):
    from app.core.db import insert
    from app.services import payments

    freeze(at(2, 8))
    api = login(make_user('duplicado'))
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9)).json()
    assert pay(api, r['id']).status_code == 200
    assert api.get(f"/reservations/{r['id']}").json()['status'] == 'confirmed'

    with tx() as conn:
        first = one(conn, 'select * from payments where reservation_id=%s', (r['id'],))
        second = insert(conn, 'payments', {
            'reservation_id': r['id'],
            'user_id': first['user_id'],
            'provider': first['provider'],
            'method': 'card',
            'status': 'pending',
            'amount_cents': first['amount_cents'],
            'idempotency_key': f"res-{r['id']}-card-2",
            'expires_at': first['expires_at'],
        })
        assert payments.apply_status(conn, second['id'], 'approved', 'api') == 'approved'

    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (r['id'],))['status'] == 'confirmed'
        assert one(conn, 'select status from payments where id=%s', (second['id'],))['status'] == 'approved'
        second_refunds = conn.execute('select * from refunds where payment_id=%s', (second['id'],)).fetchall()
        first_refunds = conn.execute('select * from refunds where payment_id=%s', (first['id'],)).fetchall()
        audit_count = one(
            conn,
            "select count(*) n from audit_logs where action='payment.duplicate_approved' and record_id=%s",
            (str(second['id']),),
        )['n']

    assert len(second_refunds) == 1
    assert second_refunds[0]['status'] in ('requested', 'completed')
    assert second_refunds[0]['amount_cents'] == first['amount_cents']
    assert first_refunds == []
    assert audit_count == 1
    approved_notifs = [n for n in api.get('/me/notifications').json() if 'Pagamento aprovado' in n['title']]
    assert len(approved_notifs) == 1


@pytest.mark.parametrize('status', ['refunded', 'charged_back'])
def test_webhook_reversao_do_excedente_preserva_reserva(world, freeze, mp, status):
    from app.core.db import insert
    from app.services import payments

    freeze(at(2, 8))
    api = login(make_user('card427_webhook'))
    rid = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9)).json()['id']
    assert pay(api, rid).status_code == 200
    with tx() as conn:
        first = one(conn, 'select * from payments where reservation_id=%s', (rid,))
        extra = insert(conn, 'payments', dict(reservation_id=rid, user_id=first['user_id'],
            provider='mercadopago', method='card', status='pending', amount_cents=first['amount_cents'],
            idempotency_key=f'card427-{rid}', expires_at=first['expires_at']))
        payments.apply_status(conn, extra['id'], 'approved', 'webhook')
        assert one(conn, 'select is_duplicate from payments where id=%s', (extra['id'],))['is_duplicate']
    mp['427'] = ProviderPayment('427', status, '', str(extra['id']), first['amount_cents'], 'card')
    response = Api().post('/webhooks/mercadopago?data.id=427&type=payment',
                          json={'data': {'id': '427'}}, headers=sign('427'))
    assert response.status_code == 200 and response.json()['status'] == status
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'confirmed'
        assert one(conn, 'select status from payments where id=%s', (first['id'],))['status'] == 'approved'


def test_chargeback_com_sessao_ativa_nao_encerra_avisa_equipe_e_pausa_reservas(world, freeze):
    from app.services import payments

    freeze(at(2, 8))
    jogador = make_user('contestou')
    api = login(jogador)
    rid = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9)).json()['id']
    assert pay(api, rid).status_code == 200
    freeze(at(2, 9, 1))
    worker.tick()
    j = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).json()
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'active'
        pagamento = one(conn, "select id from payments where reservation_id=%s and status='approved'", (rid,))
        payments.apply_status(conn, pagamento['id'], 'charged_back', 'webhook')
    with tx() as conn:
        assert one(conn, 'select status from reservations where id=%s', (rid,))['status'] == 'active'          # não encerra
        assert one(conn, 'select status from game_sessions where id=%s', (j['session_id'],))['status'] != 'ended'
        assert one(conn, "select count(*) n from audit_logs where action='payment.reversed_active_session'", ())['n'] == 1
        assert one(conn, 'select booking_blocked_at from users where id=%s', (jogador['id'],))['booking_blocked_at'] is not None
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 11))
    assert r.status_code == 403 and r.json()['code'] == 'booking_blocked'
    admin, _ = admin_api('chefe_chargeback')
    listed = [u for u in admin.get('/admin/users', params={'q': jogador['username']}).json() if u['id'] == str(jogador['id'])]
    assert listed and listed[0]['booking_blocked_at'] and listed[0]['booking_block_reason']      # a tela admin mostra a pausa
    assert admin.post(f"/admin/users/{jogador['id']}/booking-block", json={'blocked': False, 'reason': 'analisado'}).status_code == 200
    assert reserve(api, world, 30, mode='scheduled', start_at=at(2, 11)).status_code != 403
