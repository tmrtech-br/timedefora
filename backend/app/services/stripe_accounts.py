"""Cadastro de quem recebe repasse no Stripe (contas v2, SOMENTE modo teste). Card 597, pacote 2.

A pessoa é sempre um usuário do site: o proprietário de console ou o streamer (pela conta de proprietário
ligada a ele ou pelo e-mail confirmado). O link do Stripe só é entregue a ela, já autenticada: o Stripe pede
para nunca enviar esse link por e-mail. O lembrete por e-mail leva à página do site.

Vale só para quem está na lista de teste e com o Stripe escolhido no painel. Nada aqui move dinheiro."""
import logging
from datetime import timedelta
from uuid import uuid4

from ..config import settings
from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx
from ..core.errors import AppError
from . import notifications, stripe_provider
from .stripe_provider import StripeProvider

log = logging.getLogger(__name__)
PAGE = '/recebimentos'
REMINDER_EVERY = timedelta(days=3)
MAX_REMINDERS = 5
SYNC_PENDING_EVERY = timedelta(hours=1)
SYNC_ACTIVE_EVERY = timedelta(days=1)

CODE_TTL = timedelta(minutes=5)
_CODE_PREFIX = 'stripe-onboarding:'   # nenhum código de outra ação (senha, Pix) serve aqui, nem o contrário

# Streamer → usuário que recebe (alias `s` = streamers). Regra ÚNICA: a conta que aceitou o convite
# (`streamers.user_id`). E-mail e conta de proprietário do cadastro não definem quem recebe.
# Conta excluída (pelo titular ou pelo admin, que só grava `deleted_at`) nunca é recebedora.
_STREAMER_USER = """(select u.id from users u where u.id=s.user_id and u.deleted_at is null and u.status<>'deleted')"""

# Alias `s` = streamers. Arquivado só continua recebedor enquanto houver comissão retida ou ainda não enviada.
# A comissão enviada pelo Stripe segue 'eligible', por isso a transferência também é conferida.
_STREAMER_RECEIVES = """(s.status<>'archived' or exists (select 1 from streamer_commissions sc
    where sc.streamer_id=s.id and sc.amount_cents>0 and (sc.status='held' or (sc.status='eligible'
      and not exists (select 1 from stripe_transfers t join payments p on p.id=t.payment_id
          where p.reservation_id=sc.reservation_id and t.streamer_cents>0 and t.status in ('created','offset'))))))"""


def is_payee(conn, user_id) -> bool:
    return conn.execute(f"""select 1 from users u where u.id=%s and u.deleted_at is null and u.status<>'deleted' and (
            exists (select 1 from role_assignments ra join roles r on r.id=ra.role_id and r.code='owner'
                      where ra.user_id=u.id and ra.revoked_at is null)
            or exists (select 1 from consoles c where c.owner_user_id=u.id and c.deleted_at is null)
            or exists (select 1 from streamers s where {_STREAMER_RECEIVES} and {_STREAMER_USER}=u.id))""",
                        (user_id,)).fetchone() is not None


def enabled_for(conn, user_id) -> bool:
    return (stripe_provider.configured() and stripe_provider.selected_for(conn, user_id)
            and is_payee(conn, user_id))


def view(conn, user_id) -> dict:
    if not enabled_for(conn, user_id):
        from . import stripe_readiness
        result = {'enabled': False, 'status': None}
        if stripe_readiness.required(conn, user_id):
            result['required'] = True
        return result
    row = one(conn, 'select status from stripe_accounts where user_id=%s', (user_id,))
    result = {'enabled': True, 'status': row['status'] if row else 'pending'}
    from . import streamer_link
    if streamer_link.terms_pending(conn, user_id):
        result['streamer_terms_required'] = True
    from . import streamer_retention
    streamer = one(conn, "select destination_enc from streamers where user_id=%s and status<>'archived'", (user_id,))
    if streamer and not streamer_retention.has_pix(streamer):
        result['streamer_pix_required'] = True
    from . import stripe_readiness
    if stripe_readiness.required(conn, user_id):
        result['required'] = True
    return result


