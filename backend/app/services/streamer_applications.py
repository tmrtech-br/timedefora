"""Card 601: candidatura pública de streamer e a fila de decisão da equipe.

O envio é anônimo: a resposta é sempre a mesma e nenhum e-mail sai nele. O IP só é guardado como HMAC.
Recusadas e duplicadas são apagadas depois de 90 dias (`purge_due`)."""
from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta

from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx, update
from ..core.errors import conflict, not_found, unprocessable
from . import email_quota, streamer_email, streamer_link, streamers
from .email_provider import send_email

log = logging.getLogger(__name__)

DAILY_LIMIT = 3                  # envios por e-mail e por IP
GLOBAL_DAILY_LIMIT = 200         # teto da fila contra envio distribuído
REAPPLY_AFTER = timedelta(days=3)
RETENTION = timedelta(days=90)
OPEN = ('new', 'review')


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
    """Mesmo canal: sem protocolo, www, parâmetros nem barra final."""
    url = re.sub(r'^(https?://)?(www\.)?', '', url.strip().lower())
    return re.split(r'[?#]', url)[0].rstrip('/')


def _partner(conn, keys: dict):
    """Cadastro de streamer com o mesmo e-mail ou canal (são poucos: normaliza aqui)."""
    for row in all_(conn, "select id, email, channel_url from streamers where status<>'archived' order by created_at"):
        if ((row['email'] and email_key(row['email']) == keys['email_key'])
                or (row['channel_url'] and channel_key(row['channel_url']) == keys['channel_key'])):
            return row['id']
    return None


def submit(data: dict, ip: str) -> None:
    """Grava a candidatura. Repetida (na fila ou já parceira) nasce como duplicada automática; recusada há menos de
    3 dias não é gravada. Em todos os casos a resposta é a mesma e nenhum e-mail sai."""
    keys = {'email_key': email_key(data['email']), 'channel_key': channel_key(data['channel_url'])}
    security.rate_limit(f'streamer-apply-ip:{_key("ip", ip)}', DAILY_LIMIT, 86400)
    security.rate_limit(f'streamer-apply-email:{_key("email", keys["email_key"])}', DAILY_LIMIT, 86400)
    security.rate_limit('streamer-apply-all', GLOBAL_DAILY_LIMIT, 86400)
    policy_id = data.pop('policy_version_id')
    now = timeutil.now()
    with tx() as conn:
        terms = streamer_link.current_terms(conn)
        if str(policy_id) != str(terms['id']):
            raise conflict('outdated_terms', 'Os termos foram atualizados. Leia a nova versão e envie de novo.')
        # Envios ao mesmo tempo com o mesmo e-mail ou canal: um por vez, senão os dois entram como novos.
        for value in sorted(keys.values()):
            conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 601))', (value,))
        same = '(email_key=%(email_key)s or channel_key=%(channel_key)s)'
        if one(conn, f"""select 1 from streamer_applications where status='rejected' and decided_at > %(cooldown)s
                and {same} limit 1""", {**keys, 'cooldown': now - REAPPLY_AFTER}):
            return
        previous = one(conn, f"""select id from streamer_applications where status in ('new','review') and {same}
            order by created_at limit 1""", keys)
        partner = None if previous else _partner(conn, keys)
        duplicate = bool(previous or partner)
        row = insert(conn, 'streamer_applications', {
            **data, **keys, 'status': 'duplicate' if duplicate else 'new', 'duplicate_auto': duplicate,
            'duplicate_of': previous['id'] if previous else None, 'duplicate_streamer_id': partner,
            'terms_policy_id': terms['id'], 'terms_version': terms['version'], 'terms_text_hash': terms['text_hash'],
            'terms_accepted_at': now, 'ip_hash': _key('ip', ip), 'created_at': now})
        _event(conn, row['id'], None, 'Candidatura recebida pelo site')
        if duplicate:
            _event(conn, row['id'], None, 'Marcada como duplicada automaticamente: mesmo e-mail ou canal de '
                   + ('outra candidatura em aberto' if previous else 'um streamer já cadastrado'))


