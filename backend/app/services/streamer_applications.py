"""Card 601: candidatura pública de streamer e a fila de decisão da equipe.

O envio é anônimo e a resposta é sempre a mesma. A candidatura só entra na fila (e só então conta para repetida,
duplicada e afins) depois que a pessoa confirma o e-mail pelo link. Não há teto global de envios: contra abuso há
limite por IP e por e-mail e um desafio de processamento que aparece conforme o volume. O IP só é guardado como HMAC.
Sem confirmação, a candidatura é apagada quando o link vence (24 h) ou 48 h depois do envio; sem decisão, 30 dias
depois do envio; aprovada, 6 meses depois da aprovação; recusada e duplicada, depois de 90 dias (`purge_due`)."""
from __future__ import annotations

import hashlib
import hmac
import html
import ipaddress
import logging
import re
import secrets
from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from ..config import settings
from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx, update
from ..core.errors import AppError, conflict, not_found, unprocessable
from ..core.permissions import action_key, effective_permissions_sql, is_allowed, menu_key
from . import email_quota, notifications, streamer_email, streamer_link, streamers
from .email_provider import send_email
from .settings_store import get_settings

log = logging.getLogger(__name__)

DAILY_LIMIT = 3                  # envios por e-mail e por IP (IPv6: por /64)
REAPPLY_AFTER = timedelta(days=3)
RETENTION = timedelta(days=90)     # recusadas e duplicadas
UNDECIDED_MAX = timedelta(days=30)
APPROVED_MONTHS = 6               # o cadastro do parceiro continua
OPEN = ('new', 'review')
CLOSED_LIMIT = 500               # decididas mostradas na fila; as abertas aparecem todas

# Confirmação de e-mail.
CONFIRM_PAGE = '/parceiro-streamer/confirmar'
CONFIRM_TTL = timedelta(hours=24)
UNCONFIRMED_MAX = timedelta(hours=48)   # prazo da Política: sem confirmação, nada passa disto
# Confirmações por 24 h (parâmetro `streamer_confirmation_daily_limit`): não deixam um abuso gastar a cota dos
# e-mails de cadastro e de sessão. Cheia, o envio é recusado dizendo para tentar amanhã. Cada IP faz no máximo
# DAILY_LIMIT envios por dia, então um só não a monopoliza.
# Espera depois de cada falha de envio: uma queda do SMTP, curta ou de horas, não perde o link. Só depois da
# última espera a falha é definitiva (a soma cabe em UNCONFIRMED_MAX).
CONFIRM_BACKOFF = tuple(timedelta(minutes=m) for m in (1, 10, 60, 180, 360, 720))
CONFIRM_ATTEMPTS = len(CONFIRM_BACKOFF) + 1

# Desafio anti-robô (prova de processamento no navegador). Bits de zero exigidos no SHA-256.
CHALLENGE_TTL_SECONDS = 600
BUSY_PER_HOUR, FLOOD_PER_HOUR = 20, 100
CHALLENGE_BITS, FLOOD_BITS = 15, 18

# Card 612: avisos da equipe. Nenhum texto leva dado do candidato.
QUEUE_LINK = '/admin/streamers?aba=candidaturas'
DIGEST_KEY = '_streamer_digest'
DIGEST_MARGIN = timedelta(minutes=1)     # confirmação ainda sem commit entra no resumo seguinte, sem se perder


# ------------------------------------------------------------------ envio público
def _key(kind: str, value: str) -> str:
    return security.hmac_hex(f'streamer-apply-{kind}', value)


def email_key(email: str) -> str:
    """Mesma caixa postal: minúsculas, sem +tag e, no Gmail, sem pontos."""
    local, _, domain = email.strip().lower().rpartition('@')
    local = local.split('+')[0]
    if domain in ('gmail.com', 'googlemail.com'):
        local, domain = local.replace('.', ''), 'gmail.com'
    return f'{local}@{domain}'


def channel_key(url: str) -> str:
    """Mesmo canal: sem protocolo, www, barra final nem parâmetros de rastreio (`id` e `v` identificam o canal)."""
    url = re.sub(r'^(https?://)?(www\.)?', '', url.strip().lower())
    base, _, query = url.split('#')[0].partition('?')
    keep = '&'.join(sorted(p for p in query.split('&') if p.split('=')[0] in ('id', 'v')))
    return base.rstrip('/') + (f'?{keep}' if keep else '')


