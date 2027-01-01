"""Repasse semanal automático no Stripe (SOMENTE modo teste). Card 597, pacote 4.

No horário agendado (padrão: segunda às 10h, America/Sao_Paulo) envia o que já pode sair, venda por venda, pela mesma
`stripe_splits.transfer` do botão manual, que relê a conta e a cobrança e nunca paga duas vezes. Quem não está apto
fica retido e entra no lote seguinte. Falha é repetida; o que sobrar avisa os superadministradores. Horário perdido
(API fora) roda uma vez ao voltar, com aviso."""
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from ..core.errors import AppError
from . import notifications, payout_deadline, stripe_accounts, stripe_provider, stripe_splits
from .settings_store import get_settings

log = logging.getLogger(__name__)
TZ = ZoneInfo('America/Sao_Paulo')
WINDOW = timedelta(hours=24)        # prazo para um lote terminar; rodar depois disso da hora marcada gera aviso
RETRY_AFTER = timedelta(minutes=10)
MAX_ATTEMPTS = 3
PER_CYCLE = 20
FAILED_REASON = 'Não foi possível enviar neste repasse; entra no próximo.'
CHANGED_KEY = 'stripe_payout_since'   # última mudança de provedor, dia ou hora
# Recusas que são regra, não falha: não adianta repetir neste lote.
_RULES = {'split_held', 'sale_too_recent', 'nothing_to_transfer', 'payment_not_approved', 'not_found',
          'stripe_charge_mismatch'}


def slot(now: datetime, weekday: int, hour: int) -> datetime:
    """O horário agendado mais recente que já passou (weekday: 0 = segunda)."""
    local = now.astimezone(TZ)
    found = local.replace(hour=hour, minute=0, second=0, microsecond=0) - timedelta(days=(local.weekday() - weekday) % 7)
    return found if found <= local else found - timedelta(days=7)


def _candidates(conn, batch_id, due: datetime, now: datetime, limit: int | None = PER_CYCLE) -> list:
    return all_(conn, f'''select p.id from payments p join stripe_splits s on s.payment_id=p.id
        join reservations r on r.id=p.reservation_id
        left join stripe_batch_items i on i.payment_id=p.id and i.batch_id=%s
        where p.provider='stripe' and not p.is_duplicate and p.status='approved' and coalesce(p.approved_at,
          (select max(op.created_at) from owner_payouts op join owner_settlements os on os.id=op.settlement_id
           where os.reservation_id=p.reservation_id and op.status not in ('paid','cancelled') and s.owner_cents>0))
          + {payout_deadline.DAYS_SQL} * interval '1 day' <= %s
          and least(s.owner_cents + s.streamer_cents, s.total_cents - s.refunded_cents) > coalesce((select sum(t.owner_cents + t.streamer_cents)
                from stripe_transfers t where t.payment_id=p.id and t.status in ('created', 'offset')), 0)
          and (i.payment_id is null or (i.status='retry' and i.updated_at <= %s))
        order by p.approved_at limit %s''', (batch_id, due, now - RETRY_AFTER, limit))


def _send(batch_id, payment_id, reason: str) -> None:
    try:
        results = stripe_splits.transfer(payment_id, None, reason, batch_id=batch_id)
        states = {r['status'] for r in results}
        status = 'retry' if states & {'failed', 'unknown', 'in_progress'} else 'held' if 'held' in states else 'sent'
        note = next((r['reason'] for r in results if r.get('reason')), None)
    except AppError as exc:
        status, note = ('held' if exc.code in _RULES else 'retry'), exc.message
        if exc.code == 'stripe_charge_mismatch':
            with tx() as conn:
                stripe_splits.alert_superadmins(conn, 'Uma cobrança no Stripe não confere com a venda; o repasse ficou retido.',
                                                'repasse semanal', f'charge:{payment_id}:{batch_id}')
    except Exception as exc:
        log.warning('Repasse Stripe falhou: %s', type(exc).__name__)
        status, note = 'retry', 'Falha inesperada.'
    with tx() as conn:
        conn.execute('''insert into stripe_batch_items as i(batch_id, payment_id, status, attempts, reason, updated_at)
            values (%s,%s,%s,1,%s,%s) on conflict (batch_id, payment_id) do update set attempts=i.attempts+1,
                status=case when excluded.status='retry' and i.attempts+1 >= %s then 'failed' else excluded.status end,
                reason=excluded.reason, updated_at=excluded.updated_at
            where i.status<>'sent' ''',
                     (batch_id, payment_id, status, note, timeutil.now(), MAX_ATTEMPTS))


