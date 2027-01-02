"""Card 499: comissão do streamer sobre sessões compradas com o cupom dele.

Regras: percentual sobre o preço cheio (o desconto e as taxas do provedor saem da parte da plataforma), liberada
24 h depois da sessão concluída sem problema. Ausência paga metade (card 660: só as encerradas a partir da publicação
dos Termos do Streamer que trazem a regra; as anteriores ficam sem comissão); reembolso reduz na proporção devolvida (cancelamento
aprovado segue o dinheiro: sem devolução, comissão cheia); chargeback ou estorno feito no provedor retém para revisão.
Há uma comissão por venda, guardada na reserva original e apurada na última sessão da cadeia de remarcações.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import all_, audit_event, insert, one
from ..core.errors import conflict, not_found, unprocessable
from . import owner_payouts

CAUSE_MESSAGES = {
    'fraud_review': 'Venda retida para análise de suspeita de fraude.',
    'open_incident': 'Incidente aberto ou aguardando definição de responsabilidade.',
    'pending_cancellation': 'Cancelamento ou estorno pendente de conclusão.',
    'chargeback': 'Pagamento contestado (chargeback).',
    'provider_reversal': 'Pagamento estornado no provedor; confira antes de liberar ou rejeitar.',
    'failed_refund': 'Estorno recusado pelo provedor: o valor pode não ter voltado ao jogador.',
    'session_end_review': 'Sessão encerrada sem conclusão normal; revisão humana necessária.',
    'missing_payment': 'Pagamento não identificado ou não aprovado.',
    'awaiting_replacement': 'Aguardando a sessão remarcada.',
    'replacement_not_delivered': 'A sessão remarcada não foi jogada; confira antes de liberar ou rejeitar.',
    'no_retained_value': 'Ausência sem valor retido da compra: não há comissão a calcular. Confira antes de encerrar.',
}
ABSENCE_TERMS_EVENT = 'absence_terms_660'
# Frases da cláusula 2.1 que identificam uma versão dos Termos do Streamer com a regra.
_ABSENCE_RULE_PHRASES = ('%você recebe 50\\% da comissão%', '%se aplica a ausências encerradas após sua publicação%')
# Liberados pela revisão, estes dois deixam o pagamento fora do estado 'approved' e ainda assim devido.
_REVERSAL_CAUSES = ('chargeback', 'provider_reversal')


def external_facts_sql(alias: str) -> str:
    """Expressão de leitura; o alias é escolhido apenas pelo código do servidor."""
    if alias not in ('c', 'st'):
        raise ValueError('Alias inválido.')
    return f"""(exists (select 1 from payments ep where ep.reservation_id={alias}.reservation_id
        and not ep.is_duplicate and (ep.status in ('charged_back','refunded') or exists
          (select 1 from refunds erf where erf.payment_id=ep.id and erf.status='failed'
            and not (('failed_refund:'||erf.id::text)=any({alias}.released_causes)))))
        or exists (select 1 from streamer_review_holds eh join streamer_review_history ee on ee.hold_id=eh.id
          where eh.commission_id={alias}.id and eh.ended_at is null and (ee.event='external_evidence' or
          (ee.event='reason_changed' and ee.reason in ('Pagamento contestado (chargeback).',
              'Pagamento estornado no provedor; confira antes de liberar ou rejeitar.',
              'Estorno recusado pelo provedor: o valor pode não ter voltado ao jogador.')))))"""

# Alias `st` = streamer_commissions, o mesmo usado pelas condições de origem do repasse do proprietário.
PAYABLE = f"""(({owner_payouts.REAL_PAYABLE_SETTLEMENT})
    or (st.released_causes && array['chargeback','provider_reversal']::text[] and {owner_payouts.REAL_SETTLEMENT}))"""


def commission_cents(base: int, share_bps: int, total: int, refunded: int) -> int:
    """Meio centavo arredonda para cima; o restante da venda fica com a plataforma, sem sobra perdida."""
    kept, whole = (max(0, total - refunded), total) if total else (1, 1)
    return (base * share_bps * kept + 5000 * whole) // (10000 * whole)


def _chain(conn, root_id) -> list:
    """A reserva original e as remarcações dela: todas pagas pelo mesmo pagamento."""
    return [r['id'] for r in conn.execute('''with recursive tree as (
            select id from reservations where id=%s
            union select r.id from reservations r join tree t on r.rescheduled_from=t.id)
        select id from tree''', (root_id,)).fetchall()]


def _delivered_session(conn, chain: list):
    """Última sessão da cadeia em que o cliente usou o que comprou (falha sem um segundo jogado não conta)."""
    return one(conn, '''select s.id, s.reservation_id, s.ended_at, s.end_reason,
            exists (select 1 from session_events e where e.session_id=s.id and e.event_type='absence_policy_657') absence_policy_657
        from game_sessions s where reservation_id = any(%s) and ended_at is not null and end_reason<>'no_show'
          and (end_reason='user_ended' or coalesce(seconds_used,0) > 0)
        order by ended_at desc, id limit 1''', (chain,))


def _evaluated_session(conn, chain: list):
    """A sessão que decide a comissão: a última, salvo ausência numa reposição de venda já entregue."""
    last = one(conn, '''select s.id, s.reservation_id, s.ended_at, s.end_reason,
            exists (select 1 from session_events e where e.session_id=s.id and e.event_type='absence_policy_657') absence_policy_657
        from game_sessions s where reservation_id = any(%s) and ended_at is not null order by ended_at desc, id limit 1''', (chain,))
    if last and last['end_reason'] == 'no_show':
        return _delivered_session(conn, chain) or last
    return last


def _absence_terms_mark(conn, ended_at) -> dict | None:
    """Primeira versão dos Termos do Streamer com a regra que já valia quando a sessão encerrou.

    Vale a versão publicada (nunca a descartada antes de valer) ou a agendada cuja data já chegou, mesmo que a virada
    ainda não tenha rodado. Versões publicadas são imutáveis: uma redação posterior não desloca o marco."""
    return one(conn, """select d.id, d.version, coalesce(d.scheduled_for, d.published_at) effective_at
        from policy_documents d
        where d.kind='streamer_terms' and d.superseded_at is null
          and regexp_replace(d.body, '\\s+', ' ', 'g') ilike %s
          and regexp_replace(d.body, '\\s+', ' ', 'g') ilike %s
          and coalesce(d.scheduled_for, d.published_at) <= %s
          and (d.scheduled_for is null or d.replaces_id is not distinct from
               (select id from policy_documents where kind='streamer_terms' and is_current))
        order by effective_at, d.id limit 1""", (*_ABSENCE_RULE_PHRASES, ended_at))


def _apply_absence_terms(conn, session):
    """Para a comissão, a marca de ausência (card 657, que segue valendo para o proprietário) só conta a partir do
    marco dos termos. A primeira apuração grava a decisão na sessão; as seguintes apenas a leem.

    Chamar com a trava da venda (`_lock_sale`): é o que impede dois registros."""
    if not session or session['end_reason'] != 'no_show' or not session.get('absence_policy_657'):
        return session
    recorded = one(conn, 'select details from session_events where session_id=%s and event_type=%s order by id limit 1',
                   (session['id'], ABSENCE_TERMS_EVENT))
    if recorded:
        details = recorded['details']
    else:
        mark = _absence_terms_mark(conn, session['ended_at'])
        details = {'applies': bool(mark), 'policy_id': str(mark['id']) if mark else None,
                   'version': mark['version'] if mark else None,
                   'effective_at': mark['effective_at'].isoformat() if mark else None,
                   'ended_at': session['ended_at'].isoformat()}
        insert(conn, 'session_events', {'session_id': session['id'], 'event_type': ABSENCE_TERMS_EVENT,
                                        'details': Jsonb(details), 'created_at': timeutil.now()})
    return {**session, 'absence_policy_657': details['applies']}


def _replacement_state(conn, root_id, chain: list) -> str | None:
    """Situação da última remarcação enquanto ela não tem sessão encerrada (None: não há ou já foi jogada)."""
    if len(chain) < 2:
        return None
    leaf = one(conn, '''select r.status, exists (select 1 from game_sessions s
                            where s.reservation_id=r.id and s.ended_at is not null) played
        from reservations r where r.id = any(%s)
          and not exists (select 1 from reservations c where c.rescheduled_from=r.id)''', (chain,))
    if leaf['played']:
        return None
    if leaf['status'] in ('pending_payment', 'confirmed', 'active', 'needs_resolution'):
        return 'awaiting'
    if leaf['status'] != 'no_show':
        return 'undelivered'
    # Ausência reduz a comissão quando nada foi entregue antes: sem devolução, a comissão segue o dinheiro.
    return None if _delivered_session(conn, chain) else 'no_show'


def _lock_sale(conn, root_id) -> None:
    """Serializa os recálculos da venda sem travar a reserva original: quem chega por uma remarcação já
    travou a própria reserva, e travar a original depois inverteria a ordem usada pelo pagamento."""
    conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 499))', (str(root_id),))


def _facts(conn, root_id, chain: list) -> dict:
    from . import owner_settlements as os_
    payments = all_(conn, 'select status from payments where reservation_id=%s and not is_duplicate', (root_id,))
    fraud = one(conn, '''select status from streamer_fraud_holds
        where reservation_id=%s and status in ('open','confirmed')''', (root_id,))
    return {
        'fraud': fraud['status'] if fraud else None,
        'statuses': {p['status'] for p in payments},
        'refunded': one(conn, '''select coalesce(sum(rf.amount_cents),0) s from refunds rf
            join payments p on p.id=rf.payment_id
            where p.reservation_id=%s and not p.is_duplicate and rf.status='completed' ''', (root_id,))['s'],
        'replacement': _replacement_state(conn, root_id, chain),
        'incidents': all_(conn, '''select i.reservation_id, i.resolved_at, i.owner_fault, i.owner_approved_cents,
                r.owner_share_bps
            from service_incidents i join reservations r on r.id=i.reservation_id
            where i.reservation_id = any(%s)''', (chain,)),
        'pending_cancel': (any(os_._has_pending_cancel(conn, rid) for rid in chain)
                           or os_._has_open_full_refund(conn, root_id)),
    }


def _incident_cap(amount: int, base: int, share_bps: int, incidents: list, *, no_show: bool = False) -> int:
    """Falha do console com valor aprovado ao proprietário: a comissão encolhe na mesma proporção.

    A proporção é sempre sobre o preço cheio da venda: a reserva remarcada é gratuita e não tem base própria."""
    for i in incidents:
        if not (i['resolved_at'] and i['owner_fault'] == 'console' and i['owner_approved_cents'] is not None):
            continue
        ceiling = (base * (i['owner_share_bps'] or 0) + 5000) // 10000
        if ceiling:
            approved = min(i['owner_approved_cents'], ceiling)
            cap = ((base * share_bps * approved) // (20000 * ceiling) if no_show else
                   (base * share_bps * approved + 5000 * ceiling) // (10000 * ceiling))
            amount = min(amount, cap)
    return amount


def _outcome(reservation, session, facts: dict, share_bps: int, released: set[str],
             failed_refund: bool) -> tuple[int, str, str | None]:
    """(valor, status, causa da retenção)."""
    total, refunded = reservation['total_cents'], facts['refunded']
    incidents, statuses, replacement = facts['incidents'], facts['statuses'], facts['replacement']
    no_show = replacement == 'no_show' or (replacement is None and session['end_reason'] == 'no_show')
    if no_show and not session.get('absence_policy_657'):
        return 0, 'cancelled', None  # venda anterior à publicação conserva a regra original
    no_retained = no_show and total <= 0 and 'no_retained_value' not in released
    if facts.get('fraud') == 'confirmed':
        return 0, 'cancelled', None
    if no_show:
        # Metade exata, sem arredondar antes; fração de centavo permanece na plataforma.
        # Sem valor retido não há comissão: a venda vai para revisão.
        amount = (reservation['price_cents'] * share_bps * max(0, total - refunded)) // (20000 * total) if total > 0 else 0
    else:
        amount = commission_cents(reservation['price_cents'], share_bps, total, refunded)
    if replacement != 'awaiting':
        # Só o incidente da sessão apurada limita o valor.
        amount = _incident_cap(amount, reservation['price_cents'], share_bps,
                               [i for i in incidents if i['reservation_id'] == session['reservation_id']],
                               no_show=no_show)
    if (total and refunded >= total) or any(
            i['resolved_at'] and i['owner_fault'] == 'renter' for i in incidents):
        return 0, 'cancelled', None
    cause = None
    if facts.get('fraud') == 'open':
        cause = 'fraud_review'      # card 666: só o superadministrador decide
    elif replacement == 'awaiting':
        cause = 'awaiting_replacement'
    elif replacement == 'undelivered' and 'replacement_not_delivered' not in released:
        cause = 'replacement_not_delivered'
    elif any(i['resolved_at'] is None for i in incidents):
        cause = 'open_incident'
    elif facts['pending_cancel']:
        cause = 'pending_cancellation'
    elif no_retained:
        cause = 'no_retained_value'
    elif 'charged_back' in statuses and 'chargeback' not in released:
        cause = 'chargeback'
    elif 'refunded' in statuses and 'provider_reversal' not in released:
        cause = 'provider_reversal'
    elif failed_refund:
        cause = 'failed_refund'
    elif not incidents and session['end_reason'] in ('failure', 'admin') and 'session_end_review' not in released:
        cause = 'session_end_review'
    elif not statuses & {'approved', 'refunded', 'charged_back'}:
        cause = 'missing_payment'
    if not amount and not no_retained:
        return 0, 'cancelled', None
    return amount, 'held' if cause else 'eligible', cause


def held_only_by_fraud(conn, root_id) -> bool:
    """A comissão só está retida pela análise de fraude: a parte do proprietário pode seguir."""
    from . import owner_settlements as os_
    if not one(conn, "select 1 from streamer_fraud_holds where reservation_id=%s and status='open'", (root_id,)):
        return False
    row = one(conn, 'select * from streamer_commissions where reservation_id=%s', (root_id,))
    if not row or row['status'] != 'held':
        return False
    reservation = one(conn, 'select * from reservations where id=%s', (root_id,))
    session = one(conn, """select s.id, s.reservation_id, s.ended_at, s.end_reason,
        exists (select 1 from session_events e where e.session_id=s.id
                and e.event_type='absence_policy_657') absence_policy_657
        from game_sessions s where s.id=%s""", (row['session_id'],))
    session = _apply_absence_terms(conn, session)      # a apuração que reteve já gravou a decisão
    facts = {**_facts(conn, root_id, _chain(conn, root_id)), 'fraud': None}
    released = set(row['released_causes'])
    failed = os_._uncovered_failed_refunds(conn, root_id, released)
    return _outcome(reservation, session, facts, row['share_bps'], released, bool(failed))[1] != 'held'


def refresh(conn, reservation_id, *, refund_refused: bool = False) -> None:
    """Recalcula a comissão da venda. Idempotente; chamado junto da apuração do proprietário."""
    from . import owner_settlements as os_
    # Sobe a cadeia de remarcações até a reserva que tem o resgate do cupom (e o pagamento).
    links = conn.execute('''with recursive up as (
            select id, rescheduled_from from reservations where id=%s
            union select r.id, r.rescheduled_from from reservations r join up on r.id=up.rescheduled_from)
        select cr.reservation_id, cr.streamer_id, cr.streamer_share_bps
        from up join coupon_redemptions cr on cr.reservation_id=up.id
        where cr.streamer_id is not null''', (reservation_id,)).fetchall()
    if not links:
        return
    link = links[0]
    root_id = link['reservation_id']
    if not one(conn, 'select 1 from streamer_commissions where reservation_id=%s', (root_id,)):
        # A criação pede a reserva original (FK). Travar antes da trava da venda evita o ciclo com um evento
        # de pagamento, que segura a original e só depois espera a venda.
        conn.execute('select 1 from reservations where id=%s for key share', (root_id,))
    _lock_sale(conn, root_id)
    reservation = one(conn, 'select * from reservations where id=%s', (root_id,))
    chain = _chain(conn, root_id)
    session = _evaluated_session(conn, chain)
    if not reservation or not session:
        return
    previous = one(conn, 'select * from streamer_commissions where reservation_id=%s for update', (root_id,))
    facts = _facts(conn, root_id, chain)
    if previous and previous['status'] == 'paid':
        if facts['refunded'] > 0 or facts['statuses'] & {'refunded', 'charged_back'}:
            audit_event(conn, 'streamer.commission_paid_refund_after', 'streamer_commissions', previous['id'],
                        details={'reservation_id': str(root_id), 'amount_cents': previous['amount_cents'],
                                 'refunded_cents': facts['refunded']})
        return
    if previous and previous['status'] in ('rejected', 'expired'):
        return     # rejeição é definitiva; expirada só volta por decisão do superadministrador (streamer_retention)
    released = set(previous['released_causes']) if previous else set()
    if previous and previous['session_id'] != session['id']:
        released.discard('session_end_review')          # a revisão valia para a sessão anterior
    failed = ((refund_refused or not previous or previous['status'] != 'eligible')
              and bool(os_._uncovered_failed_refunds(conn, root_id, released)))
    share = link['streamer_share_bps']
    session = _apply_absence_terms(conn, session)
    amount, status, cause = _outcome(reservation, session, facts, share, released, failed)
    if reservation.get('status') == 'cancelled' and len(chain) == 1 and os_.kept_by_platform(conn, root_id):
        amount, status, cause = 0, 'cancelled', None       # card 657: cancelada antes de jogar
    reason = CAUSE_MESSAGES.get(cause)
    if previous and (previous['status'], previous['amount_cents'], previous['hold_reason'],
                     previous['session_id']) == (status, amount, reason, session['id']):
        return
    since = timeutil.now() if status == 'eligible' else None
    row = one(conn, '''
        insert into streamer_commissions(streamer_id, reservation_id, session_id, base_cents, share_bps,
                                         amount_cents, status, hold_reason, released_causes, eligible_since)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict (reservation_id) do update
        set session_id=excluded.session_id, amount_cents=excluded.amount_cents, status=excluded.status,
            hold_reason=excluded.hold_reason, released_causes=excluded.released_causes,
            eligible_since=case when excluded.status<>'eligible' then null
                when streamer_commissions.status='eligible' then streamer_commissions.eligible_since
                else excluded.eligible_since end,
            version=streamer_commissions.version + 1
        returning id''', (link['streamer_id'], root_id, session['id'], reservation['price_cents'], share,
                          amount, status, reason, sorted(released), since))
    audit_event(conn, 'streamer.commission_changed', 'streamer_commissions', row['id'],
                details={'reservation_id': str(root_id), 'from': previous['status'] if previous else None,
                         'to': status, 'amount_cents': amount})


def decide(conn, commission_id, *, action: str, actor_user_id: str, reason: str, expected_version: int,
           idempotency_key: str) -> dict:
    """Libera ou rejeita uma comissão retida. Rejeitar é definitivo."""
    from . import owner_settlements as os_
    if action not in ('release', 'reject'):
        raise unprocessable('invalid_action', 'Ação de revisão inválida.')
    reason, key = (reason or '').strip(), (idempotency_key or '').strip()
    if not reason or len(reason) > 500:
        raise unprocessable('reason_required', 'Informe o motivo da decisão (até 500 caracteres).')
    if not 8 <= len(key) <= 128:
        raise unprocessable('idempotency_key_required', 'Informe uma chave de idempotência válida.')
    lookup = one(conn, 'select reservation_id from streamer_commissions where id=%s', (commission_id,))
    if not lookup:
        raise not_found('Comissão não encontrada.')
    # Mesma ordem do refresh: reserva antes da comissão.
    reservation = one(conn, 'select * from reservations where id=%s for update', (lookup['reservation_id'],))
    _lock_sale(conn, lookup['reservation_id'])
    row = one(conn, 'select * from streamer_commissions where id=%s for update', (commission_id,))
    existing = one(conn, '''select * from streamer_commission_decisions
                            where commission_id=%s and idempotency_key=%s''', (commission_id, key))
    if existing:
        if (existing['action'], str(existing['actor_user_id']), existing['reason']) != (action, str(actor_user_id), reason):
            raise conflict('idempotency_conflict', 'Esta chave de idempotência já foi utilizada com outros parâmetros.')
        return {'ok': True, 'idempotent': True, 'commission': row}
    if row['version'] != expected_version:
        raise conflict('commission_version_conflict', 'A comissão mudou. Atualize a lista antes de decidir.')
    if row['status'] != 'held':
        raise conflict('commission_not_held', 'Somente comissões retidas podem ser revisadas.')
    session = one(conn, '''select s.id, s.reservation_id, s.ended_at, s.end_reason,
        exists (select 1 from session_events e where e.session_id=s.id
                and e.event_type='absence_policy_657') absence_policy_657
        from game_sessions s where s.id=%s''', (row['session_id'],))
    session = _apply_absence_terms(conn, session)
    facts = _facts(conn, row['reservation_id'], _chain(conn, row['reservation_id']))
    if facts.get('fraud') == 'open':
        raise conflict('fraud_review_open', 'Venda retida por suspeita de fraude: a decisão é do superadministrador.')
    released = set(row['released_causes'])
    failed = os_._uncovered_failed_refunds(conn, row['reservation_id'], released)
    _, _, cause = _outcome(reservation, session, facts, row['share_bps'], released, bool(failed))
    cause = cause or 'manual_hold'
    if action == 'release':
        if cause in ('open_incident', 'pending_cancellation', 'awaiting_replacement'):
            raise conflict('release_blocked', CAUSE_MESSAGES[cause])
        released |= {f'failed_refund:{rid}' for rid in failed} if cause == 'failed_refund' else {cause}
        failed = os_._uncovered_failed_refunds(conn, row['reservation_id'], released)
        amount, status, next_cause = _outcome(reservation, session, facts, row['share_bps'], released, bool(failed))
        hold = CAUSE_MESSAGES.get(next_cause)
    else:
        amount, status, hold = row['amount_cents'], 'rejected', row['hold_reason']
    updated = one(conn, '''update streamer_commissions
        set amount_cents=%s, status=%s, hold_reason=%s, released_causes=%s, version=version+1,
            eligible_since=%s
        where id=%s returning *''', (amount, status, hold, sorted(released),
                                     timeutil.now() if status == 'eligible' else None, row['id']))
    insert(conn, 'streamer_commission_decisions', {
        'commission_id': row['id'], 'action': action, 'reason': reason, 'actor_user_id': actor_user_id,
        'idempotency_key': key, 'expected_version': expected_version, 'decided_cause': cause,
        'amount_cents': updated['amount_cents'], 'status_after': updated['status'], 'created_at': timeutil.now()})
    audit_event(conn, 'streamer.commission_released' if action == 'release' else 'streamer.commission_rejected',
                'streamer_commissions', row['id'], reason=reason,
                details={'cause': cause, 'amount_cents': updated['amount_cents'], 'to': updated['status']})
    return {'ok': True, 'idempotent': False, 'commission': updated}


def record_platform_delay(conn, commission_id, *, actor_user_id: str, reason: str, idempotency_key: str) -> dict:
    """Registra uma atribuição manual, sem liberar a comissão nem presumir atraso."""
    reason = (reason or '').strip()
    if not 5 <= len(reason) <= 200:
        raise unprocessable('reason_required', 'Informe o motivo com 5 a 200 caracteres, sem dados pessoais.')
    key = (idempotency_key or '').strip()
    if not 8 <= len(key) <= 128:
        raise unprocessable('idempotency_key_required', 'Informe uma chave de idempotência válida.')
    commission = one(conn, 'select id, status, hold_reason from streamer_commissions where id=%s for update', (commission_id,))
    if not commission:
        raise not_found('Comissão não encontrada.')
    existing = one(conn, '''select e.id, e.actor_user_id, e.reason from streamer_review_history e
                            join streamer_review_holds h on h.id=e.hold_id
                            where h.commission_id=%s and e.event='platform_delay' and e.idempotency_key=%s
                            order by e.occurred_at desc limit 1''', (commission_id, key))
    if existing:
        if str(existing['actor_user_id']) != str(actor_user_id) or existing['reason'] != reason:
            raise conflict('idempotency_conflict', 'Esta chave já foi utilizada com outros dados.')
        return {'ok': True, 'event_id': existing['id']}
    if commission['status'] != 'held':
        raise conflict('commission_not_held', 'Somente comissões retidas podem receber este registro.')
    hold = one(conn, 'select id from streamer_review_holds where commission_id=%s and ended_at is null for update',
               (commission_id,))
    if not hold:
        raise conflict('review_hold_missing', 'A retenção não possui histórico de análise.')
    cause = current_review_cause(conn, hold['id'], commission['hold_reason'])
    if not cause:
        raise conflict('review_cause_ambiguous', 'A causa atual precisa de revisão manual.')
    event = insert(conn, 'streamer_review_history', {'hold_id': hold['id'], 'event': 'platform_delay',
                   'reason': reason, 'status': 'held', 'actor_user_id': actor_user_id, 'idempotency_key': key,
                   'linked_event_id': cause['id']})
    audit_event(conn, 'streamer.commission_platform_delay', 'streamer_commissions', commission_id,
                reason=reason, details={'review_hold_id': str(hold['id']), 'event_id': str(event['id'])})
    return {'ok': True, 'event_id': event['id']}


def current_review_cause(conn, hold_id, current_reason):
    changes = all_(conn, '''select id,reason,occurred_at from streamer_review_history
                            where hold_id=%s and event='reason_changed'
                            order by occurred_at desc,id desc limit 2''', (hold_id,))
    if changes:
        if len(changes) > 1 and changes[0]['occurred_at'] == changes[1]['occurred_at']:
            return None
        return changes[0] if changes[0]['reason'] == current_reason else None
    initial = one(conn, "select id,reason,occurred_at from streamer_review_history where hold_id=%s and event='held'", (hold_id,))
    return initial if initial and initial['reason'] == current_reason else None


def revoke_platform_delay(conn, commission_id, event_id, *, actor_user_id, reason, idempotency_key):
    reason, key = (reason or '').strip(), (idempotency_key or '').strip()
    if not 5 <= len(reason) <= 200 or not 8 <= len(key) <= 128:
        raise unprocessable('validation_error', 'Informe motivo e chave de idempotência válidos.')
    commission = one(conn, 'select id,status from streamer_commissions where id=%s for update', (commission_id,))
    if not commission:
        raise not_found('Comissão não encontrada.')
    hold = one(conn, 'select id from streamer_review_holds where commission_id=%s and ended_at is null for update', (commission_id,))
    if not hold or commission['status'] != 'held':
        raise conflict('commission_not_held', 'Somente retenções abertas podem ser revisadas.')
    original = one(conn, "select id from streamer_review_history where id=%s and hold_id=%s and event='platform_delay'", (event_id, hold['id']))
    if not original:
        raise not_found('Registro de atraso não encontrado.')
    previous = one(conn, "select * from streamer_review_history where hold_id=%s and event='platform_delay_revoked' and idempotency_key=%s", (hold['id'], key))
    if previous:
        if str(previous['actor_user_id']) != str(actor_user_id) or previous['reason'] != reason or str(previous['linked_event_id']) != str(event_id):
            raise conflict('idempotency_conflict', 'Esta chave já foi usada com outros dados.')
        return {'ok': True, 'event_id': previous['id']}
    event = insert(conn, 'streamer_review_history', {'hold_id': hold['id'], 'event': 'platform_delay_revoked',
        'reason': reason, 'status': 'held', 'actor_user_id': actor_user_id, 'idempotency_key': key, 'linked_event_id': event_id})
    audit_event(conn, 'streamer.commission_platform_delay_revoked', 'streamer_commissions', commission_id,
                reason=reason, details={'delay_event_id': str(event_id), 'event_id': str(event['id'])})
    return {'ok': True, 'event_id': event['id']}


def review_queue(conn) -> list[dict]:
    from .streamer_review_auto import _calendar
    from .streamer_review_deadline import checked_deadline
    rows = all_(conn, f'''
        select st.id, st.streamer_id, sm.name streamer_name, st.reservation_id, r.code reservation_code,
               g.title game, st.base_cents, st.amount_cents, st.status, st.hold_reason, st.version,
               (case when st.origin='late_cancel' then st.reference_at else s.ended_at end) session_ended_at, st.updated_at, b.basis review_basis,
               h.held_at review_held_at, h.original_days, h.original_external_days, h.original_day_type,
               {external_facts_sql('st')} review_external_now,
               exists(select 1 from streamer_review_history late where late.hold_id=h.id
                      and late.event='external_evidence') review_external_late,
               coalesce(cal.holidays,h.original_holidays) review_holidays
        from streamer_commissions st
        join streamers sm on sm.id=st.streamer_id
        join reservations r on r.id=st.reservation_id
        join games g on g.id=r.game_id
        left join game_sessions s on s.id=st.session_id
        left join streamer_review_holds h on h.commission_id=st.id and h.ended_at is null
        left join streamer_review_basis b on b.hold_id=h.id
        left join lateral (select holidays from streamer_review_calendar_corrections
                           where hold_id=h.id order by created_at desc,id desc limit 1) cal on true
        where st.status='held'
        order by st.updated_at desc, st.id limit 300''')
    for row in rows:
        external = row['review_basis'] == 'bank_dispute' or row['review_external_now']
        row['review_deadline_type'] = 'calendar' if external else row['original_day_type']
        raw_days = row['original_external_days'] if external else row['original_days']
        row['review_deadline_days'] = max(30, raw_days) if external and type(raw_days) is int else raw_days
        if row['review_basis'] not in ('general', 'bank_dispute'):
            row['review_auto_status'] = 'evidencia_insuficiente'
        elif row['review_external_late'] or (row['review_external_now'] and row['review_basis'] != 'bank_dispute'):
            row['review_auto_status'] = 'revisao_bancaria_posterior'
        elif row['hold_reason'] == CAUSE_MESSAGES['missing_payment']:
            row['review_auto_status'] = 'pagamento_nao_identificado'
        else:
            calendar = _calendar(row['review_holidays'])
            try:
                due = checked_deadline(row['review_held_at'], row['review_deadline_days'],
                                       'calendar' if external else row['original_day_type'], calendar) if calendar is not None else None
            except (ValueError, TypeError):
                due = None
            row['review_auto_status'] = 'calendario_valido' if due else 'calendario_incompleto'
        for key in ('review_held_at', 'original_days', 'original_external_days', 'original_day_type', 'review_holidays'):
            row.pop(key, None)
    return rows


def correct_review_calendar(conn, commission_id, *, holidays: list[str], reason: str, actor_user_id: str) -> dict:
    from datetime import date
    from psycopg.types.json import Jsonb
    reason = (reason or '').strip()
    if not 5 <= len(reason) <= 200:
        raise unprocessable('reason_required', 'Informe motivo com 5 a 200 caracteres, sem dados pessoais.')
    if not isinstance(holidays, list) or not 1 <= len(holidays) <= 1000:
        raise unprocessable('invalid_calendar', 'Informe uma lista não vazia de feriados.')
    try:
        if any(not isinstance(v, str) or date.fromisoformat(v).isoformat() != v for v in holidays):
            raise ValueError
    except ValueError:
        raise unprocessable('invalid_calendar', 'Informe datas válidas no formato AAAA-MM-DD.') from None
    if len(set(holidays)) != len(holidays):
        raise unprocessable('invalid_calendar', 'Não repita datas.')
    commission = one(conn, 'select id,status from streamer_commissions where id=%s for update', (commission_id,))
    if not commission:
        raise not_found('Comissão não encontrada.')
    hold = one(conn, 'select id from streamer_review_holds where commission_id=%s and ended_at is null for update', (commission_id,))
    if commission['status'] != 'held' or not hold:
        raise conflict('commission_not_held', 'Somente retenções abertas podem ser corrigidas.')
    correction = insert(conn, 'streamer_review_calendar_corrections', {'hold_id': hold['id'],
                        'holidays': Jsonb(sorted(holidays)), 'actor_user_id': actor_user_id, 'reason': reason})
    audit_event(conn, 'streamer.commission_calendar_corrected', 'streamer_review_holds', hold['id'],
                reason=reason, details={'correction_id': str(correction['id']), 'holidays_count': len(holidays)})
    return {'ok': True, 'correction_id': correction['id']}
