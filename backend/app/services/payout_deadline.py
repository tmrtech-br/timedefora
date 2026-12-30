"""Prazo compartilhado dos repasses, contado desde a aprovação."""
from datetime import timedelta

from .settings_store import get_settings, without_settings_snapshot


def delay(conn):
    with without_settings_snapshot():
        value = get_settings(conn)['payout_delay_days']
    if type(value) is not int or not 1 <= value <= 30:
        raise ValueError('Prazo de repasse inválido')
    return timedelta(days=value)


def lock(conn, *, exclusive=False):
    """Serializa alteração do prazo com decisões transacionais de repasse."""
    function = 'pg_advisory_xact_lock' if exclusive else 'pg_advisory_xact_lock_shared'
    conn.execute(f'select {function}(%s)', (598071,))


def notify_change(conn, previous, days, change_id):
    """Avisa no site e por e-mail as contas com repasse pendente."""
    from ..core.db import all_
    from . import notifications
    rows = all_(conn, """select distinct p.owner_user_id user_id from owner_payouts p
        where p.status in ('scheduled','waiting_destination','awaiting_manual','failed')
        union select distinct st.owner_user_id from owner_settlements st
        where st.status='eligible' and st.owner_cents > 0
        union select distinct sm.user_id from streamer_commissions st
        join streamers sm on sm.id=st.streamer_id
        where sm.user_id is not null and st.status in ('eligible','held') and st.amount_cents > 0""")
    for row in rows:
        uid = str(row['user_id'])
        notifications.notify(conn, uid, 'payout_delay_changed', {'aviso':
            f'O prazo mudou de {previous} para {days} dias após a aprovação do pagamento. '
            'Repasses pendentes são recalculados; a sessão deve estar encerrada sem incidente há pelo menos 24 horas.'},
            dedupe=f'payout_delay_changed:{change_id}:{uid}', link='/recebimentos')


def notify_terms_rollout(conn):
    """Enfileira o aviso inicial uma única vez após publicação explícita das duas candidatas."""
    from ..core.db import all_, one
    from . import notifications
    from psycopg.types.json import Jsonb

    lock(conn, exclusive=True)
    ready = one(conn, """select count(*) n from policy_documents
        where is_current and not requires_legal_review and
        ((kind='owner_terms' and version='2.4') or
         (kind='streamer_terms' and version='card598-v1'))""")
    if not ready or ready['n'] != 2:
        return
    marker = one(conn, """insert into global_settings(key,value) values ('card598_rollout_notified',%s)
        on conflict (key) do nothing returning key""", (Jsonb(True),))
    if not marker:
        return
    days = delay(conn).days
    recipients = all_(conn, """select distinct ra.user_id from role_assignments ra
        join roles r on r.id=ra.role_id where r.code='owner' and ra.revoked_at is null
        union select distinct s.user_id from streamers s where s.user_id is not null""")
    for row in recipients:
        uid = str(row['user_id'])
        notifications.notify(conn, uid, 'payout_delay_changed', {'aviso':
            f'Os termos de repasse foram atualizados. O prazo é de {days} dias após a aprovação do pagamento; '
            'repasses pendentes são recalculados e a sessão deve ter terminado sem incidente há pelo menos 24 horas. '
            'Consulte os termos atuais e registre seu aceite.'},
            dedupe=f'card598:rollout:{uid}', link='/recebimentos')
