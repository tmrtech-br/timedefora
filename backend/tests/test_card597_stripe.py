"""Card 597, pacote 1: seletor de provedor, Checkout Stripe Pix (somente teste), webhook e conciliação.

Nenhuma chamada sai para o Stripe: `FakeStripe` substitui o transporte HTTP do módulo."""
import hashlib
import hmac
import json
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb

from app.config import settings
from app.core import timeutil
from app.core.errors import AppError
from app.core.db import one, tx
from app.services import scheduling, stripe_gateway, stripe_provider
from conftest import admin_api, at, login, make_user, reserve

WHSEC = 'whsec_card597'


class FakeStripe:
    def __init__(self):
        self.calls, self.sessions, self.intents, self.refunds = [], {}, {}, []
        self.refund_status = 'succeeded'

    def __call__(self, method, url, *, headers, data=None, params=None, timeout=None):
        path = url.removeprefix('https://api.stripe.com/v1')
        self.calls.append(SimpleNamespace(method=method, path=path, data=data or {}, params=params or {}, headers=headers))
        if method == 'POST' and path == '/checkout/sessions':
            sid = f'cs_test_{len(self.sessions) + 1}'
            self.sessions[sid] = {'id': sid, 'object': 'checkout.session', 'livemode': False, 'status': 'open',
                                  'payment_status': 'unpaid', 'payment_intent': None,
                                  'url': f'https://checkout.stripe.com/c/pay/{sid}',
                                  'metadata': {'payment_id': data['metadata[payment_id]']}}
            return self._ok(self.sessions[sid])
        if method == 'POST' and path.endswith('/expire'):
            session = self.sessions[path.split('/')[3]]
            session['status'] = 'expired'
            return self._ok(session)
        if method == 'GET' and path.startswith('/checkout/sessions/'):
            return self._ok(self.sessions[path.split('/')[3]])
        if method == 'GET' and path.startswith('/payment_intents/'):
            intent = self.intents.get(path.split('/')[2])
            return self._ok(intent) if intent else SimpleNamespace(status_code=404, json=lambda: {})
        if method == 'GET' and path == '/payment_intents':
            return self._ok({'object': 'list', 'data': list(self.intents.values()), 'has_more': False})
        if method == 'GET' and path == '/refunds':
            found = [r for r in self.refunds if r['payment_intent'] == params['payment_intent']]
            return self._ok({'object': 'list', 'data': found, 'has_more': False})
        if method == 'POST' and path == '/refunds':
            refund = {'id': f're_{len(self.refunds) + 1}', 'payment_intent': data['payment_intent'], 'amount': data['amount'],
                      'status': self.refund_status, 'metadata': {'refund_key': data['metadata[refund_key]']}}
            self.refunds.append(refund)
            return self._ok(refund)
        raise AssertionError(f'chamada inesperada {method} {path}')

    @staticmethod
    def _ok(body):
        copy = json.loads(json.dumps(body))
        return SimpleNamespace(status_code=200, json=lambda: copy)

    def intent(self, payment_id, amount, status='succeeded', pi='pi_1', **extra):
        self.intents[pi] = {'id': pi, 'object': 'payment_intent', 'livemode': False, 'status': status, 'amount': amount, 'currency': 'brl',
                            'amount_received': amount if status == 'succeeded' else 0, 'last_payment_error': None,
                            'metadata': {'payment_id': str(payment_id), 'origin': settings.api_public_url}, **extra}
        return self.intents[pi]


@pytest.fixture
def stripe(monkeypatch):
    fake = FakeStripe()
    monkeypatch.setattr(stripe_provider.httpx, 'request', fake)
    monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_test_card597')
    monkeypatch.setattr(settings, 'stripe_webhook_secret', WHSEC)
    return fake


def use_stripe(*users, monkeypatch):
    monkeypatch.setattr(settings, 'stripe_test_user_ids', tuple(str(u['id']) for u in users))
    with tx() as conn:
        conn.execute("""insert into global_settings(key,value) values ('payment_gateway', %s)
                        on conflict (key) do update set value=excluded.value""", (Jsonb('stripe'),))


def booking(world, freeze, name='card597_player'):
    freeze(at(2, 8))
    user = make_user(name)
    api = login(user)
    r = reserve(api, world, 10, 'scheduled', at(2, 9))
    assert r.status_code == 201, r.text
    return user, api, r.json()['id']


def checkout(api, rid, method='pix'):
    return api.post(f'/reservations/{rid}/checkout', json={'method': method})


def pay_row(rid):
    with tx() as conn:
        return one(conn, 'select * from payments where reservation_id=%s order by created_at desc limit 1', (rid,))


