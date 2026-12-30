"""O que a própria pessoa vê do Stripe de teste: extrato dos lotes e dados do cadastro. Card 597, pacote 7.

Tudo é filtrado pelo usuário autenticado no servidor. A lista de vendas do relatório do lote (`report.sales`)
é de todos e nunca é lida aqui. Nada é gravado."""
import logging
from datetime import datetime, timezone

from ..core import timeutil
from ..core.db import all_, one, tx
from ..core.errors import AppError
from . import stripe_accounts, stripe_payouts
from .settings_store import get_settings
from .stripe_provider import StripeProvider

log = logging.getLogger(__name__)
MAX_BATCHES = 52
MAX_CALCULATED = 8
MAX_TRANSFERS = 100
MAX_RECOVERIES = 100
DETAILS_TIMEOUT = 6   # duas leituras somam menos que os 15 s que a tela espera


def _batches(conn, user_id) -> tuple[list[dict], bool]:
    """Lotes fechados com valores da pessoa e se a lista foi cortada.

    Lote com fotografia: a entrada dela, como foi registrada. Lote sem fotografia (anterior à migração 141):
    calculado agora pela mesma regra; o enviado não muda, o retido mostra só o que continua sem sair.
    O cálculo é caro, então vale para os lotes da pessoa e no máximo os MAX_CALCULATED mais novos."""
    recorded = all_(conn, '''select b.slot, mine.person from stripe_batches b cross join lateral (
            select person from jsonb_array_elements(coalesce(b.report->'people', '[]'::jsonb)) person
             where person->>'user_id'=%s limit 1) mine
        where b.finished_at is not null and b.report is not null order by b.slot desc limit %s''',
                    (str(user_id), MAX_BATCHES + 1))
    items = []
    for row in recorded:
        person = row['person']
        entry = {key: person.get(key) or 0 for key in ('sent_cents', 'offset_cents', 'held_cents')}
        entry.update(sales_count=person.get('sales') or 0, reasons=person.get('reasons') or [])
        items.append({'slot': row['slot'], 'calculated': False, **entry})
    old = stripe_payouts.batches_without_report(conn, user_id, MAX_CALCULATED + 1)
    for row in old[:MAX_CALCULATED]:
        people, _ = stripe_payouts._summary(conn, row['id'], only=user_id)
        person = next((p for p in people if p['user_id'] == str(user_id)), None)
        if person:
            items.append({'slot': row['slot'], 'calculated': True, 'sent_cents': person['sent'],
                          'offset_cents': person['offset'], 'held_cents': person['held'],
                          'sales_count': person['sales'], 'reasons': sorted(person['reasons'])})
    items.sort(key=lambda item: item['slot'], reverse=True)
    return items[:MAX_BATCHES], len(old) > MAX_CALCULATED or len(items) > MAX_BATCHES


def statement(conn, user_id) -> dict:
    stripe_accounts._require(conn, user_id)
    batches, more_batches = _batches(conn, user_id)
    last_slot = one(conn, 'select max(slot) as at from stripe_batches where finished_at is not null')['at']
    transfers = all_(conn, '''select t.created_at, p.approved_at sold_at, b.slot,
            b.id is not null and b.finished_at is null batch_open,
            t.owner_cents + t.streamer_cents - t.offset_cents amount_cents, t.offset_cents
        from stripe_transfers t join payments p on p.id=t.payment_id
        left join stripe_batches b on b.id=t.batch_id
        where t.recipient_user_id=%s and t.status in ('created', 'offset')
        order by t.created_at desc limit %s''', (user_id, MAX_TRANSFERS + 1))
    recoveries = all_(conn, '''select r.created_at, r.status, r.owner_cents + r.streamer_cents amount_cents,
            case when r.status='debt' then greatest(0, r.owner_cents + r.streamer_cents - coalesce((
                select sum(o.cents) from stripe_debt_offsets o join stripe_transfers t on t.id=o.transfer_id
                where o.recovery_id=r.id and t.status in ('sending', 'created', 'offset')), 0))::int else 0 end open_cents
        from stripe_recoveries r where r.recipient_user_id=%s order by r.created_at desc limit %s''',
                      (user_id, MAX_RECOVERIES + 1))
    return {'batches': batches, 'last_batch_slot': last_slot, 'transfers': transfers[:MAX_TRANSFERS],
            'recoveries': recoveries[:MAX_RECOVERIES],
            'truncated': {'batches': more_batches, 'transfers': len(transfers) > MAX_TRANSFERS,
                          'recoveries': len(recoveries) > MAX_RECOVERIES}}


