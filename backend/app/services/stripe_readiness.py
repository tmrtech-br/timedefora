"""Verificação do recebedor Stripe em duas fases (card 597 P8).

A consulta externa nunca ocorre com a transação de publicação ou reserva aberta.
O token é revalidado sob trava e perde validade quando a conta é sincronizada.
"""
from ..core.db import one, tx
from ..core.errors import conflict
from ..config import settings
from . import owner_terms, stripe_accounts, stripe_provider
from .settings_store import get_settings, without_settings_snapshot


def required(conn, user_id):
    if not user_id or str(user_id) not in settings.stripe_test_user_ids:
        return False
    with without_settings_snapshot():
        return (get_settings(conn).get('stripe_required_to_publish') is True
                and stripe_provider.selected_for(conn, user_id))


def prepare(user_id):
    """Retorna token da leitura; erro externo ou conta ausente falham fechados."""
    if not user_id or str(user_id) not in settings.stripe_test_user_ids:
        return None
    with tx() as conn:
        needed = required(conn, user_id)
    if not needed:
        return None
    if not stripe_provider.configured():
        return None
    try:
        # Materializa a linha para que até a ausência de conta possa ser travada
        # e revalidada contra um vínculo concorrente.
        with tx() as conn:
            conn.execute('insert into stripe_accounts(user_id) values (%s) on conflict (user_id) do nothing', (user_id,))
        status = stripe_accounts.sync(user_id)
        with tx() as conn:
            row = one(conn, 'select account_id, status, last_synced_at, xmin::text as version from stripe_accounts where user_id=%s', (user_id,))
        if status is None and row and not row['account_id'] and row['status'] != 'restricted':
            return (str(user_id), None, None, 'missing', row['version'])
        if row and row['status'] == status and row['account_id'] and row['last_synced_at']:
            return (str(user_id), row['account_id'], row['last_synced_at'], status, row['version'])
    except Exception:
        # Falhas do provedor e indisponibilidade devem impedir a operação.
        return None
    return None


def ready(conn, user_id, token):
    owner_terms.lock(conn)  # serializa com a alteração do parâmetro no painel
    if not required(conn, user_id):
        return True
    if not token or token[0] != str(user_id) or not stripe_provider.configured():
        return False
    row = one(conn, 'select account_id, status, last_synced_at, xmin::text as version from stripe_accounts where user_id=%s for share', (user_id,))
    return bool(row and row['status'] == 'active' and token[3] == 'active' and row['account_id'] == token[1]
                and row['last_synced_at'] == token[2] and row['version'] == token[4])


def booking_ready(conn, user_id, token):
    """A ativação não bloqueia contas pendentes ou ausentes de consoles já publicados."""
    owner_terms.lock(conn)
    if not required(conn, user_id):
        return True
    if not token or token[0] != str(user_id) or not stripe_provider.configured():
        return False
    row = one(conn, 'select account_id, status, last_synced_at, xmin::text as version from stripe_accounts where user_id=%s for share', (user_id,))
    if token[3] == 'missing':
        return bool(row and not row['account_id'] and row['version'] == token[4])
    return bool(row and token[3] in ('pending', 'active') and row['status'] == token[3]
                and row['account_id'] == token[1] and row['last_synced_at'] == token[2] and row['version'] == token[4])


def require(conn, user_id, token):
    if not ready(conn, user_id, token):
        raise conflict('stripe_account_required', 'Conclua o cadastro Stripe e ative a conta em Recebimentos. '
                       'Se já concluiu, tente novamente quando o Stripe estiver disponível.')


def streamer_user(conn, streamer_id):
    row = one(conn, f'select {stripe_accounts._STREAMER_USER} as user_id from streamers s where s.id=%s', (streamer_id,))
    return row['user_id'] if row else None
