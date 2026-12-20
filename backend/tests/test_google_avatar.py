"""Card 446: testes de integração (PostgreSQL) para foto Google no login/vínculo e remoção de avatar."""
from io import BytesIO
from urllib.parse import parse_qs, urlparse

from PIL import Image

from app.core.db import tx
from app.routers import me as me_router
from app.services import avatars, google_oauth
from conftest import Api, login, make_user


def _make_jpeg(color: tuple[int, int, int] = (40, 120, 210)) -> bytes:
    buf = BytesIO()
    img = Image.new('RGB', (24, 36), color=color)
    exif = Image.Exif()
    exif[0x0112] = 6
    exif[0x010E] = 'exif-google'
    img.save(buf, format='JPEG', exif=exif.tobytes())
    return buf.getvalue()


def _make_png(color: tuple[int, int, int] = (200, 60, 100)) -> bytes:
    buf = BytesIO()
    Image.new('RGB', (16, 16), color=color).save(buf, format='PNG')
    return buf.getvalue()


def _mock_google(monkeypatch, tmp_path, *, sub: str, email: str, picture: str | None, image_bytes: bytes | None = None):
    monkeypatch.setattr(google_oauth.settings, 'google_client_id', 'test-cid')
    monkeypatch.setattr(google_oauth.settings, 'google_client_secret', 'test-csec')
    monkeypatch.setattr(avatars, 'MEDIA_DIR', tmp_path)
    monkeypatch.setattr(me_router, 'MEDIA_DIR', tmp_path)

    calls = {'image_fetch': 0}

    class _Resp:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self._data

    profile = {'sub': sub, 'email': email, 'email_verified': True, 'name': 'Jogador Google'}
    if picture is not None:
        profile['picture'] = picture

    monkeypatch.setattr(google_oauth.httpx, 'post', lambda *a, **k: _Resp({'access_token': 'tok'}))
    monkeypatch.setattr(google_oauth.httpx, 'get', lambda *a, **k: _Resp(dict(profile)))

    def fake_fetch(url: str, host: str, **kwargs):
        calls['image_fetch'] += 1
        return image_bytes if image_bytes is not None else _make_jpeg()

    monkeypatch.setattr(avatars, '_fetch_google_image', fake_fetch)
    return calls


def _start_google(api: Api, intent: str) -> str:
    r = api.get(f'/auth/google/start?intent={intent}', follow_redirects=False)
    assert r.status_code == 302, r.text
    return parse_qs(urlparse(r.headers['location']).query)['state'][0]


def test_google_signup_imports_avatar_then_delete_prevents_future_reimport(monkeypatch, tmp_path):
    calls = _mock_google(
        monkeypatch,
        tmp_path,
        sub='sub-446-signup',
        email='google446-signup@example.com',
        picture='https://lh3.googleusercontent.com/a/avatar-446=s96-c',
    )

    api = Api()
    state = _start_google(api, 'login')
    cb = api.get(f'/auth/google/callback?code=c1&state={state}', follow_redirects=False)
    assert cb.status_code == 302
    assert calls['image_fetch'] == 1

    me_data = api.get('/me').json()
    avatar_url = me_data['avatar_url']
    assert avatar_url and avatar_url.startswith('/api/media/avatars/')
    assert avatar_url.endswith('.jpg')
    saved_file = tmp_path / 'avatars' / avatar_url.rsplit('/', 1)[-1]
    assert saved_file.is_file()
    with Image.open(saved_file) as img:
        assert img.size == (36, 24)
        assert len(img.getexif()) == 0

    # Login futuro com a mesma conta Google não baixa de novo nem substitui.
    api2 = Api()
    state2 = _start_google(api2, 'login')
    cb2 = api2.get(f'/auth/google/callback?code=c2&state={state2}', follow_redirects=False)
    assert cb2.status_code == 302
    assert calls['image_fetch'] == 1
    assert api2.get('/me').json()['avatar_url'] == avatar_url

    # Usuário remove o avatar: limpa avatar_url, apaga arquivo local e grava opt-out.
    del_res = api2.delete('/me/avatar')
    assert del_res.status_code == 200, del_res.text
    assert del_res.json() == {'avatar_url': None}
    assert api2.get('/me').json()['avatar_url'] is None
    assert not saved_file.exists()

    with tx() as conn:
        row = conn.execute('select avatar_url, avatar_google_opt_out from users where id=%s', (me_data['id'],)).fetchone()
    assert row['avatar_url'] is None
    assert row['avatar_google_opt_out'] is True

    # Login futuro após remoção respeita a escolha e não reimporta foto do Google.
    api3 = Api()
    state3 = _start_google(api3, 'login')
    cb3 = api3.get(f'/auth/google/callback?code=c3&state={state3}', follow_redirects=False)
    assert cb3.status_code == 302
    assert calls['image_fetch'] == 1
    assert api3.get('/me').json()['avatar_url'] is None


