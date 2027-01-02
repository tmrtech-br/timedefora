"""Provedores de pagamento (adaptador). Mercado Pago Checkout Pro reduz o escopo PCI: dados de cartão
nunca passam pela timedefora. O provedor 'simulated' existe SOMENTE para desenvolvimento e é recusado em produção."""
import hashlib
import hmac
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, DecimalException
from typing import Protocol

import httpx

from ..config import settings
from ..core.errors import AppError

MP_API = 'https://api.mercadopago.com'
# A busca de preferências só enxerga a recém-criada alguns segundos depois (cerca de 3 s medidos).
PREFERENCE_SEARCH_WAITS = (1, 2, 3, 5, 8)
PIX_EXTRA_EXCLUDED_TYPES = ('digital_currency', 'digital_wallet')   # Mercado Crédito e carteiras digitais
# O MP exige ao menos 30 min entre a geração do Pix e o vencimento; o cliente pode gerá-lo até o fim da reserva.
PIX_EXPIRY_AFTER_HOLD = timedelta(minutes=31)
log = logging.getLogger(__name__)
MP_STATUS = {'pending': 'pending', 'in_process': 'pending', 'authorized': 'pending', 'approved': 'approved',
             'rejected': 'rejected', 'cancelled': 'cancelled', 'refunded': 'refunded', 'charged_back': 'charged_back',
             'in_mediation': 'pending'}


@dataclass
class ProviderPayment:
    provider_payment_id: str
    status: str
    status_detail: str
    external_reference: str | None
    amount_cents: int
    method: str
    approved_at: datetime | None = None     # horário de aprovação informado pelo provedor (não o da chegada do aviso)
    raw_status: str | None = None
    refunded_cents: int | None = None


class PaymentProvider(Protocol):
    """Interface única dos gateways: simulado, Mercado Pago (abaixo) e Stripe (`stripe_provider`)."""
    name: str

    def create_checkout(self, payment: dict, reservation: dict, game_title: str, method: str) -> dict: ...

    def get_payment(self, provider_payment_id: str) -> ProviderPayment | None: ...

    def refund(self, provider_payment_id: str, amount_cents: int, idempotency_key: str) -> str: ...


class SimulatedProvider:
    name = 'simulated'

    def create_checkout(self, payment: dict, reservation: dict, game_title: str, method: str) -> dict:
        if settings.is_production:
            raise AppError(500, 'simulated_in_production', 'Provedor simulado não pode ser usado em produção.')
        return {'preference_id': f"sim-pref-{payment['id']}",
                'checkout_url': f"/checkout/simulado/{payment['id']}"}

    def refund(self, provider_payment_id: str, amount_cents: int, idempotency_key: str) -> str:
        return f'sim-refund-{idempotency_key[:12]}'

    def get_payment(self, provider_payment_id: str) -> ProviderPayment | None:
        return None  # sem consulta externa no simulador


