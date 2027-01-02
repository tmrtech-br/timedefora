"""Card 585: lembrete de repasse a efetuar. Só leitura: não paga, não libera e não muda nada."""
from datetime import timedelta

from ..core import timeutil
from ..core.db import one
from . import owner_payouts, payout_deadline, streamers

# A carência de 24 h (owner_payouts.PAYOUT_DELAY) abre o aviso; passado este prazo do fim da sessão, ele é urgente.
URGENT_AFTER = timedelta(hours=36)
# Prazo do repasse mais antigo: 48 h corridas após o fim da sessão. O texto do termo (`owner_payout_sla_text`)
# é livre e fala em dias úteis; não há regra de dia útil no código.
DEADLINE = timedelta(hours=48)


def summary(conn, include_owners: bool = True) -> dict:
    """Só o que o admin consegue pagar agora, pelo mesmo critério de `mark_paid` e `streamers.pay`."""
    now = timeutil.now()
    cutoff = now - owner_payouts.PAYOUT_DELAY
    owners = one(conn, f'''
        select count(*) n, coalesce(sum(p.amount_cents), 0) cents,
               min(greatest((case when st.origin='late_cancel' then st.reference_at else s.ended_at end), (select max(coalesce(pm.approved_at, p.created_at)) + {payout_deadline.DAYS_SQL} * interval '1 day' - interval '24 hours'
                   from payments pm join reservations rs on rs.id=pm.reservation_id
                   where pm.reservation_id=st.reservation_id and not pm.is_duplicate and pm.status='approved'
                   ))) oldest
        from owner_payouts p join owner_settlements st on st.id=p.settlement_id left join game_sessions s on s.id=st.session_id
        where p.status in ('scheduled','awaiting_manual','failed')
          and st.status='eligible' and st.owner_cents=p.amount_cents
          and (case when st.origin='late_cancel' then st.reference_at else s.ended_at end) <= %s and {owner_payouts.PAYABLE_SETTLEMENT} and {owner_payouts.MATURE_PAYMENT}
          and exists (select 1 from owner_payout_destinations d where d.user_id=p.owner_user_id)''', (cutoff, now))
    if not include_owners:  # sem o menu Repasses: nem valor, nem faixa dos proprietários
        owners = {'n': 0, 'cents': 0, 'oldest': None}
    # Um repasse de streamer quita todas as comissões liberadas dele: conta por streamer.
    creators = one(conn, f'''
        select count(distinct st.streamer_id) n, coalesce(sum(st.amount_cents), 0) cents,
               -- A comissão usa o prazo salvo na venda; o atraso conta de quando ela pôde ser paga.
               min(greatest((case when st.origin='late_cancel' then st.reference_at else s.ended_at end), {streamers._PAID_AT} +
                   (select {payout_deadline.DAYS_SQL} * interval '1 day' - interval '24 hours'
                    from reservations rs where rs.id=st.reservation_id))) oldest
        from streamer_commissions st left join game_sessions s on s.id=st.session_id
        join streamers sm on sm.id=st.streamer_id
        where sm.destination_enc is not null and sm.payout_blocked_at is null and {streamers._AVAILABLE}''',
        streamers._deadlines(conn))
    oldest = min((row['oldest'] for row in (owners, creators) if row['oldest']), default=None)
    level = None if oldest is None else 'urgent' if oldest <= now - URGENT_AFTER else 'due'
    minutes_left = None if oldest is None else int((oldest + DEADLINE - now).total_seconds() // 60)
    return {'level': level, 'minutes_left': minutes_left,
            'owners': {'count': owners['n'], 'cents': owners['cents']},
            'streamers': {'count': creators['n'], 'cents': creators['cents']}}