# ------------------------------------------------------------------ equipe
def _event(conn, application_id, by_user, note: str) -> None:
    insert(conn, 'streamer_application_events', {'application_id': application_id, 'at': timeutil.now(),
                                                 'by_user': by_user, 'note': note})


def _view(conn, row: dict, include_owner_match: bool) -> dict:
    out = {k: v for k, v in row.items() if k not in ('ip_hash', 'terms_text_hash', 'terms_policy_id', 'email_key', 'channel_key')}
    # Interesse em alugar: o da conta vinculada ao cadastro ou, antes disso, o da conta com o mesmo e-mail confirmado.
    interest = one(conn, '''select min(u.owner_interest_at) at from users u
        where u.deleted_at is null and (u.id=(select user_id from streamers where id=%(sid)s)
              or (lower(u.email)=%(email)s and u.email_verified_at is not null))''',
                   {'sid': row['streamer_id'], 'email': row['email']})
    out['owner_interest_at'] = interest['at']
    if include_owner_match:
        out.update(streamers.owner_match_info(conn, {'email': row['email']}))
    return out


def listing(conn, *, include_owner_match: bool) -> list[dict]:
    rows = all_(conn, 'select * from streamer_applications order by created_at desc limit 500')
    # A coincidência só decide algo na fila aberta (e custa várias consultas por linha).
    return [_view(conn, r, include_owner_match and r['status'] in OPEN) for r in rows]


def detail(conn, application_id, *, include_owner_match: bool) -> dict:
    row = one(conn, 'select * from streamer_applications where id=%s', (application_id,))
    if not row:
        raise not_found('Candidatura não encontrada.')
    events = all_(conn, '''select e.at, e.note, u.username by_username from streamer_application_events e
        left join users u on u.id=e.by_user where e.application_id=%s order by e.id''', (application_id,))
    original = (one(conn, 'select id, name, created_at from streamer_applications where id=%s', (row['duplicate_of'],))
                if row['duplicate_of'] else None)
    partner = (one(conn, 'select id, name from streamers where id=%s', (row['duplicate_streamer_id'],))
               if row['duplicate_streamer_id'] else None)
    return {**_view(conn, row, include_owner_match), 'events': events, 'original': original,
            'original_streamer': partner}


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
    row = _lock(conn, application_id)
    original = one(conn, "select id, name from streamer_applications where id=%s and status<>'duplicate'",
                   (original_id,))
    if not original or original['id'] == row['id']:
        raise unprocessable('invalid_original', 'Escolha a candidatura original.')
    update(conn, 'streamer_applications', row['id'], {
        'status': 'duplicate', 'duplicate_of': original['id'], 'decided_at': timeutil.now(), 'decided_by': by_user})
    _event(conn, row['id'], by_user, f"Marcada como duplicada de {original['name']}")
    audit_event(conn, 'streamer.application_duplicate', 'streamer_applications', row['id'])


def restore(conn, application_id, by_user) -> None:
    """Duplicada por engano volta para Novas."""
    row = _lock(conn, application_id, ('duplicate',))
    update(conn, 'streamer_applications', row['id'], {
        'status': 'new', 'duplicate_auto': False, 'duplicate_of': None, 'duplicate_streamer_id': None,
        'decided_at': None, 'decided_by': None})
    _event(conn, row['id'], by_user, 'Voltou para Novas: não era duplicada')
    audit_event(conn, 'streamer.application_restored', 'streamer_applications', row['id'])


