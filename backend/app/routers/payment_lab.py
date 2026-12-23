"""Simulador de pagamentos (laboratório isolado): reproduz o fluxo de dinheiro com as credenciadoras sem tocar em vendas reais.

Cada simulação registra as "chamadas de API" (requisição e resposta no formato de cada credenciadora) e um razão:
cobrança Pix/cartão → aprovação → taxa da credenciadora → estornos/contestação → repasse ao proprietário → transferência
para a conta da empresa. Taxas são referências aproximadas (pesquisa de nov/2026) e devem ser confirmadas em contrato.
"""
import uuid
from typing import Literal

from fastapi import Depends
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx
from ..core.deps import Principal, require_role
from ..core.errors import conflict, not_found, unprocessable
from ..services.settings_store import get_settings
from .common import jsonable

from .admin import _require_money, router  # rotas registradas no router do admin (catálogo de permissões e menu)

ADMIN = require_role('admin')

# Referências aproximadas (comparativos públicos de 2026). pct em pontos-base; fixed em centavos; days = prazo de recebimento.
PROVIDERS = {
    'mercadopago': {'name': 'Mercado Pago', 'pix': {'pct': 99, 'fixed': 0, 'days': 0}, 'card': {'pct': 498, 'fixed': 0, 'days': 0},
                    'payout': 'Pix de saída pela conta Mercado Pago (Money Out)', 'split': 'Sim (marketplace)',
                    'notes': 'Já integrado ao site (Checkout Pro). Pix barato e cartão com recebimento na hora; split nativo para marketplace.'},
    'pagarme': {'name': 'Pagar.me', 'pix': {'pct': 99, 'fixed': 0, 'days': 0}, 'card': {'pct': 419, 'fixed': 0, 'days': 1},
                'payout': 'Transferência para recebedor (split)', 'split': 'Sim (recebedores)',
                'notes': 'Split por recebedor bem documentado; boa opção se o volume de cartão crescer.'},
    'asaas': {'name': 'Asaas', 'pix': {'pct': 0, 'fixed': 199, 'days': 0}, 'card': {'pct': 299, 'fixed': 49, 'days': 30},
              'payout': 'Transferência Pix via API (cota gratuita mensal)', 'split': 'Sim',
              'notes': 'Tarifa fixa no Pix (vale para tíquetes acima de ~R$ 200); cartão barato, mas recebimento em 30 dias.'},
    'efi': {'name': 'Efí (Gerencianet)', 'pix': {'pct': 119, 'fixed': 0, 'days': 0}, 'card': {'pct': 349, 'fixed': 0, 'days': 31},
            'payout': 'Pix de saída via API Pix', 'split': 'Sim (Pix)',
            'notes': 'API Pix completa e envio de Pix por API; cartão com recebimento em até 31 dias.'},
}
RECOMMENDED = 'mercadopago'


def fee(provider: str, method: str, amount: int) -> int:
    f = PROVIDERS[provider][method]
    return (amount * f['pct'] + 5000) // 10000 + f['fixed']


def _ref(prefix: str) -> str:
    return prefix + security.new_token(9).replace('-', '').replace('_', '')[:12].upper()


