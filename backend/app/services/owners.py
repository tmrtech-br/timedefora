"""Programa de aluguel de console: interesse do usuário e adesão como proprietário (aceite por cláusula + senha)."""
import psycopg
from psycopg.types.json import Jsonb

from ..core import security, timeutil
from ..core.db import audit_event, one
from ..core.errors import conflict, forbidden, unprocessable
from . import legal, notifications, owner_terms
from .preparation import notify_staff
from .settings_store import get_settings

SOURCES = {'signup': 'Cadastro no site', 'landing': 'Página "Alugue seu console"', 'portal': 'Portal do proprietário',
           'streamer': 'Aceite do convite de streamer'}


def _notify_support(conn, event: str, variables: dict, dedupe: str, link: str) -> None:
    """Avisa a equipe (sino + e-mail) e também o e-mail do suporte configurado em Parâmetros."""
    notify_staff(conn, event, variables, dedupe=dedupe, link=link)
    to = str(get_settings(conn).get('support_email') or '').strip()
    if not to:
        return
    sender = one(conn, '''select u.id from users u join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
                          join roles r on r.id=ra.role_id and r.code='superadmin'
                          where u.deleted_at is null and u.status='active' order by u.created_at limit 1''')
    if sender:
        notifications.notify(conn, str(sender['id']), event, variables, dedupe=f'{dedupe}:support', link=link,
                             email_to=to, in_app=False)


def register_interest(conn, user_id: str, source: str) -> bool:
    """Registra o interesse (uma vez) e avisa o suporte. Devolve False se já havia interesse registrado."""
    user = one(conn, 'select id, full_name, username, email, owner_interest_at from users where id=%s for update', (user_id,))
    if not user or user['owner_interest_at']:
        return False
    now = timeutil.now()
    conn.execute('update users set owner_interest_at=%s, owner_interest_source=%s where id=%s', (now, source, user_id))
    audit_event(conn, 'owner.interest', 'users', user_id, details={'source': source})
    _notify_support(conn, 'owner_interest', {
        'interessado': user['full_name'] or user['username'], 'email_interessado': user['email'], 'usuario_interessado': user['username'],
        'origem': SOURCES.get(source, source), 'quando': timeutil.fmt(now)}, dedupe=f'owner_interest:{user_id}', link='/admin/usuarios')
    return True


def current_terms(conn) -> dict:
    t = owner_terms.document(conn)
    if not t:
        raise unprocessable('no_terms', 'Termos do proprietário indisponíveis. Fale com o suporte.')
    body = legal.render(conn, t['body'])
    result = {**t, 'body': body, 'sections': legal.sections(body)}
    return {**result, 'text_hash': owner_terms.fingerprint(result)}


def is_active_owner(conn, user_id) -> bool:
    """O proprietário ainda existe (não excluído) e mantém o papel. Sem isso o console/conta está órfão e a equipe pode limpar."""
    return user_id is not None and bool(one(conn, """select 1 from users u
        join role_assignments ra on ra.user_id=u.id and ra.revoked_at is null
        join roles r on r.id=ra.role_id and r.code='owner' where u.id=%s and u.deleted_at is null""", (user_id,)))


def enroll(conn, p, policy_id, accepted_sections: list[int], password: str, ip: str, text_hash: str | None = None) -> dict:
    """Adesão: exige aceitar todas as cláusulas da versão vigente e confirmar a senha. Concede o papel de proprietário."""
    return _accept_terms(conn, p, policy_id, accepted_sections, password, ip, text_hash, renewal=False)


def reaccept_terms(conn, p, policy_id, accepted_sections: list[int], password: str, ip: str, text_hash: str) -> dict:
    """Novo aceite explícito; não concede papel, altera cadastro ou repete a adesão."""
    return _accept_terms(conn, p, policy_id, accepted_sections, password, ip, text_hash, renewal=True)