def approve(application_id, *, name: str | None, confirm_owner_match: bool, by_user) -> dict:
    """Cria o cadastro (mesma regra da tela de Parceiros) e NÃO envia nada: a comissão nasce em 0 e o convite só
    sai depois de a equipe definir comissão e cupom (`streamer_email._require_ready`)."""
    with tx(by_user) as conn:
        row = _lock(conn, application_id)
        if one(conn, "select 1 from streamers where lower(email)=%s and status<>'archived'", (row['email'],)):
            raise conflict('email_taken', 'Já existe um streamer com este e-mail. Marque como duplicada.')
        if not confirm_owner_match and streamers.owner_match_reasons(conn, {'email': row['email']}):
            raise conflict('owner_match', 'Esta candidatura pede conferência pela regra de parceria. Confirme para aprovar.')
        created = streamers.create(conn, {
            'name': name or row['name'], 'platforms': sorted(row['platforms']), 'commission_bps': 0,
            'email': row['email'], 'channel_url': row['channel_url'], 'contact': row['whatsapp'],
            'invite_same_email': True,
        }, None, by_user, include_owner_match=False)
        update(conn, 'streamer_applications', row['id'], {
            'status': 'approved', 'streamer_id': created['id'], 'decided_at': timeutil.now(), 'decided_by': by_user})
        _event(conn, row['id'], by_user, 'Aprovada: cadastro criado, aguardando comissão e cupom para o convite')
        audit_event(conn, 'streamer.application_approved', 'streamer_applications', row['id'],
                    details={'streamer_id': str(created['id'])})
    return {'ok': True, 'streamer_id': created['id']}


def rejection_message(name: str, reason: str) -> tuple[str, str, str]:
    paragraphs = [
        'Obrigado pelo interesse em ser parceiro streamer do Time de Fora. Analisamos sua candidatura e, neste '
        'momento, não vamos seguir com a parceria.',
        f'Motivo: {reason}',
        'Isso não muda nada na sua conta no site. Você pode se candidatar de novo depois de 3 dias.',
        'Dúvidas? Fale pelo Suporte do site.',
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
    try:
        provider_id = send_email(row['email'], *rejection_message(row['name'], row['rejection_reason']))
    except Exception as error:
        log.warning('Falha no e-mail de recusa da candidatura %s (%s)', row['id'], type(error).__name__)
        return False
    with tx(by_user) as conn:
        streamer_email._record(conn, provider_id, timeutil.now())
        conn.execute('update streamer_applications set rejection_email_at=%s where id=%s', (timeutil.now(), row['id']))
        _event(conn, row['id'], by_user, 'E-mail de recusa enviado')
    return True


def reject(application_id, reason: str, by_user) -> dict:
    with tx(by_user) as conn:
        row = _lock(conn, application_id)
        update(conn, 'streamer_applications', row['id'], {
            'status': 'rejected', 'rejection_reason': reason, 'decided_at': timeutil.now(), 'decided_by': by_user})
        _event(conn, row['id'], by_user, f'Recusada. Motivo: {reason}')
        audit_event(conn, 'streamer.application_rejected', 'streamer_applications', row['id'])
    return {'ok': True, 'email_sent': send_rejection(application_id, by_user)}


def remove(conn, application_id, reason: str) -> None:
    """Exclusão a pedido do titular. Não mexe no cadastro de streamer já criado."""
    if not one(conn, 'delete from streamer_applications where id=%s returning id', (application_id,)):
        raise not_found('Candidatura não encontrada.')
    audit_event(conn, 'streamer.application_deleted', 'streamer_applications', application_id, reason=reason)


# ------------------------------------------------------------------ retenção
def purge(conn) -> int:
    rows = all_(conn, '''delete from streamer_applications
        where status in ('rejected','duplicate') and coalesce(decided_at, created_at) <= %s returning id''',
                (timeutil.now() - RETENTION,))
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
    conn.execute('delete from streamer_applications where email=lower(%s)', (email,))


def export_for_email(conn, email: str) -> list[dict]:
    return all_(conn, '''select name, email, channel_url, platforms, audience, whatsapp, message, status,
            terms_version, terms_accepted_at, rejection_reason, created_at
        from streamer_applications where email=lower(%s) order by created_at''', (email,))


# ------------------------------------------------------------------ normalização
_URL = re.compile(r'^https://[a-z0-9-]+(\.[a-z0-9-]+)+/[^\s<>"\'\\]+$', re.I)


def channel_url(value: str) -> str | None:
    """Aceita `twitch.tv/nome` ou com http(s) e devolve sempre https. Outro esquema é recusado."""
    value = value.strip().rstrip('/')
    value = re.sub(r'^https?://(www\.)?|^www\.', '', value, flags=re.I)
    value = f'https://{value}'
    return value if len(value) <= 200 and _URL.fullmatch(value) else None
