"""Cadastro de quem recebe repasse no Stripe (contas v2, SOMENTE modo teste). Card 597, pacote 2.

A pessoa é sempre um usuário do site: o proprietário de console ou o streamer (pela conta de proprietário
ligada a ele ou pelo e-mail confirmado). O link do Stripe só é entregue a ela, já autenticada: o Stripe pede
para nunca enviar esse link por e-mail. O lembrete por e-mail leva à página do site.

Vale só para quem está na lista de teste e com o Stripe escolhido no painel. Nada aqui move dinheiro."""
import logging
from datetime import timedelta

from ..config import settings
from ..core import timeutil
from ..core.db import all_, one, tx
from ..core.errors import AppError
from . import notifications, stripe_provider
from .stripe_provider import StripeProvider

log = logging.getLogger(__name__)
PAGE = '/recebimentos'
REMINDER_EVERY = timedelta(days=3)
MAX_REMINDERS = 5
SYNC_PENDING_EVERY = timedelta(hours=1)
SYNC_ACTIVE_EVERY = timedelta(days=1)

# Streamer → usuário que recebe: a conta de proprietário ligada a ele; sem ela, o e-mail confirmado.
_STREAMER_USER = """coalesce(s.owner_user_id, (select u.id from users u
    where lower(u.email)=lower(s.email) and u.email_verified_at is not null and u.status<>'deleted' limit 1))"""


def is_payee(conn, user_id) -> bool:
    return conn.execute(f"""select 1 from users u where u.id=%s and u.status<>'deleted' and (
            exists (select 1 from consoles c where c.owner_user_id=u.id and c.deleted_at is null)
            or exists (select 1 from streamers s where s.status<>'archived' and {_STREAMER_USER}=u.id))""",
                        (user_id,)).fetchone() is not None


def enabled_for(conn, user_id) -> bool:
    return (stripe_provider.configured() and stripe_provider.selected_for(conn, user_id)
            and is_payee(conn, user_id))


def view(conn, user_id) -> dict:
    if not enabled_for(conn, user_id):
        return {'enabled': False, 'status': None}
    row = one(conn, 'select status from stripe_accounts where user_id=%s', (user_id,))
    return {'enabled': True, 'status': row['status'] if row else 'pending'}


def account_ready(conn, user_id) -> bool:
    """Repasse pelo Stripe só para conta ativa (usado pelo repasse semanal, pacote 4)."""
    return conn.execute("select 1 from stripe_accounts where user_id=%s and status='active'",
                        (user_id,)).fetchone() is not None


def _require(conn, user_id) -> None:
    if not enabled_for(conn, user_id):
        raise AppError(404, 'stripe_onboarding_unavailable', 'Cadastro no Stripe indisponível para esta conta.')


def _create_account(user: dict) -> str:
    """Pré-preenche o que já temos; o resto (CPF, banco, termos, selfie) a própria pessoa informa no Stripe."""
    given, _, surname = (user['full_name'] or user['username']).strip().partition(' ')
    individual = {'given_name': given[:100], 'email': user['email']}
    if surname.strip():
        individual['surname'] = surname.strip()[:100]
    profile = {'product_description': 'Repasse do aluguel de jogos e consoles (Time de Fora)'}
    if settings.frontend_url.startswith('https://'):
        profile['business_url'] = settings.frontend_url
    account = StripeProvider().request_v2('POST', '/core/accounts', body={
        'contact_email': user['email'],
        'display_name': (user['full_name'] or user['username'])[:100],
        'dashboard': 'none',
        'defaults': {'responsibilities': {'fees_collector': 'stripe', 'losses_collector': 'stripe'},
                     'profile': profile},
        'configuration': {
            'recipient': {'capabilities': {'stripe_balance': {'stripe_transfers': {'requested': True}}}},
            'merchant': {'mcc': '7994', 'capabilities': {'card_payments': {'requested': True}}}},
        'identity': {'country': 'br', 'entity_type': 'individual', 'individual': individual},
        'metadata': {'user_id': str(user['id'])},
    }, idempotency_key=f"tdf-account:{user['id']}")
    account_id = str(account.get('id') or '')
    if not account_id.startswith('acct_'):
        raise AppError(502, 'stripe_error', 'O Stripe não devolveu a conta.')
    return account_id


def create_link(user_id) -> str:
    """Link novo do cadastro hospedado (vale poucos minutos); cria a conta na primeira vez."""
    with tx() as conn:
        _require(conn, user_id)
        conn.execute('insert into stripe_accounts(user_id) values (%s) on conflict (user_id) do nothing', (user_id,))
        row = one(conn, 'select account_id, status from stripe_accounts where user_id=%s', (user_id,))
        if row['status'] == 'active':   # conta pronta: uma sessão tomada não pode reabrir o cadastro
            raise AppError(409, 'stripe_onboarding_done', 'Seu cadastro no Stripe já está concluído.')
        user = one(conn, 'select id, email, full_name, username from users where id=%s', (user_id,))
    account_id = row['account_id']
    if not account_id:
        created = _create_account(user)
        with tx() as conn:
            account_id = one(conn, """update stripe_accounts set account_id=coalesce(account_id, %s), updated_at=%s
                                      where user_id=%s returning account_id""",
                             (created, timeutil.now(), user_id))['account_id']
    base = settings.frontend_url.rstrip('/') + PAGE
    link = StripeProvider().request_v2('POST', '/core/account_links', body={
        'account': account_id,
        'use_case': {'type': 'account_onboarding', 'account_onboarding': {
            'refresh_url': f'{base}?renovar=1', 'return_url': f'{base}?retorno=1'}}})
    url = str(link.get('url') or '')
    if not url.startswith('https://'):
        raise AppError(502, 'stripe_error', 'O Stripe não devolveu o endereço do cadastro.')
    return url


