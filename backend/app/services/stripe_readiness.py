"""Verificação do recebedor Stripe em duas fases (card 597 P8).

A consulta externa nunca ocorre com a transação de publicação ou reserva aberta.
O token é revalidado sob trava e perde validade quando a conta é sincronizada.
"""
import logging
from uuid import uuid4
from ..core.db import one, tx
from ..core.errors import conflict
from ..config import settings
from . import owner_terms, stripe_accounts, stripe_provider
from .settings_store import get_settings, without_settings_snapshot

log = logging.getLogger(__name__)


def _unavailable(user_id):
    """Mantém reserva de console publicado quando há falha operacional, com aviso à equipe."""
    log.warning('Verificação Stripe indisponível para um recebedor de teste.')
    try:
        from . import notifications
        with tx() as conn:
            rows = conn.execute("""select distinct u.id from users u join role_assignments ra on ra.user_id=u.id
                and ra.revoked_at is null join roles r on r.id=ra.role_id and r.code='superadmin'
                where u.status='active' and u.deleted_at is null""").fetchall()
            for row in rows:
                notifications.notify(conn, str(row['id']), 'staff_incident',
                    {'incidente': 'Verificação Stripe indisponível', 'detalhe': 'Confira a configuração e a disponibilidade do Stripe de teste.'},
                    dedupe=f'stripe-unavailable:{row["id"]}:{uuid4().hex}', link='/admin/repasses')
    except Exception:
        log.error('Não foi possível registrar aviso de indisponibilidade Stripe.')
    return (str(user_id), None, None, 'unavailable', None)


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
        return _unavailable(user_id)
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
        log.warning('Falha ao consultar situação Stripe; detalhes omitidos para proteger credenciais.')
        return _unavailable(user_id)
    return None


def ready(conn, user_id, token):
    owner_terms.lock(conn)  # serializa com a alteração do parâmetro no painel
    if not required(conn, user_id):
        return True
    if not token or token[0] != str(user_id) or not stripe_provider.configured():
        return False
    row = one(conn, 'select account_id, status, last_synced_at, xmin::text as version from stripe_accounts where user_id=%s for share', (user_id,))
    return bool(row and row['status'] == 'active' and token[3] == 'active' and row['account_id'] == token[1])


def booking_ready(conn, user_id, token):
    """A ativação não bloqueia contas pendentes ou ausentes de consoles já publicados."""
    owner_terms.lock(conn)
    if not required(conn, user_id):
        return True
    if not token or token[0] != str(user_id):
        return False
    row = one(conn, 'select account_id, status, last_synced_at, xmin::text as version from stripe_accounts where user_id=%s for share', (user_id,))
    if token[3] == 'unavailable':
        return not row or row['status'] != 'restricted'
    if token[3] == 'missing':
        return bool(row and not row['account_id'] and row['status'] != 'restricted')
    return bool(row and token[3] in ('pending', 'active') and row['status'] in ('pending', 'active')
                and row['account_id'] == token[1])


def require(conn, user_id, token):
    if token and token[3] == 'unavailable' and required(conn, user_id):
        raise conflict('stripe_unavailable', 'A verificação Stripe está indisponível. Tente novamente mais tarde.')
    if not ready(conn, user_id, token):
        raise conflict('stripe_account_required', 'Conclua o cadastro Stripe e ative a conta em Recebimentos. '
                       'Se já concluiu, tente novamente quando o Stripe estiver disponível.')


def streamer_user(conn, streamer_id):
    row = one(conn, f'select {stripe_accounts._STREAMER_USER} as user_id from streamers s where s.id=%s', (streamer_id,))
    return row['user_id'] if row else None


def resolve_streamer_user(conn, owner_id, email):
    row = one(conn, """select coalesce(%s::uuid, (select u.id from users u where lower(u.email)=lower(%s)
                     and u.email_verified_at is not null and u.status<>'deleted' limit 1)) as user_id""", (owner_id, email))
    return row['user_id'] if row else None


def prepare_game(game_id, console_id=None):
    from . import scheduling
    with tx() as conn:
        candidates = scheduling.eligible_consoles(conn, game_id, console_id)
    return {str(uid): prepare(uid) for uid in {row['owner_user_id'] for row in candidates if row['owner_user_id']}}
