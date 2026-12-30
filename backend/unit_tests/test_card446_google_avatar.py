"""Card 446: testes unitários da importação segura de foto Google e remoção de avatar."""
from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import httpx
import pytest
from PIL import Image

from app.core import endpoint_http, security, timeutil
from app.core.deps import Principal
from app.routers import me as me_router
from app.services import avatars, google_oauth


def _make_image(fmt: str = 'PNG', size: tuple[int, int] = (32, 32), exif_orientation: int | None = None) -> bytes:
    buf = BytesIO()
    img = Image.new('RGB', size, color=(64, 128, 220))
    if exif_orientation is not None and fmt == 'JPEG':
        exif = Image.Exif()
        exif[0x0112] = exif_orientation
        exif[0x010E] = 'exif-privado'
        img.save(buf, format='JPEG', exif=exif.tobytes())
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


def _principal(user_id: str) -> Principal:
    return Principal(
        user_id=user_id,
        session_id='sess-1',
        username='jogador',
        full_name='Jogador Teste',
        email='jogador@example.invalid',
        status='active',
        email_verified=True,
        roles={'client'},
    )


@pytest.mark.parametrize('url', [
    'https://lh3.googleusercontent.com/a/ACg8ocK123456=s96-c',
    'https://lh1.googleusercontent.com/a-/AOh14G123=s96-c',
    'https://lh6.googleusercontent.com/photo.jpg?sz=96',
    'https://lh3.googleusercontent.com:443/a/foto',
    '  https://lh4.googleusercontent.com/a/trimmed  ',
])
def test_validate_google_picture_url_accepts_google_image_hosts(url):
    res = avatars.validate_google_picture_url(url)
    assert res is not None
    normalized, host = res
    assert normalized == url.strip()
    assert host.endswith('.googleusercontent.com')


@pytest.mark.parametrize('url', [
    None,
    123,
    '',
    '   ',
    'http://lh3.googleusercontent.com/a/foto=s96-c',
    'https://lh3.googleusercontent.com:8443/a/foto',
    'https://lh3.googleusercontent.com:80/a/foto',
    'https://user:pass@lh3.googleusercontent.com/a/foto',
    'https://lh3.googleusercontent.com/a/foto#frag',
    'https://lh3.googleusercontent.com/',
    'https://lh3.googleusercontent.com',
    'https://lh3.googleusercontent.com/a/../secret',
    'https://lh3.googleusercontent.com/a/foto\nnewline',
    'https://lh3.googleusercontent.com/a\\foto',
    'https://lh3.googleusercontent.com/' + 'a' * 2100,
    'https://lh0.googleusercontent.com/a/foto',
    'https://lh7.googleusercontent.com/a/foto',
    'https://1.2.3.4.bc.googleusercontent.com/a/foto',
    'https://doc-00.docs.googleusercontent.com/a/foto',
    'https://googleusercontent.com/a/foto',
    'https://lh3.googleusercontent.com.evil.example/a/foto',
    'https://evil.example/lh3.googleusercontent.com/a/foto',
    'https://accounts.google.com/a/foto',
    'https://127.0.0.1/a/foto.png',
    'https://169.254.169.254/latest/meta-data',
    'https://[::1]/a/foto.png',
])
def test_validate_google_picture_url_rejects_untrusted_or_malformed(url):
    assert avatars.validate_google_picture_url(url) is None


@pytest.mark.parametrize('blocked_ip', [
    '127.0.0.1',
    '10.0.0.5',
    '169.254.169.254',
    '::1',
    '::ffff:127.0.0.1',
])
def test_import_google_avatar_blocks_private_dns_ssrf(tmp_path, monkeypatch, blocked_ip):
    def fake_dns(host, port):
        family = 23 if ':' in blocked_ip else 2
        return [(family, 1, 6, '', (blocked_ip, port))]

    monkeypatch.setattr(endpoint_http, '_lookup_dns', fake_dns)
    saved = avatars.import_google_avatar(
        'https://lh3.googleusercontent.com/a/ssrf-test=s96-c',
        media_dir=tmp_path,
        timeout=2.0,
    )
    assert saved is None
    assert not (tmp_path / 'avatars').exists()


def _patch_mock_transport(monkeypatch, handler):
    monkeypatch.setattr(endpoint_http, '_Transport', lambda host, port, nets, deadline: httpx.MockTransport(handler))