_unanswered: dict = {}   # lote -> quando o Stripe não respondeu pela última vez


def _confirm(batch: dict) -> bool:
    """Antes de dar algo como falho, pergunta ao Stripe. Devolve False se não deu para perguntar."""
    last = _unanswered.get(batch['id'])
    if last and timeutil.now() - last < RETRY_AFTER:
        return False   # Stripe fora: não insiste a cada ciclo
    with tx() as conn:
        doubtful = all_(conn, '''select distinct i.payment_id from stripe_batch_items i
            join stripe_transfers t on t.payment_id=i.payment_id and t.status='sending'
            where i.batch_id=%s and i.status in ('retry', 'failed')''', (batch['id'],))
    answered = True
    for row in doubtful:
        try:
            stripe_splits._reconcile(row['payment_id'], None, 'conferência antes de fechar o lote')
        except Exception as exc:
            answered = False
            log.warning('Conferência do lote falhou: %s', getattr(exc, 'code', type(exc).__name__))
    if answered:
        _unanswered.pop(batch['id'], None)
    else:
        _unanswered[batch['id']] = timeutil.now()
    return answered


# Vendas em que a pessoa pode ter parte: pela divisão, por uma linha de envio ou como proprietária na cadeia de
# remarcações. Serve para não calcular o lote inteiro quando só uma pessoa vai ler.
_MINE = """with recursive mine as (
        select reservation_id id from owner_settlements where owner_user_id=%(user)s
        union select r.rescheduled_from from reservations r join mine m on m.id=r.id where r.rescheduled_from is not null)
    """
_MY_ITEM = """(s.streamer_user_id=%(user)s or p.reservation_id in (select id from mine where id is not null)
        or exists (select 1 from stripe_transfers t where t.payment_id=i.payment_id and t.recipient_user_id=%(user)s))"""


def batches_without_report(conn, user_id, limit: int) -> list[dict]:
    """Lotes fechados sem fotografia em que a pessoa tem envio ou item que não saiu, do mais novo ao mais antigo."""
    return all_(conn, _MINE + f"""select b.id, b.slot from stripe_batches b
        where b.finished_at is not null and b.report is null and (
            exists (select 1 from stripe_transfers t where t.batch_id=b.id and t.recipient_user_id=%(user)s
                     and t.status in ('created', 'offset'))
            or exists (select 1 from stripe_batch_items i join stripe_splits s on s.payment_id=i.payment_id
                        join payments p on p.id=i.payment_id
                        where i.batch_id=b.id and i.status in ('held', 'failed') and {_MY_ITEM}))
        order by b.slot desc limit %(limit)s""", {'user': user_id, 'limit': limit})


def _summary(conn, batch_id, only=None) -> tuple[list[dict], int]:
    """Por pessoa, só o que é DELA: o que saiu neste lote e o que não saiu (retido ou com falha), com o motivo.
    Devolve também o retido de quem não tem conta no site (sem pessoa a quem mostrar, mas conta no total).
    Com `only`, lê apenas as vendas em que essa pessoa pode ter parte."""
    people: dict = {}
    unlinked = 0

    def entry(user_id):
        return people.setdefault(str(user_id), {'user_id': str(user_id), 'sent': 0, 'sales': 0, 'held': 0,
                                                'offset': 0, 'reasons': set()})

    for row in all_(conn, '''select recipient_user_id, sum(owner_cents + streamer_cents - offset_cents)::bigint cents,
            count(*)::bigint sales, sum(offset_cents)::bigint offs from stripe_transfers
            where batch_id=%s and status in ('created', 'offset') and recipient_user_id is not null
            group by recipient_user_id''', (batch_id,)):
        person = entry(row['recipient_user_id'])
        person.update(sent=int(row['cents']), sales=int(row['sales']), offset=int(row['offs'] or 0))
        if row['offs']:
            person['reasons'].add(f"Descontado para compensar valor recebido a mais: {_money(int(row['offs']))}.")
    items = all_(conn, (_MINE if only else '') + f'''select i.payment_id, i.status, p.reservation_id,
            s.streamer_user_id, s.streamer_cents, s.hold_reason,
            coalesce((select sum(t.owner_cents + t.streamer_cents) from stripe_transfers t
                       where t.payment_id=i.payment_id and t.status in ('created', 'offset')), 0)::int sent,
            s.total_cents - s.refunded_cents kept from stripe_batch_items i
            join stripe_splits s on s.payment_id=i.payment_id join payments p on p.id=i.payment_id
            where i.batch_id=%(batch)s and i.status in ('held', 'failed') {'and ' + _MY_ITEM if only else ''}''',
                 {'batch': batch_id, 'user': only})
    for item in items:
        parts = [(o['user_id'], 'owner', int(o['cents']))
                 for o in stripe_splits.owner_parts(conn, item['reservation_id'], include_paid=False)]
        paid = one(conn, "select 1 from streamer_commissions where reservation_id=%s and status='paid'",
                   (item['reservation_id'],))
        if item['streamer_cents'] and not paid:
            parts.append((item['streamer_user_id'], 'streamer', item['streamer_cents']))
        left = max(0, item['kept'] - item['sent'])   # o retido da venda nunca passa do que sobrou dela
        for user_id, role, cents in parts:
            if cents <= 0 or one(conn, f"""select 1 from stripe_transfers where payment_id=%s and status in ('created', 'offset')
                                           and {role}_cents>0""", (item['payment_id'],)):
                continue
            held = min(cents, left)
            left -= held
            if not user_id:
                unlinked += held
                continue
            own = one(conn, '''select hold_reason from stripe_transfers where payment_id=%s and status='held'
                                 and recipient_user_id=%s''', (item['payment_id'], user_id))
            if not (own and own['hold_reason']) and item['status'] == 'failed':
                text = FAILED_REASON
            else:
                reason = (own and own['hold_reason']) or item['hold_reason']
                text = stripe_splits.HOLDS.get(reason, 'Aguardando liberação.')
            person = entry(user_id)
            person['held'] += held
            person['reasons'].add(text)
    return list(people.values()), unlinked