class MercadoPagoProvider:
    name = 'mercadopago'
    allow_account_money = False   # parâmetro mp_account_money_enabled, definido pelo checkout

    def __init__(self, config=None):
        self.config = config
        self._test_account = None

    @property
    def environment(self):
        return self.config.environment if self.config is not None else settings.mp_env

    @property
    def access_token(self):
        return self.config.access_token if self.config is not None else settings.mp_access_token

    def _is_test_account(self) -> bool:
        """O token pertence a um usuário de teste do Mercado Pago? Sem resposta confiável, recusa a operação."""
        if self._test_account is None:
            try:
                r = httpx.get(f'{MP_API}/users/me', headers=self._headers(), timeout=15)
                tags = r.json().get('tags') if r.status_code == 200 else None
            except (httpx.HTTPError, ValueError, AttributeError):
                tags = None
            if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
                raise AppError(502, 'mp_unreachable', 'Não foi possível confirmar a conta no Mercado Pago.')
            self._test_account = 'test_user' in tags
        return self._test_account

    def _check_mode(self, data: dict) -> None:
        live = data.get('live_mode')
        confirmed = self.environment in ('test', 'live') and type(live) is bool and live == (self.environment == 'live')
        # Credenciais de teste atuais (APP_USR) são de um usuário de teste, e o MP marca os objetos dele
        # com live_mode=true. Só o ambiente de teste aceita isso, e só com a conta confirmada pelo próprio MP.
        if not confirmed and self.environment == 'test' and live is True:
            confirmed = self._is_test_account()
        if not confirmed:
            log.error('Ambiente do Mercado Pago ausente ou divergente; operação recusada.')
            raise AppError(502, 'mp_environment_mismatch', 'O ambiente do Mercado Pago não foi confirmado.')

    def _headers(self, idem: str | None = None) -> dict:
        if not self.access_token:
            raise AppError(503, 'mp_not_configured', 'Mercado Pago não configurado (MP_ACCESS_TOKEN).')
        h = {'Authorization': f'Bearer {self.access_token}'}
        if idem:
            h['X-Idempotency-Key'] = idem
        return h

    def create_checkout(self, payment: dict, reservation: dict, game_title: str, method: str) -> dict:
        if self.environment == 'live' and not getattr(self, 'live_authorized', False):
            raise AppError(503, 'mp_live_disabled', 'Pagamentos reais ainda não estão habilitados.')
        if self.environment == 'live' and (self.access_token.startswith('TEST-') or self._is_test_account()):
            raise AppError(503, 'mp_test_account', 'Conta de teste não pode receber pagamentos reais.')
        excluded = [{'id': t} for t in (('credit_card', 'debit_card', 'prepaid_card', 'ticket', 'atm') if method == 'pix'
                                        else ('ticket', 'atm', 'bank_transfer'))]
        body = {
            'items': [{'id': str(reservation['id']), 'title': f"timedefora — {game_title} ({reservation['minutes']} min)",
                       'quantity': 1, 'currency_id': 'BRL', 'unit_price': round(payment['amount_cents'] / 100, 2)}],
            'external_reference': str(payment['id']),
            'notification_url': settings.api_public_url.rstrip('/') + '/webhooks/mercadopago',
            'back_urls': {s: f"{settings.frontend_url.rstrip('/')}/checkout/retorno?reserva={reservation['id']}"
                          for s in ('success', 'pending', 'failure')},
            'auto_return': 'approved',
            'expires': True,
            'expiration_date_to': payment['expires_at'].isoformat(timespec='milliseconds'),
            'payment_methods': {'excluded_payment_types': excluded, 'installments': 1},
            'statement_descriptor': 'TIMEDEFORA',
        }
        if method == 'pix':
            r = self._post_pix_preference(body, payment)
        else:
            r = self._post_preference(body, payment['idempotency_key'])
        if r.status_code >= 300:
            raise AppError(502, 'mp_error', f'Mercado Pago recusou a criação do checkout (HTTP {r.status_code}).')
        d = r.json()
        if 'live_mode' in d:
            self._check_mode(d)
        else:
            self._verify_preference_mode(str(d['id']), str(payment['id']))
        return {'preference_id': d['id'], 'checkout_url': d['init_point']}

    def _post_pix_preference(self, body: dict, payment: dict):
        """Tenta a preferência mais restrita; a cada HTTP 400 afrouxa um degrau, para não derrubar a venda."""
        base = body['payment_methods']['excluded_payment_types']
        narrow = base + [{'id': t} for t in PIX_EXTRA_EXCLUDED_TYPES]
        # Sem date_of_expiration o código Pix vale 24 h (expiration_date_to só limita a preferência).
        short = {**body, 'date_of_expiration': (payment['expires_at'] + PIX_EXPIRY_AFTER_HOLD).isoformat(timespec='milliseconds')}
        attempts = [('', short, narrow)]
        if not self.allow_account_money:
            attempts.insert(0, ('-pix-only', short, narrow + [{'id': 'account_money'}]))
        attempts.append(('-basic', body, base))
        for number, (suffix, candidate, excluded) in enumerate(attempts, start=1):
            candidate = {**candidate, 'payment_methods': {**body['payment_methods'], 'excluded_payment_types': excluded}}
            r = self._post_preference(candidate, payment['idempotency_key'] + suffix)
            if r.status_code != 400 or number == len(attempts):
                return r
            if suffix == '-pix-only':
                log.warning('Mercado Pago recusou a 1ª tentativa do checkout Pix (HTTP 400); repetindo sem a exclusão do saldo.')
            else:
                log.warning('Mercado Pago recusou o checkout Pix (HTTP 400); repetindo com o corpo básico, sem a validade curta do Pix.')

    def _post_preference(self, body: dict, idempotency_key: str):
        try:
            return httpx.post(f'{MP_API}/checkout/preferences', json=body, headers=self._headers(idempotency_key), timeout=15)
        except httpx.HTTPError:
            raise AppError(502, 'mp_unreachable', 'Não foi possível contatar o Mercado Pago.')

    def _verify_preference_mode(self, preference_id: str, reference: str) -> None:
        # A busca oficial de preferências documenta live_mode; a criação não.
        for wait in (0, *PREFERENCE_SEARCH_WAITS):
            if wait:
                time.sleep(wait)
            item = self._find_preference(preference_id, reference)
            if item is not None:
                self._check_mode(item)
                return
        log.error('Preferência não apareceu na busca do Mercado Pago; checkout recusado.')
        raise AppError(502, 'mp_environment_mismatch', 'O ambiente do Mercado Pago não foi confirmado.')

    def _find_preference(self, preference_id: str, reference: str) -> dict | None:
        for offset in range(0, 100, 20):
            try:
                response = httpx.get(f'{MP_API}/checkout/preferences/search',
                    params={'external_reference': reference, 'limit': 20, 'offset': offset},
                    headers=self._headers(), timeout=15)
            except httpx.HTTPError:
                raise AppError(502, 'mp_unreachable', 'Não foi possível verificar o ambiente do checkout.')
            if response.status_code >= 300:
                raise AppError(502, 'mp_error', 'Não foi possível verificar o ambiente do checkout.')
            data = response.json()
            elements = data.get('elements') if isinstance(data, dict) else None
            if not isinstance(elements, list):
                break
            for item in elements:
                if isinstance(item, dict) and str(item.get('id')) == preference_id and str(item.get('external_reference')) == reference:
                    return item
            if len(elements) < 20:
                break
        return None

    def get_payment(self, provider_payment_id: str) -> ProviderPayment | None:
        try:
            r = httpx.get(f'{MP_API}/v1/payments/{provider_payment_id}', headers=self._headers(), timeout=15)
        except httpx.HTTPError:
            raise AppError(502, 'mp_unreachable', 'Não foi possível consultar o Mercado Pago.')
        if r.status_code == 404:
            return None
        if r.status_code >= 300:
            raise AppError(502, 'mp_error', f'Consulta ao Mercado Pago falhou (HTTP {r.status_code}).')
        d = r.json()
        self._check_mode(d)
        ptype = d.get('payment_type_id') or ''
        try:
            approved = datetime.fromisoformat(d['date_approved']) if d.get('date_approved') else None
        except (TypeError, ValueError):
            approved = None
        refunded = None
        if d.get('transaction_amount_refunded') is not None:
            try:
                value = Decimal(str(d['transaction_amount_refunded'])) * 100
                if value.is_finite() and value >= 0 and value == value.to_integral_value():
                    refunded = int(value)
            except (ValueError, TypeError, DecimalException):
                pass
        return ProviderPayment(str(d['id']), MP_STATUS.get(d.get('status'), 'pending'), d.get('status_detail') or '',
                               d.get('external_reference'), int(round(float(d.get('transaction_amount') or 0) * 100)),
                               'pix' if ptype == 'bank_transfer' else ('card' if 'card' in ptype else 'unknown'), approved,
                               raw_status=d.get('status'), refunded_cents=refunded)

    def confirm_external_refund(self, provider_payment_id: str, refund_id: str, amount_cents: int) -> bool:
        """Consulta uma devolução existente sem criar operação financeira."""
        if not str(provider_payment_id).isdigit() or not str(refund_id).isdigit():
            return False
        try:
            response = httpx.get(f'{MP_API}/v1/payments/{provider_payment_id}/refunds/{refund_id}',
                                 headers=self._headers(), timeout=15)
            data = response.json() if response.status_code == 200 else None
            amount = Decimal(str(data.get('amount'))) * 100 if isinstance(data, dict) else None
        except (httpx.HTTPError, ValueError, TypeError, DecimalException):
            return False
        return bool(isinstance(data, dict) and str(data.get('id')) == str(refund_id)
                    and str(data.get('payment_id')) == str(provider_payment_id)
                    and data.get('status') == 'approved' and amount.is_finite()
                    and amount == amount_cents)

    def search_payment_ids(self, external_reference: str) -> list[str]:
        """Procura todos os pagamentos da referência; nunca aceita uma resposta truncada."""
        ids = []
        offset = 0
        while True:
            try:
                r = httpx.get(f'{MP_API}/v1/payments/search', params={'external_reference': external_reference, 'limit': 100, 'offset': offset}, headers=self._headers(), timeout=15)
            except httpx.HTTPError:
                raise AppError(502, 'mp_unreachable', 'Não foi possível consultar o Mercado Pago.')
            if r.status_code >= 300:
                raise AppError(502, 'mp_error', 'Consulta ao Mercado Pago falhou.')
            data = r.json()
            results = data.get('results')
            paging = data.get('paging')
            if not isinstance(results, list) or not isinstance(paging, dict) or type(paging.get('total')) is not int:
                raise AppError(502, 'mp_invalid_response', 'Resposta de consulta inválida.')
            for item in results:
                if not isinstance(item, dict) or str(item.get('external_reference')) != str(external_reference) or not item.get('id'):
                    raise AppError(502, 'mp_invalid_response', 'Resposta de consulta inválida.')
                self._check_mode(item)
                ids.append(str(item['id']))
            offset += len(results)
            if offset > 5 or paging['total'] > 5:
                raise AppError(409, 'mp_search_too_large', 'Pagamento requer conciliação manual.')
            if offset >= paging['total']:
                return list(dict.fromkeys(ids))
            if not results:
                raise AppError(502, 'mp_invalid_response', 'Resposta de consulta incompleta.')

    def refund(self, provider_payment_id: str, amount_cents: int, idempotency_key: str) -> str:
        try:
            r = httpx.post(f'{MP_API}/v1/payments/{provider_payment_id}/refunds', json={'amount': round(amount_cents / 100, 2)},
                           headers=self._headers(idempotency_key), timeout=20)
        except httpx.HTTPError:
            raise AppError(502, 'mp_unreachable', 'Não foi possível contatar o Mercado Pago.')
        if r.status_code >= 300:
            if r.status_code >= 500 or r.status_code in (408, 409, 429):
                raise AppError(502, 'mp_unreachable', 'O provedor ainda não confirmou o resultado do estorno.')
            raise AppError(502, 'mp_refund_error', f'Estorno recusado pelo Mercado Pago (HTTP {r.status_code}).')
        try:
            result = r.json()
        except ValueError:
            result = None
        refund_id = result.get('id') if isinstance(result, dict) else None
        if (type(refund_id) not in (str, int) or not str(refund_id).strip()
                or result.get('status') != 'approved'):
            raise AppError(502, 'mp_refund_unknown', 'O provedor ainda não confirmou o resultado do estorno.')
        if 'amount' in result:
            try:
                amount = Decimal(str(result['amount']))
                matches = amount.is_finite() and amount * 100 == amount_cents
            except (DecimalException, ValueError):
                matches = False
            if not matches:
                raise AppError(502, 'mp_refund_unknown', 'O valor do estorno não foi confirmado pelo provedor.')
        return str(refund_id)