def test_import_google_avatar_downloads_sanitizes_and_saves_locally(tmp_path, monkeypatch):
    raw_jpeg = _make_image('JPEG', (20, 40), exif_orientation=6)

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == 'https://lh3.googleusercontent.com/a/foto-valida=s96-c'
        assert request.headers.get('accept-encoding') == 'identity'
        return httpx.Response(200, headers={'content-type': 'image/jpeg'}, content=raw_jpeg)

    _patch_mock_transport(monkeypatch, handler)
    saved = avatars.import_google_avatar('https://lh3.googleusercontent.com/a/foto-valida=s96-c', media_dir=tmp_path)
    assert saved is not None
    avatar_url, target_path = saved
    assert avatar_url.startswith('/api/media/avatars/')
    assert avatar_url.endswith('.jpg')
    assert target_path.is_file()
    with Image.open(target_path) as img:
        assert img.size == (40, 20)
        assert len(img.getexif()) == 0


@pytest.mark.parametrize('case', [
    'redirect_302',
    'status_404',
    'gzip_encoding',
    'svg_content_type',
    'html_content_type',
    'gif_content_type',
    'oversized_content_length',
    'oversized_body',
    'forged_magic_bytes',
    'corrupt_png',
    'too_many_pixels',
])
def test_import_google_avatar_rejects_unsafe_responses(tmp_path, monkeypatch, case):
    def handler(request: httpx.Request) -> httpx.Response:
        if case == 'redirect_302':
            return httpx.Response(302, headers={'location': 'http://169.254.169.254/latest/meta-data'})
        if case == 'status_404':
            return httpx.Response(404, headers={'content-type': 'image/png'}, content=_make_image('PNG'))
        if case == 'gzip_encoding':
            return httpx.Response(200, headers={'content-type': 'image/png', 'content-encoding': 'gzip'}, content=_make_image('PNG'))
        if case == 'svg_content_type':
            return httpx.Response(200, headers={'content-type': 'image/svg+xml'}, content=b'<svg></svg>')
        if case == 'html_content_type':
            return httpx.Response(200, headers={'content-type': 'text/html'}, content=b'<html></html>')
        if case == 'gif_content_type':
            return httpx.Response(200, headers={'content-type': 'image/gif'}, content=b'GIF89a')
        if case == 'oversized_content_length':
            return httpx.Response(200, headers={'content-type': 'image/png', 'content-length': str(avatars.AVATAR_MAX_BYTES + 1)}, content=b'x')
        if case == 'oversized_body':
            return httpx.Response(200, headers={'content-type': 'image/png'}, content=_make_image('PNG') + b'\x00' * (avatars.AVATAR_MAX_BYTES + 10))
        if case == 'forged_magic_bytes':
            return httpx.Response(200, headers={'content-type': 'image/png'}, content=b'<html>not-an-image</html>')
        if case == 'corrupt_png':
            return httpx.Response(200, headers={'content-type': 'image/png'}, content=b'\x89PNG\r\n\x1a\ncorrupted')
        if case == 'too_many_pixels':
            buf = BytesIO()
            Image.new('1', (5000, 10)).save(buf, format='PNG')
            return httpx.Response(200, headers={'content-type': 'image/png'}, content=buf.getvalue())
        raise AssertionError(case)

    _patch_mock_transport(monkeypatch, handler)
    saved = avatars.import_google_avatar('https://lh3.googleusercontent.com/a/test=s96-c', media_dir=tmp_path)
    assert saved is None
    avatars_dir = tmp_path / 'avatars'
    assert not avatars_dir.exists() or list(avatars_dir.iterdir()) == []


def test_delete_avatar_sets_opt_out_and_removes_only_safe_local_file(tmp_path, monkeypatch):
    avatars_dir = tmp_path / 'avatars'
    avatars_dir.mkdir(parents=True)
    own_file = avatars_dir / 'atual.png'
    own_file.write_bytes(_make_image('PNG'))
    outside_file = tmp_path / 'keep.txt'
    outside_file.write_text('keep', encoding='utf-8')

    monkeypatch.setattr(me_router, 'MEDIA_DIR', tmp_path)
    state = {'avatar_url': '/api/media/avatars/atual.png', 'opt_out': False}

    class FakeConn:
        def execute(self, sql, params=()):
            q = ' '.join(sql.lower().split())
            if 'from pg_attribute' in q:
                return type('R', (), {'fetchone': lambda self: {'exists': 1}})()
            if 'update users set avatar_url=null, avatar_google_opt_out=true' in q:
                state['avatar_url'] = None
                state['opt_out'] = True
                return type('R', (), {'fetchone': lambda self: None})()
            raise AssertionError(q)

    @contextmanager
    def fake_tx():
        yield FakeConn()

    monkeypatch.setattr(me_router, 'tx', fake_tx)
    monkeypatch.setattr(me_router, 'one', lambda conn, sql, params: {'avatar_url': state['avatar_url']})

    res = me_router.delete_avatar(p=_principal('u1'))
    assert res == {'avatar_url': None}
    assert state['avatar_url'] is None
    assert state['opt_out'] is True
    assert not own_file.exists()

    # Path traversal em avatar_url legado nunca apaga arquivo fora de avatars/.
    state['avatar_url'] = '/api/media/avatars/../keep.txt'
    res2 = me_router.delete_avatar(p=_principal('u1'))
    assert res2 == {'avatar_url': None}
    assert outside_file.is_file()


