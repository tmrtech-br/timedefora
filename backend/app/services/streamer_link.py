"""Card 597 (S1): vínculo do streamer com uma conta do site, por convite, e aceite dos termos do streamer.

O recebedor é SOMENTE `streamers.user_id`, gravado quando a própria pessoa digita o código enviado por e-mail.
O código nunca é devolvido por API nem registrado em log: no banco fica só o HMAC da parte secreta."""
from __future__ import annotations

import logging
import secrets
from datetime import timedelta
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from ..core import security, timeutil
from ..core.db import all_, audit_event, insert, one, tx
from ..core.errors import AppError, conflict, forbidden, not_found, unprocessable
from . import legal, notifications, owner_terms

log = logging.getLogger(__name__)

PAGE = '/streamer'
CODE_TTL = timedelta(days=7)
MAX_ATTEMPTS = 5                          # por convite (cadastro)
LOCK_FOR = timedelta(minutes=30)
_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'   # sem 0/O e 1/I
_SELECTOR, _SECRET = 6, 10
TERMS_KIND, TERMS_CONTEXT = 'streamer_terms', 'streamer_enrollment'


def _invalid():
    # Uma mensagem só: não revela se o código existe, venceu, foi usado ou está bloqueado.
    return unprocessable('invalid_invite', 'Código inválido ou vencido. Peça um novo código à equipe Time de Fora.')


def normalize(code: str) -> str:
    return ''.join(c for c in code.upper() if c.isalnum())


def _hash(selector: str, secret: str) -> str:
    return security.hmac_hex('streamer-invite', selector, secret)


# ------------------------------------------------------------------ convite (equipe)
def prepare_invite(conn, streamer: dict, by_user) -> tuple[str, str]:
    """Cria o convite ainda INATIVO e devolve (id, código). Só passa a valer em `activate_invite`, depois que o
    e-mail saiu: falha no envio não invalida o código anterior nem deixa um código que ninguém recebeu."""
    if streamer['status'] == 'archived':
        raise conflict('streamer_archived', 'Streamer arquivado: reative o cadastro antes de convidar.')
    if streamer['user_id']:
        raise conflict('streamer_linked', 'Este cadastro já está vinculado. Desvincule antes de gerar outro código.')
    if not streamer['email']:
        raise conflict('no_email', 'Cadastre o e-mail do streamer antes de enviar.')
    now = timeutil.now()
    selector = ''.join(secrets.choice(_ALPHABET) for _ in range(_SELECTOR))
    secret = ''.join(secrets.choice(_ALPHABET) for _ in range(_SECRET))
    row = insert(conn, 'streamer_invites', {
        'streamer_id': streamer['id'], 'selector': selector, 'code_hash': _hash(selector, secret),
        'email': streamer['email'], 'expires_at': now + CODE_TTL, 'invalidated_at': now, 'created_by': by_user,
        'created_at': now})
    code = selector + secret
    return row['id'], '-'.join(code[i:i + 4] for i in range(0, len(code), 4))


def activate_invite(conn, streamer_id, invite_id) -> bool:
    """Liga o convite enviado e invalida os anteriores. Falso se o cadastro mudou enquanto o e-mail saía."""
    streamer = one(conn, 'select email, user_id, status from streamers where id=%s for no key update', (streamer_id,))
    invite = one(conn, 'select email from streamer_invites where id=%s', (invite_id,))
    if (not streamer or not invite or streamer['user_id'] or streamer['status'] == 'archived'
            or streamer['email'] != invite['email']):
        return False
    invalidate_invites(conn, streamer_id)
    conn.execute('update streamer_invites set invalidated_at=null where id=%s', (invite_id,))
    audit_event(conn, 'streamer.invited', 'streamers', streamer_id)
    return True


def discard_invite(invite_id) -> None:
    with tx() as conn:
        conn.execute('delete from streamer_invites where id=%s and used_at is null', (invite_id,))


def invalidate_invites(conn, streamer_id) -> None:
    conn.execute('''update streamer_invites set invalidated_at=%s
                    where streamer_id=%s and used_at is null and invalidated_at is null''',
                 (timeutil.now(), streamer_id))


