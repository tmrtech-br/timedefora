"""Google OAuth 2.0 / OpenID Connect (Authorization Code + PKCE).

Não associa contas apenas por coincidência de e-mail: se já existir conta com o
mesmo e-mail e sem vínculo Google, o usuário precisa entrar com senha e vincular
pelo perfil (prova de propriedade das duas contas).
BLOQUEADO POR DEPENDÊNCIA EXTERNA até GOOGLE_CLIENT_ID/SECRET serem configurados.
"""
import base64
import hashlib
import logging
import re
import secrets
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

import httpx

from ..config import settings
from ..core import security, timeutil
from ..core.db import insert, tx
from ..core.errors import AppError
from ..core.usernames import username_problem
from . import auth, avatars, deletion_email
from .settings_store import get_settings

log = logging.getLogger('locaplay.google_oauth')

AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
USERINFO_URL = 'https://openidconnect.googleapis.com/v1/userinfo'


def configured() -> bool:
    return bool(settings.google_client_id and settings.google_client_secret)


def redirect_uri() -> str:
    return settings.frontend_url.rstrip('/') + '/api/auth/google/callback'


def start(intent: str, user_id: str | None, session_id: str | None = None) -> str:
    if not configured():
        raise AppError(503, 'google_not_configured', 'Login com Google ainda não foi configurado neste ambiente.')
    if intent == 'link' and (not user_id or not session_id):
        raise AppError(401, 'auth_required', 'Entre para vincular sua conta Google.')
    state = security.new_token()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    values = {'provider': 'google', 'state_hash': security.sha256(state), 'code_verifier': verifier,
              'intent': intent, 'user_id': user_id, 'expires_at': timeutil.now() + timedelta(minutes=10)}
    if intent == 'link':
        values['session_id'] = session_id
    with tx(actor_id=user_id) as conn:
        if intent == 'link' and not conn.execute(
                '''select 1 from pg_attribute where attrelid = 'public.oauth_states'::regclass
                   and attname = 'session_id' and not attisdropped''').fetchone():
            raise AppError(503, 'google_link_unavailable', 'Vínculo Google temporariamente indisponível.')
        insert(conn, 'oauth_states', values)
    return AUTH_URL + '?' + urlencode({'client_id': settings.google_client_id, 'redirect_uri': redirect_uri(),
                                       'response_type': 'code', 'scope': 'openid email profile', 'state': state,
                                       'code_challenge': challenge, 'code_challenge_method': 'S256',
                                       'prompt': 'select_account'})


def _unique_username(conn, name: str) -> str:
    base = re.sub(r'[^A-Za-z0-9_]', '', (name or 'jogador').split(' ')[0])[:16] or 'jogador'
    if len(base) < 3:
        base = (base + 'jogador')[:8]
    if username_problem(base):
        base = 'jogador'
    candidate = base
    while conn.execute('select 1 from users where lower(username)=lower(%s)', (candidate,)).fetchone():
        candidate = f'{base}{secrets.randbelow(9999):04d}'
    return candidate


def _assert_link_session(conn, st: dict, session_id: str | None, *, lock: bool) -> None:
    if st['intent'] != 'link':
        return
    expected_session = st.get('session_id')
    if (not st.get('user_id') or not expected_session or not session_id
            or not security.consteq(str(session_id), str(expected_session))):
        raise AppError(401, 'invalid_state', 'Sessão de login expirada. Tente novamente.')
    sql = '''select 1 from auth_sessions where id=%s and user_id=%s
             and revoked_at is null and expires_at > %s'''
    if lock:
        sql += ' for share'
    if not conn.execute(sql, (expected_session, st['user_id'], timeutil.now())).fetchone():
        raise AppError(401, 'invalid_state', 'Sessão de login expirada. Tente novamente.')


def _can_import_google_avatar(conn, user_id: str, *, is_new_user: bool = False) -> bool:
    if not avatars.has_google_avatar_opt_out_column(conn):
        return False
    if is_new_user:
        return True
    row = conn.execute(
        """select avatar_url, avatar_google_opt_out from users
           where id=%s and deleted_at is null and status not in ('deleted','suspended')""",
        (user_id,),
    ).fetchone()
    if not row:
        return False
    return not (row.get('avatar_url') or '').strip() and not bool(row.get('avatar_google_opt_out'))


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _try_import_google_avatar(user_id: str, picture_url: str) -> None:
    """Importa a foto do Google fora da transação de login/vínculo sem nunca falhar o acesso."""
    try:
        saved = avatars.import_google_avatar(picture_url)
    except Exception:  # noqa: BLE001
        log.warning('Falha inesperada ao importar foto de perfil do Google (user_id=%s).', user_id)
        return
    if not saved:
        return
    avatar_url, target_path = saved
    try:
        with tx(actor_id=user_id) as conn:
            updated = conn.execute(
                """update users set avatar_url=%s
                   where id=%s and deleted_at is null and status not in ('deleted','suspended')
                     and coalesce(btrim(avatar_url), '') = ''
                     and not avatar_google_opt_out
                   returning id""",
                (avatar_url, user_id),
            ).fetchone()
    except Exception:  # noqa: BLE001
        _unlink_quiet(target_path)
        log.warning('Não foi possível salvar foto importada do Google no perfil (user_id=%s).', user_id)
        return
    if not updated:
        _unlink_quiet(target_path)