class _FakeGoogleAvatarEnv:
    def __init__(self, monkeypatch, tmp_path: Path, *, migration_applied: bool = True):
        self.now = timeutil.now()
        self.tmp_path = tmp_path
        self.migration_applied = migration_applied
        self.users: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.oauth_states: dict[str, dict] = {}
        self.linked_accounts: list[dict] = []
        self.in_tx = False
        self.import_calls: list[str] = []
        self.on_import = None
        self.import_should_fail = False
        self.google_profile = {
            'sub': 'google-sub-446',
            'email': 'jogador446@example.invalid',
            'email_verified': True,
            'name': 'Jogador Google',
            'given_name': 'Jogador',
            'picture': 'https://lh3.googleusercontent.com/a/avatar446=s96-c',
        }

        monkeypatch.setattr(google_oauth.settings, 'google_client_id', 'cid')
        monkeypatch.setattr(google_oauth.settings, 'google_client_secret', 'csec')
        monkeypatch.setattr(google_oauth.settings, 'frontend_url', 'http://localhost:3000')
        monkeypatch.setattr(timeutil, 'now', lambda: self.now)
        monkeypatch.setattr(google_oauth, 'tx', self.tx)
        monkeypatch.setattr(google_oauth, 'insert', self.insert)
        monkeypatch.setattr(google_oauth.deletion_email, 'assert_available', lambda conn, email: None)
        monkeypatch.setattr(google_oauth, 'get_settings', lambda conn: {'signup_enabled': True})
        monkeypatch.setattr(google_oauth.auth, 'create_session', lambda conn, uid, ip, ua: 'tok-' + uid)
        monkeypatch.setattr(google_oauth.httpx, 'post', self._fake_post)
        monkeypatch.setattr(google_oauth.httpx, 'get', self._fake_get)
        monkeypatch.setattr(avatars, 'MEDIA_DIR', tmp_path)
        monkeypatch.setattr(avatars, 'import_google_avatar', self._fake_import)

    def add_user(self, email: str, username: str, *, avatar_url: str | None = None, opt_out: bool = False) -> dict:
        uid = str(uuid4())
        row = {
            'id': uid, 'email': email, 'username': username, 'full_name': username,
            'status': 'active', 'deleted_at': None, 'email_verified_at': self.now,
            'avatar_url': avatar_url, 'avatar_google_opt_out': opt_out,
        }
        self.users[uid] = row
        return row

    def add_session(self, user_id: str) -> str:
        sid = str(uuid4())
        self.sessions[sid] = {
            'id': sid, 'user_id': user_id, 'revoked_at': None,
            'expires_at': self.now + timedelta(days=1),
        }
        return sid

    def start(self, intent: str, user_id: str | None = None, session_id: str | None = None) -> str:
        url = google_oauth.start(intent, user_id, session_id)
        return parse_qs(urlparse(url).query)['state'][0]

    def insert(self, conn, table: str, values: dict) -> dict:
        row = {'id': str(uuid4()), **values}
        if table == 'oauth_states':
            row.setdefault('used_at', None)
            self.oauth_states[row['state_hash']] = row
        elif table == 'linked_accounts':
            row.setdefault('unlinked_at', None)
            self.linked_accounts.append(row)
        elif table == 'users':
            row.setdefault('deleted_at', None)
            row.setdefault('avatar_url', None)
            row.setdefault('avatar_google_opt_out', False)
            self.users[row['id']] = row
        return row

    def _fake_post(self, *args, **kwargs):
        return type('R', (), {'raise_for_status': lambda self: None, 'json': lambda self: {'access_token': 'at'}})()

    def _fake_get(self, *args, **kwargs):
        profile = dict(self.google_profile)
        return type('R', (), {'raise_for_status': lambda self: None, 'json': lambda self: profile})()

    def _fake_import(self, picture_url: str, **kwargs):
        # Download externo nunca pode rodar com transação de banco aberta.
        assert not self.in_tx, 'import_google_avatar não pode rodar dentro de tx()'
        self.import_calls.append(picture_url)
        if self.on_import:
            self.on_import()
        if self.import_should_fail:
            return None
        return avatars.save_avatar_bytes(_make_image('PNG'), 'png', media_dir=self.tmp_path)

    @contextmanager
    def tx(self, **kwargs):
        env = self
        env.in_tx = True

        class _Res:
            def __init__(self, row):
                self._row = row

            def fetchone(self):
                return self._row

        class _Conn:
            def execute(self, sql: str, params=()):
                q = ' '.join(sql.lower().split())
                if 'from pg_attribute' in q and 'session_id' in q:
                    return _Res({'exists': 1})
                if 'from pg_attribute' in q and 'avatar_google_opt_out' in q:
                    return _Res({'exists': 1} if env.migration_applied else None)
                if q.startswith('select * from oauth_states where state_hash=%s'):
                    return _Res(env.oauth_states.get(params[0]))
                if q.startswith('update oauth_states set used_at=%s where id=%s'):
                    for row in env.oauth_states.values():
                        if row['id'] == params[1]:
                            row['used_at'] = params[0]
                    return _Res(None)
                if q.startswith('select 1 from users where id=%s'):
                    u = env.users.get(str(params[0]))
                    ok = u and u['deleted_at'] is None and u['status'] not in ('deleted', 'suspended')
                    return _Res({'ok': 1} if ok else None)
                if q.startswith('select 1 from auth_sessions where id=%s and user_id=%s'):
                    sid, uid, now = params
                    s = env.sessions.get(str(sid)) if sid else None
                    ok = s and str(s['user_id']) == str(uid) and s['revoked_at'] is None and s['expires_at'] > now
                    return _Res({'ok': 1} if ok else None)
                if 'from linked_accounts l join users u' in q:
                    sub = params[0]
                    for link in env.linked_accounts:
                        if link['provider'] == 'google' and link['provider_subject'] == sub and link['unlinked_at'] is None:
                            u = env.users.get(str(link['user_id']))
                            if u and u['deleted_at'] is None:
                                return _Res({'user_id': link['user_id']})
                    return _Res(None)
                if q.startswith("select 1 from linked_accounts where provider='google'"):
                    found = any(link['provider'] == 'google' and link['provider_subject'] == params[0]
                                and link['unlinked_at'] is None for link in env.linked_accounts)
                    return _Res({'ok': 1} if found else None)
                if q.startswith('select status from users where id=%s'):
                    u = env.users.get(str(params[0]))
                    return _Res({'status': u['status']} if u else None)
                if q.startswith('select avatar_url, avatar_google_opt_out from users'):
                    u = env.users.get(str(params[0]))
                    if u and u['deleted_at'] is None and u['status'] not in ('deleted', 'suspended'):
                        return _Res({'avatar_url': u['avatar_url'], 'avatar_google_opt_out': u['avatar_google_opt_out']})
                    return _Res(None)
                if q.startswith('update users set avatar_url=%s'):
                    new_url, uid = params
                    u = env.users.get(str(uid))
                    if (u and u['deleted_at'] is None and u['status'] not in ('deleted', 'suspended')
                            and not (u['avatar_url'] or '').strip() and not u['avatar_google_opt_out']):
                        u['avatar_url'] = new_url
                        return _Res({'id': uid})
                    return _Res(None)
                if q.startswith('select 1 from users where lower(email)=%s'):
                    for u in env.users.values():
                        if u['deleted_at'] is None and u['email'].lower() == params[0]:
                            return _Res({'ok': 1})
                    return _Res(None)
                if q.startswith('select 1 from users where lower(username)=lower(%s)'):
                    for u in env.users.values():
                        if u['username'].lower() == params[0].lower():
                            return _Res({'ok': 1})
                    return _Res(None)
                if (q.startswith('insert into role_assignments')
                        or q.startswith('insert into notification_preferences')
                        or q.startswith('update users set last_login_at=')):
                    return _Res(None)
                raise AssertionError(f'SQL não mapeado: {q}')

        try:
            yield _Conn()
        finally:
            env.in_tx = False