def verify_mp_signature(x_signature: str, x_request_id: str, data_id: str, secret: str, max_age_seconds: int = 600) -> tuple[bool, int | None]:
    """Valida x-signature (HMAC-SHA256 do manifesto id/request-id/ts) e janela antirreplay."""
    parts = dict(p.split('=', 1) for p in (x_signature or '').split(',') if '=' in p)
    ts, v1 = parts.get('ts', '').strip(), parts.get('v1', '').strip()
    if not ts or not v1 or not secret:
        return False, None
    data_id = data_id.lower() if data_id.isalnum() else data_id
    manifest = f'id:{data_id};request-id:{x_request_id};ts:{ts};'
    expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    try:
        ts_i = int(ts)
    except ValueError:
        return False, None
    ts_s = ts_i / 1000 if ts_i > 10 ** 12 else ts_i
    fresh = abs(time.time() - ts_s) <= max_age_seconds
    return hmac.compare_digest(expected, v1) and fresh, ts_i


def get_provider(name: str | None = None, config=None) -> PaymentProvider:
    name = name or settings.payment_provider
    if name == 'mercadopago':
        if config is None:
            from ..core.db import tx
            from .payment_config import PaymentConfigError, get_effective_mp_config
            try:
                with tx() as conn:
                    config = get_effective_mp_config(conn)
            except PaymentConfigError as exc:
                raise AppError(503, 'payment_config_unavailable', str(exc)) from None
        return MercadoPagoProvider(config)
    if name == 'simulated':
        return SimulatedProvider()
    if name == 'stripe':
        from .stripe_provider import StripeProvider
        return StripeProvider()
    raise AppError(500, 'invalid_provider', 'Provedor de pagamento inválido.')
