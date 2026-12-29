"""Cliente HTTP do Stripe (Checkout Pix) restrito ao MODO TESTE. Card 597, pacote 1.

Só aceita chave `sk_test_`/`rk_test_` e recusa qualquer objeto `livemode`. Desligado por padrão: sem chave,
sem segredo de webhook, fora da lista de teste ou com outro provedor selecionado, nada aqui é usado.
Não acessa o banco (exceto a leitura do seletor); o processamento fica em `stripe_gateway`."""
import hashlib
import hmac
import time
from datetime import datetime, timezone

import httpx

from ..config import settings
from ..core import timeutil
from ..core.errors import AppError
from .payment_providers import ProviderPayment
from .settings_store import get_settings, without_settings_snapshot

API = 'https://api.stripe.com/v1'
API_V2 = 'https://api.stripe.com/v2'
API_VERSION = '2026-12-16.endive'
BRAND_NAME = 'Time de Fora'
# O Checkout não aceita sessão com menos de 30 min.
SESSION_SECONDS = 31 * 60
PIX_MIN_SECONDS, PIX_MAX_SECONDS = 10, 1_209_600


def secret_key() -> str:
    key = settings.stripe_secret_key.strip()
    return key if key.startswith(('sk_test_', 'rk_test_')) else ''


def configured() -> bool:
    """Cobrar exige chave de teste E segredo do webhook: sem confirmação automática, não se cobra."""
    return bool(secret_key() and settings.stripe_webhook_secret.startswith('whsec_'))


def selected_for(conn, user_id) -> bool:
    """Stripe escolhido no painel e usuário na lista de teste (ambiente; nunca vem do banco)."""
    if str(user_id) not in settings.stripe_test_user_ids:
        return False   # sem lista não há consulta ao banco
    with without_settings_snapshot():
        return get_settings(conn).get('payment_gateway') == 'stripe'


def verify_signature(header: str, body: bytes, secret: str, max_age_seconds: int = 300) -> tuple[bool, int | None]:
    """`Stripe-Signature`: HMAC-SHA256 de "t.corpo", com janela antirreplay."""
    timestamp, signatures = None, []
    for part in (header or '').split(','):
        name, _, value = part.strip().partition('=')
        if name == 't' and value.isdigit():
            timestamp = int(value)
        elif name == 'v1':
            signatures.append(value)
    if timestamp is None or not signatures or not secret:
        return False, None
    expected = hmac.new(secret.encode(), f'{timestamp}.'.encode() + body, hashlib.sha256).hexdigest().encode()
    matches = any(hmac.compare_digest(expected, value.encode('utf-8')) for value in signatures)
    return matches and abs(time.time() - timestamp) <= max_age_seconds, timestamp


def webhook_endpoint() -> dict:
    """Card 597: id mascarado do aviso cadastrado no Stripe de teste (só leitura, para a tela de Parâmetros)."""
    try:
        found = StripeProvider().request('GET', '/webhook_endpoints', params={'limit': 20}).get('data') or []
    except AppError:
        return {'webhook_lookup': 'unavailable', 'webhook_id': None}
    ids = [str(e.get('id') or '') for e in found
           if str(e.get('url') or '').endswith('/webhooks/stripe') and e.get('status') == 'enabled']
    if not ids:
        return {'webhook_lookup': 'missing', 'webhook_id': None}
    return {'webhook_lookup': 'found', 'webhook_id': f'we_…{ids[0][-4:]}'}


