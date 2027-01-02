"""Card 661: descontos no repasse Pix de proprietário e streamer (aviso, contestação, decisão e compensação).

Nada aqui move dinheiro: o desconto só muda o valor líquido do repasse que a equipe registra.
Ordem de travas: as do repasse (prazo, reserva, repasse, apuração) primeiro e a da pessoa beneficiária por último.

Ganchos dos pacotes seguintes: `register_portal_notice` (aviso visível no portal) e `register_email_sent`
(e-mail aceito para envio). Sem os dois o prazo não começa e nada é descontado.
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import all_, audit_event, insert, one, tx
from ..core.errors import conflict, not_found, unprocessable
from .payout_discount_rules import can_contest, contest_due, decision_due, next_status, plan, target_cents
from .streamer_review_deadline import BRASILIA
from .settings_store import get_settings

log = logging.getLogger('locaplay.payout_discounts')
_BENEFICIARY = {'owner': 'owner_user_id', 'streamer': 'streamer_id'}
# EndToEndId do Pix: E + ISPB (8) + data e hora (12) + sequencial (11).
_PIX_PROOF = re.compile(r'E\d{20}[A-Za-z0-9]{11}')
_DIGIT_RUN = re.compile(r'\d[\d().\- ]*')
_MINE = '''(d.owner_user_id=%(user)s
    or d.streamer_id in (select id from streamers where user_id=%(user)s))'''


def lock(conn, kind: str, beneficiary_id) -> None:
    """Serializa tudo o que muda o saldo de uma pessoa."""
    conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 661))', (f'{kind}:{beneficiary_id}',))


def _holidays(conn) -> set[date]:
    """Calendário de feriados nacionais já usado pela análise de comissões."""
    value = get_settings(conn).get('streamer_review_holidays')
    try:
        return {date.fromisoformat(v) for v in value or []}
    except (TypeError, ValueError):
        return set()        # calendário ilegível: nenhum prazo é calculado


def published_at(conn) -> datetime | None:
    """Marco de publicação das regras: descontos só alcançam fatos ocorridos depois dele."""
    found = one(conn, "select value from global_settings where key='payout_discounts_since'")
    return datetime.fromisoformat(found['value']) if found else None


def publish(conn, *, reason: str, by_user) -> datetime:
    """Grava o marco uma única vez, com a hora do servidor: não pode ser alterado nem antecipado."""
    reason = (reason or '').strip()
    if not 5 <= len(reason) <= 500:
        raise unprocessable('validation_error', 'Informe um motivo em 5 a 500 caracteres.')
    inserted = one(conn, """insert into global_settings(key,value,updated_by) values ('payout_discounts_since',%s,%s)
        on conflict (key) do nothing returning key""", (Jsonb(timeutil.now().isoformat()), by_user))
    at = published_at(conn)
    if inserted:
        audit_event(conn, 'payment.payout_discounts_published', 'global_settings', 'payout_discounts_since',
                    reason=reason, details={'published_at': at.isoformat()})
    return at


def _event(conn, item_id, event: str, *, actor=None, cents=None, owner_payout_id=None, streamer_payout_id=None,
           manual_reason=None, manual_proof=None) -> None:
    insert(conn, 'payout_discount_events', {
        'discount_id': item_id, 'event': event, 'actor_user_id': actor, 'cents': cents,
        'owner_payout_id': owner_payout_id, 'streamer_payout_id': streamer_payout_id, 'occurred_at': timeutil.now(),
        **({'manual_reason': manual_reason, 'manual_proof': manual_proof} if manual_proof else {})})


def _set(conn, item: dict, **values) -> dict:
    assignments = ', '.join(f'{column}=%({column})s' for column in values)   # colunas fixas no código
    conn.execute(f'update payout_discounts set {assignments} where id=%(id)s', {**values, 'id': item['id']})
    return {**item, **values}


def _sale(conn, reservation_id) -> list:
    """A venda: reserva original e remarcações, todas pagas pelo mesmo pagamento."""
    from .streamer_commissions import _chain

    root = one(conn, '''with recursive up as (
            select id, rescheduled_from from reservations where id=%s
            union select r.id, r.rescheduled_from from reservations r join up on r.id=up.rescheduled_from)
        select id from up where rescheduled_from is null''', (reservation_id,))
    if not root:
        raise not_found('Venda não encontrada.')
    return [root['id'], *(i for i in _chain(conn, root['id']) if i != root['id'])]


def _blocked(conn, reservation_id) -> bool:
    """Incidente, cancelamento ou remarcação em aberto: valor contestado não é liberado por prazo."""
    from .streamer_commissions import _facts

    chain = _sale(conn, reservation_id)
    facts = _facts(conn, chain[0], chain)
    return (any(i['resolved_at'] is None or i['owner_fault'] is None for i in facts['incidents'])
            or bool(facts['pending_cancel']) or facts['replacement'] in ('awaiting', 'undelivered'))


def _advance(conn, item: dict, now: datetime) -> tuple[dict, list]:
    """O que os prazos já determinam, sem gravar: item resultante e passos [(colunas, evento)].
    É a única regra de transição: a prévia e o registro do repasse passam por ela."""
    steps = []

    def step(values, event=None):
        nonlocal item
        item = {**item, **values}
        steps.append((values, event))

    if item['status'] == 'pending_notice' and item['portal_visible_at'] and item['email_sent_at']:
        due = contest_due(item['portal_visible_at'], item['email_sent_at'], _holidays(conn))
        if due:
            step({'status': 'open', 'contest_due': due}, 'opened')
    elif item['status'] == 'contested' and item['decision_due'] is None:
        due = decision_due(item['contested_at'], _holidays(conn))
        if due:
            step({'decision_due': due})
    blocked = item['status'] == 'contested' and _blocked(conn, item['reservation_id'])
    status = next_status(item, now, blocked=blocked)
    if status != item['status']:
        step({'status': status}, status)
    return item, steps


def _refresh(conn, item: dict, now: datetime | None = None) -> dict:
    """Grava as transições vencidas. Chamar com a pessoa travada e a linha bloqueada."""
    result, steps = _advance(conn, item, now or timeutil.now())
    for values, event in steps:
        _set(conn, item, **values)
        if event:
            _event(conn, item['id'], event)
    return result


def _locked(conn, item_id) -> dict:
    found = one(conn, '''select beneficiary_kind, coalesce(owner_user_id, streamer_id) beneficiary
                         from payout_discounts where id=%s''', (item_id,))
    if not found:
        raise not_found('Desconto não encontrado.')
    lock(conn, found['beneficiary_kind'], found['beneficiary'])
    return one(conn, 'select * from payout_discounts where id=%s for update', (item_id,))


def _items(conn, kind: str, beneficiary_id, *, for_update: bool = False) -> list[dict]:
    column = _BENEFICIARY[kind]
    suffix = ' for update' if for_update else ''
    return all_(conn, f'select * from payout_discounts where {column}=%s order by created_at, id{suffix}',
                (beneficiary_id,))


def _source(conn, source_type: str, source_id, chain: list) -> dict | None:
    """Quando o fato se concluiu (`at`, comparado com o Pix), quando começou (`fact_at`, comparado com a
    publicação) e a que pagamento ou incidente se refere. None: não é desta venda."""
    queries = {
        'refund': """select rf.completed_at at, least(rf.created_at, rf.completed_at) fact_at,
              rf.payment_id, rf.incident_id from refunds rf
            join payments p on p.id=rf.payment_id
            where rf.id=%s and rf.status='completed' and not p.is_duplicate and p.reservation_id=any(%s)""",
        'payment_reversal': """select (select min(e.created_at) from payment_events e where e.payment_id=p.id
                and e.to_status in ('refunded','charged_back') and coalesce(e.details->>'ignored','')<>'true') at,
              p.id payment_id, null::uuid incident_id, p.status payment_status
            from payments p where p.id=%s and not p.is_duplicate
              and p.status in ('refunded','charged_back') and p.reservation_id=any(%s)""",
        'incident': """select i.resolved_at at, i.started_at fact_at, null::uuid payment_id, i.id incident_id
            from service_incidents i where i.id=%s and i.reservation_id=any(%s)""",
    }
    found = one(conn, queries[source_type], (source_id, chain)) if source_type in queries else None
    return found if found and found['at'] else None


def _same_fact(conn, column: str, beneficiary_id, source_type: str, source: dict) -> bool:
    """O mesmo dinheiro por outro caminho: estorno x reversão do pagamento, ou estorno x incidente.
    Contestação do cartão/banco depois de um estorno parcial é aceita: o teto do valor pago limita o restante."""
    return bool(one(conn, f"""select 1 from payout_discounts d where d.{column}=%(who)s and d.status<>'released'
        and ((%(type)s='refund' and d.source_type='payment_reversal' and d.source_id=%(payment)s)
          or (%(type)s='refund' and d.source_type='incident' and d.source_id=%(incident)s)
          or (%(type)s='payment_reversal' and %(status)s::text='refunded' and d.source_type='refund'
              and d.source_id in (select id from refunds where payment_id=%(payment)s))
          or (%(type)s='incident' and d.source_type='refund'
              and d.source_id in (select id from refunds where incident_id=%(incident)s)))
        limit 1""", {'who': beneficiary_id, 'type': source_type, 'payment': source['payment_id'],
                     'incident': source['incident_id'], 'status': source.get('payment_status')}))


def _paid(conn, kind: str, beneficiary_id, chain: list) -> dict:
    """Quanto a pessoa já recebeu por esta venda (bruto) e quando foi o primeiro Pix. Teste não conta."""
    from .owner_payouts import TEST_ONLY_SETTLEMENT

    if kind == 'owner':
        sql = f"""select coalesce(sum(p.amount_cents + p.discount_cents),0) cents, min(p.paid_at) at
            from owner_payouts p join owner_settlements st on st.id=p.settlement_id
            where p.owner_user_id=%s and st.reservation_id=any(%s) and p.status='paid'
              and not {TEST_ONLY_SETTLEMENT}"""
    else:
        sql = f"""select coalesce(sum(st.amount_cents),0) cents, min(sp.created_at) at
            from streamer_commissions st join streamer_payouts sp on sp.id=st.payout_id
            where st.streamer_id=%s and st.reservation_id=any(%s) and st.status='paid'
              and not {TEST_ONLY_SETTLEMENT}"""
    return one(conn, sql, (beneficiary_id, chain))


def create(conn, *, beneficiary_kind: str, beneficiary_id, reservation_id, source_type: str, source_id,
           amount_cents: int, reason: str, by_user) -> tuple[dict, bool]:
    """Devolve (item, criado). Só para venda já paga: a que ainda não foi paga é recalculada pela apuração."""
    if beneficiary_kind not in _BENEFICIARY:
        raise unprocessable('validation_error', 'Beneficiário inválido.')
    if type(amount_cents) is not int or amount_cents <= 0:
        raise unprocessable('validation_error', 'Informe o valor em centavos, maior que zero.')
    reason = (reason or '').strip()
    if not 5 <= len(reason) <= 500:
        raise unprocessable('validation_error', 'Descreva o motivo em 5 a 500 caracteres.')
    column = _BENEFICIARY[beneficiary_kind]
    chain = _sale(conn, reservation_id)
    # Mesma ordem do repasse: a reserva antes da pessoa.
    conn.execute('select id from reservations where id=any(%s) order by id for key share', (chain,))
    lock(conn, beneficiary_kind, beneficiary_id)
    source = _source(conn, source_type, source_id, chain)
    if not source:
        raise unprocessable('invalid_source', 'O evento informado não pertence a esta venda ou não está concluído.')
    existing = one(conn, f'''select * from payout_discounts where {column}=%s and source_type=%s and source_id=%s
                             and status<>'released' ''', (beneficiary_id, source_type, source_id))
    if existing:
        if existing['amount_cents'] != amount_cents or existing['reservation_id'] not in chain:
            raise conflict('discount_conflict', 'Este evento já tem um desconto com outros dados.')
        return existing, False
    if _same_fact(conn, column, beneficiary_id, source_type, source):
        raise conflict('discount_conflict', 'Este fato já tem um desconto lançado por outro registro.')
    paid = _paid(conn, beneficiary_kind, beneficiary_id, chain)
    if not paid['cents']:
        raise conflict('sale_not_paid', 'Não há repasse pago desta venda para esta pessoa.')
    if source['at'] <= paid['at']:
        raise conflict('event_before_payment', 'O evento é anterior ao Pix desta venda e já foi considerado nele.')
    since = published_at(conn)
    if not since:
        raise conflict('discounts_not_published', 'As regras de desconto ainda não foram publicadas.')
    if (source.get('fact_at') or source['at']) <= since:
        raise conflict('event_before_publication', 'O evento é anterior à publicação das regras de desconto.')
    used = one(conn, f'''select coalesce(sum(case status when 'released' then 0 when 'decided' then approved_cents
                                                   else amount_cents end),0) n
                         from payout_discounts where {column}=%s and reservation_id=any(%s)''',
               (beneficiary_id, chain))['n']
    if amount_cents > paid['cents'] - used:
        raise conflict('amount_exceeds_paid', 'O valor passa do que ainda pode ser descontado desta venda.',
                       available_cents=max(0, paid['cents'] - used))
    item = insert(conn, 'payout_discounts', {
        'beneficiary_kind': beneficiary_kind, column: beneficiary_id, 'reservation_id': reservation_id,
        'source_type': source_type, 'source_id': source_id, 'reason': reason, 'amount_cents': amount_cents,
        'created_by': by_user, 'created_at': timeutil.now()})
    _event(conn, item['id'], 'created', actor=by_user, cents=amount_cents)
    audit_event(conn, 'payment.payout_discount_created', 'payout_discounts', item['id'],
                details={'reservation_id': str(reservation_id), 'amount_cents': amount_cents,
                         'source_type': source_type, 'source_id': str(source_id)})
    return item, True


def _register_notice(conn, item_id, column: str, event: str, at: datetime | None) -> dict:
    item = _locked(conn, item_id)
    if item[column] is None:
        item = _set(conn, item, **{column: at or timeutil.now()})
        _event(conn, item['id'], event)
    return _refresh(conn, item)


def register_portal_notice(conn, item_id, at: datetime | None = None) -> dict:
    """Gancho: o aviso ficou visível no portal. Vale a primeira vez."""
    return _register_notice(conn, item_id, 'portal_visible_at', 'portal_visible', at)


def register_email_sent(conn, item_id, at: datetime | None = None) -> dict:
    """Gancho: o e-mail do aviso foi enviado (falha de envio não chama; o reenvio chama quando der certo)."""
    return _register_notice(conn, item_id, 'email_sent_at', 'email_sent', at)


def contest(conn, item_id, *, user_id, text: str) -> dict:
    text = (text or '').strip()
    if not 5 <= len(text) <= 500:
        raise unprocessable('validation_error', 'Escreva a contestação em 5 a 500 caracteres.')
    mine = one(conn, f'''select 1 from payout_discounts d where d.id=%(id)s and d.portal_visible_at is not null
                         and {_MINE}''', {'id': item_id, 'user': user_id})
    if not mine:
        raise not_found('Desconto não encontrado.')
    item = _refresh(conn, _locked(conn, item_id))
    if item['status'] == 'contested':
        return item
    now = timeutil.now()
    if not can_contest(item, now):
        raise conflict('contest_window_closed', 'O prazo para contestar este desconto terminou.')
    item = _set(conn, item, status='contested', contested_at=now, contested_by=user_id, contest_text=text,
                decision_due=decision_due(now, _holidays(conn)))
    _event(conn, item['id'], 'contested', actor=user_id)
    audit_event(conn, 'payment.payout_discount_contested', 'payout_discounts', item['id'])
    return item


def decide(conn, item_id, *, approved_cents: int, note: str, by_user) -> dict:
    """Aceita (valor cheio), reduz ou recusa (zero) o desconto contestado."""
    note = (note or '').strip()
    if not 5 <= len(note) <= 500:
        raise unprocessable('validation_error', 'Explique a decisão em 5 a 500 caracteres.')
    item = _refresh(conn, _locked(conn, item_id))
    if item['status'] == 'decided' and item['approved_cents'] == approved_cents:
        return item
    if item['status'] != 'contested':
        raise conflict('not_contested', 'Este desconto não está aguardando decisão.')
    if type(approved_cents) is not int or not 0 <= approved_cents <= item['amount_cents']:
        raise unprocessable('validation_error', 'O valor aprovado vai de zero até o valor do desconto.')
    item = _set(conn, item, status='decided', approved_cents=approved_cents, decided_at=timeutil.now(),
                decided_by=by_user, decision_text=note)
    _event(conn, item['id'], 'decided', actor=by_user, cents=approved_cents)
    audit_event(conn, 'payment.payout_discount_decided', 'payout_discounts', item['id'],
                details={'approved_cents': approved_cents, 'amount_cents': item['amount_cents']})
    return item


def return_manually(conn, item_id, *, amount_cents: int, reason: str, proof: str, by_user) -> dict:
    """Devolução feita fora do repasse (a equipe já enviou o Pix): baixa o que está retido além do devido.
    Motivo e comprovante ficam no histórico do desconto, que não expira como a auditoria."""
    reason, proof = (reason or '').strip(), (proof or '').strip()
    if not 5 <= len(reason) <= 500:
        raise unprocessable('validation_error', 'Informe o motivo em 5 a 500 caracteres.')
    if '@' in reason or any(sum(c.isdigit() for c in run) >= 10 for run in _DIGIT_RUN.findall(reason)):
        raise unprocessable('validation_error', 'Não informe e-mail, documento, telefone ou chave Pix no motivo.')
    if not _PIX_PROOF.fullmatch(proof):
        raise unprocessable('validation_error', 'Informe o identificador da transação Pix (começa com E, 32 caracteres).')
    item = _refresh(conn, _locked(conn, item_id))
    excess = item['applied_cents'] - target_cents(item)
    if excess <= 0:
        raise conflict('nothing_to_return', 'Não há valor retido a devolver neste desconto.')
    if amount_cents != excess:
        raise conflict('amount_changed', 'O valor a devolver é diferente do informado.', current_amount_cents=excess)
    # Um Pix pode cobrir vários descontos da mesma pessoa, nunca de pessoas diferentes.
    conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 661))', (f'proof:{proof}',))
    if one(conn, """select 1 from payout_discount_events e join payout_discounts d on d.id=e.discount_id
                    where e.manual_proof=%s and coalesce(d.owner_user_id, d.streamer_id)<>%s limit 1""",
           (proof, item['owner_user_id'] or item['streamer_id'])):
        raise conflict('proof_in_use', 'Este comprovante já foi usado na devolução de outra pessoa.')
    item = _set(conn, item, applied_cents=item['applied_cents'] - excess)
    _event(conn, item['id'], 'returned', actor=by_user, cents=excess, manual_reason=reason, manual_proof=proof)
    audit_event(conn, 'payment.payout_discount_settled', 'payout_discounts', item['id'], reason=reason,
                details={'amount_cents': excess, 'proof': proof})
    return item


def preview(conn, kind: str, beneficiary_id, gross_cents: int) -> int:
    """Quanto o próximo repasse reteria (negativo: devolveria), sem gravar nada."""
    now = timeutil.now()
    items = [_advance(conn, i, now)[0] for i in _items(conn, kind, beneficiary_id)]
    return sum(cents for _, cents in plan(items, gross_cents))


def prepare(conn, kind: str, beneficiary_id, gross_cents: int) -> list[tuple]:
    """Movimentos deste repasse, com a pessoa travada até o fim da transação. Quem confere o líquido e quem
    grava usam esta mesma lista: líquido = bruto - soma. Registrar com `record` na mesma transação."""
    lock(conn, kind, beneficiary_id)
    now = timeutil.now()
    items = [_refresh(conn, i, now) for i in _items(conn, kind, beneficiary_id, for_update=True)]
    return plan(items, gross_cents)


def record(conn, moves: list[tuple], *, owner_payout_id=None, streamer_payout_id=None) -> int:
    """Grava os movimentos de `prepare` e devolve o total."""
    for item_id, cents in moves:
        conn.execute('update payout_discounts set applied_cents=applied_cents+%s where id=%s', (cents, item_id))
        _event(conn, item_id, 'applied' if cents > 0 else 'returned', cents=abs(cents),
               owner_payout_id=owner_payout_id, streamer_payout_id=streamer_payout_id)
        audit_event(conn, 'payment.payout_discount_applied', 'payout_discounts', item_id,
                    details={'amount_cents': cents})
    return sum(cents for _, cents in moves)


def apply(conn, kind: str, beneficiary_id, gross_cents: int) -> int:
    return record(conn, prepare(conn, kind, beneficiary_id, gross_cents))


def advance_due() -> int:
    """Job: confirma o que não foi contestado e libera o que passou do prazo de decisão. Repetível."""
    today = timeutil.now().astimezone(BRASILIA).date()
    with tx() as conn:
        # Só o que pode mudar: item parado no prazo não ocupa a vez dos outros.
        ids = [r['id'] for r in all_(conn, """select id from payout_discounts
            where portal_visible_at is not null and (
                  (status='pending_notice' and email_sent_at is not null)
               or (status='open' and contest_due < %s)
               or (status='contested' and (decision_due is null or decision_due < %s)))
            order by created_at""", (today, today))]
    changed = 0
    for item_id in ids:
        try:
            with tx() as conn:       # uma transação por item: uma falha não segura os demais
                item = _locked(conn, item_id)
                changed += _refresh(conn, item)['status'] != item['status']
        except Exception:
            log.exception('Falha ao atualizar o prazo do desconto %s', item_id)
    return changed


def pending_for_deletion(conn, user_id, streamer_ids: list) -> bool:
    """Contestação aberta ou valor retido que ainda volta à pessoa: a conta não pode ser excluída."""
    return bool(one(conn, """select 1 from payout_discounts d
        where (d.owner_user_id=%s or d.streamer_id=any(%s))
          and (d.status='contested' or d.applied_cents > case d.status
               when 'confirmed' then d.amount_cents when 'decided' then d.approved_cents else 0 end)
        limit 1""", (user_id, streamer_ids)))


_PUBLIC = '''d.id, d.beneficiary_kind, d.reservation_id, r.code reservation_code, d.reason, d.amount_cents,
    d.status, d.approved_cents, d.applied_cents, d.contest_due, d.contested_at, d.decision_due,
    d.decided_at, d.decision_text, d.portal_visible_at, d.created_at'''


def mine(conn, user_id) -> list[dict]:
    """O que a própria pessoa vê: só descontos já avisados no portal."""
    return all_(conn, f'''select {_PUBLIC},
            case when d.contested_by=%(user)s then d.contest_text end contest_text
        from payout_discounts d join reservations r on r.id=d.reservation_id
        where d.portal_visible_at is not null and {_MINE} order by d.created_at desc limit 200''', {'user': user_id})


def listing(conn) -> list[dict]:
    return all_(conn, f'''select {_PUBLIC}, d.owner_user_id, d.streamer_id, d.source_type, d.source_id,
               d.email_sent_at, d.contest_text, d.created_by, d.decided_by
        from payout_discounts d join reservations r on r.id=d.reservation_id
        order by d.created_at desc limit 500''')


def export_for_user(conn, user_id) -> list[dict]:
    """Portabilidade (LGPD): os descontos da própria pessoa, sem dados da equipe."""
    return all_(conn, f'''select d.reason, d.amount_cents, d.status, d.approved_cents, d.applied_cents,
        case when d.contested_by=%(user)s then d.contest_text end contest_text, d.decision_text, d.created_at
        from payout_discounts d where {_MINE}
        order by d.created_at''', {'user': user_id})


def scrub_user(conn, user_id) -> None:
    """Exclusão de conta: apaga o texto livre da pessoa; valores e histórico ficam (obrigação financeira)."""
    conn.execute('update payout_discounts set contest_text=null where contest_text is not null and contested_by=%s',
                 (user_id,))