def test_google_signup_imports_avatar_and_subsequent_login_does_not_overwrite_or_refetch(tmp_path, monkeypatch):
    env = _FakeGoogleAvatarEnv(monkeypatch, tmp_path)

    # 1) Primeiro login (criação da conta): importa foto para storage local.
    state1 = env.start('login')
    r1 = google_oauth.callback('code1', state1, '127.0.0.1', 'ua')
    assert r1['redirect'] == '/aceite-termos'
    assert len(env.users) == 1
    user = next(iter(env.users.values()))
    assert user['avatar_url'] and user['avatar_url'].startswith('/api/media/avatars/')
    first_avatar = user['avatar_url']
    assert len(env.import_calls) == 1

    # 2) Novo login com outra foto no Google: não baixa de novo nem substitui o avatar já existente.
    env.google_profile['picture'] = 'https://lh3.googleusercontent.com/a/outra-foto=s96-c'
    state2 = env.start('login')
    r2 = google_oauth.callback('code2', state2, '127.0.0.1', 'ua')
    assert r2['redirect'] == '/'
    assert user['avatar_url'] == first_avatar
    assert len(env.import_calls) == 1


def test_google_login_and_link_respect_manual_removal_and_chosen_avatar(tmp_path, monkeypatch):
    env = _FakeGoogleAvatarEnv(monkeypatch, tmp_path)
    user = env.add_user('escolhido@example.invalid', 'escolhido', avatar_url='/api/media/avatars/custom.png')
    sid = env.add_session(user['id'])

    # Vínculo com avatar já escolhido: não baixa nem sobrescreve.
    state_link = env.start('link', user['id'], sid)
    r_link = google_oauth.callback('c1', state_link, '127.0.0.1', 'ua', sid)
    assert r_link['redirect'] == '/perfil?google=vinculado'
    assert user['avatar_url'] == '/api/media/avatars/custom.png'
    assert env.import_calls == []

    # Usuário remove o avatar (opt_out=True): login futuro não reimporta foto do Google.
    user['avatar_url'] = None
    user['avatar_google_opt_out'] = True
    state_login = env.start('login')
    r_login = google_oauth.callback('c2', state_login, '127.0.0.1', 'ua')
    assert r_login['redirect'] == '/'
    assert user['avatar_url'] is None
    assert env.import_calls == []


