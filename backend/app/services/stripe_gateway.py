"""Stripe (modo teste) contra o banco: webhook, recuperação de pendentes e conciliação diária. Card 597.

Nada do corpo do webhook decide dinheiro: o estado é sempre relido no Stripe e aplicado por
`payments.apply_status`, a mesma máquina de estados do Mercado Pago."""
import logging
import re
import threading
import time
import uuid
from datetime import timedelta

from psycopg.types.json import Jsonb

from ..config import settings
from ..core import timeutil
from ..core.db import audit_event, one, tx
from ..core.errors import AppError
from . import maintenance, payments, preparation, stripe_accounts, stripe_payouts, stripe_provider, stripe_recovery, stripe_splits
from .stripe_provider import StripeProvider

log = logging.getLogger(__name__)
SESSION_EVENTS = ('checkout.session.completed', 'checkout.session.async_payment_succeeded',
                  'checkout.session.async_payment_failed', 'checkout.session.expired')
INTENT_EVENTS = ('payment_intent.succeeded', 'payment_intent.payment_failed')
ACCOUNT_EVENTS = ('account.updated',)
DISPUTE_EVENTS = ('charge.dispute.created', 'charge.dispute.updated', 'charge.dispute.closed')
RECONCILE_KEY = '_stripe_reconciled_at'
_OBJECT_ID = re.compile(r'^[A-Za-z0-9_]{1,200}$')
_background = threading.Lock()


def _uuid(value) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


@payments._retry_schedule_contention
def _apply(payment_id: str, info, source: str) -> str:
    with tx() as conn:
        maintenance.lock(conn, shared=True)
        payments._lock_payment_reservation(conn, payment_id)
        local = one(conn, 'select provider, status, reservation_id from payments where id=%s for update', (payment_id,))
        if not local or local['provider'] != 'stripe':
            return 'ignored'
        # A conciliação repete a cada 2 min: só grava evento quando há algo a mudar.
        if source == 'reconciliation' and info.status != 'approved' and local['status'] != 'pending':
            return 'ignored'
        result = payments.apply_status(conn, payment_id, info.status, source, {'status_detail': info.status_detail},
                                       info.provider_payment_id, info.amount_cents, info.method,
                                       approved_at=info.approved_at)
    payments.dispatch_refunds(payment_id)
    if result == 'approved':
        preparation.refresh_due(local['reservation_id'])
    return result


def apply_intent(intent_id: str, source: str) -> str:
    info = StripeProvider().get_payment(intent_id)
    reference = _uuid(info.external_reference) if info else None
    if reference is None or info.status == 'pending':
        return 'ignored'
    return _apply(reference, info, source)


def _close_session(payment_id: str) -> str:
    """Sessão vencida no Stripe: só muda cobrança ainda aberta aqui."""
    with tx() as conn:
        maintenance.lock(conn, shared=True)
        payments._lock_payment_reservation(conn, payment_id)
        local = one(conn, 'select provider, status from payments where id=%s for update', (payment_id,))
        if not local or local['provider'] != 'stripe' or local['status'] not in ('created', 'pending'):
            return 'ignored'
        return payments.apply_status(conn, payment_id, 'expired', 'reconciliation', {'reason': 'checkout vencido'})


def _sync_session(session: dict) -> str:
    intent = session.get('payment_intent')
    if intent:
        result = apply_intent(intent, 'webhook')
        if result != 'ignored':
            return result
    reference = _uuid((session.get('metadata') or {}).get('payment_id'))
    if reference and session.get('status') == 'expired':
        return _close_session(reference)
    return 'ignored'