def res_status(rid):
    with tx() as conn:
        return one(conn, 'select status from reservations where id=%s', (rid,))['status']


def signed(api, event, secret=WHSEC, age=0):
    body = json.dumps(event).encode()
    ts = int(time.time()) - age
    sig = hmac.new(secret.encode(), f'{ts}.'.encode() + body, hashlib.sha256).hexdigest()
    return api.c.post('/webhooks/stripe', content=body, headers={'Stripe-Signature': f't={ts},v1={sig}'})


def event(kind, obj, eid='evt_1', livemode=False):
    return {'id': eid, 'type': kind, 'livemode': livemode, 'data': {'object': obj}}


def started(world, freeze, monkeypatch, stripe, name='card597_player'):
    user, api, rid = booking(world, freeze, name)
    use_stripe(user, monkeypatch=monkeypatch)
    r = checkout(api, rid)
    assert r.status_code == 200, r.text
    with tx() as conn:   # o default do banco usa o relógio real; os prazos da conciliação usam o congelado
        conn.execute('update payments set created_at=%s where reservation_id=%s', (timeutil.now(), rid))
    row = pay_row(rid)
    return user, api, rid, row


def paid(stripe, row, pi='pi_1'):
    """O cliente pagou o Pix no Stripe: sessão concluída e PaymentIntent aprovado."""
    session = stripe.sessions[row['provider_preference_id']]
    session.update(status='complete', payment_status='paid', payment_intent=pi)
    stripe.intent(row['id'], row['amount_cents'], pi=pi)
    return session


# ------------------------------------------------------------------ alternador

def test_off_by_default(world, freeze, stripe, monkeypatch):
    user, api, rid = booking(world, freeze)
    monkeypatch.setattr(settings, 'stripe_test_user_ids', (str(user['id']),))
    r = checkout(api, rid)
    assert r.status_code == 200 and r.json()['provider'] == 'simulated'
    assert stripe.calls == []


def test_gateway_switch_never_two_active(stripe, monkeypatch):
    api, _ = admin_api('card597_super')
    put = lambda key, value: api.put(f'/admin/settings/{key}', json={'value': value, 'reason': 'Teste do dono'})
    assert api.get('/admin/settings').json()['values']['payment_gateway'] == 'mercadopago'
    assert put('payment_gateway', 'ambos').status_code == 422
    assert put('payment_gateway', ['stripe', 'mercadopago']).status_code == 422
    assert put('payment_gateway', 'stripe').status_code == 200
    assert api.get('/admin/settings').json()['values']['payment_gateway'] == 'stripe'
    live = put('payments_live', True)
    assert live.status_code == 409 and live.json()['code'] == 'gateway_stripe_test_only'
    assert put('payment_gateway', 'mercadopago').status_code == 200
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('payments_live', %s)", (Jsonb(True),))
    blocked = put('payment_gateway', 'stripe')
    assert blocked.status_code == 409 and blocked.json()['code'] == 'payments_live_enabled'


def test_gateway_switch_requires_test_configuration(stripe, monkeypatch):
    api, _ = admin_api('card597_super')
    monkeypatch.setattr(settings, 'stripe_secret_key', 'sk_live_nunca')
    r = api.put('/admin/settings/payment_gateway', json={'value': 'stripe', 'reason': 'Teste do dono'})
    assert r.status_code == 409 and r.json()['code'] == 'stripe_not_configured'
    assert 'sk_live' not in r.text
    ordinary, _ = admin_api('card597_admin', role='admin')
    assert ordinary.put('/admin/settings/payment_gateway', json={'value': 'mercadopago'}).status_code == 403


# ------------------------------------------------------------------ checkout

def test_checkout_pix_session(world, freeze, stripe, monkeypatch):
    _, _, rid, row = started(world, freeze, monkeypatch, stripe)
    assert row['provider'] == 'stripe' and row['status'] == 'pending' and row['provider_environment'] == 'test'
    assert row['checkout_url'].startswith('https://checkout.stripe.com/')
    call = stripe.calls[-1]
    data = call.data
    assert data['allowed_payment_method_types[0]'] == 'pix' and 'allowed_payment_method_types[1]' not in data
    assert not any(key.startswith('payment_method_types') for key in data)   # recusado pela API atual
    assert data['line_items[0][price_data][unit_amount]'] == row['amount_cents']
    assert data['line_items[0][price_data][currency]'] == 'brl'
    with tx() as conn:
        hold = one(conn, 'select hold_expires_at from reservations where id=%s', (rid,))['hold_expires_at']
    assert data['payment_method_options[pix][expires_after_seconds]'] == int((hold - timeutil.now()).total_seconds())
    assert data['branding_settings[display_name]'] == 'Time de Fora'
    assert data['custom_text[submit][message]']
    assert data['metadata[payment_id]'] == data['payment_intent_data[metadata][payment_id]'] == str(row['id'])
    assert call.headers['Idempotency-Key'].startswith(row['idempotency_key'] + ':')