def _status(account: dict, previous: str, returned: bool) -> str:
    """Ativo = pode receber transferências. Restrito = já preencheu (ou já esteve ativo) e o Stripe ainda barra."""
    node = account
    for name in ('configuration', 'recipient', 'capabilities', 'stripe_balance', 'stripe_transfers'):
        node = (node or {}).get(name)
    capability = (node or {}).get('status')
    if capability == 'active':
        return 'active'
    if previous == 'active' or (returned and capability in ('restricted', 'unsupported')):
        return 'restricted'
    return 'pending'


def sync(user_id, returned: bool = False) -> str | None:
    """Relê a conta no Stripe. None quando a pessoa ainda não tem conta."""
    with tx() as conn:
        row = one(conn, 'select account_id, status, returned_at from stripe_accounts where user_id=%s', (user_id,))
    if not row or not row['account_id']:
        return None
    account = StripeProvider().request_v2('GET', f"/core/accounts/{row['account_id']}",
                                          params={'include': ['configuration.recipient', 'requirements']})
    now = timeutil.now()
    with tx() as conn:
        current = one(conn, 'select status, returned_at from stripe_accounts where user_id=%s for update', (user_id,))
        came_back = returned or current['returned_at'] is not None
        status = _status(account, current['status'], came_back)
        conn.execute("""update stripe_accounts set status=%s, returned_at=%s, last_synced_at=%s, updated_at=%s
                        where user_id=%s""",
                     (status, current['returned_at'] or (now if returned else None), now, now, user_id))
    return status


def sync_account(account_id: str) -> str:
    """Aviso `account.updated`: o corpo não decide nada, a conta é relida no Stripe."""
    with tx() as conn:
        row = one(conn, 'select user_id from stripe_accounts where account_id=%s', (account_id,))
    if not row:
        return 'ignored'
    sync(row['user_id'])
    return 'processed'


def sync_due(limit: int = 10) -> int:
    """Sem webhook (ou aviso perdido): pendentes a cada hora, ativas uma vez por dia."""
    if not stripe_provider.secret_key():
        return 0
    now = timeutil.now()
    with tx() as conn:
        rows = all_(conn, """select user_id from stripe_accounts where account_id is not null
                              and (last_synced_at is null or last_synced_at < case when status='active' then %s else %s end)
                              order by last_synced_at nulls first limit %s""",
                    (now - SYNC_ACTIVE_EVERY, now - SYNC_PENDING_EVERY, limit))
    done = 0
    for row in rows:
        try:
            sync(row['user_id'])
            done += 1
        except Exception as exc:   # uma conta com problema não trava as outras
            log.warning('Sincronização de conta Stripe falhou: %s', getattr(exc, 'code', type(exc).__name__))
            with tx() as conn:   # vai para o fim da fila
                conn.execute('update stripe_accounts set last_synced_at=%s where user_id=%s', (now, row['user_id']))
    return done


def send_reminders() -> int:
    """A cada 3 dias, no máximo 5 vezes, para quem ainda não está ativo (mesmo quem nem começou)."""
    if not stripe_provider.configured():
        return 0
    now, sent = timeutil.now(), 0
    for user_id in settings.stripe_test_user_ids:
        with tx() as conn:
            if not enabled_for(conn, user_id):
                continue
            conn.execute('insert into stripe_accounts(user_id) values (%s) on conflict (user_id) do nothing', (user_id,))
            row = one(conn, """update stripe_accounts set last_reminder_at=%s, reminder_count=reminder_count+1
                               where user_id=%s and status<>'active' and reminder_count<%s
                                 and (last_reminder_at is null or last_reminder_at <= %s)
                               returning reminder_count""",
                      (now, user_id, MAX_REMINDERS, now - REMINDER_EVERY))
            if row:
                notifications.notify(conn, user_id, 'stripe_onboarding_reminder', {},
                                     dedupe=f"stripe-onboarding:{user_id}:{row['reminder_count']}", link=PAGE)
                sent += 1
    return sent


def admin_listing(conn) -> dict:
    """Quem recebe e está na lista de teste; streamer sem conta no site aparece para a equipe avisar."""
    items = []
    listed = list(settings.stripe_test_user_ids)
    if listed:
        for row in all_(conn, """select u.id user_id, u.username, a.status, a.last_synced_at, a.last_reminder_at,
                                        a.reminder_count
                                   from users u left join stripe_accounts a on a.user_id=u.id
                                  where u.id = any(%s::uuid[]) order by u.username""", (listed,)):
            if is_payee(conn, row['user_id']):
                items.append({**row, 'status': row['status'] or 'pending'})
    for row in all_(conn, f"""select s.name from streamers s where s.status<>'archived' and {_STREAMER_USER} is null
                              order by s.name"""):
        items.append({'user_id': None, 'username': row['name'], 'status': 'no_site_account',
                      'last_synced_at': None, 'last_reminder_at': None, 'reminder_count': 0})
    return {'configured': stripe_provider.configured(), 'items': items}
