"""Testes unitários do Card #339: entrega de /media com cache privado, isolamento e resiliência de upload."""
import asyncio
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from PIL import Image

from app.core.deps import Principal
from app.core.errors import AppError
from app.main import _MediaStaticFiles
from app.routers import me


def _make_png_bytes(width: int = 16, height: int = 16) -> bytes:
    buf = BytesIO()
    Image.new('RGB', (width, height), color=(122, 44, 240)).save(buf, format='PNG')
    return buf.getvalue()


def _principal(user_id: str, username: str = 'jogador') -> Principal:
    return Principal(
        user_id=user_id,
        session_id='s1',
        username=username,
        full_name='Jogador Teste',
        email=f'{username}@example.com',
        status='active',
        email_verified=True,
        roles={'client'},
    )


def _build_media_app(media_dir: Path) -> TestClient:
    app = FastAPI()

    @app.middleware('http')
    async def default_headers(request, call_next):
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Cache-Control'] = response.headers.get('Cache-Control', 'no-store')
        return response

    app.mount('/media', _MediaStaticFiles(directory=str(media_dir)), name='media')
    return TestClient(app)


def test_media_static_files_sets_private_cache_on_200_and_no_store_on_404(tmp_path):
    avatars = tmp_path / 'avatars'
    avatars.mkdir(parents=True)
    png = _make_png_bytes()
    (avatars / 'existing-avatar.png').write_bytes(png)

    client = _build_media_app(tmp_path)

    # CT01: avatar existente retorna 200, image/png, nosniff e cache privado de navegador.
    ok = client.get('/media/avatars/existing-avatar.png')
    assert ok.status_code == 200
    assert ok.content == png
    assert ok.headers['content-type'].startswith('image/png')
    assert ok.headers['cache-control'] == 'private, max-age=3600'
    assert ok.headers['x-content-type-options'] == 'nosniff'

    # Revalidação condicional (304) mantém Cache-Control privado.
    etag = ok.headers.get('etag')
    if etag:
        not_mod = client.get('/media/avatars/existing-avatar.png', headers={'If-None-Match': etag})
        assert not_mod.status_code == 304
        assert not_mod.headers['cache-control'] == 'private, max-age=3600'

    # CT04/CT06: ausente, listagem de diretório e path traversal retornam 404 com no-store.
    for path in (
        '/media/avatars/missing-avatar.png',
        '/media/avatars/',
        '/media/avatars/..%2Fsecret.txt',
        '/media/avatars/bad%00name.png',
    ):
        missing = client.get(path)
        assert missing.status_code == 404, path
        assert missing.headers['cache-control'] == 'no-store', path


def test_upload_avatar_returns_503_when_storage_is_unavailable_preserving_previous(tmp_path, monkeypatch):
    """CT07: falha de escrita em disco/storage retorna 503 amigável sem vazar caminhos nem alterar o banco."""
    monkeypatch.setattr(me, 'MEDIA_DIR', tmp_path / 'media')

    def fail_write(self, data):
        raise OSError('No space left on device /secret/internal/path')

    monkeypatch.setattr(Path, 'write_bytes', fail_write)
    db_called = False

    @contextmanager
    def fail_if_tx_called():
        nonlocal db_called
        db_called = True
        yield None

    monkeypatch.setattr(me, 'tx', fail_if_tx_called)

    upload = UploadFile(filename='avatar.png', file=BytesIO(_make_png_bytes()))
    principal = _principal('u-storage-fail')

    with pytest.raises(AppError) as exc:
        asyncio.run(me.upload_avatar(file=upload, p=principal))

    assert exc.value.status == 503
    assert exc.value.code == 'avatar_storage_unavailable'
    assert '/secret/' not in exc.value.message
    assert not db_called


def test_upload_avatar_cleans_up_orphan_file_if_db_update_fails(tmp_path, monkeypatch):
    """CT02/CT07: se o UPDATE no banco falhar após gravar o arquivo, o arquivo órfão é removido."""
    monkeypatch.setattr(me, 'MEDIA_DIR', tmp_path / 'media')

    @contextmanager
    def broken_tx():
        raise RuntimeError('db down')
        yield None

    monkeypatch.setattr(me, 'tx', broken_tx)

    upload = UploadFile(filename='avatar.png', file=BytesIO(_make_png_bytes()))
    principal = _principal('u-db-fail')

    with pytest.raises(RuntimeError, match='db down'):
        asyncio.run(me.upload_avatar(file=upload, p=principal))

    avatars_dir = tmp_path / 'media' / 'avatars'
    assert list(avatars_dir.iterdir()) == []


def test_upload_avatar_persists_new_and_ignores_old_cleanup_oserror(tmp_path, monkeypatch):
    """CT02/CT03/CT06: substituição persiste novo arquivo e não falha se remoção do antigo gerar OSError."""
    media_root = tmp_path / 'media'
    avatars_dir = media_root / 'avatars'
    avatars_dir.mkdir(parents=True)
    old_file = avatars_dir / 'old-google-avatar.png'
    old_file.write_bytes(_make_png_bytes())
    monkeypatch.setattr(me, 'MEDIA_DIR', media_root)

    stored = {'avatar_url': '/api/media/avatars/old-google-avatar.png'}

    class FakeConn:
        def execute(self, sql, params):
            assert params[1] == 'u-google'
            stored['avatar_url'] = params[0]

    @contextmanager
    def fake_tx():
        yield FakeConn()

    monkeypatch.setattr(me, 'tx', fake_tx)
    monkeypatch.setattr(me, 'one', lambda conn, sql, params: {'avatar_url': stored['avatar_url']})

    orig_unlink = Path.unlink

    def flaky_unlink(self, missing_ok=False):
        if self.name == 'old-google-avatar.png':
            raise PermissionError('locked')
        return orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, 'unlink', flaky_unlink)

    upload = UploadFile(filename='novo.png', file=BytesIO(_make_png_bytes()))
    principal = _principal('u-google', username='google_user')

    result = asyncio.run(me.upload_avatar(file=upload, p=principal))
    assert result['avatar_url'].startswith('/api/media/avatars/')
    assert stored['avatar_url'] == result['avatar_url']
    new_name = result['avatar_url'].rsplit('/', 1)[-1]
    assert (avatars_dir / new_name).is_file()
