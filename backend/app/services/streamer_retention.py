"""Card 597 S1b: comissão retida por falta de conta de recebimento expira.

Só expira o que está parado por causa do cadastro de quem recebe: sem chave Pix ou, em venda pelo Stripe, sem
conta vinculada e ativa. Retenção por incidente, antifraude, estorno ou divergência não conta. Nenhum dinheiro é
movido: o valor apenas deixa de ser devido e fica com a plataforma (estado `expired`).

Só expira de quem aceitou a versão vigente dos termos com o prazo em vigor escrito nela. Quem nunca aceitou (ou
não tem conta vinculada) não perde nada. Ligar ou mudar o prazo publica versão nova, que precisa de novo aceite.

Prazo: conta do que for mais recente entre a data em que a comissão ficaria pagável se o cadastro estivesse
completo, a última vez em que o cadastro esteve completo (ou em que um superadministrador devolveu o valor), a data
em que o prazo foi ligado ou mudado (nunca é retroativo) e a data do aceite. Nada expira sem o último aviso, dado
até 7 dias antes, já com o prazo atual.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx
from ..core.errors import conflict, not_found
from . import legal, notifications, owner_payouts, streamer_commissions, streamer_terms, streamers
from .settings_store import get_settings

log = logging.getLogger(__name__)
DAYS_KEY = 'streamer_retained_expiry_days'
SINCE_KEY = 'streamer_retained_expiry_since'    # quando o prazo atual passou a valer; só o sistema grava
TEST_KEY = 'streamer_retained_expiry_test'
NOTICE_MARKS = (30, 60)           # além do último aviso, 7 dias antes
FINAL_NOTICE_DAYS = 7
REASON = 'Cadastro de recebimento não configurado no prazo de {days} dias.'
EVENT = 'streamer_retention'


def _store_since(conn, user_id=None) -> None:
    conn.execute('''insert into global_settings(key,value,updated_by) values (%s,%s,%s)
        on conflict (key) do update set value=excluded.value, updated_by=excluded.updated_by''',
        (SINCE_KEY, Jsonb(timeutil.now().isoformat()), user_id))


def _next_version(conn) -> str:
    used = {r['version'] for r in all_(conn, "select version from policy_documents where kind='streamer_terms'")}
    current = one(conn, "select version from policy_documents where kind='streamer_terms' and is_current")['version']
    major, _, minor = current.partition('.')
    number = int(minor) + 1 if minor.isdigit() else 1
    while f'{major}.{number}' in used:
        number += 1
    return f'{major}.{number}'


def on_days_changed(conn, user_id, previous: int) -> None:
    """Ligar, mudar ou desligar o prazo: reinicia a contagem e agenda versão nova dos termos (aviso com a data e
    novo aceite a partir dela). Até lá a vigente continua mostrando o prazo anterior. O texto é o mesmo; o prazo
    entra por `{retencao_streamer}` e fica gravado em cada aceite."""
    _store_since(conn, user_id)
    streamer_terms.lock(conn)
    streamer_terms.promote(conn)
    current = one(conn, """select * from policy_documents where kind='streamer_terms' and is_current for update""")
    if not current:
        return
    source = streamer_terms.pending(conn) or current      # texto já anunciado não se perde
    if current['frozen_retention_days'] is None:
        conn.execute('update policy_documents set frozen_retention_days=%s where id=%s', (previous, current['id']))
    row = insert(conn, 'policy_documents', {
        'kind': source['kind'], 'version': _next_version(conn), 'title': source['title'], 'body': source['body'],
        'is_current': False, 'requires_legal_review': source['requires_legal_review']})
    streamer_terms.publish(conn, row['id'], user_id,
                           change=' O prazo para o valor retido por cadastro incompleto foi alterado.')


ADULT_CLAUSE = 'A parceria é exclusiva para pessoas com 18 anos ou mais.'   # o mesmo da migração 146
ADULT_NOTICE_KEY = 'streamer_terms_adult_notified'


def announce_adult_terms() -> int:
    """Card 601: a versão dos Termos com a regra dos 18 anos vem por migração; avisa os vinculados uma vez."""
    with tx() as conn:
        doc = one(conn, """select version from policy_documents where kind='streamer_terms' and is_current
            and strpos(body, %s) > 0""", (ADULT_CLAUSE,))
        if not doc or not one(conn, '''insert into global_settings(key, value) values (%s, %s)
                on conflict (key) do nothing returning key''', (ADULT_NOTICE_KEY, Jsonb(doc['version']))):
            return 0
        # Quem já tinha aceitado uma versão anterior; quem nunca aceitou lê a regra no primeiro aceite.
        rows = all_(conn, '''select distinct s.user_id from streamers s
            join policy_acceptances a on a.user_id=s.user_id and a.context='streamer_enrollment'
            join policy_documents d on d.id=a.policy_id and d.kind='streamer_terms' and not d.is_current
            where s.user_id is not null''')
        for row in rows:
            notifications.notify(conn, str(row['user_id']), EVENT, {'aviso':
                                 'Os termos do streamer mudaram: a parceria passa a ser exclusiva para pessoas com 18 '
                                 'anos ou mais. Leia e aceite a nova versão na página do streamer.'},
                                 dedupe=f"{EVENT}:terms:{doc['version']}:{row['user_id']}", link='/streamer')
    return len(rows)


def _accepted_with_rule(conn, user_id, rule: str):
    """Quando a pessoa aceitou a versão vigente com ESTE prazo escrito (None: não aceitou)."""
    row = one(conn, '''select min(a.accepted_at) at from policy_acceptances a
        join policy_documents d on d.id=a.policy_id and d.kind='streamer_terms' and d.is_current
        where a.user_id=%s and a.context='streamer_enrollment' and strpos(a.details->>'body', %s) > 0''',
        (user_id, rule))
    return row['at']


def _unreadable_pix(streamer: dict) -> bool:
    """Há chave gravada que não decifra: problema nosso (chave de cifra), não do streamer."""
    if not streamer['destination_enc']:
        return False
    try:
        security.decrypt(streamer['destination_enc'])
        return False
    except Exception:
        log.warning('Chave Pix ilegível no cadastro %s; nada expira até conferir.', streamer['id'])
        return True


def _marks(days: int) -> tuple[list[int], int]:
    """(marcos em dias, antecedência do último aviso)."""
    grace = min(FINAL_NOTICE_DAYS, days)
    final = days - grace
    return sorted({m for m in NOTICE_MARKS if m < final} | {final}), grace


def _scope(include_test: bool) -> str:
    """Comissões que podem expirar. Alias `st`. Teste só entra se o dono ligar."""
    test = f' or {owner_payouts.TEST_ONLY_SETTLEMENT}' if include_test else ''
    return f'''st.status='eligible' and st.amount_cents>0 and (({streamers.PAYABLE}){test})
        and not {streamers._REFUND_IN_FLIGHT}
        and not exists (select 1 from stripe_transfers t join payments tp on tp.id=t.payment_id
                        where tp.reservation_id=st.reservation_id and t.streamer_cents>0
                          and t.status in ('sending', 'created', 'offset'))
        and not exists (select 1 from stripe_divergences d join payments dp on dp.id=d.payment_id
                        where dp.reservation_id=st.reservation_id and d.resolved_at is null)'''


def _stripe_payment(conn, reservation_id):
    return one(conn, '''select * from payments
        where reservation_id=%s and provider='stripe' and not is_duplicate and status='approved' ''',
               (reservation_id,))


# Retenções da venda que não são do cadastro do streamer (a plataforma ou o proprietário precisam agir).
_PLATFORM_HOLDS = ('sem_apuracao', 'apuracao_retida', 'donos_diferentes', 'estorno_pendente',
                   'venda_nao_cobre', 'transferencia_divergente')


def _platform_hold(conn, payment) -> bool:
    """A venda está parada por algo que o cadastro do streamer não resolve (conferido agora, não no último lote)."""
    from . import stripe_splits
    return bool(payment) and bool(set(stripe_splits._compute(conn, payment)['holds']) & set(_PLATFORM_HOLDS))


def has_pix(streamer: dict) -> bool:
    from ..routers.owner import _pix_key_ok
    return bool(_pix_key_ok(streamers._safe_pix_of(streamer['destination_enc'], context='coupon')))


def _missing(conn, streamer: dict, payment) -> str | None:
    """O que falta no cadastro para esta venda ser paga (None: nada)."""
    from . import stripe_accounts
    missing = []
    if not has_pix(streamer):
        missing.append('cadastrar a chave Pix nas configurações bancárias do portal')
    if payment:
        user_id = streamer['user_id']
        if user_id and not stripe_accounts.enabled_for(conn, user_id):
            return ' e '.join(missing) or None      # fora do teste do Stripe: não há conta que ele possa criar
        if not user_id:
            missing.append('vincular a sua conta com o código de convite')
        elif not stripe_accounts.account_ready(conn, user_id):
            missing.append('ativar a conta de recebimento no Stripe')
    return ' e '.join(missing) or None


def _lock_sales(conn, streamer_id, reservation_ids: list) -> dict:
    """Mesma ordem de trava do repasse: pagamento, cadastro, venda, comissão. O lote semanal trava o pagamento
    antes de reservar o envio, então nunca paga o que esta transação expira (nem o contrário)."""
    conn.execute('select id from payments where reservation_id = any(%s) order by id for update', (reservation_ids,))
    streamer = one(conn, 'select * from streamers where id=%s for no key update', (streamer_id,))
    for reservation_id in sorted(reservation_ids, key=str):
        streamer_commissions._lock_sale(conn, reservation_id)
    return streamer


def _resplit(conn, reservation_id) -> None:
    """A divisão do Stripe passa a refletir o novo estado: o que expirou fica na parte da plataforma."""
    from . import stripe_splits
    for row in all_(conn, '''select p.* from stripe_splits s join payments p on p.id=s.payment_id
                              where p.reservation_id=%s''', (reservation_id,)):
        stripe_splits._record(conn, row)


def _expire(conn, commission: dict, days: int, now) -> None:
    conn.execute('''update streamer_commissions set status='expired', expired_at=%s, expired_reason=%s,
                    version=version+1 where id=%s''', (now, REASON.format(days=days), commission['id']))
    # Linhas só "retidas" do Stripe deixam de representar dinheiro a enviar.
    held = """from stripe_transfers t using payments p where p.id=t.payment_id and p.reservation_id=%s
              and t.status='held' and t.streamer_cents>0"""
    conn.execute(f'delete {held} and t.owner_cents=0', (commission['reservation_id'],))
    conn.execute('''update stripe_transfers t set streamer_cents=0 from payments p where p.id=t.payment_id
                    and p.reservation_id=%s and t.status='held' and t.owner_cents>0''', (commission['reservation_id'],))
    _resplit(conn, commission['reservation_id'])
    audit_event(conn, 'streamer.commission_expired', 'streamer_commissions', commission['id'],
                reason=REASON.format(days=days),
                details={'streamer_id': str(commission['streamer_id']), 'amount_cents': commission['amount_cents'],
                         'kept_by': 'platform'})


def _tell(conn, streamer: dict, message: str, dedupe: str) -> None:
    """Aviso no site e por e-mail à conta vinculada (só de quem tem conta algo pode expirar)."""
    notifications.notify(conn, str(streamer['user_id']), EVENT, {'aviso': message}, dedupe=dedupe,
                         link='/streamer')


def _streamer_run(conn, streamer_id, reservation_ids: list, days: int, since, include_test: bool, now) -> int:
    streamer = _lock_sales(conn, streamer_id, reservation_ids)
    if not streamer or not streamer['user_id'] or _unreadable_pix(streamer):
        return 0
    accepted = _accepted_with_rule(conn, streamer['user_id'],
                                   legal.streamer_retention_rule({DAYS_KEY: days}))
    if not accepted:
        return 0      # quem não aceitou o texto com este prazo não perde nada
    rows = all_(conn, f'''select st.*, gs.ended_at, rs.streamer_payout_days, {streamers._PAID_AT} paid_at,
            exists (select 1 from payments p where p.reservation_id=st.reservation_id and not p.is_duplicate
                    and p.status in ('approved','refunded','charged_back') and p.approved_at is null
                    and rs.streamer_payout_days is not null) missing_approval
        from streamer_commissions st
        join game_sessions gs on gs.id=st.session_id
        join reservations rs on rs.id=st.reservation_id
        where st.streamer_id=%s and st.reservation_id = any(%s) and {_scope(include_test)}
        order by st.id for update of st''', (streamer_id, reservation_ids))
    marks, grace = _marks(days)
    final = days - grace
    warn: dict[int, list] = {}
    expired = []
    for row in rows:
        if row['missing_approval']:
            continue  # não inventa marco para pagamento sem data de aprovação
        payment = _stripe_payment(conn, row['reservation_id'])
        missing = None if _platform_hold(conn, payment) else _missing(conn, streamer, payment)
        if not missing:       # completo, ou parado em análise: o prazo não corre
            conn.execute('update streamer_commissions set retention_reset_at=%s where id=%s', (now, row['id']))
            continue
        payable = [row['eligible_since'] or row['created_at'], row['ended_at'] + owner_payouts.PAYOUT_DELAY]
        if row['paid_at']:     # o prazo de 7 dias vale para as duas vias de repasse
            payable.append(row['paid_at'] + timedelta(days=row['streamer_payout_days'] or 7))
        start = max(payable + [since, accepted] + ([row['retention_reset_at']] if row['retention_reset_at'] else []))
        if start > now:
            continue
        age = now - start
        due = [m for m in marks if age >= timedelta(days=m)]
        if not due:
            continue
        sent = {n['mark']: n['sent_at'] for n in all_(conn, '''select mark, sent_at from streamer_retention_notices
                    where commission_id=%s and cycle=%s and sent_at>=%s''', (row['id'], start, since))}
        if final in sent and age >= timedelta(days=days) and sent[final] <= now - timedelta(days=grace):
            _expire(conn, row, days, now)
            expired.append(row)
            continue
        if due[-1] not in sent:
            left = max((start + timedelta(days=days) - now).days, grace if due[-1] == final else 0)
            warn.setdefault(due[-1], []).append((row, left, missing))
        for mark in due:     # marcos atrasados contam como dados: sai um aviso só
            conn.execute('''insert into streamer_retention_notices(commission_id, cycle, mark, sent_at)
                            values (%s,%s,%s,%s) on conflict (commission_id, cycle, mark)
                            do update set sent_at=excluded.sent_at
                            where streamer_retention_notices.sent_at < %s''', (row['id'], start, mark, now, since))
    for mark, items in warn.items():
        total = sum(row['amount_cents'] for row, _, _ in items)
        left = min(left for _, left, _ in items)
        todo = ' e '.join(sorted({missing for _, _, missing in items}))
        _tell(conn, streamer,
              f'Você tem {timeutil.money(total)} em comissão retida por cadastro incompleto. Para receber, é preciso '
              f'{todo}. Se isso não for feito em {left} dias, o valor deixa de ser devido e fica com o Time de Fora.',
              dedupe=f"{EVENT}:{streamer_id}:{mark}:{min(str(row['id']) for row, _, _ in items)}:{now.date()}")
    if expired:
        total = sum(row['amount_cents'] for row in expired)
        _tell(conn, streamer,
              f'{timeutil.money(total)} em comissão retida deixou de ser devido porque o cadastro de recebimento não '
              f'foi completado em {days} dias. Se você acha que houve engano, fale com o suporte.',
              dedupe=f"{EVENT}:{streamer_id}:expired:{min(str(row['id']) for row in expired)}:{now.date()}")
    return len(expired)


def run() -> int:
    """Avisos e expiração. Repetir não duplica aviso nem expira duas vezes."""
    with tx() as conn:
        streamer_terms.promote(conn)
        settings = get_settings(conn)
        days, include_test = int(settings.get(DAYS_KEY) or 0), settings.get(TEST_KEY) is True
        if days <= 0:
            return 0
        if not settings.get(SINCE_KEY):      # ligado sem passar pela tela: a contagem começa agora
            _store_since(conn)
            return 0
        since = datetime.fromisoformat(settings[SINCE_KEY])
        # Venda parada em análise (estorno em andamento ou divergência): o tempo parado não conta.
        conn.execute(f'''update streamer_commissions st set retention_reset_at=%s
            where st.status='eligible' and ({streamers._REFUND_IN_FLIGHT} or exists (select 1
                from stripe_divergences d join payments dp on dp.id=d.payment_id
                where dp.reservation_id=st.reservation_id and d.resolved_at is null))''', (timeutil.now(),))
        pending: dict = {}
        for row in all_(conn, f'''select st.streamer_id, st.reservation_id from streamer_commissions st
                                   where {_scope(include_test)}'''):
            pending.setdefault(row['streamer_id'], []).append(row['reservation_id'])
    expired = 0
    for streamer_id, reservation_ids in pending.items():
        try:
            with tx() as conn:
                expired += _streamer_run(conn, streamer_id, reservation_ids, days, since, include_test, timeutil.now())
        except Exception as exc:     # um cadastro com problema não trava os demais
            log.warning('Expiração de comissão do streamer %s falhou: %s', streamer_id, type(exc).__name__)
    return expired


_last_run = None


def run_due() -> int:
    """Worker: basta uma vez por hora."""
    global _last_run
    now = timeutil.now()
    if _last_run and timedelta(0) <= now - _last_run < timedelta(hours=1):
        return 0
    _last_run = now
    return run()


def at_risk(conn, streamer_id) -> dict:
    """Para o portal do streamer: quanto está com prazo correndo e quando o primeiro valor pode expirar."""
    settings = get_settings(conn)
    days, since = int(settings.get(DAYS_KEY) or 0), settings.get(SINCE_KEY)
    if not days or not since:
        return {'days': streamer_terms.effective_retention_days(conn), 'cents': 0, 'expires_at': None}
    marks, grace = _marks(days)
    rows = all_(conn, '''select st.amount_cents, n.cycle,
            (select sent_at from streamer_retention_notices f
              where f.commission_id=st.id and f.cycle=n.cycle and f.mark=%(final)s) final_sent
        from streamer_commissions st
        join lateral (select max(cycle) cycle from streamer_retention_notices
                       where commission_id=st.id and sent_at>=%(since)s) n
          on n.cycle is not null and n.cycle >= coalesce(st.retention_reset_at, n.cycle)
        where st.streamer_id=%(id)s and st.status='eligible' ''',
        {'final': days - grace, 'since': datetime.fromisoformat(since), 'id': streamer_id})
    # Aviso atrasado empurra a data: nunca antes de 7 dias depois do último aviso.
    dates = [max(r['cycle'] + timedelta(days=days),
                 (r['final_sent'] or r['cycle']) + timedelta(days=grace)) for r in rows]
    return {'days': streamer_terms.effective_retention_days(conn), 'cents': sum(r['amount_cents'] for r in rows), 'expires_at': min(dates, default=None)}


def expired_report(conn) -> dict:
    """Para o financeiro: o que deixou de ser devido e ficou com a plataforma."""
    items = all_(conn, f'''select st.id, st.streamer_id, sm.name streamer_name, r.code reservation_code,
            st.amount_cents, st.expired_at, st.expired_reason,
            {owner_payouts.TEST_ONLY_SETTLEMENT} is_test
        from streamer_commissions st join streamers sm on sm.id=st.streamer_id
        join reservations r on r.id=st.reservation_id
        where st.status='expired' order by st.expired_at desc, st.id''')
    return {'items': items, 'total_cents': sum(i['amount_cents'] for i in items if not i['is_test']),
            'test_total_cents': sum(i['amount_cents'] for i in items if i['is_test'])}


def restore(conn, commission_id, reason: str) -> dict:
    """Só superadministrador: devolve o valor expirado à retenção e reinicia o prazo."""
    lookup = one(conn, 'select reservation_id, streamer_id from streamer_commissions where id=%s', (commission_id,))
    if not lookup:
        raise not_found('Comissão não encontrada.')
    _lock_sales(conn, lookup['streamer_id'], [lookup['reservation_id']])
    row = one(conn, 'select * from streamer_commissions where id=%s for update', (commission_id,))
    if row['status'] != 'expired':
        raise conflict('commission_not_expired', 'Somente comissões expiradas podem ser devolvidas.')
    now = timeutil.now()
    conn.execute('''update streamer_commissions set status='eligible', expired_at=null, expired_reason=null,
                    retention_reset_at=%s, version=version+1 where id=%s''', (now, row['id']))
    audit_event(conn, 'streamer.commission_restored', 'streamer_commissions', row['id'], reason=reason,
                details={'amount_cents': row['amount_cents']})
    streamer_commissions.refresh(conn, row['reservation_id'])      # estorno ocorrido no meio tempo aparece
    _resplit(conn, row['reservation_id'])
    return {'ok': True}