def _report(conn, batch: dict, people: list[dict], unlinked: int) -> dict:
    """Fotografia do lote no fechamento. Guarda o id da pessoa, não o nome: conta excluída aparece anonimizada."""
    # Vendas do lote e as enviadas pelo botão enquanto ele estava aberto: o valor e a lista precisam bater.
    sales = all_(conn, '''select r.code reservation_code, coalesce(i.status, 'sent') status, i.reason from (
                select payment_id from stripe_batch_items where batch_id=%s
                union select payment_id from stripe_transfers where batch_id=%s and status in ('created', 'offset')) x
            left join stripe_batch_items i on i.batch_id=%s and i.payment_id=x.payment_id
            join payments p on p.id=x.payment_id join reservations r on r.id=p.reservation_id
            order by r.code''', (batch['id'],) * 3)
    rows = [{'user_id': row['user_id'], 'sent_cents': row['sent'], 'sales': row['sales'],
             'offset_cents': row['offset'], 'held_cents': row['held'], 'reasons': sorted(row['reasons'])}
            for row in people]
    totals = {f'sales_{status}': sum(s['status'] == status for s in sales) for status in ('sent', 'held', 'failed')}
    totals.update({key: sum(row[key] for row in rows) for key in ('sent_cents', 'offset_cents', 'held_cents')})
    totals['held_cents'] += unlinked
    return {'slot': batch['slot'].isoformat(), 'finished_at': timeutil.now().isoformat(), 'sales': sales,
            'people': rows, 'unlinked_held_cents': unlinked, 'totals': totals}


def _publish_report(conn, batch: dict, people: list[dict], unlinked: int) -> None:
    """Grava a fotografia uma única vez e avisa os superadministradores, só com data e totais."""
    report = _report(conn, batch, people, unlinked)
    if not report['sales'] and not report['people']:
        return   # lote sem nenhuma venda
    conn.execute('update stripe_batches set report=%s where id=%s and report is null', (Jsonb(report), batch['id']))
    totals = report['totals']
    for user in stripe_splits.superadmins(conn):
        notifications.notify(conn, str(user['id']), 'stripe_batch_report', {
            'data': batch['slot'].astimezone(TZ).strftime('%d/%m/%Y'), 'vendas': str(len(report['sales'])),
            'enviado': _money(totals['sent_cents']), 'retido': _money(totals['held_cents']),
            'falhas': str(totals['sales_failed'])},
            dedupe=f"stripe-report:{batch['id']}:{user['id']}", link='/admin/repasses')