def access_info(conn, rows: list[dict]) -> dict:
    """Situação do acesso de cada cadastro, para a tela do admin."""
    ids = [r['id'] for r in rows]
    names = {r['id']: r['username'] for r in all_(conn, '''select s.id, u.username from streamers s
                                                          join users u on u.id=s.user_id where s.id = any(%s)''', (ids,))}
    live = {r['streamer_id']: r['expires_at'] for r in all_(conn, '''select streamer_id, expires_at
        from streamer_invites where streamer_id = any(%s) and used_at is null and invalidated_at is null''', (ids,))}
    now = timeutil.now()
    out = {}
    for sid in ids:
        expires = live.get(sid)
        state = ('linked' if sid in names else 'none' if not expires else 'invited' if expires > now else 'expired')
        out[sid] = {'access': state, 'linked_username': names.get(sid),
                    'invite_expires_at': expires if state == 'invited' else None}
    return out


# ------------------------------------------------------------------ aviso
def _tell(conn, user_id, streamer_name: str, message: str, admin_message: str) -> None:
    """Aviso à pessoa e aos administradores a cada vínculo e desvínculo."""
    key = uuid4().hex
    if user_id:
        notifications.notify(conn, str(user_id), 'streamer_access', {'aviso': message},
                             dedupe=f'streamer-access:{user_id}:{key}', link=PAGE)
    admins = all_(conn, """select distinct u.id from users u
        join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
        join roles r on r.id=ra.role_id and r.code in ('admin','superadmin')
        where u.status='active' and u.deleted_at is null""")
    for admin in admins:
        notifications.notify(conn, str(admin['id']), 'streamer_access',
                             {'aviso': f'{streamer_name}: {admin_message}'},
                             dedupe=f'streamer-access:{admin["id"]}:{key}', link='/admin/streamers')


def unlink(conn, streamer: dict, reason: str) -> bool:
    """Desfaz o vínculo e o convite. O que ainda não foi enviado fica retido até um novo vínculo."""
    invalidate_invites(conn, streamer['id'])
    if not streamer['user_id']:
        return False
    conn.execute('''update streamers set user_id=null, linked_at=null, linked_via=null, payout_blocked_at=%s
                    where id=%s''', (timeutil.now(), streamer['id']))
    audit_event(conn, 'streamer.unlinked', 'streamers', streamer['id'], reason=reason,
                details={'user_id': str(streamer['user_id'])})
    _tell(conn, streamer['user_id'], streamer['name'],
          'A sua conta foi desvinculada do cadastro de streamer. Comissões ainda não enviadas ficam retidas '
          'até um novo vínculo ou até a equipe cadastrar de novo a chave Pix.', f'vínculo desfeito. Motivo: {reason}')
    return True


# ------------------------------------------------------------------ pessoa
def _require_personal(principal) -> None:
    if principal.is_staff:
        raise forbidden('Contas da equipe não usam o portal do streamer. Use uma conta pessoal.',
                        code='staff_not_allowed')


def linked(conn, user_id) -> dict | None:
    return one(conn, '''select id, name, status, owner_authorized, destination_enc, destination_masked, pix_key_type, pix_updated_at from streamers where user_id=%s
                        order by (status='archived'), linked_at desc limit 1''', (user_id,))


def redeem(principal, code: str, ip: str) -> dict:
    """Vincula a conta da sessão ao cadastro do código. Nenhum id de pessoa ou de cadastro vem do cliente."""
    _require_personal(principal)
    security.rate_limit(f'streamer-code:{principal.user_id}', 5, 900)
    security.rate_limit(f'streamer-code-ip:{ip}', 20, 900)
    code = normalize(code)
    selector, secret = code[:_SELECTOR], code[_SELECTOR:]
    try:
        with tx(principal.user_id) as conn:
            result = _redeem(conn, principal.user_id, selector, secret)
    except psycopg.errors.UniqueViolation:
        raise conflict('already_linked', 'Sua conta já está vinculada a um cadastro de streamer.')
    if result is None:          # fora da transação: a contagem de tentativas precisa ficar gravada
        raise _invalid()
    return result


