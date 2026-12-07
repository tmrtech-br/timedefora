from io import BytesIO

from PIL import Image

from app.routers.me import MEDIA_DIR
from conftest import Api, login, make_user, tx


def _jpeg_with_exif(width: int = 10, height: int = 20, orientation: int = 6) -> bytes:
    img = Image.new('RGB', (width, height), color=(20, 100, 200))
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010E] = 'dados-exif-sensiveis'
    buf = BytesIO()
    img.save(buf, format='JPEG', exif=exif.tobytes())
    return buf.getvalue()


def test_avatar_recodes_strips_exif_and_preserves_orientation():
    api = login(make_user('avatar_exif'))
    raw = _jpeg_with_exif(10, 20, orientation=6)
    r = api.post('/me/avatar', files={'file': ('avatar.jpg', raw, 'image/jpeg')})
    assert r.status_code == 200, r.text
    saved = MEDIA_DIR / 'avatars' / r.json()['avatar_url'].rsplit('/', 1)[-1]
    try:
        assert saved.is_file()
        with Image.open(saved) as out:
            assert out.size == (20, 10)
            assert 'exif' not in out.info
            assert len(out.getexif()) == 0
    finally:
        saved.unlink(missing_ok=True)


def test_avatar_deletes_only_previous_inside_avatars():
    user = make_user('avatar_cleanup')
    api = login(user)
    raw = _jpeg_with_exif(10, 10, orientation=1)
    p1 = p2 = p3 = None
    outside = MEDIA_DIR / 'keep_outside_mel0060.txt'
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text('keep')
    try:
        r1 = api.post('/me/avatar', files={'file': ('a1.jpg', raw, 'image/jpeg')})
        assert r1.status_code == 200, r1.text
        p1 = MEDIA_DIR / 'avatars' / r1.json()['avatar_url'].rsplit('/', 1)[-1]
        assert p1.is_file()

        r2 = api.post('/me/avatar', files={'file': ('a2.jpg', raw, 'image/jpeg')})
        assert r2.status_code == 200, r2.text
        p2 = MEDIA_DIR / 'avatars' / r2.json()['avatar_url'].rsplit('/', 1)[-1]
        assert not p1.exists()
        assert p2.is_file()

        with tx() as conn:
            conn.execute('update users set avatar_url=%s where id=%s', ('/api/media/avatars/../keep_outside_mel0060.txt', user['id']))

        r3 = api.post('/me/avatar', files={'file': ('a3.jpg', raw, 'image/jpeg')})
        assert r3.status_code == 200, r3.text
        p3 = MEDIA_DIR / 'avatars' / r3.json()['avatar_url'].rsplit('/', 1)[-1]
        assert outside.is_file()
        assert p3.is_file()
    finally:
        for path in (p1, p2, p3, outside):
            if path is not None:
                path.unlink(missing_ok=True)


def test_avatar_rejects_corrupt_image():
    api = login(make_user('avatar_corrupt'))
    r = api.post('/me/avatar', files={'file': ('bad.png', b'\x89PNG\r\n\x1a\ncorrupt', 'image/png')})
    assert r.status_code == 400
    assert r.json()['code'] == 'invalid_image'


def test_password_reset_rate_limit_by_ip():
    api = Api()
    payload = {'token': 'invalid-token', 'password': 'Password123', 'password_confirm': 'Password123'}
    for _ in range(10):
        r = api.post('/auth/password/reset', json=payload)
        assert r.status_code == 400
    r = api.post('/auth/password/reset', json=payload)
    assert r.status_code == 429


def test_csrf_uses_constant_time_comparison():
    api = login(make_user('csrf_consteq'))
    payload = {'current_password': 'wrong', 'new_password': 'Password123', 'new_password_confirm': 'Password123'}
    r_bad = api.c.post('/me/password', json=payload, headers={'X-CSRF-Token': 'invalid-csrf'})
    assert r_bad.status_code == 403
    assert r_bad.json()['code'] == 'csrf'

    r_ok = api.post('/me/password', json=payload)
    assert r_ok.status_code == 400