def _mask_email(email: str) -> str | None:
    local, at, domain = email.partition('@')
    if not (local and at and domain):
        return None
    return f'{local[:2] if len(local) > 2 else local[:1]}***@{domain}'


def _date(value) -> str | None:
    """Data da API v2 (texto ISO 8601); qualquer outro formato é tratado como indisponível."""
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).isoformat()


def _bank(listed: dict) -> dict | None:
    accounts = [a for a in listed.get('data') or [] if a.get('object') == 'bank_account']
    if not accounts:
        return None
    chosen = next((a for a in accounts if a.get('default_for_currency') and a.get('currency') == 'brl'), accounts[0])
    last4 = str(chosen.get('last4') or '')
    if not (len(last4) == 4 and last4.isdigit()):
        return None   # nada além dos quatro finais sai daqui
    return {'name': str(chosen.get('bank_name') or '')[:60] or None, 'last4': last4}


def account_details(user_id) -> dict:
    """Cadastro no Stripe, mascarado e só para o titular. Lido na hora; a Time de Fora não guarda esses dados.
    O que o Stripe não devolver fica de fora; CPF, conta completa e IDs internos nunca entram na resposta."""
    with tx() as conn:
        stripe_accounts._require(conn, user_id)
        row = one(conn, 'select account_id, status from stripe_accounts where user_id=%s', (user_id,))
        if not row or not row['account_id']:
            return {'has_account': False}
        current = get_settings(conn)
        next_payout = stripe_payouts.next_slot(conn, timeutil.now(), int(current['stripe_payout_weekday']),
                                               int(current['stripe_payout_hour']))
        # A ativação é a última passagem para "ativo" registrada na nossa trilha; sem registro, fica de fora.
        activated = row['status'] == 'active' and one(conn, '''select max(occurred_at) as at from audit_logs
            where table_name='stripe_accounts' and record_id=%s and action='payment.stripe_status_changed'
              and details->>'to'='active' ''', (str(user_id),))['at']
    result = {'has_account': True, 'status': row['status'], 'next_payout_at': next_payout.isoformat(),
              'activated_at': activated.isoformat() if activated else None,
              'name': None, 'email': None, 'created_at': None, 'bank': None, 'stripe_failed': False}
    timed_out = False
    client = StripeProvider()
    try:
        account = client.request_v2('GET', f"/core/accounts/{row['account_id']}", params={'include[0]': 'identity'},
                                    timeout=DETAILS_TIMEOUT)
        individual = (account.get('identity') or {}).get('individual') or {}
        name = ' '.join(str(individual.get(k) or '').strip() for k in ('given_name', 'surname')).strip()
        result.update(name=(name or str(account.get('display_name') or ''))[:200] or None,
                      email=_mask_email(str(account.get('contact_email') or '')),
                      created_at=_date(account.get('created')))
    except AppError as exc:
        result['stripe_failed'] = True
        timed_out = bool(exc.extra.get('timeout'))
        log.warning('Leitura do cadastro Stripe falhou: %s', exc.code)
    if timed_out:   # o Stripe está lento: responde já com o que há
        return result
    try:
        result['bank'] = _bank(client.request('GET', f"/accounts/{row['account_id']}/external_accounts",
                                              params={'object': 'bank_account', 'limit': 10}, timeout=DETAILS_TIMEOUT))
    except AppError as exc:
        # Recusa definitiva (stripe_error) é só dado indisponível; o resto é falha passageira.
        if exc.code != 'stripe_error':
            result['stripe_failed'] = True
        log.warning('Leitura do banco no Stripe falhou: %s', exc.code)
    return result
