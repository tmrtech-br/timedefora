"""Anexos privados e contexto técnico sanitizado para chamados de suporte (M-004)."""
import hashlib
import io
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from ..config import settings
from ..core import timeutil
from ..core.db import all_, tx
from ..core.errors import AppError, bad_request, not_found
from .settings_store import get_settings

log = logging.getLogger('locaplay.support_attachments')

MAX_ATTACHMENTS_PER_TICKET = 3
MAX_ATTACHMENT_BYTES = 1024 * 1024  # 1 MB
MAX_IMAGE_DIM = 4096
MAX_IMAGE_PIXELS = 16_000_000
MAX_DECODE_PIXELS = 25_000_000

ALLOWED_FORMATS = {
    'PNG': ('image/png', 'png'),
    'JPEG': ('image/jpeg', 'jpg'),
    'WEBP': ('image/webp', 'webp'),
}

_FORBIDDEN_KEY_PARTS = (
    'token', 'cookie', 'csrf', 'credential', 'password', 'secret',
    'psn', 'ip', 'sdp', 'offer', 'answer', 'authorization',
)
_IPV4_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
_IPV6_RE = re.compile(r'\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b')
_SDP_RE = re.compile(r'(?:^|\n)\s*(?:v=0|o=-|a=ice-|m=(?:video|audio)\b)', re.IGNORECASE)

_ALLOWED_TOP = {
    'session_id', 'reservation_id', 'console_name', 'game', 'input_device',
    'simulated', 'console_connection_state', 'net_ping_ms', 'webrtc',
    'audio', 'gamepad', 'console_health', 'client', 'diagnostic',
}
_ALLOWED_WEBRTC = {'fps', 'bitrate_kbps', 'rtt_ms', 'jitter_ms', 'packet_loss_pct'}
_ALLOWED_AUDIO = {'muted', 'has_audio_track', 'audio_track_enabled'}
_ALLOWED_GAMEPAD = {'connected', 'count'}
_ALLOWED_HEALTH = {'status', 'fps', 'rtt_ms', 'checked_at'}
_ALLOWED_CLIENT = {'browser_family', 'os_family'}
_ALLOWED_AXES = {'rede', 'video', 'audio', 'controles', 'console'}


def _is_forbidden_key(key: str) -> bool:
    low = key.lower()
    return any(part in low for part in _FORBIDDEN_KEY_PARTS)


def _safe_str(val: Any, max_len: int = 160) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()[:max_len]
    if not s:
        return None
    if _IPV4_RE.search(s) or _IPV6_RE.search(s) or _SDP_RE.search(s):
        return None
    return s


def _safe_num(val: Any) -> int | float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if val != val or val in (float('inf'), float('-inf')):
            return None
        return round(val, 2) if isinstance(val, float) else val
    return None