def test_checkout_outside_allowlist_is_unchanged(world, freeze, stripe, monkeypatch):
    _, api, rid = booking(world, freeze)
    use_stripe(monkeypatch=monkeypatch)
    assert checkout(api, rid).json()['provider'] == 'simulated'
    assert stripe.calls == []


@pytest.mark.parametrize('key,hook', [('', WHSEC), ('sk_live_nunca', WHSEC), ('sk_test_ok', '')])
def test_fail_closed_when_stripe_off(world, freeze, stripe, monkeypatch, key, hook):
    user, api, rid = booking(world, freeze)
    use_stripe(user, monkeypatch=monkeypatch)
    monkeypatch.setattr(settings, 'stripe_secret_key', key)
    monkeypatch.setattr(settings, 'stripe_webhook_secret', hook)
    r = checkout(api, rid)
    assert r.status_code == 503 and r.json()['code'] == 'stripe_unavailable'
    assert stripe.calls == [] and pay_row(rid) is None


def test_card_refused(world, freeze, stripe, monkeypatch):
    user, api, rid = booking(world, freeze)
    use_stripe(user, monkeypatch=monkeypatch)
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('card_payments_enabled', %s)", (Jsonb(True),))
    r = checkout(api, rid, 'card')
    assert r.status_code == 400 and r.json()['code'] == 'card_disabled'


# ------------------------------------------------------------------ webhook