def handle_event(event: dict, timestamp: int) -> str:
    """Evento já autenticado. Idempotente pelo id do evento; falha devolve 503 para o Stripe reenviar.

    Só evento concluído conta como repetido: o que ficou "received" (queda no meio) é processado de novo,
    o que é seguro porque a máquina de estados ignora aplicação repetida."""
    obj = (event.get('data') or {}).get('object')
    kind, event_id = str(event.get('type') or ''), str(event.get('id') or '')
    object_id = str(obj.get('id') or '') if isinstance(obj, dict) else ''
    if not event_id or len(event_id) > 200:
        raise AppError(400, 'invalid_json', 'Evento inválido.')
    with tx() as conn:
        # Só identificadores: o objeto do evento traz dados pessoais do pagador.
        row = payments.record_webhook(conn, 'stripe', event_id, {'id': event_id, 'type': kind, 'object_id': object_id},
                                      True, kind, object_id, timestamp)
        if row is None:
            row = one(conn, """select id from webhook_events where provider='stripe' and dedupe_key=%s
                                and processing_status='received'""", (event_id,))
    if row is None:
        return 'duplicate'
    status, error = 'ignored', None
    try:
        if event.get('livemode') is False and _OBJECT_ID.match(object_id):
            if kind in SESSION_EVENTS:
                status = _sync_session(StripeProvider().get_session(object_id))
            elif kind in INTENT_EVENTS:
                status = apply_intent(object_id, 'webhook')
            elif kind in ACCOUNT_EVENTS:
                status = stripe_accounts.sync_account(object_id)
            elif kind in DISPUTE_EVENTS:
                status = _flag_dispute(object_id)
    except Exception as exc:   # qualquer falha precisa liberar o evento para a reentrega
        error = exc.message if isinstance(exc, AppError) else f'falha inesperada ({type(exc).__name__})'
        log.warning('Webhook do Stripe não concluído: %s', error)
    with tx() as conn:
        conn.execute('update webhook_events set processing_status=%s, processed_at=%s, error=%s where id=%s',
                     ('failed' if error else 'ignored' if status == 'ignored' else 'processed',
                      None if error else timeutil.now(), error, row['id']))
    if error:
        raise AppError(503, 'retry_later', 'Falha temporária; o Stripe reenviará a notificação.')
    return status


def reconcile_pending(limit: int = 10) -> int:
    """Webhook perdido ou Pix vencido: consulta as sessões ainda abertas aqui e as encerra no Stripe."""
    if not stripe_provider.secret_key():
        return 0
    now = timeutil.now()
    with tx() as conn:
        rows = conn.execute("""select p.id, p.status, p.provider_preference_id, r.status reservation_status
                                 from payments p join reservations r on r.id=p.reservation_id
                                where p.provider='stripe' and p.provider_preference_id is not null
                                  and p.status in ('pending','rejected','expired','cancelled')
                                  and (p.status='pending' or p.expires_at > %s)
                                  and p.created_at < %s and (p.last_reconciled_at is null or p.last_reconciled_at < %s)
                                order by (p.status<>'pending'), p.last_reconciled_at nulls first, p.created_at, p.id
                                limit %s for update of p skip locked""",
                            (now - timedelta(days=2), now - timedelta(minutes=2), now - timedelta(minutes=2),
                             max(0, min(int(limit), 10)))).fetchall()
        for row in rows:
            conn.execute('update payments set last_reconciled_at=%s where id=%s', (now, row['id']))
    provider, done = StripeProvider(), 0
    for row in rows:
        try:
            session = provider.get_session(row['provider_preference_id'])
            result = 'ignored'
            if session.get('payment_intent'):
                result = apply_intent(session['payment_intent'], 'reconciliation')
            if result != 'approved':
                state = session.get('status')
                if state == 'open' and row['reservation_status'] != 'pending_payment':
                    provider.expire_session(row['provider_preference_id'])
                    state = 'expired'
                if state == 'expired':
                    _close_session(str(row['id']))
                    with tx() as conn:   # sessão encerrada não muda mais: sai do lote
                        conn.execute('update payments set last_reconciled_at=%s where id=%s',
                                     (now + timedelta(days=3650), row['id']))
            done += 1
        except Exception as exc:   # um pagamento com problema não derruba o lote
            log.warning('Conciliação Stripe de pagamento não concluída: %s', getattr(exc, 'code', type(exc).__name__))
    return done


def _claim_daily() -> bool:
    now = timeutil.now()
    with tx() as conn:
        return conn.execute("""insert into global_settings(key, value) values (%s, %s)
                               on conflict (key) do update set value=excluded.value
                               where (global_settings.value #>> '{}')::timestamptz <= %s returning key""",
                            (RECONCILE_KEY, Jsonb(now.isoformat()), now - timedelta(days=1))).fetchone() is not None


def _recent_intents() -> list[dict]:
    provider, found, cursor = StripeProvider(), [], None
    for _ in range(10):   # no máximo 1000 lançamentos por dia
        params = {'limit': 100, 'created[gte]': int(time.time()) - 4 * 86400, 'expand[]': 'data.latest_charge'}
        if cursor:
            params['starting_after'] = cursor
        page = provider.request('GET', '/payment_intents', params=params)
        found.extend(page.get('data') or [])
        if not page.get('has_more') or not page.get('data'):
            return found
        cursor = page['data'][-1]['id']
    raise AppError(502, 'stripe_error', 'Lançamentos demais para conciliar de uma vez.')