def _pick_dict(raw: Any, allowed: set[str], kind: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or k not in allowed or _is_forbidden_key(k):
            continue
        if kind == 'num':
            n = _safe_num(v)
            if n is not None:
                out[k] = n
        elif kind == 'bool':
            if isinstance(v, bool):
                out[k] = v
        elif kind == 'str':
            s = _safe_str(v, 80)
            if s is not None:
                out[k] = s
    return out


def sanitize_technical_context(raw: Any, *, console_health: dict | None = None) -> dict:
    """Filtra technical_context por allowlist estrita e descarta dados proibidos (token, cookie, PSN, IP, SDP)."""
    if not isinstance(raw, dict):
        raw = {}
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or k not in _ALLOWED_TOP or _is_forbidden_key(k):
            continue
        if k in ('session_id', 'reservation_id', 'console_name', 'game', 'input_device'):
            s = _safe_str(v, 140)
            if s is not None:
                out[k] = s
        elif k == 'simulated':
            if isinstance(v, bool):
                out[k] = v
        elif k == 'console_connection_state':
            if isinstance(v, str) and v in ('connected', 'reconnecting', 'failed'):
                out[k] = v
        elif k == 'net_ping_ms':
            n = _safe_num(v)
            if n is not None and n >= 0:
                out[k] = n
        elif k == 'webrtc':
            d = _pick_dict(v, _ALLOWED_WEBRTC, 'num')
            if d is not None:
                out[k] = d
        elif k == 'audio':
            d = _pick_dict(v, _ALLOWED_AUDIO, 'bool')
            if d is not None:
                out[k] = d
        elif k == 'gamepad':
            if isinstance(v, dict):
                gp: dict[str, Any] = {}
                if isinstance(v.get('connected'), bool):
                    gp['connected'] = v['connected']
                cnt = _safe_num(v.get('count'))
                if isinstance(cnt, int) and 0 <= cnt <= 16:
                    gp['count'] = cnt
                if gp:
                    out[k] = gp
        elif k == 'client':
            d = _pick_dict(v, _ALLOWED_CLIENT, 'str')
            if d:
                out[k] = d
        elif k == 'console_health':
            if isinstance(v, dict):
                ch: dict[str, Any] = {}
                if v.get('status') in ('online', 'degraded', 'offline', 'error'):
                    ch['status'] = v['status']
                for nf in ('fps', 'rtt_ms'):
                    n = _safe_num(v.get(nf))
                    if n is not None:
                        ch[nf] = n
                ca = _safe_str(v.get('checked_at'), 40)
                if ca:
                    ch['checked_at'] = ca
                if ch:
                    out[k] = ch
        elif k == 'diagnostic' and isinstance(v, dict):
            diag: dict[str, Any] = {}
            if summary := _safe_str(v.get('summary'), 300):
                diag['summary'] = summary
            if isinstance(v.get('axes'), dict):
                axes: dict[str, dict[str, str]] = {}
                for ax, aval in v['axes'].items():
                    if ax in _ALLOWED_AXES and isinstance(aval, dict):
                        ax_out: dict[str, str] = {}
                        if aval.get('status') in ('ok', 'warn', 'error', 'unavailable'):
                            ax_out['status'] = aval['status']
                        if detail := _safe_str(aval.get('detail'), 200):
                            ax_out['detail'] = detail
                        if ax_out:
                            axes[ax] = ax_out
                if axes:
                    diag['axes'] = axes
            if diag:
                out[k] = diag

    if console_health and 'console_health' not in out:
        ch_db: dict[str, Any] = {}
        if console_health.get('status') in ('online', 'degraded', 'offline', 'error'):
            ch_db['status'] = console_health['status']
        for nf in ('fps', 'rtt_ms'):
            n = _safe_num(console_health.get(nf))
            if n is not None:
                ch_db[nf] = n
        if console_health.get('checked_at'):
            ch_db['checked_at'] = console_health['checked_at'].isoformat() if hasattr(console_health['checked_at'], 'isoformat') else str(console_health['checked_at'])[:40]
        if ch_db:
            out['console_health'] = ch_db
    return out


def validate_and_sanitize_image(data: bytes) -> tuple[bytes, str, str, str]:
    """Decodifica a imagem de verdade, rejeita SVG/executável/bomba de pixels e remove EXIF/metadados."""
    if not data:
        raise bad_request('invalid_image', 'O arquivo enviado está vazio.')
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise bad_request('file_too_large', 'Cada imagem deve ter no máximo 1 MB.')

    head = data[:64].lstrip()
    if head.startswith((b'<', b'MZ', b'\x7fELF', b'#!')):
        raise bad_request('invalid_image', 'Formato não permitido. Envie uma imagem PNG, JPEG ou WebP.')

    Image.MAX_IMAGE_PIXELS = MAX_DECODE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as raw_img:
            fmt = (raw_img.format or '').upper()
            if fmt not in ALLOWED_FORMATS:
                raise bad_request('invalid_image', 'Formato não permitido. Envie uma imagem PNG, JPEG ou WebP.')
            w, h = raw_img.size
            if w <= 0 or h <= 0 or w > MAX_IMAGE_DIM or h > MAX_IMAGE_DIM or (w * h) > MAX_IMAGE_PIXELS:
                raise bad_request('image_too_large', f'Dimensões máximas permitidas: {MAX_IMAGE_DIM}x{MAX_IMAGE_DIM} pixels.')
            raw_img.load()
            img = ImageOps.exif_transpose(raw_img)
            if fmt == 'JPEG':
                if img.mode in ('RGBA', 'LA'):
                    bg = Image.new('RGB', img.size, (255, 255, 255))
                    bg.paste(img, mask=img.split()[-1])
                    img = bg
                elif img.mode != 'RGB':
                    img = img.convert('RGB')
            else:
                if img.mode not in ('RGB', 'RGBA'):
                    img = img.convert('RGBA' if 'A' in img.getbands() else 'RGB')
            # Nova instância sem info/exif/xmp/icc_profile para garantir remoção completa de metadados.
            clean = Image.new(img.mode, img.size)
            clean.paste(img, (0, 0))
    except AppError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise bad_request('image_too_large', 'A imagem excede o limite de dimensões permitido.')
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        raise bad_request('invalid_image', 'Arquivo inválido ou corrompido. Envie uma imagem PNG, JPEG ou WebP.')

    mime_type, ext = ALLOWED_FORMATS[fmt]
    out = io.BytesIO()
    if fmt == 'JPEG':
        clean.save(out, format='JPEG', quality=88, optimize=True)
        if out.tell() > MAX_ATTACHMENT_BYTES:
            out = io.BytesIO()
            clean.save(out, format='JPEG', quality=75, optimize=True)
    elif fmt == 'WEBP':
        clean.save(out, format='WEBP', quality=88)
        if out.tell() > MAX_ATTACHMENT_BYTES:
            out = io.BytesIO()
            clean.save(out, format='WEBP', quality=75)
    else:
        clean.save(out, format='PNG', optimize=True)

    sanitized = out.getvalue()
    if len(sanitized) > MAX_ATTACHMENT_BYTES:
        raise bad_request('file_too_large', 'A imagem excedeu o limite de 1 MB após o processamento.')

    return sanitized, mime_type, ext, hashlib.sha256(sanitized).hexdigest()


def is_supabase_configured() -> bool:
    return bool(settings.supabase_url and settings.supabase_service_role_key)


def attachments_enabled() -> bool:
    return is_supabase_configured() or not settings.is_production


def require_attachments_enabled() -> None:
    if not attachments_enabled():
        raise AppError(
            503,
            'attachments_unavailable',
            'Os anexos de suporte estão desativados porque o armazenamento privado não está configurado.',
        )


def _local_dir() -> Path:
    if settings.support_attachments_dir:
        return Path(settings.support_attachments_dir)
    return Path(__file__).resolve().parents[2] / 'private_storage' / 'support_attachments'


def _local_path(storage_key: str) -> Path:
    base = _local_dir().resolve()
    target = (base / storage_key).resolve()
    if base not in target.parents:
        raise bad_request('invalid_key', 'Chave de armazenamento inválida.')
    return target


def _supabase_headers(content_type: str | None = None) -> dict[str, str]:
    h = {
        'Authorization': f'Bearer {settings.supabase_service_role_key}',
        'apikey': settings.supabase_service_role_key,
    }
    if content_type:
        h['Content-Type'] = content_type
    return h


def save_object(storage_key: str, data: bytes, mime_type: str) -> None:
    require_attachments_enabled()
    if is_supabase_configured():
        url = f"{settings.supabase_url}/storage/v1/object/{settings.supabase_support_bucket}/{storage_key}"
        try:
            resp = httpx.post(url, content=data, headers={**_supabase_headers(mime_type), 'x-upsert': 'false'}, timeout=15.0)
        except httpx.HTTPError:
            log.warning('Erro de rede ao enviar anexo ao Supabase Storage (key=%s)', storage_key)
            raise AppError(502, 'storage_error', 'Não foi possível salvar o anexo no momento.')
        if resp.status_code not in (200, 201):
            log.warning('Falha ao salvar anexo no Supabase Storage (status=%s, key=%s)', resp.status_code, storage_key)
            raise AppError(502, 'storage_error', 'Não foi possível salvar o anexo no momento.')
        return
    target = _local_path(storage_key)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def read_object(storage_key: str) -> bytes:
    require_attachments_enabled()
    if is_supabase_configured():
        url = f"{settings.supabase_url}/storage/v1/object/authenticated/{settings.supabase_support_bucket}/{storage_key}"
        try:
            resp = httpx.get(url, headers=_supabase_headers(), timeout=15.0)
        except httpx.HTTPError:
            log.warning('Erro de rede ao ler anexo do Supabase Storage (key=%s)', storage_key)
            raise AppError(502, 'storage_error', 'Não foi possível carregar o anexo no momento.')
        if resp.status_code == 404:
            raise not_found('Anexo não encontrado.')
        if resp.status_code != 200:
            log.warning('Falha ao ler anexo do Supabase Storage (status=%s, key=%s)', resp.status_code, storage_key)
            raise AppError(502, 'storage_error', 'Não foi possível carregar o anexo no momento.')
        return resp.content
    target = _local_path(storage_key)
    if not target.is_file():
        raise not_found('Anexo não encontrado.')
    return target.read_bytes()


def delete_object(storage_key: str) -> None:
    if is_supabase_configured():
        url = f"{settings.supabase_url}/storage/v1/object/{settings.supabase_support_bucket}/{storage_key}"
        try:
            resp = httpx.delete(url, headers=_supabase_headers(), timeout=15.0)
        except httpx.HTTPError as exc:
            log.warning('Erro de rede ao apagar anexo no Supabase Storage (key=%s)', storage_key)
            raise AppError(502, 'storage_error', 'Falha ao apagar anexo.') from exc
        if resp.status_code not in (200, 204, 404):
            log.warning('Falha ao apagar anexo no Supabase Storage (status=%s, key=%s)', resp.status_code, storage_key)
            raise AppError(502, 'storage_error', 'Falha ao apagar anexo.')
        return
    target = _local_path(storage_key)
    target.unlink(missing_ok=True)


def purge_expired(now: datetime | None = None) -> int:
    """Remove anexos de chamados fechados há mais de N dias. Idempotente; falha em um item não impede os demais."""
    n = now or timeutil.now()
    with tx() as conn:
        days = int(get_settings(conn).get('support_attachment_retention_days', 5))
        cutoff = n - timedelta(days=days)
        rows = all_(
            conn,
            """select a.id, a.storage_key
                 from support_attachments a
                 join support_tickets t on t.id = a.ticket_id
                where a.purged_at is null
                  and t.status = 'closed'
                  and coalesce(t.closed_at, t.updated_at) <= %s
                order by a.created_at
                limit 200""",
            (cutoff,),
        )
    purged = 0
    for row in rows:
        try:
            delete_object(row['storage_key'])
        except Exception:  # noqa: BLE001 — tenta novamente no próximo ciclo do worker
            log.warning('Falha ao expurgar anexo %s; tentará novamente no próximo ciclo.', row['id'])
            continue
        with tx() as conn:
            res = conn.execute(
                'update support_attachments set purged_at=%s where id=%s and purged_at is null',
                (n, row['id']),
            )
            if res.rowcount:
                purged += 1
    return purged


def purge_user_attachments(conn, user_id: str, now: datetime) -> int:
    """Remove todos os anexos de um usuário (exclusão LGPD)."""
    rows = all_(
        conn,
        'select id, storage_key from support_attachments where user_id=%s and purged_at is null for update',
        (user_id,),
    )
    purged = 0
    for row in rows:
        delete_object(row['storage_key'])
        conn.execute('update support_attachments set purged_at=%s where id=%s and purged_at is null', (now, row['id']))
        purged += 1
    return purged