def _api(provider: str, action: str, sim: dict, amount: int | None = None, extra: dict | None = None) -> dict:
    """Requisição/resposta no formato aproximado da API de cada credenciadora (apenas ilustrativo)."""
    value = (amount if amount is not None else sim['amount_cents']) / 100
    pix = sim['method'] == 'pix'
    pid = sim.get('provider_id') or _ref('PAY')
    if provider == 'mercadopago':
        calls = {
            'create': ('POST', '/v1/payments', {'transaction_amount': value, 'payment_method_id': 'pix' if pix else 'visa',
                                                'description': 'Sessão timedefora', 'external_reference': sim['id']},
                       {'id': pid, 'status': 'pending', **({'point_of_interaction': {'transaction_data': {'qr_code': '00020126...BR.GOV.BCB.PIX'}}} if pix else {})}),
            'approve': ('WEBHOOK', 'payment.updated', {'data': {'id': pid}}, {'id': pid, 'status': 'approved', 'status_detail': 'accredited'}),
            'reject': ('WEBHOOK', 'payment.updated', {'data': {'id': pid}}, {'id': pid, 'status': 'rejected', 'status_detail': 'cc_rejected_insufficient_amount'}),
            'refund': ('POST', f'/v1/payments/{pid}/refunds', {'amount': value}, {'id': _ref('RF'), 'status': 'approved', 'amount': value}),
            'chargeback': ('WEBHOOK', 'chargebacks', {'data': {'id': _ref('CB')}}, {'payment_id': pid, 'status': 'charged_back'}),
            'payout': ('POST', '/v1/transaction-intents/process', {'amount': value, 'pix_key': '***'}, {'id': _ref('E'), 'status': 'approved'}),
            'transfer': ('POST', '/v1/withdrawals', {'amount': value, 'bank_account': 'conta da empresa'}, {'id': _ref('WD'), 'status': 'in_process'}),
        }
    elif provider == 'pagarme':
        calls = {
            'create': ('POST', '/core/v5/orders', {'items': [{'amount': int(value * 100), 'description': 'Sessão'}],
                                                   'payments': [{'payment_method': 'pix' if pix else 'credit_card'}]},
                       {'id': pid, 'status': 'pending', 'charges': [{'id': _ref('ch_'), 'status': 'pending'}]}),
            'approve': ('WEBHOOK', 'order.paid', {'id': pid}, {'id': pid, 'status': 'paid'}),
            'reject': ('WEBHOOK', 'order.payment_failed', {'id': pid}, {'id': pid, 'status': 'failed'}),
            'refund': ('DELETE', f'/core/v5/charges/{pid}', {'amount': int(value * 100)}, {'id': pid, 'status': 'refunded'}),
            'chargeback': ('WEBHOOK', 'charge.chargedback', {'id': pid}, {'id': pid, 'status': 'chargedback'}),
            'payout': ('POST', '/core/v5/recipients/{id}/transfers', {'amount': int(value * 100)}, {'id': _ref('tran_'), 'status': 'transferred'}),
            'transfer': ('POST', '/core/v5/recipients/{empresa}/withdrawals', {'amount': int(value * 100)}, {'id': _ref('wdr_'), 'status': 'pending'}),
        }
    elif provider == 'asaas':
        calls = {
            'create': ('POST', '/v3/payments', {'customer': 'cus_000', 'billingType': 'PIX' if pix else 'CREDIT_CARD', 'value': value},
                       {'id': pid, 'status': 'PENDING'}),
            'approve': ('WEBHOOK', 'PAYMENT_RECEIVED' if pix else 'PAYMENT_CONFIRMED', {'payment': {'id': pid}}, {'id': pid, 'status': 'RECEIVED' if pix else 'CONFIRMED'}),
            'reject': ('WEBHOOK', 'PAYMENT_REPROVED_BY_RISK_ANALYSIS', {'payment': {'id': pid}}, {'id': pid, 'status': 'REFUSED'}),
            'refund': ('POST', f'/v3/payments/{pid}/refund', {'value': value}, {'id': pid, 'status': 'REFUNDED'}),
            'chargeback': ('WEBHOOK', 'PAYMENT_CHARGEBACK_REQUESTED', {'payment': {'id': pid}}, {'id': pid, 'status': 'CHARGEBACK_REQUESTED'}),
            'payout': ('POST', '/v3/transfers', {'value': value, 'pixAddressKey': '***', 'operationType': 'PIX'}, {'id': _ref('TR'), 'status': 'DONE'}),
            'transfer': ('POST', '/v3/transfers', {'value': value, 'bankAccount': 'conta da empresa'}, {'id': _ref('TR'), 'status': 'PENDING'}),
        }
    else:
        calls = {
            'create': ('PUT', f'/v2/cob/{sim["id"][:26]}', {'valor': {'original': f'{value:.2f}'}, 'chave': 'chave-pix-empresa'},
                       {'txid': pid, 'status': 'ATIVA', 'pixCopiaECola': '00020126...BR.GOV.BCB.PIX'}),
            'approve': ('WEBHOOK', 'pix', {'pix': [{'txid': pid, 'valor': f'{value:.2f}'}]}, {'txid': pid, 'status': 'CONCLUIDA'}),
            'reject': ('WEBHOOK', 'cobranca', {'txid': pid}, {'txid': pid, 'status': 'REMOVIDA_PELO_PSP'}),
            'refund': ('PUT', f'/v2/pix/{pid}/devolucao/{_ref("D")}', {'valor': f'{value:.2f}'}, {'status': 'EM_PROCESSAMENTO'}),
            'chargeback': ('WEBHOOK', 'cobranca', {'txid': pid}, {'status': 'CONTESTADA'}),
            'payout': ('PUT', f'/v2/gn/pix/{_ref("ID")}', {'valor': f'{value:.2f}', 'favorecido': {'chave': '***'}}, {'e2eId': _ref('E'), 'status': 'REALIZADO'}),
            'transfer': ('PUT', f'/v2/gn/pix/{_ref("ID")}', {'valor': f'{value:.2f}', 'favorecido': {'contaBanco': 'empresa'}}, {'e2eId': _ref('E'), 'status': 'REALIZADO'}),
        }
    method, path, req, res = calls[action]
    return {'method': method, 'path': path, 'request': {**req, **(extra or {})}, 'response': res}


