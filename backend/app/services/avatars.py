"""Validação, higienização, armazenamento local e importação segura de avatar."""
from __future__ import annotations

import logging
import os
import re
import time
import uuid
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from ..core import endpoint_http
from ..core.errors import AppError, bad_request

log = logging.getLogger('locaplay.avatars')

AVATAR_MAX_BYTES = 2 * 1024 * 1024
AVATAR_PREFIX = '/api/media/avatars/'
_MAGIC = {b'\x89PNG\r\n\x1a\n': 'png', b'\xff\xd8\xff': 'jpg', b'RIFF': 'webp'}
_PIL_FORMAT = {'png': 'PNG', 'jpg': 'JPEG', 'webp': 'WEBP'}
_ALLOWED_CONTENT_TYPES = frozenset({'image/png', 'image/jpeg', 'image/webp'})
_AVATAR_MAX_DIM = 4096
_AVATAR_MAX_PIXELS = 16_000_000
_AVATAR_OUTPUT_SIZE = (1024, 1024)
_GOOGLE_IMAGE_HOST_RE = re.compile(r'^lh[1-6]\.googleusercontent\.com$')
_GOOGLE_FETCH_TIMEOUT_SECONDS = 5.0
_GOOGLE_URL_MAX_LEN = 2048
_DEFAULT_MEDIA_DIR = Path(__file__).resolve().parents[2] / 'media'
MEDIA_DIR = Path(os.getenv('MEDIA_DIR', _DEFAULT_MEDIA_DIR))


def resolve_media_dir(media_dir: Path | None = None) -> Path:
    if media_dir is not None:
        return Path(media_dir)
    if MEDIA_DIR != _DEFAULT_MEDIA_DIR:
        return MEDIA_DIR
    env_dir = os.getenv('MEDIA_DIR')
    return Path(env_dir) if env_dir else MEDIA_DIR


def has_google_avatar_opt_out_column(conn) -> bool:
    """Compatibilidade antes da aplicação da migração 118."""
    if conn is None or not hasattr(conn, 'execute'):
        return False
    row = conn.execute(
        """select 1 from pg_attribute
           where attrelid = 'public.users'::regclass
             and attname = 'avatar_google_opt_out'
             and not attisdropped"""
    ).fetchone()
    return row is not None


def detect_avatar_ext(data: bytes) -> str | None:
    ext = next((e for m, e in _MAGIC.items() if data.startswith(m)), None)
    if ext == 'webp' and (len(data) < 12 or data[8:12] != b'WEBP'):
        return None
    return ext


def clean_avatar(data: bytes, ext: str) -> bytes:
    if ext not in _PIL_FORMAT:
        raise bad_request('invalid_image', 'Envie uma imagem PNG, JPEG ou WebP.')
    try:
        with Image.open(BytesIO(data)) as src:
            width, height = src.size
            if width > _AVATAR_MAX_DIM or height > _AVATAR_MAX_DIM or width * height > _AVATAR_MAX_PIXELS:
                raise bad_request('image_too_large', 'Imagem muito grande. Use até 4096x4096 pixels.')
            img = ImageOps.exif_transpose(src)
            img.load()
            img.thumbnail(_AVATAR_OUTPUT_SIZE)
            if ext == 'jpg' and img.mode not in ('RGB', 'L'):
                img = img.convert('RGB')
            elif ext == 'webp' and img.mode == 'P':
                img = img.convert('RGBA')
            img.info.pop('exif', None)
            out = BytesIO()
            img.save(out, format=_PIL_FORMAT[ext])
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise bad_request('invalid_image', 'Envie uma imagem PNG, JPEG ou WebP.')


def save_avatar_bytes(clean_data: bytes, ext: str, *, media_dir: Path | None = None) -> tuple[str, Path]:
    avatars_dir = (resolve_media_dir(media_dir) / 'avatars').resolve()
    name = f'{uuid.uuid4()}.{ext}'
    target_path = avatars_dir / name
    avatars_dir.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(clean_data)
    return f'{AVATAR_PREFIX}{name}', target_path