def ip_group(ip: str) -> str:
    """Quem tem um bloco IPv6 troca de endereço à vontade: o limite vale para o /64."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if address.version == 4:
        return ip
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network(f'{address}/64', strict=False))


def _partner(conn, keys: dict):
    """Cadastro de streamer com o mesmo e-mail ou canal (são poucos: normaliza aqui)."""
    for row in all_(conn, "select id, email, channel_url from streamers where status<>'archived' order by created_at"):
        if ((row['email'] and email_key(row['email']) == keys['email_key'])
                or (row['channel_url'] and channel_key(row['channel_url']) == keys['channel_key'])):
            return row['id']
    return None


def _conflict_finder(conn):
    """Card 614: o que hoje ainda faz de uma candidatura uma repetida (streamer não arquivado ou candidatura em
    aberto com o mesmo e-mail ou canal). Lê as duas listas uma vez e devolve a consulta por candidatura."""
    streamers_now = all_(conn, "select id, name, email, channel_url from streamers where status<>'archived' order by created_at")
    open_now = all_(conn, """select id, name, email_key, channel_key from streamer_applications
        where status in ('new','review') order by email_confirmed_at, id""")

    def find(row: dict) -> dict | None:
        candidates = [('streamer', r, bool(r['email']) and email_key(r['email']) == row['email_key'],
                       bool(r['channel_url']) and channel_key(r['channel_url']) == row['channel_key'])
                      for r in streamers_now]
        if row['status'] != 'approved':      # aprovada sem cadastro só disputa com cadastros
            candidates += [('application', r, r['email_key'] == row['email_key'], r['channel_key'] == row['channel_key'])
                           for r in open_now if r['id'] != row['id']]
        for kind, other, same_email, same_channel in candidates:
            if same_email or same_channel:
                return {'kind': kind, 'id': other['id'], 'name': other['name'],
                        'by': 'e-mail e canal' if same_email and same_channel else 'e-mail' if same_email else 'canal'}
        return None

    return find


def _orphan(row: dict) -> bool:
    """Aprovada cujo cadastro foi excluído (a chave estrangeira esvazia `streamer_id`)."""
    return row['status'] == 'approved' and not row['streamer_id']


def _expired(row: dict) -> bool:
    """O prazo sem decisão conta do envio: passada dele, voltar para a fila seria apagar na limpeza seguinte."""
    return row['created_at'] <= timeutil.now() - UNDECIDED_MAX


def _challenge_bits(conn, ip_hash: str) -> int:
    now = timeutil.now()
    seen = one(conn, """select count(*) filter (where created_at > %(hour)s) as hour,
            count(*) filter (where ip_hash = %(ip)s) as mine
        from streamer_applications where created_at > %(day)s""",
               {'hour': now - timedelta(hours=1), 'day': now - timedelta(days=1), 'ip': ip_hash})
    if seen['hour'] >= FLOOD_PER_HOUR:
        return FLOOD_BITS
    return CHALLENGE_BITS if seen['hour'] >= BUSY_PER_HOUR or seen['mine'] else 0


def _new_challenge(bits: int) -> dict:
    body = f'{int(timeutil.now().timestamp())}.{bits}.{secrets.token_hex(8)}'
    return {'token': f"{body}.{_key('pow', body)}", 'bits': bits}


def _solved(token: str, solution: str, bits: int) -> bool:
    body, _, signature = token.rpartition('.')
    if not token.isascii() or not hmac.compare_digest(signature, _key('pow', body)):
        return False
    issued, asked, nonce = body.split('.')
    if int(asked) < bits or timeutil.now().timestamp() - int(issued) > CHALLENGE_TTL_SECONDS:
        return False
    digest = hashlib.sha256(f'{token}:{solution}'.encode()).digest()
    if int.from_bytes(digest, 'big') >> (256 - int(asked)):
        return False
    try:
        security.rate_limit(f'streamer-apply-pow:{nonce}', 1, 86400)      # cada desafio vale uma vez
    except AppError:
        return False
    return True


def _anonymous_audit(conn) -> None:
    """Registro sem quem enviou: nem IP, nem conta (se estava logada), nem id do pedido."""
    conn.execute("""select set_config('app.actor_ip', '', true), set_config('app.actor_id', '', true),
        set_config('app.request_id', '', true)""")


def confirmations(conn) -> dict:
    """Uso da cota de confirmações nas últimas 24 h, contando as que ainda esperam envio."""
    limit = get_settings(conn)['streamer_confirmation_daily_limit']
    used = one(conn, """select count(*) as n from streamer_applications where confirmation_sent_at > %s
            or (status='unconfirmed' and confirmation_sent_at is null and confirmation_attempts < %s)""",
               (timeutil.now() - timedelta(days=1), CONFIRM_ATTEMPTS))['n']
    return {'used': used, 'limit': limit,
            'full': used >= limit or email_quota.sent_last_24h(conn) >= email_quota.ALERT_ABOVE}


def _alert_full() -> None:
    """Uma vez por dia: a equipe precisa saber que candidatos estão sendo mandados para amanhã."""
    try:
        security.rate_limit('streamer-apply-full-alert', 1, 86400)
    except AppError:
        return
    log.warning('Cota diária de e-mails de confirmação de candidatura esgotada')
    with tx() as conn:
        _anonymous_audit(conn)
        audit_event(conn, 'streamer.application_quota_full', 'streamer_applications',
                    details={'limit': confirmations(conn)['limit']})


def _blocked(conn, keys: dict) -> bool:
    """Recusada há menos de 3 dias: o envio é descartado. Fica na auditoria só o código do e-mail, para a equipe
    ver que houve nova tentativa."""
    if not one(conn, """select 1 from streamer_applications where status='rejected' and decided_at > %(cooldown)s
            and (email_key=%(email_key)s or channel_key=%(channel_key)s) limit 1""",
               {**keys, 'cooldown': timeutil.now() - REAPPLY_AFTER}):
        return False
    _anonymous_audit(conn)
    audit_event(conn, 'streamer.application_blocked', 'streamer_applications',
                details={'email_hash': _key('email', keys['email_key'])})
    return True


def submit(data: dict, ip: str, challenge: str = '', solution: str = '') -> tuple[dict | None, object]:
    """Guarda a candidatura à espera da confirmação do e-mail. Devolve (desafio a resolver, id a confirmar)."""
    keys = {'email_key': email_key(data['email']), 'channel_key': channel_key(data['channel_url'])}
    ip = ip_group(ip)
    ip_hash = _key('ip', ip)
    policy_id = data.pop('policy_version_id')
    with tx() as conn:
        terms = streamer_link.current_terms(conn)
        if str(policy_id) != str(terms['id']):
            raise conflict('outdated_terms', 'Os termos foram atualizados. Leia a nova versão e envie de novo.')
        bits = _challenge_bits(conn, ip_hash)
    if bits and not _solved(challenge, solution, bits):
        return _new_challenge(bits), None
    # Antes de tudo o que depende dos dados: a resposta é a mesma para qualquer e-mail.
    with tx() as conn:
        full = confirmations(conn)['full']
    if full:
        _alert_full()
        raise AppError(503, 'confirmations_full', 'Hoje já enviamos o máximo de e-mails de confirmação. Nada foi '
                                                  'registrado: tente de novo amanhã.')
    security.rate_limit(f'streamer-apply-ip:{_key("ip", ip)}', DAILY_LIMIT, 86400)
    now = timeutil.now()
    with tx() as conn:
        if _blocked(conn, keys):
            return None, None
    try:
        # Também limita os e-mails de confirmação para o mesmo endereço. Calado: não revela envios de terceiros.
        security.rate_limit(f'streamer-apply-email:{_key("email", keys["email_key"])}', DAILY_LIMIT, 86400)
    except AppError:
        return None, None
    with tx() as conn:
        row = insert(conn, 'streamer_applications', {
            **data, **keys, 'status': 'unconfirmed', 'terms_policy_id': terms['id'],
            'terms_version': terms['version'], 'terms_text_hash': terms['text_hash'], 'terms_accepted_at': now,
            'adult_declared_at': now,
            'ip_hash': ip_hash, 'created_at': now})
        _event(conn, row['id'], None, 'Candidatura recebida pelo site')
    return None, row['id']


# ------------------------------------------------------------------ confirmação do e-mail
def confirmation_message(link: str) -> tuple[str, str, str]:
    # Nada do que foi digitado entra no e-mail: quem recebe pode não ser quem enviou o formulário.
    paragraphs = [
        'Recebemos uma candidatura de parceiro streamer com este e-mail. Para ela entrar na análise, confirme o '
        'endereço pelo link abaixo, que vale por até 24 horas.',
        'Se não foi você, ignore este e-mail: sem a confirmação nada é analisado e os dados são apagados.',
    ]
    content = ('<p style="margin:0 0 14px">Olá!</p>'
               + ''.join(f'<p style="margin:0 0 14px">{html.escape(p)}</p>' for p in paragraphs)
               + f'<p style="margin:0 0 18px"><a href="{html.escape(link)}" style="color:#6525ad;font-weight:bold">'
                 'Confirmar minha candidatura</a></p>')
    text = '\n\n'.join(['Olá!', *paragraphs, link, 'Equipe Time de Fora'])
    return ('Confirme sua candidatura de streamer', text,
            streamer_email._layout('Confirme seu e-mail', content, why=streamer_email.WHY_APPLIED))


def send_confirmation(application_id) -> bool:
    """Gera o link e envia uma vez. Sem cota ou com falha, fica pendente para o worker."""
    token, now = secrets.token_urlsafe(32), timeutil.now()
    with tx() as conn:
        sent = one(conn, 'select count(*) as n from streamer_applications where confirmation_sent_at > %s',
                   (now - timedelta(days=1),))['n']
        if (sent >= get_settings(conn)['streamer_confirmation_daily_limit']
                or email_quota.sent_last_24h(conn) >= email_quota.ALERT_ABOVE):
            return False
        row = one(conn, """update streamer_applications
            set confirm_token_hash=%s, confirm_expires_at=least(%s, created_at + %s), confirmation_sent_at=%s
            where id=%s and status='unconfirmed' and confirmation_sent_at is null and created_at > %s
            returning email""",
                  (_key('confirm', token), now + CONFIRM_TTL, UNCONFIRMED_MAX, now, application_id,
                   now - UNCONFIRMED_MAX))
    if not row:
        return False
    link = f"{settings.frontend_url.rstrip('/')}{CONFIRM_PAGE}#codigo={token}"
    try:
        provider_id = send_email(row['email'], *confirmation_message(link))
    except Exception as error:
        log.warning('Falha no e-mail de confirmação da candidatura %s (%s)', application_id, type(error).__name__)
        with tx() as conn:
            failed = one(conn, """update streamer_applications
                set confirm_token_hash=null, confirm_expires_at=null, confirmation_sent_at=null,
                    confirmation_attempts=confirmation_attempts + 1
                where id=%s and status='unconfirmed' returning confirmation_attempts""", (application_id,))
            if failed and failed['confirmation_attempts'] < CONFIRM_ATTEMPTS:
                conn.execute('update streamer_applications set confirmation_retry_at=%s where id=%s',
                             (now + CONFIRM_BACKOFF[failed['confirmation_attempts'] - 1], application_id))
            elif failed:
                log.warning('E-mail de confirmação da candidatura %s desistido após %s tentativas',
                            application_id, CONFIRM_ATTEMPTS)
        return False
    with tx() as conn:
        streamer_email._record(conn, provider_id, now)
    return True


def send_pending() -> int:
    """Worker: confirmações que ficaram sem envio (cota ou falha), por ordem de chegada."""
    now = timeutil.now()
    with tx() as conn:
        # Sem tentativa ainda: 2 min de folga para o envio feito junto com o pedido. Falhou: só depois da espera.
        rows = all_(conn, """select id from streamer_applications where status='unconfirmed'
            and confirmation_sent_at is null and confirmation_attempts < %s and created_at > %s
            and coalesce(confirmation_retry_at, created_at + interval '2 minutes') <= %s
            order by created_at, id limit 10""", (CONFIRM_ATTEMPTS, now - UNCONFIRMED_MAX, now))
    return sum(send_confirmation(r['id']) for r in rows)


def _by_token(conn, token: str, *, lock: bool = False) -> dict:
    row = one(conn, 'select * from streamer_applications where confirm_token_hash=%s'
              + (' for update' if lock else ''), (_key('confirm', token),))
    if not row or (row['status'] == 'unconfirmed' and row['confirm_expires_at'] <= timeutil.now()):
        raise AppError(404, 'invalid_link', 'Este link não vale mais. Envie a candidatura de novo.')
    return row


def preview(token: str) -> dict:
    """O que a pessoa vai confirmar (para quem recebeu o e-mail sem ter enviado perceber)."""
    with tx() as conn:
        row = _by_token(conn, token)
    return {'name': row['name'], 'channel_url': row['channel_url'], 'confirmed': row['status'] != 'unconfirmed'}


def confirm(token: str) -> None:
    """Põe a candidatura na fila. Repetida (na fila ou já parceira) entra como duplicada automática."""
    with tx() as conn:
        found = _by_token(conn, token)
        # Confirmações ao mesmo tempo com o mesmo e-mail ou canal: uma por vez, senão as duas entram como novas.
        for value in sorted((found['email_key'], found['channel_key'])):
            conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 601))', (value,))
        row = _by_token(conn, token, lock=True)
        if row['status'] != 'unconfirmed':
            return
        keys = {'email_key': row['email_key'], 'channel_key': row['channel_key']}
        if _blocked(conn, keys):
            conn.execute('delete from streamer_applications where id=%s', (row['id'],))
            return
        previous = one(conn, """select id from streamer_applications where status in ('new','review')
            and (email_key=%(email_key)s or channel_key=%(channel_key)s) order by email_confirmed_at, id limit 1""", keys)
        partner = None if previous else _partner(conn, keys)
        duplicate = bool(previous or partner)
        now = timeutil.now()
        update(conn, 'streamer_applications', row['id'], {
            'status': 'duplicate' if duplicate else 'new', 'duplicate_auto': duplicate,
            'duplicate_of': previous['id'] if previous else None, 'duplicate_streamer_id': partner,
            'email_confirmed_at': now, 'confirm_expires_at': None})
        _event(conn, row['id'], None, 'E-mail confirmado pelo link')
        if not duplicate:
            _notify_bell(conn, row['id'])
        if duplicate:
            _event(conn, row['id'], None, 'Marcada como duplicada automaticamente: mesmo e-mail ou canal de '
                   + ('outra candidatura em aberto' if previous else 'um streamer já cadastrado'))
        if previous:
            _event(conn, previous['id'], None, 'Chegou outra candidatura com o mesmo e-mail ou canal: veja as duplicadas')
        conn.execute("""delete from streamer_applications where status='unconfirmed'
            and email_key=%(email_key)s and channel_key=%(channel_key)s""", keys)


# ------------------------------------------------------------------ avisos da equipe (card 612)
def can_open_queue(permissions: dict[str, bool], superadmin: bool) -> bool:
    """Quem abre a fila: menu Financeiro (dispensado ao superadministrador) e a própria rota."""
    return is_allowed(permissions, 'level:admin', None if superadmin else menu_key('financeiro'),
                      action_key('GET', '/admin/streamers/applications'))


def _team(conn) -> list:
    """Administradores e superadministradores ativos que conseguem abrir a fila (menu Financeiro e a própria rota)."""
    rows = all_(conn, f"""select u.id, bool_or(ro.code='superadmin') superadmin,
            {effective_permissions_sql('u.id')} permissions
        from users u join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
        join roles ro on ro.id=ra.role_id
        where ro.code in ('admin','superadmin') and u.status='active' and u.deleted_at is null group by u.id""")
    return [str(r['id']) for r in rows if can_open_queue(r['permissions'], r['superadmin'])]


def _notify_bell(conn, application_id) -> None:
    """Sino do painel. Falha aqui não desfaz a confirmação de quem se candidatou."""
    try:
        with conn.transaction():
            for user_id in _team(conn):
                notifications.notify(conn, user_id, 'streamer_application', {},
                                     dedupe=f'streamer_application:{application_id}:{user_id}', link=QUEUE_LINK,
                                     email=False)
    except Exception as error:  # noqa: BLE001
        log.warning('Falha ao avisar a equipe da candidatura %s (%s)', application_id, type(error).__name__)


def send_digest() -> int:
    """Worker: resumo diário por e-mail, só a contagem. Um por dia a partir da hora configurada, e só com novidade.

    A marca do dia e a fila de e-mails são gravadas na mesma transação: reinício ou dois processos não repetem.
    """
    now = timeutil.now()
    local = now.astimezone(timeutil.TZ)
    with tx() as conn:
        settings_now = get_settings(conn)
        if not settings_now['streamer_applications_enabled'] or local.hour < settings_now['streamer_digest_hour']:
            return 0
        today = local.date().isoformat()
        row = one(conn, 'select value from global_settings where key=%s', (DIGEST_KEY,))
        previous = row['value'] if row else {}
        if previous.get('day', '') >= today:
            return 0
        team = _team(conn)
        # Cota apertada: não marca o dia, tenta de novo no próximo ciclo.
        if email_quota.sent_last_24h(conn) + len(team) > email_quota.ALERT_ABOVE:
            return 0
        cut = now - DIGEST_MARGIN
        if not one(conn, """insert into global_settings(key, value) values (%s, %s)
                on conflict (key) do update set value=excluded.value
                where global_settings.value->>'day' < excluded.value->>'day' returning key""",
                   (DIGEST_KEY, Jsonb({'day': today, 'cut': cut.isoformat()}))):
            return 0
        count = one(conn, """select count(*) as n from streamer_applications
            where status in ('new','review') and email_confirmed_at <= %s
              and email_confirmed_at > coalesce(%s::timestamptz, '-infinity')""", (cut, previous.get('cut')))['n']
        if not count:
            return 0
        summary = (f'{count} nova candidatura de streamer aguardando análise' if count == 1
                   else f'{count} novas candidaturas de streamer aguardando análise')
        for user_id in team:
            notifications.notify(conn, user_id, 'streamer_applications_digest', {'resumo': summary},
                                 dedupe=f'streamer_digest:{today}:{user_id}', link=QUEUE_LINK, in_app=False)
    return count


# ------------------------------------------------------------------ equipe
def _event(conn, application_id, by_user, note: str) -> None:
    insert(conn, 'streamer_application_events', {'application_id': application_id, 'at': timeutil.now(),
                                                 'by_user': by_user, 'note': note})


def _view(conn, row: dict, *, with_match: bool, find_conflict) -> dict:
    hidden = ('ip_hash', 'terms_text_hash', 'terms_policy_id', 'email_key', 'channel_key', 'confirm_token_hash',
              'confirm_expires_at', 'confirmation_sent_at', 'confirmation_attempts',
              'confirmation_retry_at')
    out = {k: v for k, v in row.items() if k not in hidden}
    out['conflict'] = find_conflict(row) if row['status'] == 'duplicate' or _orphan(row) else None
    out['reopen_expired'] = row['status'] == 'duplicate' and _expired(row)
    # Interesse em alugar (todo admin que abre a fila): o da conta vinculada ao cadastro ou, antes disso, o da
    # conta com o mesmo e-mail confirmado.
    out['owner_interest_at'] = one(conn, '''select min(u.owner_interest_at) at from users u
        where u.deleted_at is null and (u.id=(select user_id from streamers where id=%(sid)s)
              or (lower(u.email)=%(email)s and u.email_verified_at is not null))''',
        {'sid': row['streamer_id'], 'email': row['email']})['at']
    if with_match:
        out.update(streamers.owner_match_info(conn, {'email': row['email']}))
    return out


def listing(conn, *, include_owner_match: bool) -> list[dict]:
    # Todas as abertas, das mais antigas para as novas; decididas só as mais recentes. Sem confirmação não entra.
    rows = all_(conn, "select * from streamer_applications where status in ('new','review') order by created_at, id")
    rows += all_(conn, """select * from streamer_applications where status in ('approved','rejected','duplicate')
        order by created_at desc, id limit %s""", (CLOSED_LIMIT,))
    duplicates = {r['duplicate_of']: r['n'] for r in all_(conn, """select duplicate_of, count(*) as n
        from streamer_applications where status='duplicate' and duplicate_of is not null group by duplicate_of""")}
    find_conflict = _conflict_finder(conn)
    # A coincidência só decide algo na fila aberta (e custa várias consultas por linha).
    return [{**_view(conn, r,
                     with_match=include_owner_match and r['status'] in OPEN, find_conflict=find_conflict),
             'duplicates': duplicates.get(r['id'], 0)} for r in rows]


def detail(conn, application_id, *, include_owner_match: bool) -> dict:
    row = one(conn, "select * from streamer_applications where id=%s and status<>'unconfirmed'", (application_id,))
    if not row:
        raise not_found('Candidatura não encontrada.')
    events = all_(conn, '''select e.at, e.note, u.username by_username from streamer_application_events e
        left join users u on u.id=e.by_user where e.application_id=%s order by e.id''', (application_id,))
    original = (one(conn, 'select id, name, created_at from streamer_applications where id=%s', (row['duplicate_of'],))
                if row['duplicate_of'] else None)
    partner = (one(conn, 'select id, name from streamers where id=%s', (row['duplicate_streamer_id'],))
               if row['duplicate_streamer_id'] else None)
    duplicates = all_(conn, '''select id, name, email, channel_url, created_at from streamer_applications
        where duplicate_of=%s and status='duplicate' order by created_at, id''', (application_id,))
    return {**_view(conn, row, with_match=include_owner_match, find_conflict=_conflict_finder(conn)),
            'events': events, 'original': original, 'original_streamer': partner, 'duplicates': duplicates}


def _lock_keys(conn, application_id) -> None:
    """A trava da confirmação (uma por e-mail e uma por canal), sempre antes da trava da linha."""
    found = one(conn, 'select email_key, channel_key from streamer_applications where id=%s', (application_id,))
    if found:
        for value in sorted((found['email_key'], found['channel_key'])):
            conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 601))', (value,))


def _lock(conn, application_id, allowed: tuple[str, ...] = OPEN) -> dict:
    row = one(conn, 'select * from streamer_applications where id=%s for update', (application_id,))
    if not row:
        raise not_found('Candidatura não encontrada.')
    if row['status'] not in allowed:
        raise conflict('already_decided', 'Esta candidatura já foi decidida. Atualize a lista.')
    return row


def start_review(conn, application_id, by_user) -> None:
    row = _lock(conn, application_id, ('new',))
    update(conn, 'streamer_applications', row['id'], {'status': 'review'})
    _event(conn, row['id'], by_user, 'Análise iniciada')


def mark_duplicate(conn, application_id, original_id, by_user) -> None:
    # Uma marcação por vez: sem isso, A→B e B→A ao mesmo tempo passariam.
    conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 601))', ('streamer-duplicate',))
    row = _lock(conn, application_id)
    original = one(conn, """select id, name from streamer_applications
            where id=%s and status not in ('duplicate','unconfirmed')""",
                   (original_id,))
    if not original or original['id'] == row['id']:
        raise unprocessable('invalid_original', 'Escolha a candidatura original.')
    update(conn, 'streamer_applications', row['id'], {
        'status': 'duplicate', 'duplicate_of': original['id'], 'decided_at': timeutil.now(), 'decided_by': by_user})
    _event(conn, row['id'], by_user, f"Marcada como duplicada de {original['name']}")
    audit_event(conn, 'streamer.application_duplicate', 'streamer_applications', row['id'])


def restore(conn, application_id, by_user) -> None:
    """Card 614: reavalia a duplicidade (automática ou manual) e, sem conflito, devolve a candidatura a Novas."""
    _lock_keys(conn, application_id)
    row = _lock(conn, application_id, ('duplicate',))
    if _expired(row):
        raise conflict('reopen_expired', 'Enviada há mais de 30 dias: pelo prazo da Política de Privacidade não pode '
                                         'voltar para a fila. Peça para a pessoa se candidatar de novo.')
    other = _conflict_finder(conn)(row)
    if other:
        what = 'o streamer' if other['kind'] == 'streamer' else 'a candidatura em aberto de'
        raise conflict('still_duplicate', f"Não dá para reabrir: {what} {other['name']} usa o mesmo {other['by']}.")
    update(conn, 'streamer_applications', row['id'], {
        'status': 'new', 'duplicate_auto': False, 'duplicate_of': None, 'duplicate_streamer_id': None,
        'decided_at': None, 'decided_by': None})
    _event(conn, row['id'], by_user, 'Reaberta após reavaliação: nenhum conflito')
    audit_event(conn, 'streamer.application_reopened', 'streamer_applications', row['id'])


def approve(application_id, *, name: str | None, confirm_owner_match: bool, by_user) -> dict:
    """Cria o cadastro (mesma regra da tela de Parceiros) e NÃO envia nada: a comissão nasce em 0 e o convite só
    sai depois de a equipe definir comissão e cupom (`streamer_email._require_ready`). Vale também para a aprovada
    cujo cadastro foi excluído (card 614)."""
    with tx(by_user) as conn:
        _lock_keys(conn, application_id)      # duas aprovações do mesmo e-mail ou canal: uma por vez
        row = _lock(conn, application_id, (*OPEN, 'approved'))
        again = row['status'] == 'approved'
        if again and row['streamer_id']:
            raise conflict('already_decided', 'Esta candidatura já foi decidida. Atualize a lista.')
        if _partner(conn, row):
            raise conflict('email_taken', 'Já existe um streamer com este e-mail ou canal.'
                                          + ('' if again else ' Marque como duplicada.'))
        if not confirm_owner_match and streamers.owner_match_reasons(conn, {'email': row['email']}):
            raise conflict('owner_match', 'Esta candidatura pede conferência pela regra de parceria. Confirme para aprovar.')
        created = streamers.create(conn, {
            'name': name or row['name'], 'platforms': sorted(row['platforms']), 'commission_bps': 0,
            # A mensagem não é copiada para o cadastro: fica só na candidatura, que a exclusão apaga.
            'email': row['email'], 'channel_url': row['channel_url'], 'contact': row['whatsapp'],
            'invite_same_email': True,
        }, None, by_user, include_owner_match=False)
        # Recriar não é nova decisão: o prazo de retenção continua contando da aprovação original (LGPD).
        update(conn, 'streamer_applications', row['id'], {
            'status': 'approved', 'streamer_id': created['id'],
            **({} if again else {'decided_at': timeutil.now(), 'decided_by': by_user})})
        _event(conn, row['id'], by_user, 'Novo cadastro criado (o anterior foi excluído)' if again
               else 'Aprovada: cadastro criado, aguardando comissão e cupom para o convite')
        audit_event(conn, 'streamer.application_approved', 'streamer_applications', row['id'],
                    details={'streamer_id': str(created['id']), **({'recreated': True} if again else {})})
    return {'ok': True, 'streamer_id': created['id']}


def rejection_message(name: str, reason: str) -> tuple[str, str, str]:
    paragraphs = [
        'Obrigado pelo interesse em ser parceiro streamer do Time de Fora. Analisamos sua candidatura e, neste '
        'momento, não vamos seguir com a parceria.',
        f'Motivo: {reason}',
        'Se você tem conta no site, nada muda nela. Você pode se candidatar de novo depois de 3 dias.',
        'Os dados desta candidatura são apagados em 90 dias. Para dúvidas, para pedir a revisão da decisão ou a '
        'exclusão dos dados, escreva para privacidade@timedefora.com.br.',
    ]
    content = (f'<p style="margin:0 0 14px">Olá, <strong>{html.escape(name)}</strong>!</p>'
               + ''.join(f'<p style="margin:0 0 14px">{html.escape(p)}</p>' for p in paragraphs))
    text = '\n\n'.join([f'Olá, {name}!', *paragraphs, 'Equipe Time de Fora'])
    return ('Sobre a sua candidatura de streamer', text,
            streamer_email._layout('Sobre a sua candidatura', content, why=streamer_email.WHY_APPLIED))


def send_rejection(application_id, by_user) -> bool:
    """Envia o e-mail de recusa ainda não enviado. Falha não desfaz a decisão: dá para reenviar."""
    with tx(by_user) as conn:
        row = _lock(conn, application_id, ('rejected',))
        if row['rejection_email_at']:
            raise conflict('already_sent', 'O e-mail de recusa já foi enviado.')
        if email_quota.sent_last_24h(conn) >= email_quota.NEAR_LIMIT:
            return False
        # Marca antes de enviar: dois cliques ao mesmo tempo não mandam dois e-mails.
        conn.execute('update streamer_applications set rejection_email_at=%s where id=%s', (timeutil.now(), row['id']))
    try:
        provider_id = send_email(row['email'], *rejection_message(row['name'], row['rejection_reason']))
    except Exception as error:
        log.warning('Falha no e-mail de recusa da candidatura %s (%s)', row['id'], type(error).__name__)
        with tx(by_user) as conn:
            conn.execute('update streamer_applications set rejection_email_at=null where id=%s', (row['id'],))
        return False
    with tx(by_user) as conn:
        streamer_email._record(conn, provider_id, timeutil.now())
        _event(conn, row['id'], by_user, 'E-mail de recusa enviado')
    return True


def reject(application_id, reason_id, by_user) -> dict:
    with tx(by_user) as conn:
        row = _lock(conn, application_id)
        chosen = one(conn, 'select id, title, text from streamer_rejection_reasons where id=%s and active', (reason_id,))
        if not chosen:
            raise unprocessable('invalid_rejection_reason', 'Este motivo não está mais disponível. Escolha outro.')
        reason = chosen['text']          # cópia: editar o motivo depois não muda o que a pessoa recebeu
        update(conn, 'streamer_applications', row['id'], {
            'status': 'rejected', 'rejection_reason': reason, 'decided_at': timeutil.now(), 'decided_by': by_user})
        _event(conn, row['id'], by_user, f"Recusada. Motivo: {chosen['title']}")
        audit_event(conn, 'streamer.application_rejected', 'streamer_applications', row['id'],
                    details={'reason_id': str(chosen['id'])})
    return {'ok': True, 'email_sent': send_rejection(application_id, by_user)}


def remove(conn, application_id, reason: str) -> None:
    """Exclusão a pedido do titular: apaga todas as candidaturas do mesmo e-mail. Não mexe no cadastro de
    streamer já criado."""
    row = one(conn, 'select name, email from streamer_applications where id=%s', (application_id,))
    if not row:
        raise not_found('Candidatura não encontrada.')
    # O motivo fica na auditoria, que sobrevive à exclusão: sem dados da pessoa.
    # Palavra inteira: um nome curto ("Ed") não pode casar com "pedido".
    if '@' in reason or re.search(rf'(?<!\w){re.escape(row["name"])}(?!\w)', reason, re.IGNORECASE):
        raise unprocessable('personal_data_in_reason', 'O motivo fica na auditoria: não inclua nome nem e-mail.')
    delete_for_email(conn, row['email'])
    audit_event(conn, 'streamer.application_deleted', 'streamer_applications', application_id, reason=reason)


# ------------------------------------------------------------------ motivos de recusa
def rejection_reasons(conn) -> list[dict]:
    return all_(conn, 'select id, title, text, active, position from streamer_rejection_reasons order by position, title')


def save_reason(conn, reason_id, data: dict) -> dict:
    """Cria (`reason_id` vazio) ou altera. Não há exclusão: motivo que não serve mais é desativado."""
    fields = ('title', 'text', 'active', 'position')
    if reason_id is None:
        if data.get('position') is None:
            data = {**data, 'position': one(conn, 'select coalesce(max(position), 0) + 10 as n '
                                                  'from streamer_rejection_reasons')['n']}
        row = insert(conn, 'streamer_rejection_reasons', {k: data[k] for k in fields})
        audit_event(conn, 'streamer.rejection_reason_created', 'streamer_rejection_reasons', row['id'],
                    details={k: row[k] for k in fields})
    else:
        old = one(conn, 'select * from streamer_rejection_reasons where id=%s for update', (reason_id,))
        if not old:
            raise not_found('Motivo não encontrado.')
        changes = {k: data[k] for k in fields if data.get(k) is not None and data[k] != old[k]}
        if changes:
            update(conn, 'streamer_rejection_reasons', old['id'], {**changes, 'updated_at': timeutil.now()})
            audit_event(conn, 'streamer.rejection_reason_updated', 'streamer_rejection_reasons', old['id'],
                        details={'antes': {k: old[k] for k in changes}, 'depois': changes})
        row = {**old, **changes}
    return {k: row[k] for k in ('id', *fields)}


# ------------------------------------------------------------------ retenção
def purge(conn) -> int:
    now = timeutil.now()
    # Sem confirmação no prazo (link vencido ou 48 h desde o envio do formulário): nada fica guardado.
    conn.execute("""delete from streamer_applications where status='unconfirmed'
        and (confirm_expires_at <= %s or created_at <= %s)""", (now, now - UNCONFIRMED_MAX))
    # O código do IP só serve para limitar envios recentes.
    conn.execute('update streamer_applications set ip_hash=null where ip_hash is not null and created_at <= %s',
                 (now - timedelta(days=2),))
    conn.execute("delete from rate_limit_buckets where bucket_key like 'streamer-apply-%%' and window_started_at <= %s",
                 (now - timedelta(days=2),))
    rows = all_(conn, '''delete from streamer_applications
        where (status in ('rejected','duplicate') and coalesce(decided_at, created_at) <= %(closed)s)
           or (status in ('new','review') and created_at <= %(undecided)s)
           or (status='approved' and decided_at <= %(now)s - make_interval(months => %(months)s))
        returning id''', {'closed': now - RETENTION, 'undecided': now - UNDECIDED_MAX, 'now': now,
                          'months': APPROVED_MONTHS})
    if rows:
        audit_event(conn, 'streamer.applications_purged', 'streamer_applications', details={'count': len(rows)})
    return len(rows)


_last_run: datetime | None = None


def purge_due() -> int:
    """Worker: basta uma vez por hora."""
    global _last_run
    now = timeutil.now()
    if _last_run and timedelta(0) <= now - _last_run < timedelta(hours=1):
        return 0
    with tx() as conn:
        count = purge(conn)
    _last_run = now
    return count


# ------------------------------------------------------------------ titular (exclusão de conta e portabilidade)
def delete_for_email(conn, email: str) -> None:
    conn.execute('delete from streamer_applications where email_key=%s', (email_key(email),))


def export_for_email(conn, email: str) -> list[dict]:
    return all_(conn, '''select name, email, channel_url, platforms, audience, whatsapp, message, status,
            terms_version, terms_accepted_at, adult_declared_at, rejection_reason, created_at
        from streamer_applications where email_key=%s order by created_at''', (email_key(email),))


# ------------------------------------------------------------------ normalização
_URL = re.compile(r'^https://[a-z0-9-]+(\.[a-z0-9-]+)+/[^\s<>"\'\\]+$', re.I)


def channel_url(value: str) -> str | None:
    """Aceita `twitch.tv/nome` ou com http(s) e devolve sempre https. Outro esquema é recusado."""
    value = value.strip().rstrip('/')
    value = re.sub(r'^https?://(www\.)?|^www\.', '', value, flags=re.I)
    value = f'https://{value}'
    return value if len(value) <= 200 and _URL.fullmatch(value) else None