def test_google_link_without_avatar_imports_google_photo(tmp_path, monkeypatch):
    env = _FakeGoogleAvatarEnv(monkeypatch, tmp_path)
    user = env.add_user('semfoto@example.invalid', 'semfoto')
    sid = env.add_session(user['id'])

    state = env.start('link', user['id'], sid)
    res = google_oauth.callback('c1', state, '127.0.0.1', 'ua', sid)
    assert res['redirect'] == '/perfil?google=vinculado'
    assert user['avatar_url'] and user['avatar_url'].startswith('/api/media/avatars/')
    assert len(env.import_calls) == 1


def test_google_avatar_concurrent_removal_cleans_up_orphan_file(tmp_path, monkeypatch):
    env = _FakeGoogleAvatarEnv(monkeypatch, tmp_path)
    user = env.add_user('race@example.invalid', 'raceuser')
    sid = env.add_session(user['id'])

    def remove_during_download():
        user['avatar_google_opt_out'] = True

    env.on_import = remove_during_download
    state = env.start('link', user['id'], sid)
    res = google_oauth.callback('c1', state, '127.0.0.1', 'ua', sid)
    assert res['redirect'] == '/perfil?google=vinculado'
    assert user['avatar_url'] is None
    assert list((tmp_path / 'avatars').iterdir()) == []


def test_google_avatar_failure_or_unapplied_migration_never_blocks_login(tmp_path, monkeypatch):
    # Falha no download não bloqueia login.
    env = _FakeGoogleAvatarEnv(monkeypatch, tmp_path, migration_applied=True)
    env.import_should_fail = True
    state = env.start('login')
    res = google_oauth.callback('c1', state, '127.0.0.1', 'ua')
    assert res['redirect'] == '/aceite-termos'
    user = next(iter(env.users.values()))
    assert user['avatar_url'] is None

    # Sem migração 118 aplicada, pula importação sem erro 500.
    env2 = _FakeGoogleAvatarEnv(monkeypatch, tmp_path, migration_applied=False)
    state2 = env2.start('login')
    res2 = google_oauth.callback('c2', state2, '127.0.0.1', 'ua')
    assert res2['redirect'] == '/aceite-termos'
    assert env2.import_calls == []
