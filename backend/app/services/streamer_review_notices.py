"""Avisos de análise de comissão, derivados do histórico transacional da retenção."""
import logging
from psycopg.types.json import Jsonb

from ..config import settings
from ..core import timeutil
from ..core.db import all_, audit_event, isolated_savepoint, tx
from . import notifications, streamer_commissions

log = logging.getLogger('locaplay.streamer_review_notices')
_CATEGORIES = {
    'fraud_review': 'análise de segurança da venda',
    'open_incident': 'incidente técnico em análise',
    'pending_cancellation': 'cancelamento ou estorno em análise',
    'chargeback': 'contestação ou estorno do pagamento em análise',
    'provider_reversal': 'contestação ou estorno do pagamento em análise',
    'failed_refund': 'contestação ou estorno do pagamento em análise',
    'awaiting_replacement': 'remarcação em análise',
    'replacement_not_delivered': 'remarcação em análise',
    'session_end_review': 'análise operacional da sessão',
    'missing_payment': 'análise operacional do pagamento',
    'no_retained_value': 'análise operacional do pagamento',
}
_RESULTS = {
    'fraud_review': 'análise de segurança da venda',
    'open_incident': 'incidente técnico na sessão',
    'pending_cancellation': 'cancelamento ou estorno do pagamento',
    'chargeback': 'pagamento contestado ou estornado',
    'provider_reversal': 'pagamento contestado ou estornado',
    'failed_refund': 'situação da devolução do pagamento',
    'awaiting_replacement': 'remarcação da sessão',
    'replacement_not_delivered': 'sessão remarcada não realizada',
    'session_end_review': 'encerramento da sessão',
    'missing_payment': 'pagamento não identificado ou não aprovado',
    'no_retained_value': 'não comparecimento sem valor retido da compra',
}
_GENERIC = 'análise pela equipe'
_RESULT_GENERIC = 'decisão da equipe após análise; peça o detalhamento ao suporte'
_LINK = '/streamer'


def _category(reason, *, code=False, result=False):
    if not code:
        reason = next((key for key, message in streamer_commissions.CAUSE_MESSAGES.items() if message == reason), None)
    return (_RESULTS if result else _CATEGORIES).get(reason, _RESULT_GENERIC if result else _GENERIC)


def _deadline(row):
    external = row['original_basis'] == 'bank_dispute'
    count = max(30, row['original_external_days']) if external else row['original_days']
    kind = 'calendar' if external else row['original_day_type']
    return (f'{count} dias úteis (segunda a sexta, exceto feriados nacionais)' if kind == 'business'
            else f'{count} dias corridos')


def _queue(conn, row):
    # A exclusão/desvinculação trava streamers antes de apagar os dados. Não aguarde uma trava
    # enquanto segura o histórico: pule e releia o cadastro no próximo ciclo.
    hold = conn.execute('select ended_at from streamer_review_holds where id=%s for share skip locked',
                        (row['hold_id'],)).fetchone()
    if not hold or (row['event'] != 'closed' and hold['ended_at'] is not None):
        return False
    commission = conn.execute('select hold_reason from streamer_commissions where id=%s for share skip locked',
                              (row['commission_id'],)).fetchone()
    if not commission:
        return False
    if row['event'] != 'closed':
        external = conn.execute(f"select {streamer_commissions.external_facts_sql('c')} as is_external from streamer_commissions c where c.id=%s",
                                (row['commission_id'],)).fetchone()
        if not external or (row['notice_key'].endswith(':external') !=
                            (row['review_basis'] != 'bank_dispute' and external['is_external'])):
            return False
        if external and external['is_external']:
            row['original_basis'] = 'bank_dispute'
    if row['event'] != 'closed':
        row['current_reason'] = commission['hold_reason']
    streamer = conn.execute('select user_id,email from streamers where id=%s for share skip locked',
                            (row['streamer_id'],)).fetchone()
    if not streamer:
        return False
    user_id = streamer['user_id']
    user = conn.execute('select status from users where id=%s for key share skip locked', (user_id,)).fetchone() if user_id else None
    if user_id and (not user or user['status'] == 'deleted'):
        return False
    code = ('streamer_review_held' if row['event'] != 'closed' else
            'streamer_review_rejected' if row['status'] == 'rejected' else
            'streamer_review_cancelled' if row['status'] == 'cancelled' else 'streamer_review_released')
    reason = (_category(row['rejection_cause'], code=True, result=True) if row['status'] == 'rejected' else
              _category(row['current_reason'], result=row['status'] == 'cancelled'))
    if row['status'] == 'cancelled' and reason == _RESULT_GENERIC:
        reason = 'análise pela equipe'
    base = {'nome_usuario': 'streamer', 'site': settings.frontend_url, 'codigo': row['code'],
            'motivo': reason, 'prazo': _deadline(row), 'link': settings.frontend_url.rstrip('/') + _LINK}
    key = row['notice_key']
    queued = []
    if row['event'] == 'reason_changed':
        previous = conn.execute("""select d.payload->>'motivo' motivo,d.payload->>'prazo' prazo from streamer_review_history old
            join notification_deliveries d on d.dedupe_key in ('streamer_review:'||old.id::text||':email',
                                                               'streamer_review:'||old.id::text||':external:email')
            where old.hold_id=%s and old.id<>%s and d.event_code='streamer_review_held' and d.status<>'skipped'
            order by d.created_at desc, d.id desc limit 1""", (row['hold_id'], row['id'])).fetchone()
        previous = bool(previous and previous['motivo'] == reason and previous['prazo'] == base['prazo'])
        portal = conn.execute("""select n.body from streamer_review_history old
            join notifications n on n.dedupe_key in ('streamer_review:'||old.id::text||':in_app:'||%s::text,
                                                       'streamer_review:'||old.id::text||':external:in_app:'||%s::text)
            where old.hold_id=%s and old.id<>%s and n.event_code='streamer_review_held'
            order by n.created_at desc,n.id desc limit 1""",
            (user_id, user_id, row['hold_id'], row['id'])).fetchone() if user_id else None
        portal = bool(portal and ('Motivo: ' + reason + '.') in portal['body'] and base['prazo'] in portal['body'])
    else:
        previous = portal = None
    if streamer['email'] and streamer['email'].strip():
        added = conn.execute("""insert into notification_deliveries(user_id,channel,event_code,template_code,
            dedupe_key,to_address,payload,next_attempt_at,status) values (%s,'email',%s,%s,%s,%s,%s,%s,%s)
            on conflict (dedupe_key) do nothing returning id""", (user_id, code, code, key + ':email',
            streamer['email'], Jsonb(base), timeutil.now(), 'skipped' if previous else 'pending')).fetchone()
        if added and not previous:
            queued.append('email')
    if user_id:
        template = notifications._template(conn, code, 'in_app')
        added = conn.execute("""insert into notifications(user_id,event_code,title,body,link,dedupe_key,hidden_by_user_at)
            values (%s,%s,%s,%s,%s,%s,%s) on conflict (dedupe_key) do nothing returning id""",
            (user_id, code, notifications.render(template['subject'], base, False),
             notifications.render(template['body_text'], base, False), _LINK,
             key + ':in_app:' + str(user_id), timeutil.now() if portal else None)).fetchone()
        if added and not portal:
            queued.append('in_app')
    if queued:
        audit_event(conn, 'streamer.commission_review_notice', 'streamer_review_holds', row['hold_id'],
                    details={'event_id': str(row['id']), 'channels': queued})
    return bool(queued)