def callback(code: str, state: str, ip: str, ua: str, session_id: str | None = None) -> dict:
    """Retorna {'session_token'?, 'redirect'}."""
    if not configured():
        raise AppError(503, 'google_not_configured', 'Login com Google não configurado.')
    with tx() as conn:
        st = conn.execute('select * from oauth_states where state_hash=%s for update', (security.sha256(state or ''),)).fetchone()
        if not st or st['used_at'] or st['expires_at'] <= timeutil.now():
            raise AppError(400, 'invalid_state', 'Sessão de login expirada. Tente novamente.')
        _assert_link_session(conn, st, session_id, lock=False)
        conn.execute('update oauth_states set used_at=%s where id=%s', (timeutil.now(), st['id']))
    try:
        tok = httpx.post(TOKEN_URL, timeout=10, data={
            'code': code, 'client_id': settings.google_client_id, 'client_secret': settings.google_client_secret,
            'redirect_uri': redirect_uri(), 'grant_type': 'authorization_code', 'code_verifier': st['code_verifier']})
        tok.raise_for_status()
        info = httpx.get(USERINFO_URL, timeout=10, headers={'Authorization': f"Bearer {tok.json()['access_token']}"})
        info.raise_for_status()
        info = info.json()
    except (httpx.HTTPError, KeyError, ValueError):
        raise AppError(502, 'google_error', 'Não foi possível concluir o login com Google.')
    sub, email = info.get('sub'), deletion_email.normalize(info.get('email'))
    if not sub or not email or not info.get('email_verified'):
        raise AppError(400, 'google_email_unverified', 'A conta Google precisa ter e-mail verificado.')
    picture = avatars.validate_google_picture_url(info.get('picture'))
    avatar_user_id: str | None = None
    result: dict | None = None
    with tx(actor_id=str(st['user_id']) if st['user_id'] else None) as conn:
        deletion_email.assert_available(conn, email)
        if st['user_id'] and not conn.execute("""select 1 from users where id=%s and deleted_at is null
                and status not in ('deleted','suspended') for share""", (st['user_id'],)).fetchone():
            raise AppError(401, 'invalid_state', 'Sessão de login expirada. Tente novamente.')
        _assert_link_session(conn, st, session_id, lock=True)
        linked = conn.execute("""select l.user_id from linked_accounts l join users u on u.id=l.user_id
                                 where l.provider='google' and l.provider_subject=%s and l.unlinked_at is null
                                 and u.deleted_at is null""", (sub,)).fetchone()
        # card 610: vínculo que sobrou em conta excluída (até rodar release_deleted_identities).
        if not linked and conn.execute("""select 1 from linked_accounts where provider='google'
                and provider_subject=%s and unlinked_at is null""", (sub,)).fetchone():
            return {'redirect': '/perfil?google=ja_vinculado' if st['intent'] == 'link'
                    else '/entrar?erro=google_conta_excluida'}
        if st['intent'] == 'link':
            if linked and str(linked['user_id']) != str(st['user_id']):
                return {'redirect': '/perfil?google=ja_vinculado'}
            if not linked:
                insert(conn, 'linked_accounts', {'user_id': st['user_id'], 'provider': 'google', 'link_type': 'oauth',
                                                 'provider_subject': sub, 'provider_email': email,
                                                 'display_name': info.get('name')})
            uid = str(st['user_id'])
            if picture and _can_import_google_avatar(conn, uid):
                avatar_user_id = uid
            result = {'redirect': '/perfil?google=vinculado'}
        else:
            is_new_user = False
            if linked:
                user_id = str(linked['user_id'])
                u = conn.execute('select status from users where id=%s', (user_id,)).fetchone()
                if u['status'] in ('suspended', 'deleted'):
                    return {'redirect': '/entrar?erro=conta_suspensa'}
                redirect_to = '/'
            else:
                if conn.execute('select 1 from users where lower(email)=%s and deleted_at is null', (email,)).fetchone():
                    return {'redirect': '/entrar?erro=google_vincular'}
                if not get_settings(conn).get('signup_enabled', True):
                    return {'redirect': '/entrar?erro=cadastro_desativado'}
                u = insert(conn, 'users', {'full_name': (info.get('name') or email.split('@')[0])[:120].ljust(3, '_'),
                                           'username': _unique_username(conn, info.get('given_name') or info.get('name') or ''),
                                           'email': email, 'status': 'active', 'email_verified_at': timeutil.now(),
                                           'password_hash': None})
                user_id = str(u['id'])
                conn.execute("insert into role_assignments(user_id, role_id) select %s, id from roles where code='client'", (user_id,))
                conn.execute('insert into notification_preferences(user_id) values (%s)', (user_id,))
                insert(conn, 'linked_accounts', {'user_id': user_id, 'provider': 'google', 'link_type': 'oauth',
                                                 'provider_subject': sub, 'provider_email': email, 'display_name': info.get('name')})
                redirect_to = '/aceite-termos'
                is_new_user = True
            if picture and _can_import_google_avatar(conn, user_id, is_new_user=is_new_user):
                avatar_user_id = user_id
            conn.execute('update users set last_login_at=%s where id=%s', (timeutil.now(), user_id))
            token = auth.create_session(conn, user_id, ip, ua)
            result = {'session_token': token, 'redirect': redirect_to}
    if avatar_user_id and picture:
        _try_import_google_avatar(avatar_user_id, picture[0])
    return result
