"""Confirmação do ambiente do checkout: índice de busca atrasado e credenciais de usuário de teste."""
from copy import deepcopy
from datetime import datetime, timezone

import httpx
import pytest

from app.config import settings
from app.core.errors import AppError
from app.services import payment_providers
from app.services.payment_providers import MercadoPagoProvider


class Response:
    def __init__(self, data, status_code=200):
        self.data, self.status_code = data, status_code

    def json(self):
        return self.data


def fake_mercadopago(monkeypatch, *, mode, searches, tags=(), me_status=200):
    """`searches` é a sequência de respostas da busca de preferências (a última se repete)."""
    monkeypatch.setattr(settings, 'mp_env', mode)
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    calls = {'search': 0, 'me': 0, 'waits': []}

    def get(url, **kwargs):
        if url.endswith('/users/me'):
            calls['me'] += 1
            return Response({'tags': list(tags)}, me_status)
        calls['search'] += 1
        return Response({'elements': searches[min(calls['search'], len(searches)) - 1]})

    monkeypatch.setattr(payment_providers.httpx, 'get', get)
    monkeypatch.setattr(payment_providers.time, 'sleep', calls['waits'].append)
    return calls


def preference(live_mode):
    return [{'id': 'pref', 'external_reference': 'p', 'live_mode': live_mode}]


@pytest.mark.parametrize('mode,live_mode', [('test', False), ('live', True)])
def test_waits_for_the_search_index(monkeypatch, mode, live_mode):
    calls = fake_mercadopago(monkeypatch, mode=mode, searches=[[], [], preference(live_mode)])
    MercadoPagoProvider()._verify_preference_mode('pref', 'p')
    assert calls['search'] == 3 and calls['waits'] == [1, 2]


def test_gives_up_after_bounded_waits(monkeypatch):
    calls = fake_mercadopago(monkeypatch, mode='test', searches=[[]])
    with pytest.raises(AppError) as error:
        MercadoPagoProvider()._verify_preference_mode('pref', 'p')
    assert error.value.code == 'mp_environment_mismatch'
    assert calls['search'] == len(calls['waits']) + 1 and sum(calls['waits']) <= 20


def test_divergent_environment_is_not_retried(monkeypatch):
    calls = fake_mercadopago(monkeypatch, mode='live', searches=[preference(False)])
    with pytest.raises(AppError):
        MercadoPagoProvider()._verify_preference_mode('pref', 'p')
    assert calls['search'] == 1 and not calls['waits']


def test_test_user_credentials_are_accepted_in_test_mode(monkeypatch):
    calls = fake_mercadopago(monkeypatch, mode='test', searches=[preference(True)], tags=['normal', 'test_user'])
    provider = MercadoPagoProvider()
    provider._verify_preference_mode('pref', 'p')
    provider._check_mode({'live_mode': True})
    assert calls['me'] == 1


@pytest.mark.parametrize('tags', [[], ['normal']])
def test_real_account_is_still_rejected_in_test_mode(monkeypatch, tags):
    fake_mercadopago(monkeypatch, mode='test', searches=[preference(True)], tags=tags)
    with pytest.raises(AppError) as error:
        MercadoPagoProvider()._verify_preference_mode('pref', 'p')
    assert error.value.code == 'mp_environment_mismatch'


def test_unconfirmed_account_fails_closed(monkeypatch):
    fake_mercadopago(monkeypatch, mode='test', searches=[preference(True)], tags=['test_user'], me_status=500)
    with pytest.raises(AppError) as error:
        MercadoPagoProvider()._check_mode({'live_mode': True})
    assert error.value.code == 'mp_unreachable'

    def offline(*args, **kwargs):
        raise httpx.ConnectError('offline')

    monkeypatch.setattr(payment_providers.httpx, 'get', offline)
    with pytest.raises(AppError) as error:
        MercadoPagoProvider()._check_mode({'live_mode': True})
    assert error.value.code == 'mp_unreachable'


def test_test_user_never_turns_live_mode_false_into_live(monkeypatch):
    fake_mercadopago(monkeypatch, mode='live', searches=[preference(False)], tags=['test_user'])
    with pytest.raises(AppError):
        MercadoPagoProvider()._check_mode({'live_mode': False})


@pytest.mark.parametrize('method,excluded', [
    ('pix', {'credit_card', 'debit_card', 'prepaid_card', 'ticket', 'atm', 'digital_currency', 'digital_wallet', 'account_money'}),
    ('card', {'bank_transfer', 'ticket', 'atm'}),
])
def test_checkout_excludes_payment_types_by_method(monkeypatch, method, excluded):
    """Padrão: somente Pix (o saldo Mercado Pago também é pedido como excluído)."""
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    sent = {}

    def post(url, **kwargs):
        sent.update(kwargs['json'])
        return Response({'id': 'pref', 'init_point': 'https://example.invalid/checkout', 'live_mode': False}, 201)

    monkeypatch.setattr(payment_providers.httpx, 'post', post)
    MercadoPagoProvider().create_checkout(
        {'id': 'p', 'amount_cents': 100, 'expires_at': datetime.now(timezone.utc), 'idempotency_key': 'i'},
        {'id': 'r', 'minutes': 10}, 'Jogo', method)
    assert {item['id'] for item in sent['payment_methods']['excluded_payment_types']} == excluded

