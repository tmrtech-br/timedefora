"""Avisos de análise de comissão, derivados do histórico transacional da retenção."""
from psycopg.types.json import Jsonb

from ..config import settings
from ..core import timeutil
from ..core.db import all_, audit_event, tx
from . import notifications, streamer_commissions

_CATEGORIES = {
    'open_incident': 'incidente técnico em análise',
    'pending_cancellation': 'cancelamento ou estorno em análise',
    'chargeback': 'contestação ou estorno do pagamento em análise',
    'provider_reversal': 'contestação ou estorno do pagamento em análise',
    'failed_refund': 'contestação ou estorno do pagamento em análise',
    'awaiting_replacement': 'remarcação em análise',
    'replacement_not_delivered': 'remarcação em análise',
    'session_end_review': 'análise operacional da sessão',
    'missing_payment': 'análise operacional do pagamento',
}
_GENERIC = 'análise pela equipe'
_LINK = '/streamer'


def _category(reason, *, code=False):
    if not code:
        reason = next((key for key, message in streamer_commissions.CAUSE_MESSAGES.items() if message == reason), None)
    return _CATEGORIES.get(reason, _GENERIC)


def _deadline(row):
    external = row['original_basis'] == 'bank_dispute'
    count = row['original_external_days'] if external else row['original_days']
    kind = row['original_external_day_type'] if external else row['original_day_type']
    return (f'{count} dias úteis (segunda a sexta, exceto feriados nacionais)' if kind == 'business'
            else f'{count} dias corridos')


def run(limit: int = 50) -> int:
    """Reprocessa histórico até enfileirar cada canal elegível; nunca envia dentro da transação."""
    with tx() as conn:
        rows = all_(conn, """select e.id, e.event, e.status, h.id hold_id, h.initial_reason,
             h.original_basis, h.original_days, h.original_external_days, h.original_day_type,
             h.original_external_day_type, s.user_id, s.email, r.code,
             (select d.decided_cause from streamer_commission_decisions d
              where d.commission_id=c.id and d.action='reject' order by d.created_at desc, d.id desc limit 1) rejection_cause,
             u.status user_status
          from streamer_review_history e join streamer_review_holds h on h.id=e.hold_id
          join streamer_commissions c on c.id=h.commission_id join streamers s on s.id=c.streamer_id
          join reservations r on r.id=c.reservation_id left join users u on u.id=s.user_id
          where (e.event='held' or (e.event='closed' and e.status in ('eligible','paid','rejected','cancelled')))
          and ((s.email is not null and btrim(s.email)<>'' and (s.user_id is null or u.status<>'deleted') and not exists
              (select 1 from notification_deliveries n where n.dedupe_key='streamer_review:'||e.id::text||':email'))
            or (s.user_id is not null and u.status<>'deleted' and not exists
              (select 1 from notifications n where n.dedupe_key='streamer_review:'||e.id::text||':in_app:'||s.user_id::text)))
          order by h.held_at, case when e.event='held' then 0 else 1 end, e.id
          limit %s for update of e skip locked""", (limit,))
        count = 0
        for row in rows:
            code = ('streamer_review_held' if row['event'] == 'held' else
                    'streamer_review_rejected' if row['status'] == 'rejected' else
                    'streamer_review_cancelled' if row['status'] == 'cancelled' else 'streamer_review_released')
            reason = _category(row['rejection_cause'], code=True) if row['status'] == 'rejected' else _category(row['initial_reason'])
            base = {'nome_usuario': 'streamer', 'site': settings.frontend_url, 'codigo': row['code'],
                    'motivo': reason, 'prazo': _deadline(row), 'link': settings.frontend_url.rstrip('/') + _LINK}
            key = f"streamer_review:{row['id']}"
            queued = []
            if row['email'] and (not row['user_id'] or row['user_status'] != 'deleted'):
                added = conn.execute("""insert into notification_deliveries(user_id,channel,event_code,template_code,
                    dedupe_key,to_address,payload,next_attempt_at) values (%s,'email',%s,%s,%s,%s,%s,%s)
                    on conflict (dedupe_key) do nothing returning id""", (row['user_id'], code, code, key + ':email',
                    row['email'], Jsonb(base), timeutil.now())).fetchone()
                if added:
                    queued.append('email')
            if row['user_id'] and row['user_status'] != 'deleted':
                template = notifications._template(conn, code, 'in_app')
                added = conn.execute("""insert into notifications(user_id,event_code,title,body,link,dedupe_key)
                    values (%s,%s,%s,%s,%s,%s) on conflict (dedupe_key) do nothing returning id""",
                    (row['user_id'], code, notifications.render(template['subject'], base, False),
                     notifications.render(template['body_text'], base, False), _LINK,
                     key + ':in_app:' + str(row['user_id']))).fetchone()
                if added:
                    queued.append('in_app')
            if queued:
                audit_event(conn, 'streamer.commission_review_notice', 'streamer_review_holds', row['hold_id'],
                            details={'event_id': str(row['id']), 'channels': queued})
                count += 1
        return count
