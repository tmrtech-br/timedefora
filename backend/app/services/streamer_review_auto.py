"""Liberação de análise vencida, desativada por padrão e sem executar pagamentos."""
from datetime import date
import logging
import threading

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from . import owner_settlements, streamer_commissions
from .settings_store import get_internal_setting
from .streamer_review_deadline import checked_deadline, eligible_for_automatic_review

log = logging.getLogger('locaplay.streamer_review_auto')
_cursor = None
_cursor_lock = threading.Lock()


def _calendar(value):
    if not isinstance(value, list):
        return None
    try:
        parsed = {date.fromisoformat(v) for v in value if isinstance(v, str)}
        return parsed if len(parsed) == len(value) else None
    except ValueError:
        return None


def _lock_related(conn, chain):
    """Não aguarda alterações simultâneas dos fatos; tenta novamente no próximo ciclo."""
    relations = (
        ('payments', 'reservation_id=any(%s)'),
        ('cancellation_requests', 'reservation_id=any(%s)'),
        ('service_incidents', 'reservation_id=any(%s)'),
        ('game_sessions', 'reservation_id=any(%s)'),
        ('refunds', 'reservation_id=any(%s)'),
    )
    for table, condition in relations:
        ids = [row['id'] for row in all_(conn, f'select id from {table} where {condition}', (chain,))]
        if ids and len(all_(conn, f'select id from {table} where id=any(%s) order by id for update skip locked', (ids,))) != len(ids):
            return False
    return True