def _redeem(conn, user_id, selector: str, secret: str) -> dict | None:
    user = one(conn, 'select status, email_verified_at, email from users where id=%s for update', (user_id,))
    if not user or user['status'] != 'active' or not user['email_verified_at']:
        raise forbidden('Confirme seu e-mail e mantenha a conta ativa para vincular.', code='account_not_eligible')
    if one(conn, "select 1 from streamers where user_id=%s and status<>'archived'", (user_id,)):
        raise conflict('already_linked', 'Sua conta já está vinculada a um cadastro de streamer.')
    found = one(conn, 'select id, streamer_id from streamer_invites where selector=%s', (selector,))
    if not found:
        return None
    # Mesma ordem da edição e da compra: cupons, depois o cadastro, depois o convite.
    conn.execute('select id from coupons where streamer_id=%s order by id for update', (found['streamer_id'],)).fetchall()
    streamer = one(conn, 'select * from streamers where id=%s for no key update', (found['streamer_id'],))
    invite = one(conn, 'select * from streamer_invites where id=%s for update', (found['id'],))
    now = timeutil.now()
    if (not streamer or not invite or invite['used_at'] or invite['invalidated_at'] or invite['expires_at'] <= now
            or (invite['locked_until'] and invite['locked_until'] > now)):
        return None
    if not security.consteq(invite['code_hash'], _hash(selector, secret)):
        attempts = invite['attempts'] + 1
        locked = now + LOCK_FOR if attempts >= MAX_ATTEMPTS else None
        conn.execute('update streamer_invites set attempts=%s, locked_until=%s where id=%s',
                     (0 if locked else attempts, locked, invite['id']))
        if locked:
            audit_event(conn, 'streamer.invite_locked', 'streamers', streamer['id'])
        return None
    if streamer['status'] == 'archived' or streamer['user_id'] or streamer['email'] != invite['email']:
        return None
    # Card 601: só depois do código conferido, para não revelar nada a quem não o tem. O convite não é gasto.
    if streamer.get('invite_same_email') and (user['email'] or '').lower() != invite['email'].lower():
        raise forbidden('Este código só vale para a conta com o mesmo e-mail da candidatura. Entre com essa conta.',
                        code='email_mismatch')
    conn.execute("""update streamers set user_id=%s, linked_at=%s, linked_via='invite', payout_blocked_at=null
                    where id=%s""", (user_id, now, streamer['id']))
    conn.execute('update streamer_invites set used_at=%s, used_by=%s where id=%s', (now, user_id, invite['id']))
    audit_event(conn, 'streamer.linked', 'streamers', streamer['id'], details={'user_id': str(user_id)})
    username = one(conn, 'select username from users where id=%s', (user_id,))['username']
    _tell(conn, user_id, streamer['name'], 'A sua conta foi vinculada ao cadastro de streamer.',
          f'vinculado a @{username}.')
    return {'ok': True}


# ------------------------------------------------------------------ termos
def current_terms(conn) -> dict:
    doc = one(conn, '''select id, version, title, body, published_at from policy_documents
                       where kind=%s and is_current''', (TERMS_KIND,))
    if not doc:
        raise unprocessable('no_terms', 'Termos do streamer indisponíveis. Fale com o suporte.')
    from . import payout_deadline
    if payout_deadline.is_streamer_payout_terms(doc['body']):
        body = legal.render(conn, doc['body'])
    else:
        # Versões antigas mantêm os sete dias publicados, mesmo após troca do parâmetro.
        from .settings_store import get_settings
        st = {**get_settings(conn), 'payout_delay_days': 7}
        body = legal.render_from_settings(st, doc['body'], ai_retention_days=legal._ai_retention_days(conn))
    result = {**doc, 'body': body, 'sections': legal.sections(body)}
    return {**result, 'text_hash': owner_terms.fingerprint(result)}


def accepted_at(conn, user_id, policy_id):
    row = one(conn, 'select accepted_at from policy_acceptances where user_id=%s and policy_id=%s and context=%s',
              (user_id, policy_id, TERMS_CONTEXT))
    return row['accepted_at'] if row else None