def account_ready(conn, user_id) -> bool:
    """Repasse pelo Stripe só para conta ativa (usado pelo repasse semanal, pacote 4)."""
    return conn.execute("select 1 from stripe_accounts where user_id=%s and status='active'",
                        (user_id,)).fetchone() is not None


def _require(conn, user_id) -> None:
    if not enabled_for(conn, user_id):
        raise AppError(404, 'stripe_onboarding_unavailable', 'Cadastro no Stripe indisponível para esta conta.')
    from . import streamer_link
    if streamer_link.terms_pending(conn, user_id):
        raise AppError(409, 'streamer_terms_required',
                       'Aceite os termos do streamer antes de cadastrar o recebimento.')


def _code_hash(user_id, email: str, code: str) -> str:
    return _CODE_PREFIX + security.hmac_hex('stripe-onboarding', str(user_id), email, code)


def send_code(user_id) -> None:
    """Código por e-mail exigido antes de cada link: só a sessão não basta para definir quem recebe."""
    with tx(user_id) as conn:
        _require(conn, user_id)
        user = one(conn, 'select email from users where id=%s for update', (user_id,))
        now = timeutil.now()
        conn.execute('''update password_reset_tokens set invalidated_at=%s where user_id=%s
                        and token_hash like %s and used_at is null and invalidated_at is null''',
                     (now, user_id, _CODE_PREFIX + '%'))
        code = security.new_numeric_code(8)
        token = insert(conn, 'password_reset_tokens', {
            'user_id': user_id, 'token_hash': _code_hash(user_id, user['email'], code), 'expires_at': now + CODE_TTL})
        notifications.notify(conn, str(user_id), 'stripe_onboarding_code', {'codigo': code, 'validade': '5 minutos'},
                             dedupe=f"stripe-code:{token['id']}", in_app=False)
    notifications.process_deliveries(limit=5)


def _use_code(conn, user_id, code: str) -> None:
    email = one(conn, 'select email from users where id=%s', (user_id,))['email']
    now = timeutil.now()
    used = one(conn, '''update password_reset_tokens set used_at=%s where user_id=%s and token_hash=%s
                        and used_at is null and invalidated_at is null and expires_at > %s returning id''',
               (now, user_id, _code_hash(user_id, email, code), now))
    if not used:
        raise AppError(403, 'invalid_confirmation', 'Código inválido ou vencido. Peça um novo código.')


def _tell(conn, user_id, message: str, *, dedupe=None) -> None:
    """Aviso imediato ao titular (e-mail e no site)."""
    notifications.notify(conn, str(user_id), 'stripe_account_status', {'aviso': message},
                         dedupe=dedupe or f'stripe-notice:{user_id}:{uuid4().hex}', link=PAGE)


def _create_account(user: dict, key: str) -> str:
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
    }, idempotency_key=key)
    account_id = str(account.get('id') or '')
    if not account_id.startswith('acct_'):
        raise AppError(502, 'stripe_error', 'O Stripe não devolveu a conta.')
    return account_id