def _local(payment_id: str) -> dict | None:
    with tx() as conn:
        return one(conn, """select p.id, p.status, p.amount_cents, p.provider,
                                   (select coalesce(sum(amount_cents),0) from refunds rf
                                     where rf.payment_id=p.id and rf.status='completed') refunded_cents,
                                   (select coalesce(array_agg(rf.amount_cents), array[]::integer[]) from refunds rf
                                     where rf.payment_id=p.id and rf.status in ('requested','processing')) pending_refund_cents
                              from payments p where p.id=%s""", (payment_id,))


def _compare(intent: dict, payment_id: str) -> str | None:
    paid = intent.get('status') == 'succeeded'
    local = _local(payment_id)
    if not local or local['provider'] != 'stripe':
        return 'pago_sem_registro' if paid else None
    if not paid:
        return 'baixa_sem_pagamento' if local['status'] == 'approved' else None
    if local['status'] not in ('approved', 'refunded', 'charged_back'):
        try:
            apply_intent(intent['id'], 'reconciliation')   # corrige sozinho; só alerta o que sobrar
        except Exception as exc:
            log.warning('Conciliação diária do Stripe não corrigiu um pagamento: %s',
                        getattr(exc, 'code', type(exc).__name__))
        local = _local(payment_id)
        if local['status'] not in ('approved', 'refunded', 'charged_back'):
            return 'pago_sem_baixa'
    if intent.get('amount_received') != local['amount_cents']:
        return 'valor_divergente'
    charge = intent.get('latest_charge')
    if isinstance(charge, dict):
        difference = int(charge.get('amount_refunded') or 0) - local['refunded_cents']
        if difference:
            # Divergência só é explicada por valores integrais de tentativas locais ainda abertas.
            possible = {0}
            pending = local.get('pending_refund_cents') or []
            if difference > 0 and len(pending) <= 128:
                for amount in pending:
                    possible |= {value + amount for value in possible if value + amount <= difference}
                    if difference in possible:
                        return None
                    if len(possible) > 10000:
                        break
            return 'estorno_divergente'
    return None


def _alert(payment_id: str, kind: str) -> None:
    with tx() as conn:
        if kind in ('estorno_divergente', 'contestacao_incerta'):
            from . import payments
            payments._lock_payment_reservation(conn, payment_id)
            conn.execute('select id from payments where id=%s for update', (payment_id,))
            conn.execute('''insert into refund_external_uncertainties(payment_id, kind, detected_at, cleared_at)
                values (%s, %s, %s, null) on conflict (payment_id) do update set
                kind=case when refund_external_uncertainties.kind='contestacao_incerta'
                     and refund_external_uncertainties.cleared_at is null then 'contestacao_incerta' else excluded.kind end,
                revision=refund_external_uncertainties.revision+1,
                detected_at=excluded.detected_at, cleared_at=null''', (payment_id, kind, timeutil.now()))
        audit_event(conn, 'payment.stripe_divergence', 'payments', payment_id, details={'kind': kind})
        preparation.notify_staff(conn, 'staff_incident', {
            'incidente': 'Divergência na conciliação do Stripe (teste)',
            'detalhe': f'Pagamento {payment_id}: {kind.replace("_", " ")}. Compare o painel do Stripe com o financeiro.'},
            dedupe=f'stripe-divergence:{payment_id}:{kind}', link='/admin/financeiro')


def confirm_no_active_reversal(payment_id: str, provider_payment_id: str, refunded_cents: int) -> bool:
    """Consulta o provedor sem travas locais; dados ausentes nunca autorizam a liberação."""
    if not provider_payment_id or not _OBJECT_ID.fullmatch(provider_payment_id):
        return False
    intent = StripeProvider().request('GET', f'/payment_intents/{provider_payment_id}',
                                      params={'expand[]': 'latest_charge'})
    metadata, charge = intent.get('metadata') or {}, intent.get('latest_charge')
    if not (metadata.get('payment_id') == str(payment_id) and metadata.get('origin') == settings.api_public_url
            and intent.get('status') == 'succeeded' and isinstance(charge, dict)
            and type(charge.get('amount_refunded')) is int and charge['amount_refunded'] == refunded_cents):
        return False
    if charge.get('disputed') is False:
        return True
    charge_id = charge.get('id')
    if charge.get('disputed') is not True or not isinstance(charge_id, str) or not _OBJECT_ID.fullmatch(charge_id):
        return False
    disputes = StripeProvider().request('GET', '/disputes', params={'charge': charge_id, 'limit': 100})
    rows = disputes.get('data')
    return bool(disputes.get('has_more') is False and isinstance(rows, list) and rows
                and all(isinstance(item, dict) and item.get('charge') == charge_id
                        and item.get('status') == 'won' for item in rows))