def terms_pending(conn, user_id) -> bool:
    """Todo streamer vinculado precisa do aceite antes do cadastro de recebimento, mesmo sendo proprietário de
    console: os termos de proprietário não tratam de cupom nem de comissão. O envio pelo Stripe não confere o
    aceite (`stripe_splits.transfer`): quem já tinha conta ativa continua recebendo."""
    return conn.execute('''select 1 where exists (select 1 from streamers where user_id=%(user)s)
        and not exists (select 1 from policy_acceptances a join policy_documents d on d.id=a.policy_id
            where a.user_id=%(user)s and a.context=%(context)s and d.kind=%(kind)s and d.is_current)''',
                        {'user': user_id, 'context': TERMS_CONTEXT, 'kind': TERMS_KIND}).fetchone() is not None


def access(conn, principal) -> dict:
    """O que a página do streamer mostra: só o que é da própria conta."""
    _require_personal(principal)
    mine = linked(conn, principal.user_id)
    if not mine:
        return {'linked': False, 'same_as_owner_pix': None}
    from . import streamer_retention
    from . import streamers
    terms = current_terms(conn)
    is_owner = 'owner' in principal.roles
    return {'linked': True, 'name': mine['name'], 'status': mine['status'],
            'owner_authorized': mine['owner_authorized'], 'is_owner': is_owner,
            'has_pix': streamer_retention.has_pix(mine), 'pix_masked': mine['destination_masked'],
            'pix_key_type': mine['pix_key_type'],
            'same_as_owner_pix': streamers.same_as_owner_pix(conn, principal.user_id, mine['destination_enc']),
            'retention': streamer_retention.at_risk(conn, mine['id']),
            'terms': {**terms, 'accepted_at': accepted_at(conn, principal.user_id, terms['id'])}}


def accept_terms(conn, principal, policy_id, accepted_sections: list[int], password: str, ip: str,
                 text_hash: str) -> dict:
    _require_personal(principal)
    user = one(conn, '''select password_hash, to_jsonb(users) ? 'adult_confirmed_at' as has_adult_col,
                               to_jsonb(users)->>'adult_confirmed_at' as adult_confirmed_at
                        from users where id=%s for update''', (principal.user_id,))
    if not linked(conn, principal.user_id):
        raise not_found('Sua conta não está vinculada a um cadastro de streamer.')
    if not user or (user['has_adult_col'] and user['adult_confirmed_at'] is None):
        raise forbidden('A parceria de streamer é exclusiva para maiores de 18 anos.',
                        code='adult_confirmation_required')
    terms = current_terms(conn)
    if str(policy_id) != str(terms['id']):
        raise conflict('outdated_terms', 'Os termos foram atualizados. Recarregue a página e leia a nova versão.')
    if sorted(set(accepted_sections)) != list(range(len(terms['sections']))):
        raise unprocessable('acceptance_required', 'Marque o aceite de todas as cláusulas para continuar.')
    security.rate_limit(f'streamer_terms:{principal.user_id}', 8, 900)
    owner_terms.confirm_text(terms, text_hash)
    if not user['password_hash']:
        raise unprocessable('password_not_set', 'Sua conta entra com o Google e ainda não tem senha. Crie uma senha '
                                                'no seu perfil e volte para aceitar os termos.')
    if not security.verify_password(user['password_hash'], password):
        raise unprocessable('invalid_password', 'Senha incorreta. Digite a senha da sua conta para confirmar.',
                            fields={'password': 'Senha incorreta.'})
    if accepted_at(conn, principal.user_id, terms['id']):
        return {'ok': True, 'version': terms['version']}
    row = insert(conn, 'policy_acceptances', {
        'user_id': principal.user_id, 'policy_id': terms['id'], 'context': TERMS_CONTEXT, 'ip': ip,
        'details': Jsonb({
            'sections': terms['sections'], 'password_confirmed': True, 'accepted_at': timeutil.now().isoformat(),
            'title': terms['title'], 'body': terms['body'], 'version': terms['version'],
            'text_hash': terms['text_hash']})})
    audit_event(conn, 'streamer.terms_accepted', 'policy_acceptances', row['id'],
                details={'version': terms['version'], 'text_hash': terms['text_hash'], 'ip': ip})
    return {'ok': True, 'version': terms['version']}