class StripeProvider:
    name = 'stripe'

    def request(self, method: str, path: str, *, data: dict | None = None, params: dict | None = None,
                idempotency_key: str | None = None, missing_ok: bool = False,
                json: dict | None = None, base: str = API, account: str | None = None,
                timeout: float = 15) -> dict | None:
        key = secret_key()
        if not key:
            raise AppError(503, 'stripe_unavailable', 'Stripe de teste não configurado.')
        headers = {'Authorization': f'Bearer {key}', 'Stripe-Version': API_VERSION}
        if idempotency_key:
            headers['Idempotency-Key'] = idempotency_key
        if account:   # ler em nome de uma conta conectada
            headers['Stripe-Account'] = account
        try:
            body_kwargs = {'json': json} if json is not None else {'data': data}
            response = httpx.request(method, base + path, headers=headers, params=params, timeout=timeout, **body_kwargs)
        except httpx.HTTPError as exc:
            raise AppError(502, 'stripe_unreachable', 'Não foi possível contatar o Stripe.',
                           {'timeout': True} if isinstance(exc, httpx.TimeoutException) else None) from None
        if missing_ok and response.status_code == 404:
            return None
        if response.status_code >= 300:
            code = 'stripe_unreachable' if response.status_code >= 500 or response.status_code in (408, 409, 429) else 'stripe_error'
            raise AppError(502, code, f'O Stripe recusou a operação (HTTP {response.status_code}).',
                           {'http': response.status_code})
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise AppError(502, 'stripe_unreachable', 'Resposta inválida do Stripe.')
        if body.get('livemode') is True:
            raise AppError(502, 'stripe_live_refused', 'Objeto do modo real recusado: somente teste.')
        return body

    def request_v2(self, method: str, path: str, *, body: dict | None = None, params: dict | None = None,
                   idempotency_key: str | None = None, timeout: float = 15) -> dict:
        """API v2 (contas conectadas): corpo em JSON. Mesmas recusas do v1."""
        return self.request(method, path, json=body, params=params, idempotency_key=idempotency_key, base=API_V2,
                            timeout=timeout)

    def create_checkout(self, payment: dict, reservation: dict, game_title: str, method: str) -> dict:
        if method != 'pix':
            raise AppError(400, 'card_disabled', 'No momento aceitamos apenas Pix.')
        remaining = int((payment['expires_at'] - timeutil.now()).total_seconds())
        if remaining < PIX_MIN_SECONDS:
            raise AppError(409, 'hold_expired', 'Esta reserva provisória expirou. Faça uma nova reserva.')
        # A página dura ao menos tanto quanto a reserva (o Stripe aceita no máximo 24 h).
        session_ends = int(time.time()) + max(SESSION_SECONDS, min(remaining, 86_000))
        back = f"{settings.frontend_url.rstrip('/')}/checkout/retorno?reserva={reservation['id']}"
        reference = str(payment['id'])
        session = self.request('POST', '/checkout/sessions', data={
            'mode': 'payment',
            'locale': 'pt-BR',
            'allowed_payment_method_types[0]': 'pix',
            'line_items[0][quantity]': 1,
            'line_items[0][price_data][currency]': 'brl',
            'line_items[0][price_data][unit_amount]': payment['amount_cents'],
            'line_items[0][price_data][product_data][name]': f"{BRAND_NAME}: {game_title} ({reservation['minutes']} min)",
            # O Stripe conta a partir da geração do QR Code, então o código pode passar um pouco do prazo;
            # Pix pago depois do prazo é estornado sem confirmar (`payments.apply_status`).
            'payment_method_options[pix][expires_after_seconds]': min(remaining, PIX_MAX_SECONDS),
            'expires_at': session_ends,
            'client_reference_id': reference,
            'metadata[payment_id]': reference,
            'payment_intent_data[metadata][payment_id]': reference,
            # Separa os lançamentos deste ambiente dos demais que usem a mesma conta de teste.
            'payment_intent_data[metadata][origin]': settings.api_public_url,
            'branding_settings[display_name]': BRAND_NAME,
            'custom_text[submit][message]': 'Pague o Pix dentro do prazo da reserva. A confirmação é automática.',
            'success_url': back,
            'cancel_url': back,
        }, idempotency_key=f"{payment['idempotency_key']}:{session_ends}")
        if not session.get('id') or not str(session.get('url', '')).startswith('https://'):
            raise AppError(502, 'stripe_error', 'O Stripe não devolveu o endereço do checkout.')
        return {'preference_id': session['id'], 'checkout_url': session['url']}

    def get_session(self, session_id: str) -> dict:
        return self.request('GET', f'/checkout/sessions/{session_id}')

    def expire_session(self, session_id: str) -> None:
        self.request('POST', f'/checkout/sessions/{session_id}/expire')

    def get_payment(self, provider_payment_id: str) -> ProviderPayment | None:
        intent = self.request('GET', f'/payment_intents/{provider_payment_id}',
                              params={'expand[]': 'latest_charge'}, missing_ok=True)
        if intent is None:
            return None
        state = intent.get('status')
        if state == 'succeeded':
            status = 'approved'
        elif state == 'canceled':
            status = 'cancelled'
        elif state == 'requires_payment_method' and intent.get('last_payment_error'):
            status = 'rejected'
        else:
            status = 'pending'
        detail = str(state)
        currency = intent.get('currency')
        if status == 'approved' and currency != 'brl':
            status, detail = 'rejected', f'moeda divergente: {str(currency)[:8]}'
        charge = intent.get('latest_charge')
        created = charge.get('created') if isinstance(charge, dict) else None
        return ProviderPayment(
            str(intent['id']), status, detail, (intent.get('metadata') or {}).get('payment_id'),
            int(intent.get('amount_received' if state == 'succeeded' else 'amount') or 0), 'pix',
            datetime.fromtimestamp(created, timezone.utc) if created else None)

    def refund(self, provider_payment_id: str, amount_cents: int, idempotency_key: str) -> str:
        """Procura o estorno deste pedido antes de criar: o Stripe só guarda a chave de idempotência por 24 h.

        Os códigos `mp_*` são os que a fila de estornos já entende (retentar, recusar ou conciliar)."""
        try:
            listed = self.request('GET', '/refunds', params={'payment_intent': provider_payment_id, 'limit': 100})
            refund = next((r for r in listed.get('data') or []
                           if (r.get('metadata') or {}).get('refund_key') == idempotency_key), None)
            if refund is None:
                if listed.get('has_more'):
                    raise AppError(502, 'stripe_unreachable', 'Estornos demais para conferir.')
                refund = self.request('POST', '/refunds', data={
                    'payment_intent': provider_payment_id, 'amount': amount_cents,
                    'metadata[refund_key]': idempotency_key}, idempotency_key=idempotency_key)
        except AppError as error:
            if error.code == 'stripe_error':
                raise AppError(502, 'mp_refund_error', 'Estorno recusado pelo Stripe.') from None
            raise AppError(502, 'mp_unreachable', 'O Stripe ainda não confirmou o resultado do estorno.') from None
        if refund.get('status') == 'succeeded' and refund.get('amount') == amount_cents and refund.get('id'):
            return str(refund['id'])
        if refund.get('status') in ('failed', 'canceled'):
            raise AppError(502, 'mp_refund_error', 'Estorno recusado pelo Stripe.')
        raise AppError(502, 'mp_unreachable', 'O Stripe ainda não confirmou o resultado do estorno.')