def _accept_terms(conn, p, policy_id, accepted_sections, password, ip, text_hash, *, renewal):
    if p.is_staff:
        raise forbidden('Contas da equipe não podem ser proprietárias. Use uma conta pessoal.')
    owner_terms.lock(conn)
    # Serializa duas adesões do mesmo usuário, inclusive concessão do papel e notificações.
    user = one(conn, """select password_hash, full_name, username, email,
                               to_jsonb(users) ? 'adult_confirmed_at' as has_adult_col,
                               to_jsonb(users)->>'adult_confirmed_at' as adult_confirmed_at
                        from users where id=%s for update""", (p.user_id,))
    if not user or (user.get('has_adult_col', True) and user.get('adult_confirmed_at') is None):
        raise forbidden('A adesão ao programa de proprietários é exclusiva para maiores de 18 anos.',
                        code='adult_confirmation_required')
    if renewal and not one(conn, '''select 1 from role_assignments ra join roles r on r.id=ra.role_id
                                   where ra.user_id=%s and r.code='owner' and ra.revoked_at is null''', (p.user_id,)):
        raise forbidden()
    terms = current_terms(conn)
    if str(policy_id) != str(terms['id']):
        raise conflict('outdated_terms', 'Os termos foram atualizados. Recarregue a página e leia a nova versão.')
    if sorted(set(accepted_sections)) != list(range(len(terms['sections']))):
        raise unprocessable('acceptance_required', 'Marque o aceite de todas as cláusulas para continuar.')
    security.rate_limit(f'owner_enroll:{p.user_id}', 8, 900)
    owner_terms.confirm_text(terms, text_hash)
    if not user or not security.verify_password(user['password_hash'], password):
        raise unprocessable('invalid_password', 'Senha incorreta. Digite a senha da sua conta para confirmar.',
                            fields={'password': 'Senha incorreta.'})
    now = timeutil.now()
    # A data de início pode ter sido cruzada durante a verificação de senha.
    latest = current_terms(conn)
    if latest['text_hash'] != terms['text_hash']:
        raise conflict('outdated_terms', 'Os termos foram atualizados. Recarregue a página e leia a nova versão.')
    if not renewal and not one(conn, '''select 1 from role_assignments ra join roles r on r.id=ra.role_id
                        where ra.user_id=%s and r.code='owner' and ra.revoked_at is null''', (p.user_id,)):
        conn.execute("insert into role_assignments(user_id, role_id) select %s, id from roles where code='owner' on conflict do nothing",
                     (p.user_id,))
    try:
        accepted = one(conn, '''insert into policy_acceptances(user_id, policy_id, context, ip, details) values (%s,%s,'owner_enrollment',%s,%s)
                                on conflict (user_id, policy_id) where context='owner_enrollment' do nothing returning id''',
                       (p.user_id, terms['id'], ip, Jsonb(
                           {'sections': terms['sections'], 'password_confirmed': True, 'accepted_at': now.isoformat(),
                            'title': terms['title'], 'body': terms['body'], 'version': terms['version'], 'text_hash': terms['text_hash']})))
    except psycopg.errors.CheckViolation as error:
        if error.diag.constraint_name == 'owner_terms_v21_outdated':
            raise conflict('outdated_terms', 'Os termos foram atualizados. Recarregue a página e leia a nova versão.')
        raise
    if not renewal:
        conn.execute('update users set owner_interest_at=coalesce(owner_interest_at, %s), owner_interest_source=coalesce(owner_interest_source, %s) where id=%s',
                     (now, 'portal', p.user_id))
    if accepted:
        # Card 597: registra quando a adesão foi autorizada no cadastro de streamer ("É proprietário").
        authorized = not renewal and bool(one(conn, '''select 1 from streamers where user_id=%s and owner_authorized
                                                      and status<>'archived' ''', (p.user_id,)))
        audit_event(conn, 'owner.terms_reaccepted' if renewal else 'owner.terms_accepted', 'policy_acceptances', accepted['id'],
                    details={'version': terms['version'], 'text_hash': terms['text_hash'], 'ip': ip,
                             'sections': len(terms['sections']), 'password_confirmed': True,
                             **({'streamer_authorized': True} if authorized else {})})
    if accepted and not renewal:
        _notify_support(conn, 'owner_enrolled', {'interessado': user['full_name'] or user['username'], 'email_interessado': user['email'],
                                                 'versao': terms['version'], 'quando': timeutil.fmt(now)},
                        dedupe=f"owner_enrolled:{p.user_id}:{terms['id']}", link='/admin/aprovacoes')
    return {'ok': True, 'version': terms['version']}