def _finish(batch: dict) -> None:
    """Um resumo por pessoa e, se algo ficou sem sair, alerta aos superadministradores."""
    if not _confirm(batch) and timeutil.now() - batch['created_at'] <= WINDOW:
        return   # tenta de novo no próximo ciclo
    with tx() as conn:
        if not one(conn, 'update stripe_batches set finished_at=%s where id=%s and finished_at is null returning id',
                   (timeutil.now(), batch['id'])):
            return
        stripe_splits.settle_items(conn, batch_id=batch['id'])
        conn.execute("update stripe_batch_items set status='failed' where batch_id=%s and status='retry'",
                     (batch['id'],))
        day = batch['slot'].astimezone(TZ).strftime('%d/%m/%Y')
        # Envio pelo botão (ou adotado) enquanto o lote estava aberto entra no resumo deste lote.
        conn.execute('''update stripe_transfers set batch_id=%s
                         where batch_id is null and status in ('created', 'offset') and updated_at >= %s''',
                     (batch['id'], batch['created_at']))
        people, unlinked = _summary(conn, batch['id'])
        _publish_report(conn, batch, people, unlinked)
        for row in people:
            # Só quem está na lista de teste vê o repasse; sem valor, sem resumo.
            if not (row['sent'] or row['held'] or row['sales']) or not stripe_accounts.enabled_for(conn, str(row['user_id'])):
                continue
            notifications.notify(conn, str(row['user_id']), 'stripe_payout_summary', {
                'data': day, 'enviado': _money(row['sent']), 'vendas': str(row['sales']), 'retido': _money(row['held']),
                'motivo': ''.join(f' Motivo: {text}' for text in sorted(row['reasons']))},
                dedupe=f"stripe-batch:{batch['id']}:{row['user_id']}", link='/recebimentos')
        totals = {r['status']: r['n'] for r in all_(conn, '''select status, count(*) n from stripe_batch_items
                                                            where batch_id=%s group by status''', (batch['id'],))}
        if totals:   # lote sem nenhuma venda não é evento
            audit_event(conn, 'payment.stripe_batch_finished', 'stripe_batches', batch['id'], details=totals)
        if totals.get('failed'):
            stripe_splits.alert_superadmins(conn, f"Repasse de {day}: {totals['failed']} venda(s) sem envio confirmado. "
                                            'Confira em Repasses.', 'repasse semanal', f"batch:{batch['id']}")


def _money(cents: int) -> str:
    return f'R$ {cents // 100},{cents % 100:02d}'


def _opens(conn, due: datetime) -> bool:
    """Só abre lote para horário posterior à última mudança de dia/hora e no máximo um por semana."""
    since = one(conn, "select value #>> '{}' as changed from global_settings where key=%s", (CHANGED_KEY,))
    if since and due < datetime.fromisoformat(since['changed']).astimezone(TZ).replace(minute=0, second=0, microsecond=0):
        return False
    return not one(conn, 'select 1 from stripe_batches where slot > %s', (due - timedelta(days=6),))


def next_slot(conn, now: datetime, weekday: int, hour: int) -> datetime:
    """Próximo horário agendado em que o lote vai de fato abrir, pela mesma regra de run_due."""
    due = slot(now, weekday, hour)
    last = due if _opens(conn, due) else one(conn, 'select max(slot) as at from stripe_batches')['at']
    found = due + timedelta(days=7)
    while last and last > found - timedelta(days=6):
        found += timedelta(days=7)
    return found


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
        new = _opens(conn, due)   # sem mudança, o horário perdido (API fora) roda uma vez ao voltar
        stale = all_(conn, 'select id, slot, created_at from stripe_batches where finished_at is null') if new else []
    for batch in stale:   # chegou o horário seguinte: fecha; o que faltou entra no lote novo
        _finish(batch)
    with tx() as conn:
        batch = one(conn, '''select id, slot, created_at from stripe_batches where finished_at is null
                               order by slot desc limit 1''')
        if not batch:   # lote interrompido (mesmo há dias) é retomado; sem lote aberto, abre o do horário
            if not new:
                return 0
            earlier = one(conn, 'select 1 from stripe_batches limit 1')   # na primeira vez não há atraso a avisar
            batch = one(conn, '''insert into stripe_batches(slot, created_at) values (%s,%s)
                                   on conflict (slot) do nothing returning id, slot, created_at''', (due, now))
            if not batch:
                return 0
            if earlier and now - due > WINDOW:
                stripe_splits.alert_superadmins(
                    conn, f"O repasse de {due.strftime('%d/%m/%Y %H:%M')} não rodou no horário e está rodando agora.",
                    'repasse semanal', f"late:{batch['id']}")
    due = batch['slot'].astimezone(TZ)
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
    return all_(conn, '''select b.id, b.slot, b.finished_at, b.report is not null has_report,
            count(i.*) filter (where i.status='sent') sent, count(i.*) filter (where i.status='held') held,
            count(i.*) filter (where i.status in ('retry','failed')) failed
        from stripe_batches b left join stripe_batch_items i on i.batch_id=b.id
        group by b.id order by b.slot desc limit 10''')