def checkout_posts(monkeypatch, method, statuses, allow_account_money=False):
    """Executa o checkout com o Mercado Pago respondendo os status informados, na ordem."""
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'mock')
    posts = []

    def post(url, **kwargs):
        posts.append((deepcopy(kwargs['json']), kwargs['headers']['X-Idempotency-Key']))
        status = statuses[len(posts) - 1]
        return Response({'id': 'pref', 'init_point': 'https://example.invalid', 'live_mode': False}, status)

    monkeypatch.setattr(payment_providers.httpx, 'post', post)
    provider = MercadoPagoProvider()
    provider.allow_account_money = allow_account_money
    provider.create_checkout(
        {'id': 'p', 'amount_cents': 100, 'expires_at': datetime(2026, 1, 1, 12, 5, tzinfo=timezone.utc),
         'idempotency_key': 'i'}, {'id': 'r', 'minutes': 10}, 'Jogo', method)
    return posts


def test_pix_code_expires_shortly_after_the_hold(monkeypatch):
    # O padrão do Mercado Pago é 24 h; o mínimo aceito para Pix é 30 min.
    [(body, _)] = checkout_posts(monkeypatch, 'pix', [201])
    assert body['date_of_expiration'] == '2026-01-01T12:36:00.000+00:00'
    assert body['expiration_date_to'] == '2026-01-01T12:05:00.000+00:00'


def test_card_preference_keeps_default_payment_expiry(monkeypatch):
    [(body, _)] = checkout_posts(monkeypatch, 'card', [201])
    assert 'date_of_expiration' not in body


def excluded_types(body):
    return {item['id'] for item in body['payment_methods']['excluded_payment_types']}


def test_account_money_setting_keeps_balance_available(monkeypatch):
    [(body, _)] = checkout_posts(monkeypatch, 'pix', [201], allow_account_money=True)
    assert 'account_money' not in excluded_types(body) and 'bank_transfer' not in excluded_types(body)
    assert {'credit_card', 'ticket', 'atm'} <= excluded_types(body)


def test_refused_balance_exclusion_keeps_the_other_restrictions(monkeypatch, caplog):
    first, second = checkout_posts(monkeypatch, 'pix', [400, 201])
    assert excluded_types(first[0]) - excluded_types(second[0]) == {'account_money'}
    assert second[0]['date_of_expiration'] == first[0]['date_of_expiration']
    assert first[1] != second[1]
    assert 'sem a exclusão do saldo' in caplog.text


def test_pix_checkout_falls_back_to_the_basic_preference(monkeypatch, caplog):
    posts = checkout_posts(monkeypatch, 'pix', [400, 400, 201])
    assert 'sem a validade curta do Pix' in caplog.text
    assert 'date_of_expiration' not in posts[2][0]
    assert excluded_types(posts[2][0]) == {'credit_card', 'debit_card', 'prepaid_card', 'ticket', 'atm'}
    assert len({key for _, key in posts}) == 3


@pytest.mark.parametrize('method,statuses', [('pix', [400, 400, 400]), ('card', [400]), ('pix', [500])])
def test_checkout_refusal_is_still_an_error(monkeypatch, method, statuses):
    with pytest.raises(AppError) as error:
        checkout_posts(monkeypatch, method, statuses)
    assert error.value.code == 'mp_error'


@pytest.mark.parametrize('tags, status', [(['test_user'], 200), ([], 500)])
def test_live_checkout_refuses_unconfirmed_or_test_account_before_post(monkeypatch, tags, status):
    fake_mercadopago(monkeypatch, mode='live', searches=[[]], tags=tags, me_status=status)
    posts = []
    monkeypatch.setattr(payment_providers.httpx, 'post', lambda *args, **kwargs: posts.append(args))
    provider = MercadoPagoProvider()
    provider.live_authorized = True
    with pytest.raises(AppError):
        provider.create_checkout(
            {'id': 'p', 'amount_cents': 100, 'expires_at': datetime.now(timezone.utc), 'idempotency_key': 'i'},
            {'id': 'r', 'minutes': 10}, 'Jogo', 'pix')
    assert not posts


def test_live_checkout_allows_confirmed_real_account(monkeypatch):
    calls = fake_mercadopago(monkeypatch, mode='live', searches=[[]], tags=['normal'])
    monkeypatch.setattr(payment_providers.httpx, 'post', lambda *args, **kwargs: Response(
        {'id': 'pref', 'init_point': 'https://example.invalid', 'live_mode': True}, 201))
    provider = MercadoPagoProvider()
    provider.live_authorized = True
    payment = {'id': 'p', 'amount_cents': 100, 'expires_at': datetime.now(timezone.utc), 'idempotency_key': 'i'}
    for _ in range(2):
        assert provider.create_checkout(payment, {'id': 'r', 'minutes': 10}, 'Jogo', 'pix')['preference_id'] == 'pref'
    assert calls['me'] == 1