def test_webhook_rejects_bad_signature(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    done = event('checkout.session.completed', paid(stripe, row))
    for response in (signed(api, done, secret='whsec_errado'), signed(api, done, age=3600),
                     api.c.post('/webhooks/stripe', json=done)):
        assert response.status_code == 401 and response.json()['code'] == 'invalid_signature'
    assert res_status(rid) == 'pending_payment'
    with tx() as conn:
        assert one(conn, 'select count(*) n from webhook_events')['n'] == 0


def test_webhook_fail_closed_without_secret(stripe, monkeypatch, world, freeze):
    _, api, rid = booking(world, freeze)
    monkeypatch.setattr(settings, 'stripe_webhook_secret', '')
    r = signed(api, event('checkout.session.completed', {'id': 'cs_x'}), secret='')
    assert r.status_code == 503 and stripe.calls == []


def test_webhook_confirms_once(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    done = event('checkout.session.completed', paid(stripe, row))
    assert signed(api, done).json() == {'status': 'approved'}
    assert res_status(rid) == 'confirmed'
    assert signed(api, done).json() == {'status': 'duplicate'}
    again = signed(api, event('payment_intent.succeeded', stripe.intents['pi_1'], eid='evt_2'))
    assert again.status_code == 200
    with tx() as conn:
        assert one(conn, "select count(*) n from payment_events where payment_id=%s and to_status='approved' "
                         "and not coalesce((details->>'ignored')::boolean, false)", (row['id'],))['n'] == 1
        assert one(conn, 'select count(*) n from refunds')['n'] == 0
    assert pay_row(rid)['provider_payment_id'] == 'pi_1'


def test_webhook_does_not_trust_the_body(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    forged = {**stripe.sessions[row['provider_preference_id']], 'payment_status': 'paid'}
    assert signed(api, event('checkout.session.completed', forged)).status_code == 200
    assert res_status(rid) == 'pending_payment'


def test_webhook_ignores_livemode_and_unknown_types(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    done = paid(stripe, row)
    assert signed(api, event('checkout.session.completed', done, livemode=True)).json() == {'status': 'ignored'}
    assert signed(api, event('charge.updated', done, eid='evt_9')).json() == {'status': 'ignored'}
    assert res_status(rid) == 'pending_payment'


def test_payment_failed_then_hold_expires(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    intent = stripe.intent(row['id'], row['amount_cents'], status='requires_payment_method',
                           last_payment_error={'code': 'payment_intent_payment_attempt_expired'})
    assert signed(api, event('payment_intent.payment_failed', intent)).json() == {'status': 'rejected'}
    assert res_status(rid) == 'pending_payment'
    freeze(timeutil.now() + timedelta(hours=1))
    with tx() as conn:
        scheduling.expire_stale_holds(conn)
    assert res_status(rid) == 'expired'


# ------------------------------------------------------------------ expiração e conciliação

def test_reconcile_pending_recovers_lost_webhook(world, freeze, stripe, monkeypatch):
    _, _, rid, row = started(world, freeze, monkeypatch, stripe)
    paid(stripe, row)
    freeze(timeutil.now() + timedelta(minutes=3))
    stripe_gateway.reconcile_pending()
    assert res_status(rid) == 'confirmed'


def test_expired_pix_closes_session_and_releases(world, freeze, stripe, monkeypatch):
    _, _, rid, row = started(world, freeze, monkeypatch, stripe)
    freeze(timeutil.now() + timedelta(hours=1))
    with tx() as conn:
        scheduling.expire_stale_holds(conn)
    stripe_gateway.reconcile_pending()
    assert res_status(rid) == 'expired'
    assert stripe.sessions[row['provider_preference_id']]['status'] == 'expired'


def test_daily_reconciliation_alerts_divergence_once(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    assert signed(api, event('checkout.session.completed', paid(stripe, row))).status_code == 200
    admin_api('card597_staff')
    stripe.intents['pi_1']['amount_received'] = row['amount_cents'] + 1
    stripe.intent('00000000-0000-0000-0000-000000000597', 700, pi='pi_orfao')
    stripe.intent('x', 900, pi='pi_outro_sistema', metadata={})
    assert stripe_gateway.reconcile_daily() == 2
    with tx() as conn:
        found = conn.execute("select record_id, details from audit_logs where action='payment.stripe_divergence' order by record_id").fetchall()
        assert len(found) == 2
        assert one(conn, "select count(*) n from notifications where dedupe_key like 'stripe-divergence:%%'")['n'] >= 2
    calls = len(stripe.calls)
    assert stripe_gateway.reconcile_daily() is None and len(stripe.calls) == calls
    freeze(timeutil.now() + timedelta(days=1, minutes=1))
    assert stripe_gateway.reconcile_daily() is not None


def test_daily_reconciliation_off_without_key(world, stripe, monkeypatch):
    monkeypatch.setattr(settings, 'stripe_secret_key', '')
    assert stripe_gateway.reconcile_daily() is None and stripe.calls == []


def test_reconcile_does_not_repeat_events_for_closed_payment(world, freeze, stripe, monkeypatch):
    _, api, _, row = started(world, freeze, monkeypatch, stripe)
    intent = stripe.intent(row['id'], row['amount_cents'], status='requires_payment_method',
                           last_payment_error={'code': 'payment_intent_payment_attempt_expired'})
    assert signed(api, event('payment_intent.payment_failed', intent)).status_code == 200
    stripe.sessions[row['provider_preference_id']]['payment_intent'] = 'pi_1'

    def events():
        with tx() as conn:
            return one(conn, 'select count(*) n from payment_events where payment_id=%s', (row['id'],))['n']

    before = events()
    freeze(timeutil.now() + timedelta(minutes=3))
    stripe_gateway.reconcile_pending()
    assert events() == before


# ------------------------------------------------------------------ ressalvas dos revisores A/B

def test_webhook_unexpected_failure_is_reprocessed_on_redelivery(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    done = event('checkout.session.completed', paid(stripe, row))
    real = stripe_gateway.payments.apply_status

    def boom(*args, **kwargs):
        raise RuntimeError('banco caiu')

    monkeypatch.setattr(stripe_gateway.payments, 'apply_status', boom)
    failed = signed(api, done)
    assert failed.status_code == 503 and failed.json()['code'] == 'retry_later'
    with tx() as conn:
        assert one(conn, "select processing_status s from webhook_events where dedupe_key='evt_1'")['s'] == 'failed'
    monkeypatch.setattr(stripe_gateway.payments, 'apply_status', real)
    assert signed(api, done).json() == {'status': 'approved'}
    assert res_status(rid) == 'confirmed'


def test_webhook_left_received_by_a_crash_is_reprocessed(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    done = event('checkout.session.completed', paid(stripe, row))
    with tx() as conn:
        stripe_gateway.payments.record_webhook(conn, 'stripe', 'evt_1', {'id': 'evt_1'}, True, 'x', 'x', None)
    assert signed(api, done).json() == {'status': 'approved'}
    assert res_status(rid) == 'confirmed'
    assert signed(api, done).json() == {'status': 'duplicate'}


def hold_of(rid):
    with tx() as conn:
        return one(conn, 'select hold_expires_at from reservations where id=%s', (rid,))['hold_expires_at']


def test_pix_paid_after_deadline_is_refunded_even_with_free_slot(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    deadline = hold_of(rid)
    session = paid(stripe, row)
    stripe.intents['pi_1']['latest_charge'] = {'created': int(deadline.timestamp()) + 5}
    freeze(deadline + timedelta(seconds=10))
    with tx() as conn:
        scheduling.expire_stale_holds(conn)
    assert signed(api, event('checkout.session.completed', session)).json() == {'status': 'approved'}
    assert res_status(rid) == 'expired'
    assert [r['amount'] for r in stripe.refunds] == [row['amount_cents']]
    assert pay_row(rid)['status'] == 'refunded'


def test_pix_paid_on_time_but_delivered_late_still_confirms(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    deadline = hold_of(rid)
    session = paid(stripe, row)
    stripe.intents['pi_1']['latest_charge'] = {'created': int(deadline.timestamp()) - 5}
    freeze(deadline + timedelta(seconds=10))
    with tx() as conn:
        scheduling.expire_stale_holds(conn)
    assert signed(api, event('checkout.session.completed', session)).status_code == 200
    assert res_status(rid) == 'confirmed' and stripe.refunds == []


def test_pix_never_outlives_the_hold(world, stripe, freeze):
    freeze(at(2, 8))
    payment = {'id': 'p', 'amount_cents': 100, 'idempotency_key': 'k', 'expires_at': timeutil.now() + timedelta(seconds=9)}
    with pytest.raises(AppError) as error:
        stripe_provider.StripeProvider().create_checkout(payment, {'id': 'r', 'minutes': 10}, 'Jogo', 'pix')
    assert error.value.code == 'hold_expired' and stripe.calls == []


def test_wrong_currency_never_confirms(world, freeze, stripe, monkeypatch):
    _, api, rid, row = started(world, freeze, monkeypatch, stripe)
    session = paid(stripe, row)
    stripe.intents['pi_1']['currency'] = 'usd'
    assert signed(api, event('checkout.session.completed', session)).json() == {'status': 'rejected'}
    assert res_status(rid) == 'pending_payment'


def test_refund_is_not_created_twice_after_idempotency_window(stripe):
    provider = stripe_provider.StripeProvider()
    stripe.refund_status = 'pending'
    for _ in range(2):
        with pytest.raises(AppError) as error:
            provider.refund('pi_1', 300, 'refund-abc')
        assert error.value.code == 'mp_unreachable'
    stripe.refunds[0]['status'] = stripe.refund_status = 'succeeded'
    assert provider.refund('pi_1', 300, 'refund-abc') == 're_1'
    assert provider.refund('pi_1', 300, 'refund-outro') != 're_1'   # outro pedido, outro estorno
    stripe.refunds[0]['status'] = 'failed'
    with pytest.raises(AppError) as error:
        provider.refund('pi_1', 300, 'refund-abc')
    assert error.value.code == 'mp_refund_error' and len(stripe.refunds) == 2


def test_closed_session_is_not_polled_again(world, freeze, stripe, monkeypatch):
    _, _, _, row = started(world, freeze, monkeypatch, stripe)
    freeze(timeutil.now() + timedelta(hours=1))
    with tx() as conn:
        scheduling.expire_stale_holds(conn)
    assert stripe_gateway.reconcile_pending() == 1
    calls = len(stripe.calls)
    freeze(timeutil.now() + timedelta(minutes=10))
    assert stripe_gateway.reconcile_pending() == 0 and len(stripe.calls) == calls


def test_one_broken_payment_does_not_abort_the_batch(world, freeze, stripe, monkeypatch):
    _, _, rid, row = started(world, freeze, monkeypatch, stripe)
    paid(stripe, row)
    stripe.sessions.clear()   # KeyError dentro do falso: falha inesperada
    freeze(timeutil.now() + timedelta(minutes=3))
    assert stripe_gateway.reconcile_pending() == 0


def test_reconciliation_runs_outside_the_worker_cycle(stripe, monkeypatch):
    release, seen = threading.Event(), []
    monkeypatch.setattr(stripe_gateway, 'reconcile_pending', lambda: (seen.append('pending'), release.wait(5)))
    monkeypatch.setattr(stripe_gateway, 'reconcile_daily', lambda: seen.append('daily'))
    first = stripe_gateway.reconcile_in_background()
    assert first.is_alive() and stripe_gateway.reconcile_in_background() is None   # nunca duas ao mesmo tempo
    release.set()
    first.join(5)
    assert seen == ['pending', 'daily']
    monkeypatch.setattr(settings, 'stripe_secret_key', '')
    assert stripe_gateway.reconcile_in_background() is None