def confirm_external_refund(payment_id: str, provider_payment_id: str, refund_id: str,
                            amount_cents: int, refunded_cents: int) -> bool:
    """Só registra reembolso individual confirmado pelo Stripe e sem reversão ativa."""
    if not refund_id.startswith('re_') or not _OBJECT_ID.fullmatch(refund_id):
        return False
    refund = StripeProvider().request('GET', f'/refunds/{refund_id}')
    if not (isinstance(refund, dict) and refund.get('id') == refund_id
            and refund.get('livemode') is not True and refund.get('status') == 'succeeded'
            and refund.get('payment_intent') == provider_payment_id
            and refund.get('currency') == 'brl' and type(refund.get('amount')) is int
            and refund['amount'] == amount_cents):
        return False
    return confirm_no_active_reversal(payment_id, provider_payment_id, refunded_cents)


def _flag_dispute(dispute_id: str) -> str:
    """Registra incerteza; nunca infere o resultado financeiro pelo corpo do webhook."""
    provider = StripeProvider()
    dispute = provider.request('GET', f'/disputes/{dispute_id}')
    if dispute.get('status') == 'won':
        return 'ignored'  # não apaga incertezas anteriores ou outras contestações
    charge_id = dispute.get('charge')
    if not isinstance(charge_id, str) or not _OBJECT_ID.fullmatch(charge_id):
        raise AppError(502, 'stripe_unreachable', 'Contestação sem cobrança identificável.')
    charge = provider.request('GET', f'/charges/{charge_id}')
    intent_id = charge.get('payment_intent')
    if not isinstance(intent_id, str) or not _OBJECT_ID.fullmatch(intent_id):
        raise AppError(502, 'stripe_unreachable', 'Cobrança sem pagamento identificável.')
    info = provider.get_payment(intent_id)
    payment_id = _uuid(info.external_reference) if info else None
    if not payment_id:
        return 'ignored'
    with tx() as conn:
        match = one(conn, "select 1 from payments where id=%s and provider='stripe' and provider_payment_id=%s",
                    (payment_id, intent_id))
    if not match:
        return 'ignored'
    _alert(payment_id, 'contestacao_incerta')
    return 'processed'


def reconcile_daily() -> int | None:
    """Uma vez por dia: Stripe x banco. None quando não era a vez; senão, o número de divergências."""
    if not stripe_provider.secret_key() or not _claim_daily():
        return None
    try:
        intents = _recent_intents()
    except Exception:
        with tx() as conn:   # tenta de novo em 1 hora, não no ciclo seguinte
            conn.execute('update global_settings set value=%s where key=%s',
                         (Jsonb((timeutil.now() - timedelta(hours=23)).isoformat()), RECONCILE_KEY))
        raise
    found, seen = [], set()
    for intent in intents:
        metadata = intent.get('metadata') or {}
        payment_id = _uuid(metadata.get('payment_id'))
        if payment_id is None or metadata.get('origin') != settings.api_public_url:
            continue
        seen.add(str(intent['id']))
        kind = _compare(intent, payment_id)
        if kind:
            found.append((payment_id, kind))
    with tx() as conn:
        rows = conn.execute("""select id, provider_payment_id from payments where provider='stripe'
                               and status='approved' and approved_at > %s""",
                            (timeutil.now() - timedelta(days=3),)).fetchall()
    found += [(str(r['id']), 'baixa_sem_pagamento') for r in rows if r['provider_payment_id'] not in seen]
    for payment_id, kind in dict.fromkeys(found):
        _alert(payment_id, kind)
    return len(dict.fromkeys(found))


def reconcile_in_background() -> threading.Thread | None:
    """Fora do ciclo do worker: as chamadas ao Stripe podem demorar. Uma execução por vez no processo."""
    if not stripe_provider.secret_key() or not _background.acquire(blocking=False):
        return None

    def run():
        try:
            for step in (reconcile_pending, reconcile_daily, stripe_accounts.sync_due, stripe_accounts.send_reminders,
                         stripe_splits.reconcile_sending, stripe_splits.record_due,
                         stripe_recovery.run_due,
                         stripe_payouts.run_due):
                try:
                    step()
                except Exception as exc:
                    log.warning('Conciliação Stripe falhou: %s', getattr(exc, 'code', type(exc).__name__))
        finally:
            _background.release()

    thread = threading.Thread(target=run, name='stripe-reconcile', daemon=True)
    thread.start()
    return thread