def delete_local_avatar(avatar_url: str | None, *, media_dir: Path | None = None, user_id: str | None = None) -> bool:
    if not avatar_url or not avatar_url.startswith(AVATAR_PREFIX):
        return False
    avatars_dir = (resolve_media_dir(media_dir) / 'avatars').resolve()
    old_path = (avatars_dir / avatar_url[len(AVATAR_PREFIX):]).resolve()
    if old_path == avatars_dir or not old_path.is_relative_to(avatars_dir) or not old_path.is_file():
        return False
    try:
        old_path.unlink(missing_ok=True)
        return True
    except OSError:
        log.warning('Não foi possível remover avatar antigo (user_id=%s).', user_id or '-')
        return False


def validate_google_picture_url(url: object) -> tuple[str, str] | None:
    """Aceita apenas URL HTTPS de imagem do Google (lh1..lh6.googleusercontent.com) sem userinfo ou porta customizada."""
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw or len(raw) > _GOOGLE_URL_MAX_LEN or re.search(r'[\s\\\x00-\x1f\x7f]', raw):
        return None
    if '#' in raw:
        return None
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None:
        return None
    if parsed.fragment or port not in (None, 443):
        return None
    host = (parsed.hostname or '').lower()
    if not host or '%' in host or host.endswith('.') or not _GOOGLE_IMAGE_HOST_RE.fullmatch(host):
        return None
    if not parsed.path.startswith('/') or len(parsed.path) <= 1 or '..' in parsed.path.split('/'):
        return None
    return raw, host


def _fetch_google_image(url: str, host: str, *, timeout: float = _GOOGLE_FETCH_TIMEOUT_SECONDS,
                        max_bytes: int = AVATAR_MAX_BYTES) -> bytes | None:
    limit = min(max(float(timeout), 0.1), 10.0)
    deadline = time.monotonic() + limit
    headers = {'Accept': 'image/png,image/jpeg,image/webp', 'Accept-Encoding': 'identity'}
    try:
        with httpx.Client(
            transport=endpoint_http._Transport(host, 443, [], deadline),
            trust_env=False,
            follow_redirects=False,
            timeout=limit,
        ) as client:
            with client.stream('GET', url, headers=headers) as response:
                if response.is_redirect or response.status_code != 200:
                    return None
                if response.headers.get('content-encoding', 'identity').strip().lower() != 'identity':
                    return None
                content_type = (response.headers.get('content-type') or '').split(';', 1)[0].strip().lower()
                if content_type not in _ALLOWED_CONTENT_TYPES:
                    return None
                content_length = (response.headers.get('content-length') or '').strip()
                if content_length:
                    if not content_length.isdigit() or int(content_length) > max_bytes:
                        return None
                content = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if time.monotonic() > deadline or len(content) + len(chunk) > max_bytes:
                        return None
                    content.extend(chunk)
                return bytes(content) if content else None
    except (httpx.HTTPError, OSError, ValueError):
        log.warning('Não foi possível baixar imagem de perfil do Google.')
        return None


def import_google_avatar(picture_url: object, *, media_dir: Path | None = None,
                         timeout: float = _GOOGLE_FETCH_TIMEOUT_SECONDS) -> tuple[str, Path] | None:
    """Baixa, valida, higieniza e grava localmente a foto do Google. Retorna (avatar_url, path) ou None."""
    validated = validate_google_picture_url(picture_url)
    if not validated:
        return None
    url, host = validated
    raw_data = _fetch_google_image(url, host, timeout=timeout, max_bytes=AVATAR_MAX_BYTES)
    if not raw_data or len(raw_data) > AVATAR_MAX_BYTES:
        return None
    ext = detect_avatar_ext(raw_data)
    if not ext:
        return None
    try:
        clean_data = clean_avatar(raw_data, ext)
    except AppError:
        log.warning('Imagem de perfil do Google recusada na validação.')
        return None
    try:
        return save_avatar_bytes(clean_data, ext, media_dir=media_dir)
    except OSError:
        log.warning('Armazenamento de avatares indisponível ao importar imagem do Google.')
        return None