def run(limit: int = 50) -> int:
    """Reprocessa o histórico; uma falha reverte só seu aviso e os demais continuam."""
    with tx() as conn:
        rows = all_(conn, f"""select e.id, e.event, e.status, h.id hold_id, c.id commission_id, c.streamer_id, k.notice_key, b.basis review_basis,
             case when h.ended_at is null then c.hold_reason else
               coalesce(e.reason, (select x.reason from streamer_review_history x where x.hold_id=h.id
                         and x.event='reason_changed' order by x.occurred_at desc,x.id desc limit 1),h.initial_reason)
             end current_reason,
             case when b.basis='bank_dispute' or {streamer_commissions.external_facts_sql('c')}
                  then 'bank_dispute' else h.original_basis end original_basis,
             h.original_days, h.original_external_days, h.original_day_type,
             h.original_external_day_type, r.code,
             (select d.decided_cause from streamer_commission_decisions d
              where d.commission_id=c.id and d.action='reject' order by d.created_at desc, d.id desc limit 1) rejection_cause
          from streamer_review_history e join streamer_review_holds h on h.id=e.hold_id
          left join streamer_review_basis b on b.hold_id=h.id
          join streamer_commissions c on c.id=h.commission_id join streamers s on s.id=c.streamer_id
          cross join lateral (select 'streamer_review:'||e.id::text||case
             when e.event<>'closed' and b.basis is distinct from 'bank_dispute' and {streamer_commissions.external_facts_sql('c')}
             then ':external' else '' end as notice_key) k
          join reservations r on r.id=c.reservation_id left join users u on u.id=s.user_id
          where ((e.event='held' and h.ended_at is null and not exists
                   (select 1 from streamer_review_history x where x.hold_id=h.id and x.event='reason_changed')) or
                 (e.event='reason_changed' and h.ended_at is null and
                  e.id=(select x.id from streamer_review_history x where x.hold_id=h.id and x.event='reason_changed'
                        order by x.occurred_at desc, x.id desc limit 1)) or
                 (e.event='closed' and e.status in ('eligible','paid','rejected','cancelled')))
          and ((s.email is not null and btrim(s.email)<>'' and (s.user_id is null or u.status<>'deleted') and not exists
              (select 1 from notification_deliveries n where n.dedupe_key=k.notice_key||':email'))
            or (s.user_id is not null and u.status<>'deleted' and not exists
              (select 1 from notifications n where n.dedupe_key=k.notice_key||':in_app:'||s.user_id::text)))
          order by h.held_at, case when e.event='held' then 0 else 1 end, e.id
          limit %s for update of e skip locked""", (limit,))
        count = 0
        for row in rows:
            try:
                with isolated_savepoint(conn):
                    count += int(_queue(conn, row))
            except Exception as exc:
                log.warning('Falha ao enfileirar aviso de análise %s (%s)', row['id'], type(exc).__name__)
        return count