def _release(commission_id):
    with tx() as conn:
        # Serializa a troca do portão com a alteração financeira, sem depender do cache do worker.
        gate = one(conn, "select value from global_settings where key='streamer_review_auto_release_enabled' for share")
        if not gate or gate['value'] is not True:
            return False
        lookup = one(conn, 'select reservation_id from streamer_commissions where id=%s', (commission_id,))
        if not lookup:
            return False
        root = lookup['reservation_id']
        reservation = one(conn, 'select * from reservations where id=%s for update skip locked', (root,))
        if not reservation:
            return False
        # Não bloquear um webhook que já segura a trava de venda.
        acquired = one(conn, 'select pg_try_advisory_xact_lock(hashtextextended(%s,499)) ok', (str(root),))
        if not acquired['ok']:
            return False
        chain = streamer_commissions._chain(conn, root)
        locked = all_(conn, 'select id from reservations where id=any(%s) order by id for update skip locked', (chain,))
        if len(locked) != len(chain):
            return False
        if not _lock_related(conn, chain):
            return False
        row = one(conn, 'select * from streamer_commissions where id=%s for update skip locked', (commission_id,))
        if not row or row['status'] != 'held':
            return False
        hold = one(conn, '''select h.*, b.basis, coalesce(cal.holidays,h.original_holidays) effective_holidays
            from streamer_review_holds h join streamer_review_basis b on b.hold_id=h.id
            left join lateral (select holidays from streamer_review_calendar_corrections where hold_id=h.id
                               order by created_at desc,id desc limit 1) cal on true
            where h.commission_id=%s and h.ended_at is null for update of h skip locked''', (commission_id,))
        if not hold or hold['basis'] == 'unknown':
            return False
        holidays = _calendar(hold['effective_holidays'])
        if holidays is None:
            return False
        external_now = one(conn, f"select {streamer_commissions.external_facts_sql('c')} as is_external from streamer_commissions c where c.id=%s", (commission_id,))['is_external']
        # Um fato bancário surgido depois da abertura requer decisão humana, mesmo após o prazo externo.
        late_external = one(conn, "select 1 from streamer_review_history where hold_id=%s and event='external_evidence' limit 1", (hold['id'],))
        if late_external or (external_now and hold['basis'] != 'bank_dispute'):
            return False
        cause_event = streamer_commissions.current_review_cause(conn, hold['id'], row['hold_reason'])
        if not cause_event:
            return False
        delay = one(conn, '''select 1 from streamer_review_history e where e.hold_id=%s and e.event='platform_delay'
            and e.linked_event_id=%s and e.actor_user_id is not null and length(btrim(e.reason)) >= 5
            and not exists(select 1 from streamer_review_history x where x.event='platform_delay_revoked'
                           and x.linked_event_id=e.id and x.hold_id=e.hold_id) limit 1''', (hold['id'], cause_event['id']))
        external = hold['basis'] == 'bank_dispute' or external_now
        days = max(30, hold['original_external_days']) if external else hold['original_days']
        kind = 'calendar' if external else hold['original_day_type']
        due = checked_deadline(hold['held_at'], days, kind, holidays)
        facts = streamer_commissions._facts(conn, root, chain)
        open_refund = bool(one(conn, '''select 1 from refunds rf join payments p on p.id=rf.payment_id
             where p.reservation_id=any(%s) and not p.is_duplicate and rf.status in ('requested','processing') limit 1''', (chain,)))
        if not eligible_for_automatic_review(enabled=True, platform_delay=bool(delay),
             incident_open=any(i['resolved_at'] is None for i in facts['incidents']),
             cancellation_open=facts['pending_cancel'] or open_refund,
             reschedule_open=facts['replacement'] in ('awaiting','undelivered'), due_date=due, now=timeutil.now()):
            return False
        session = streamer_commissions._evaluated_session(conn, chain)
        if not session:
            return False
        session = streamer_commissions._apply_absence_terms(conn, session)
        released = set(row['released_causes'])
        failed = owner_settlements._uncovered_failed_refunds(conn, root, released)
        _, status, cause = streamer_commissions._outcome(reservation, session, facts, row['share_bps'], released, bool(failed))
        # Liberar só causas analisáveis, nunca um fato ambíguo ou uma segunda causa pendente.
        soft = {'chargeback', 'provider_reversal', 'failed_refund', 'session_end_review'}
        if status != 'held' or cause not in soft or streamer_commissions.CAUSE_MESSAGES.get(cause) != row['hold_reason']:
            return False
        if cause == 'failed_refund':
            released.update(f'failed_refund:{rid}' for rid in failed)
        elif cause:
            released.add(cause)
        failed = owner_settlements._uncovered_failed_refunds(conn, root, released)
        amount, status, next_cause = streamer_commissions._outcome(reservation, session, facts, row['share_bps'], released, bool(failed))
        if status != 'eligible' or next_cause or amount != row['amount_cents']:
            return False
        inserted = one(conn, '''insert into streamer_review_auto_releases(hold_id,due_date,original_basis,cause,released_at)
            values (%s,%s,%s,%s,%s) on conflict do nothing returning hold_id''',
            (hold['id'], due, hold['basis'], cause or 'resolved', timeutil.now()))
        if not inserted:
            return False
        conn.execute('''update streamer_commissions set status='eligible', hold_reason=null, released_causes=%s,
                     eligible_since=%s, version=version+1 where id=%s''', (sorted(released), timeutil.now(), row['id']))
        audit_event(conn, 'streamer.commission_auto_released', 'streamer_commissions', row['id'],
                    details={'hold_id': str(hold['id']), 'due_date': due.isoformat(), 'basis': hold['basis'], 'cause': cause})
        return True


def run(limit: int = 50) -> int:
    global _cursor
    with _cursor_lock, tx() as conn:
        if get_internal_setting(conn, 'streamer_review_auto_release_enabled', False) is not True:
            _cursor = None
            return 0
        query = '''select c.id,h.held_at from streamer_commissions c
            join streamer_review_holds h on h.commission_id=c.id and h.ended_at is null
            join streamer_review_basis b on b.hold_id=h.id and b.basis<>'unknown'
            where c.status='held' and exists(select 1 from streamer_review_history e
                where e.hold_id=h.id and e.event='platform_delay')'''
        rows = all_(conn, query + (' and (h.held_at,c.id)>(%s,%s)' if _cursor else '') +
                    ' order by h.held_at,c.id limit %s', (*_cursor, limit) if _cursor else (limit,))
        if not rows and _cursor:
            _cursor = None
            rows = all_(conn, query + ' order by h.held_at,c.id limit %s', (limit,))
        _cursor = (rows[-1]['held_at'], rows[-1]['id']) if rows else None
        ids = [row['id'] for row in rows]
    count = 0
    for commission_id in ids:
        try:
            count += int(_release(commission_id))
        except Exception as exc:
            log.warning('Falha na análise de liberação %s (%s)', commission_id, type(exc).__name__)
    return count