def create_link(user_id, code: str) -> str:
    """Link novo do cadastro hospedado (vale poucos minutos); cria a conta na primeira vez."""
    with tx(user_id) as conn:
        _require(conn, user_id)
        conn.execute('insert into stripe_accounts(user_id, created_at) values (%s, %s) on conflict (user_id) do nothing',
                     (user_id, timeutil.now()))
        row = one(conn, 'select account_id, status, created_at from stripe_accounts where user_id=%s', (user_id,))
        user = one(conn, 'select id, email, full_name, username from users where id=%s', (user_id,))
    account_id, status = row['account_id'], row['status']
    if account_id:
        status = sync(user_id) or status   # decide pelo Stripe de agora, não pelo valor guardado
    if status == 'active':   # conta pronta: uma sessão tomada não pode reabrir o cadastro
        raise AppError(409, 'stripe_onboarding_done', 'Seu cadastro no Stripe já está concluído.')
    with tx(user_id) as conn:
        _use_code(conn, user_id, code)
    if not account_id:
        # A chave inclui o registro: depois de um desvínculo, o Stripe cria uma conta nova em vez de repetir a antiga.
        created = _create_account(user, f"tdf-account:{user['id']}:{int(row['created_at'].timestamp())}")
        with tx(user_id) as conn:
            saved = one(conn, """update stripe_accounts set account_id=coalesce(account_id, %s), updated_at=%s
                                 where user_id=%s returning account_id""", (created, timeutil.now(), user_id))
            if not saved:
                raise AppError(409, 'stripe_onboarding_changed', 'O cadastro mudou. Tente de novo.')
            account_id = saved['account_id']
            if account_id == created:
                audit_event(conn, 'payment.stripe_account_created', 'stripe_accounts', user_id, details={'account_id': created})
                _tell(conn, user_id, 'Uma conta para receber foi criada no seu nome.')
    base = settings.frontend_url.rstrip('/') + PAGE
    link = StripeProvider().request_v2('POST', '/core/account_links', body={
        'account': account_id,
        'use_case': {'type': 'account_onboarding', 'account_onboarding': {
            'refresh_url': f'{base}?renovar=1', 'return_url': f'{base}?retorno=1'}}})
    url = str(link.get('url') or '')
    if not url.startswith('https://'):
        raise AppError(502, 'stripe_error', 'O Stripe não devolveu o endereço do cadastro.')
    with tx(user_id) as conn:
        audit_event(conn, 'payment.stripe_link_issued', 'stripe_accounts', user_id, details={'account_id': account_id})
        _tell(conn, user_id, 'Um link para preencher o seu cadastro de recebimento foi gerado.')
    return url


def _status(account: dict, previous: str, returned: bool) -> str:
    """Ativo = pode receber transferências. Restrito = já preencheu (ou já esteve ativo) e o Stripe ainda barra."""
    if account.get('closed') is True:
        return 'restricted'
    node = account
    for name in ('configuration', 'recipient', 'capabilities', 'stripe_balance', 'stripe_transfers'):
        node = (node or {}).get(name)
    capability = (node or {}).get('status')
    if capability == 'active':
        return 'active'
    if previous in ('active', 'restricted') or (returned and capability in ('pending', 'restricted', 'unsupported')):
        return 'restricted'
    return 'pending'


def sync(user_id, returned: bool = False) -> str | None:
    """Relê a conta no Stripe. None quando a pessoa ainda não tem conta."""
    with tx() as conn:
        row = one(conn, 'select account_id, status, returned_at from stripe_accounts where user_id=%s', (user_id,))
    if not row or not row['account_id']:
        return None
    started = timeutil.now()
    account = StripeProvider().request_v2('GET', f"/core/accounts/{row['account_id']}", params={
        'include[0]': 'configuration.recipient', 'include[1]': 'requirements'})   # a API v2 exige o índice
    with tx() as conn:
        current = one(conn, """select account_id, status, returned_at, last_synced_at from stripe_accounts
                               where user_id=%s for update""", (user_id,))
        if not current or current['account_id'] != row['account_id']:
            return None   # desvinculada durante a leitura
        returned_at = current['returned_at'] or (started if returned else None)
        if current['last_synced_at'] and current['last_synced_at'] > started:
            # Outra leitura, iniciada depois desta, já gravou: a resposta daqui está velha.
            conn.execute('update stripe_accounts set returned_at=%s where user_id=%s', (returned_at, user_id))
            return current['status']
        status = _status(account, current['status'], returned_at is not None)
        conn.execute("""update stripe_accounts set status=%s, returned_at=%s, last_synced_at=%s, updated_at=%s
                        where user_id=%s""", (status, returned_at, started, started, user_id))
        if status != current['status']:
            _changed(conn, user_id, current['status'], status)
    return status


_LABEL = {'pending': 'pendente', 'restricted': 'restrito', 'active': 'ativo'}