def ledger(sim: dict) -> dict:
    ev = sim['events']
    approved = any(e['type'] == 'approved' for e in ev)
    gross = sim['amount_cents'] if approved else 0
    gateway = sum(e.get('fee_cents', 0) for e in ev)
    refunds = sum(e['amount_cents'] for e in ev if e['type'] == 'refund')
    chargeback = sum(e['amount_cents'] for e in ev if e['type'] == 'chargeback')
    kept = max(0, gross - refunds - chargeback)
    owner_due = (kept * sim['owner_share_bps'] + 5000) // 10000
    owner_paid = sum(e['amount_cents'] for e in ev if e['type'] == 'owner_payout')
    received = gross - gateway - refunds - chargeback
    platform = received - max(owner_due, owner_paid)
    transferred = sum(e['amount_cents'] for e in ev if e['type'] == 'company_transfer')
    return {'gross_cents': gross, 'gateway_fee_cents': gateway, 'refunds_cents': refunds, 'chargeback_cents': chargeback,
            'net_received_cents': received, 'owner_due_cents': owner_due, 'owner_paid_cents': owner_paid,
            'owner_pending_cents': owner_due - owner_paid, 'platform_cents': platform, 'company_transferred_cents': transferred,
            'company_pending_cents': max(0, platform - transferred), 'approved': approved}


def _view(sim: dict) -> dict:
    out = jsonable(sim)
    out['ledger'] = ledger(sim)
    out['provider_name'] = PROVIDERS[sim['provider']]['name']
    return out


@router.get('/payment-lab/providers')
def providers(p: Principal = Depends(ADMIN)):
    _require_money(p)
    return {'providers': PROVIDERS, 'recommended': RECOMMENDED,
            'disclaimer': 'Taxas de referência de comparativos públicos (nov/2026). Confirme no contrato da credenciadora.'}


@router.get('/payment-lab/simulations')
def simulations(p: Principal = Depends(ADMIN)):
    _require_money(p)
    with tx() as conn:
        return [_view(s) for s in all_(conn, 'select * from payment_simulations order by created_at desc limit 30')]


class SimulationIn(BaseModel):
    provider: Literal['mercadopago', 'pagarme', 'asaas', 'efi']
    method: Literal['pix', 'card']
    amount_cents: int = Field(ge=100, le=1_000_000)
    owner_share_bps: int | None = Field(default=None, ge=0, le=10000)


@router.post('/payment-lab/simulations', status_code=201)
def create_simulation(body: SimulationIn, p: Principal = Depends(ADMIN)):
    _require_money(p)
    with tx(p.user_id) as conn:
        share = body.owner_share_bps if body.owner_share_bps is not None else int(get_settings(conn).get('owner_share_bps') or 0)
        sim = {'id': str(uuid.uuid4()), 'provider': body.provider, 'method': body.method, 'amount_cents': body.amount_cents,
               'owner_share_bps': share, 'events': []}
        call = _api(body.provider, 'create', sim)
        sim['provider_id'] = call['response'].get('id') or call['response'].get('txid')
        event = {'type': 'created', 'at': timeutil.now().isoformat(), 'amount_cents': body.amount_cents,
                 'label': 'Cobrança Pix criada (QR Code)' if body.method == 'pix' else 'Cobrança no cartão criada', 'api': call,
                 'provider_id': sim['provider_id']}
        row = insert(conn, 'payment_simulations', {'id': sim['id'], 'provider': body.provider, 'method': body.method,
                                                   'amount_cents': body.amount_cents, 'owner_share_bps': share,
                                                   'status': 'pending', 'events': Jsonb([event]), 'created_by': p.user_id})
        audit_event(conn, 'payment_lab.created', 'payment_simulations', row['id'], details={'provider': body.provider, 'method': body.method})
        return _view(row)


class ActionIn(BaseModel):
    action: Literal['approve', 'reject', 'refund', 'chargeback', 'payout', 'transfer']
    amount_cents: int | None = Field(default=None, ge=1)


