"""Comissão retida por falta de dados de recebimento (card 656: o valor não expira mais).

O valor retido por cadastro incompleto continua devido: o streamer tem pelo menos 12 meses para reclamar e, depois,
vale só a prescrição legal, com o valor ainda no extrato. Nenhum código expira comissão. O estado `expired` existe
só como histórico da regra antiga (card 597), com a devolução pelo superadministrador.
"""
from __future__ import annotations

import logging

from psycopg.types.json import Jsonb

from ..core import timeutil
from ..core.db import all_, audit_event, one, tx
from ..core.errors import conflict, not_found
from . import notifications, owner_payouts, streamer_commissions, streamers

log = logging.getLogger(__name__)
EVENT = 'streamer_retention'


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


def has_pix(streamer: dict) -> bool:
    from ..routers.owner import _pix_key_ok
    return bool(_pix_key_ok(streamers._safe_pix_of(streamer['destination_enc'], context='coupon')))


def _lock_sales(conn, streamer_id, reservation_ids: list) -> dict:
    """Mesma ordem de trava do repasse: pagamento, cadastro, venda, comissão. É a ordem do
    lote semanal, que trava o pagamento antes de reservar o envio."""
    conn.execute('select id from payments where reservation_id = any(%s) order by id for update', (reservation_ids,))
    streamer = one(conn, 'select * from streamers where id=%s for no key update', (streamer_id,))
    for reservation_id in sorted(reservation_ids, key=str):
        streamer_commissions._lock_sale(conn, reservation_id)
    return streamer


def _resplit(conn, reservation_id) -> None:
    """A divisão do Stripe passa a refletir o novo estado: o que foi devolvido volta a ser do streamer."""
    from . import stripe_splits
    for row in all_(conn, '''select p.* from stripe_splits s join payments p on p.id=s.payment_id
                              where p.reservation_id=%s''', (reservation_id,)):
        stripe_splits._record(conn, row)


def expired_report(conn) -> dict:
    """Para o financeiro: histórico do que a regra antiga expirou."""
    items = all_(conn, f'''select st.id, st.streamer_id, sm.name streamer_name, r.code reservation_code,
            st.amount_cents, st.expired_at, st.expired_reason,
            {owner_payouts.TEST_ONLY_SETTLEMENT} is_test
        from streamer_commissions st join streamers sm on sm.id=st.streamer_id
        join reservations r on r.id=st.reservation_id
        where st.status='expired' order by st.expired_at desc, st.id''')
    return {'items': items, 'total_cents': sum(i['amount_cents'] for i in items if not i['is_test']),
            'test_total_cents': sum(i['amount_cents'] for i in items if i['is_test'])}


def restore(conn, commission_id, reason: str) -> dict:
    """Só superadministrador: devolve o valor expirado à retenção."""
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