def _changed(conn, user_id, before: str, after: str) -> None:
    """Trilha e aviso ao titular a cada mudança de situação."""
    audit_event(conn, 'payment.stripe_status_changed', 'stripe_accounts', user_id, details={'from': before, 'to': after})
    if before == 'active':   # voltou a pedir informação: os lembretes recomeçam
        conn.execute('update stripe_accounts set reminder_count=0, last_reminder_at=null where user_id=%s', (user_id,))
    window = int(timeutil.now().timestamp()) // 3600
    account = one(conn, 'select account_id from stripe_accounts where user_id=%s', (user_id,))
    identity = account['account_id'] if account and account['account_id'] else 'unlinked'
    _tell(conn, user_id, f'A situação do seu cadastro de recebimento agora é: {_LABEL[after]}.',
          dedupe=f'stripe-status:{user_id}:{identity}:{after}:{window}')
    if after == 'restricted':
        admins = all_(conn, """select distinct u.id from users u
            join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
            join roles r on r.id=ra.role_id and r.code='superadmin'
            where u.status='active' and u.deleted_at is null""")
        for admin in admins:
            notifications.notify(conn, str(admin['id']), 'staff_incident',
                {'incidente': 'Conta de recebimento Stripe restrita',
                 'detalhe': f'Verifique o cadastro de recebimento do usuário {user_id} em Repasses.'},
                dedupe=f'stripe-restricted:{user_id}:{identity}:{after}:{admin["id"]}:{window}', link='/admin/repasses')


def unlink(user_id, actor_id: str, reason: str) -> None:
    """Desfaz o vínculo de um cadastro feito errado. A conta continua no Stripe de teste (id fica na auditoria)."""
    with tx(actor_id) as conn:
        from . import owner_terms, stripe_readiness
        owner_terms.lock(conn)
        row = one(conn, 'select account_id, status from stripe_accounts where user_id=%s for update', (user_id,))
        if not row:
            raise AppError(404, 'not_found', 'Não há cadastro no Stripe para esta pessoa.')
        if row['status'] == 'restricted' or (row['status'] == 'active' and stripe_readiness.required(conn, user_id)):
            # A desvinculação não deve reabrir reservas de uma conta já restrita.
            now = timeutil.now()
            conn.execute("""update stripe_accounts set account_id=null, status='restricted', returned_at=null,
                            last_synced_at=null, created_at=greatest(%s, created_at + interval '1 second'),
                            updated_at=%s where user_id=%s""", (now, now, user_id))
            if row['status'] == 'active':
                _changed(conn, user_id, 'active', 'restricted')
        else:
            conn.execute('delete from stripe_accounts where user_id=%s', (user_id,))
        audit_event(conn, 'payment.stripe_account_unlinked', 'stripe_accounts', user_id, reason=reason,
                    details={'account_id': row['account_id'], 'status': row['status']})
        _tell(conn, user_id, 'A equipe desvinculou o seu cadastro de recebimento.')


def forget(conn, user_id) -> None:
    """Exclusão de conta (LGPD): o vínculo sai; o id fica na auditoria para a equipe encerrar no Stripe."""
    row = one(conn, 'delete from stripe_accounts where user_id=%s returning account_id', (user_id,))
    if row:
        audit_event(conn, 'payment.stripe_account_unlinked', 'stripe_accounts', user_id, reason='account_deleted',
                    details={'account_id': row['account_id']})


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
        rows = all_(conn, """select a.user_id from stripe_accounts a join users u on u.id=a.user_id
                              where a.account_id is not null and u.status<>'deleted'
                                and (a.last_synced_at is null
                                     or a.last_synced_at < case when a.status='active' then %s else %s end)
                              order by a.last_synced_at nulls first limit %s""",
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
            if not enabled_for(conn, user_id) or not one(
                    conn, "select 1 from users where id=%s and status='active'", (user_id,)):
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
                                        a.reminder_count, a.account_id is not null has_account
                                   from users u left join stripe_accounts a on a.user_id=u.id
                                  where u.id = any(%s::uuid[]) order by u.username""", (listed,)):
            if is_payee(conn, row['user_id']):
                items.append({**row, 'status': row['status'] or 'pending'})
    for row in all_(conn, f"""select s.name from streamers s where {_STREAMER_RECEIVES} and {_STREAMER_USER} is null
                              order by s.name"""):
        items.append({'user_id': None, 'username': row['name'], 'status': 'no_site_account', 'has_account': False,
                      'last_synced_at': None, 'last_reminder_at': None, 'reminder_count': 0})
    return {'configured': stripe_provider.configured(), 'items': items}