def test_google_link_imports_only_when_no_chosen_avatar_and_never_replaces_custom(monkeypatch, tmp_path):
    # Usuário sem avatar vincula Google -> importa foto.
    user_no_avatar = make_user('sem_avatar_446')
    api_a = login(user_no_avatar)
    calls_a = _mock_google(
        monkeypatch,
        tmp_path,
        sub='sub-446-link-a',
        email='link-a-446@example.com',
        picture='https://lh3.googleusercontent.com/a/link-a=s96-c',
    )
    state_a = _start_google(api_a, 'link')
    cb_a = api_a.get(f'/auth/google/callback?code=la&state={state_a}', follow_redirects=False)
    assert cb_a.status_code == 302
    assert cb_a.headers['location'].endswith('/perfil?google=vinculado')
    assert calls_a['image_fetch'] == 1
    google_avatar = api_a.get('/me').json()['avatar_url']
    assert google_avatar and google_avatar.startswith('/api/media/avatars/')
    google_file = tmp_path / 'avatars' / google_avatar.rsplit('/', 1)[-1]
    assert google_file.is_file()

    # Troca manual substitui a foto importada e limpa o arquivo antigo.
    up = api_a.post('/me/avatar', files={'file': ('custom.png', _make_png(), 'image/png')})
    assert up.status_code == 200, up.text
    custom_avatar = up.json()['avatar_url']
    assert custom_avatar != google_avatar
    assert not google_file.exists()

    # Usuário já com avatar escolhido vincula Google -> nunca substitui nem baixa foto.
    user_with_avatar = make_user('com_avatar_446')
    api_b = login(user_with_avatar)
    up_b = api_b.post('/me/avatar', files={'file': ('minha.png', _make_png(), 'image/png')})
    assert up_b.status_code == 200, up_b.text
    chosen_b = up_b.json()['avatar_url']

    calls_b = _mock_google(
        monkeypatch,
        tmp_path,
        sub='sub-446-link-b',
        email='link-b-446@example.com',
        picture='https://lh3.googleusercontent.com/a/link-b=s96-c',
    )
    state_b = _start_google(api_b, 'link')
    cb_b = api_b.get(f'/auth/google/callback?code=lb&state={state_b}', follow_redirects=False)
    assert cb_b.status_code == 302
    assert cb_b.headers['location'].endswith('/perfil?google=vinculado')
    assert calls_b['image_fetch'] == 0
    assert api_b.get('/me').json()['avatar_url'] == chosen_b


def test_delete_avatar_requires_auth_and_blocks_later_link_reimport(monkeypatch, tmp_path):
    anon = Api()
    assert anon.delete('/me/avatar').status_code == 401

    user = make_user('remove_before_link')
    api = login(user)
    up = api.post('/me/avatar', files={'file': ('a.png', _make_png(), 'image/png')})
    assert up.status_code == 200
    assert api.delete('/me/avatar').status_code == 200

    calls = _mock_google(
        monkeypatch,
        tmp_path,
        sub='sub-446-removed-link',
        email='removed-link-446@example.com',
        picture='https://lh3.googleusercontent.com/a/removed=s96-c',
    )
    state = _start_google(api, 'link')
    cb = api.get(f'/auth/google/callback?code=rl&state={state}', follow_redirects=False)
    assert cb.status_code == 302
    assert calls['image_fetch'] == 0
    assert api.get('/me').json()['avatar_url'] is None


def test_google_untrusted_picture_url_is_ignored_without_blocking_login(monkeypatch, tmp_path):
    calls = _mock_google(
        monkeypatch,
        tmp_path,
        sub='sub-446-ssrf',
        email='ssrf-446@example.com',
        picture='http://169.254.169.254/latest/meta-data',
    )
    api = Api()
    state = _start_google(api, 'login')
    cb = api.get(f'/auth/google/callback?code=ssrf&state={state}', follow_redirects=False)
    assert cb.status_code == 302
    assert calls['image_fetch'] == 0
    assert api.get('/me').json()['avatar_url'] is None