@router.post('/payment-lab/simulations/{sid}/actions')
def act(sid: uuid.UUID, body: ActionIn, p: Principal = Depends(ADMIN)):
    _require_money(p)
    with tx(p.user_id) as conn:
        sim = one(conn, 'select * from payment_simulations where id=%s for update', (sid,))
        if not sim:
            raise not_found()
        sim = dict(sim)
        sim['id'] = str(sim['id'])
        sim['provider_id'] = next((e.get('provider_id') for e in sim['events'] if e.get('provider_id')), None)
        led = ledger(sim)
        now = timeutil.now().isoformat()
        a = body.action
        if a in ('approve', 'reject'):
            if sim['status'] != 'pending':
                raise conflict('not_pending', 'A cobrança já foi finalizada.')
            if a == 'approve':
                f = fee(sim['provider'], sim['method'], sim['amount_cents'])
                days = PROVIDERS[sim['provider']][sim['method']]['days']
                event = {'type': 'approved', 'at': now, 'amount_cents': sim['amount_cents'], 'fee_cents': f,
                         'label': f'Pagamento aprovado · taxa da credenciadora {timeutil.money(f)} · recebimento em D+{days}',
                         'api': _api(sim['provider'], 'approve', sim)}
                status = 'approved'
            else:
                event = {'type': 'rejected', 'at': now, 'amount_cents': 0, 'label': 'Pagamento recusado (nada é cobrado)',
                         'api': _api(sim['provider'], 'reject', sim)}
                status = 'rejected'
        else:
            if not led['approved'] or sim['status'] in ('rejected', 'charged_back'):
                raise conflict('not_approved', 'Aprove o pagamento antes (ou a cobrança já foi contestada).')
            status = sim['status']
            if a == 'refund':
                remaining = led['gross_cents'] - led['refunds_cents'] - led['chargeback_cents']
                amount = body.amount_cents or remaining
                if not 0 < amount <= remaining:
                    raise unprocessable('invalid_amount', f'Estorno máximo: {timeutil.money(remaining)}.')
                event = {'type': 'refund', 'at': now, 'amount_cents': amount,
                         'label': ('Estorno total' if amount == remaining else 'Estorno parcial') + f' de {timeutil.money(amount)}'
                         + (' · repasse já pago: diferença compensada em repasses futuros' if led['owner_paid_cents'] else ''),
                         'api': _api(sim['provider'], 'refund', sim, amount)}
                status = 'refunded' if amount == remaining else 'partially_refunded'
            elif a == 'chargeback':
                remaining = led['gross_cents'] - led['refunds_cents'] - led['chargeback_cents']
                if remaining <= 0:
                    raise conflict('nothing_left', 'Não há valor a contestar.')
                event = {'type': 'chargeback', 'at': now, 'amount_cents': remaining,
                         'label': f'Contestação (chargeback) de {timeutil.money(remaining)} · repasse suspenso',
                         'api': _api(sim['provider'], 'chargeback', sim)}
                status = 'charged_back'
            elif a == 'payout':
                if led['owner_pending_cents'] <= 0:
                    raise conflict('nothing_to_pay', 'Não há valor pendente para o proprietário.')
                amount = led['owner_pending_cents']
                event = {'type': 'owner_payout', 'at': now, 'amount_cents': amount,
                         'label': f'Repasse de {timeutil.money(amount)} ao proprietário por Pix',
                         'api': _api(sim['provider'], 'payout', sim, amount)}
            else:
                if led['company_pending_cents'] <= 0:
                    raise conflict('nothing_to_transfer', 'Não há saldo da plataforma para transferir.')
                amount = led['company_pending_cents']
                event = {'type': 'company_transfer', 'at': now, 'amount_cents': amount,
                         'label': f'Transferência de {timeutil.money(amount)} para a conta da empresa',
                         'api': _api(sim['provider'], 'transfer', sim, amount)}
        events = [*sim['events'], event]
        row = one(conn, 'update payment_simulations set events=%s, status=%s where id=%s returning *', (Jsonb(events), status, sid))
        audit_event(conn, f'payment_lab.{a}', 'payment_simulations', sid, details={'amount_cents': event.get('amount_cents')})
        return _view(row)


@router.delete('/payment-lab/simulations')
def clear(p: Principal = Depends(ADMIN)):
    _require_money(p)
    with tx(p.user_id) as conn:
        conn.execute('delete from payment_simulations')
    return {'ok': True}
