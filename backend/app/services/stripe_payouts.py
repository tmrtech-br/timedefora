"""Repasse semanal automático no Stripe (SOMENTE modo teste). Card 597, pacote 4.

No horário agendado (padrão: segunda às 10h, America/Sao_Paulo) envia o que já pode sair, venda por venda, pela mesma
`stripe_splits.transfer` do botão manual, que relê a conta e a cobrança e nunca paga duas vezes. Quem não está apto
fica retido e entra no lote seguinte. Falha é repetida dentro de 24 h; o que sobrar avisa os superadministradores."""
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from ..core.errors import AppError
from . import notifications, stripe_accounts, stripe_provider, stripe_splits
from .settings_store import get_settings

log = logging.getLogger(__name__)
TZ = ZoneInfo('America/Sao_Paulo')
WINDOW = timedelta(hours=24)        # perdeu a hora (servidor fora do ar): ainda roda neste prazo
RETRY_AFTER = timedelta(minutes=10)
MAX_ATTEMPTS = 3
PER_CYCLE = 20
# Recusas que são regra, não falha: não adianta repetir neste lote.
_RULES = {'split_held', 'sale_too_recent', 'nothing_to_transfer', 'payment_not_approved', 'not_found',
          'stripe_charge_mismatch'}


def slot(now: datetime, weekday: int, hour: int) -> datetime:
    """O horário agendado mais recente que já passou (weekday: 0 = segunda)."""
    local = now.astimezone(TZ)
    found = local.replace(hour=hour, minute=0, second=0, microsecond=0) - timedelta(days=(local.weekday() - weekday) % 7)
    return found if found <= local else found - timedelta(days=7)


def _candidates(conn, batch_id, due: datetime, now: datetime) -> list:
    return all_(conn, '''select p.id from payments p join stripe_splits s on s.payment_id=p.id
        left join stripe_batch_items i on i.payment_id=p.id and i.batch_id=%s
        where p.provider='stripe' and not p.is_duplicate and p.status='approved' and p.approved_at <= %s
          and s.owner_cents + s.streamer_cents > coalesce((select sum(t.owner_cents + t.streamer_cents)
                from stripe_transfers t where t.payment_id=p.id and t.status='created'), 0)
          and (i.payment_id is null or (i.status='retry' and i.updated_at <= %s))
        order by p.approved_at limit %s''', (batch_id, due - stripe_splits.MIN_AGE, now - RETRY_AFTER, PER_CYCLE))


def _send(batch_id, payment_id, reason: str) -> None:
    try:
        results = stripe_splits.transfer(payment_id, None, reason, batch_id=batch_id)
        states = {r['status'] for r in results}
        status = 'retry' if states & {'failed', 'unknown', 'in_progress'} else 'held' if 'held' in states else 'sent'
        note = next((r['reason'] for r in results if r.get('reason')), None)
    except AppError as exc:
        status, note = ('held' if exc.code in _RULES else 'retry'), exc.message
    except Exception as exc:
        log.warning('Repasse Stripe falhou: %s', type(exc).__name__)
        status, note = 'retry', 'Falha inesperada.'
    with tx() as conn:
        conn.execute('''insert into stripe_batch_items as i(batch_id, payment_id, status, attempts, reason, updated_at)
            values (%s,%s,%s,1,%s,%s) on conflict (batch_id, payment_id) do update set attempts=i.attempts+1,
                status=case when excluded.status='retry' and i.attempts+1 >= %s then 'failed' else excluded.status end,
                reason=excluded.reason, updated_at=excluded.updated_at''',
                     (batch_id, payment_id, status, note, timeutil.now(), MAX_ATTEMPTS))


def _finish(batch: dict) -> None:
    """Um resumo por pessoa e, se algo ficou sem sair, alerta aos superadministradores."""
    with tx() as conn:
        if not one(conn, 'update stripe_batches set finished_at=%s where id=%s and finished_at is null returning id',
                   (timeutil.now(), batch['id'])):
            return
        conn.execute("update stripe_batch_items set status='failed' where batch_id=%s and status='retry'",
                     (batch['id'],))
        day = batch['slot'].astimezone(TZ).strftime('%d/%m/%Y')
        for row in all_(conn, '''select recipient_user_id user_id,
                    coalesce(sum(owner_cents + streamer_cents) filter (where status='created'), 0) sent,
                    count(*) filter (where status='created') sales,
                    coalesce(sum(owner_cents + streamer_cents) filter (where status='held'), 0) held
                from stripe_transfers where batch_id=%s and recipient_user_id is not null
                group by recipient_user_id''', (batch['id'],)):
            # Só quem está na lista de teste vê o repasse; sem valor, sem resumo.
            if not (row['sent'] or row['held']) or not stripe_accounts.enabled_for(conn, str(row['user_id'])):
                continue
            notifications.notify(conn, str(row['user_id']), 'stripe_payout_summary', {
                'data': day, 'enviado': _money(row['sent']), 'vendas': str(row['sales']), 'retido': _money(row['held'])},
                dedupe=f"stripe-batch:{batch['id']}:{row['user_id']}", link='/recebimentos')
        totals = {r['status']: r['n'] for r in all_(conn, '''select status, count(*) n from stripe_batch_items
                                                            where batch_id=%s group by status''', (batch['id'],))}
        audit_event(conn, 'payment.stripe_batch_finished', 'stripe_batches', batch['id'], details=totals)
        if totals.get('failed'):
            stripe_splits.alert_superadmins(conn, f"Repasse de {day}: {totals['failed']} venda(s) não saíram. Confira em Repasses.",
                                            'lote', f"batch:{batch['id']}")


def _money(cents: int) -> str:
    return f'R$ {cents // 100},{cents % 100:02d}'


def run_due() -> int:
    """Worker: roda o lote do horário agendado. Devolve quantas vendas tentou neste ciclo."""
    if not stripe_provider.configured():
        return 0
    now = timeutil.now()
    with tx() as conn:
        current = get_settings(conn)
        if current.get('payment_gateway') != 'stripe' or current.get('payments_live') is True:
            return 0
        due = slot(now, int(current['stripe_payout_weekday']), int(current['stripe_payout_hour']))
        stale = all_(conn, 'select id, slot from stripe_batches where finished_at is null and slot <= %s',
                     (now - WINDOW,))
    for batch in stale:   # o prazo acabou: fecha e avisa
        _finish(batch)
    if now - due > WINDOW:
        return 0
    with tx() as conn:
        conn.execute('insert into stripe_batches(slot) values (%s) on conflict (slot) do nothing', (due,))
        batch = one(conn, 'select id, slot, finished_at from stripe_batches where slot=%s', (due,))
    if batch['finished_at']:
        return 0
    stripe_splits.record_due()
    with tx() as conn:
        rows = _candidates(conn, batch['id'], due, now)
    reason = f"Repasse semanal automático de {due.strftime('%d/%m/%Y %H:%M')}"
    for row in rows:
        _send(batch['id'], row['id'], reason)
    with tx() as conn:
        waiting = _candidates(conn, batch['id'], due, now + timedelta(days=1))   # inclui o que ainda vai repetir
    if not waiting:
        _finish(batch)
    return len(rows)


def admin_listing(conn) -> list[dict]:
    return all_(conn, '''select b.slot, b.finished_at,
            count(i.*) filter (where i.status='sent') sent, count(i.*) filter (where i.status='held') held,
            count(i.*) filter (where i.status in ('retry','failed')) failed
        from stripe_batches b left join stripe_batch_items i on i.batch_id=b.id
        group by b.id order by b.slot desc limit 10''')
