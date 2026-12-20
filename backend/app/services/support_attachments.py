"""Anexos privados e contexto técnico sanitizado para chamados de suporte (M-004)."""
import hashlib
import io
import ipaddress
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from ..config import settings
from ..core import timeutil
from ..core.db import after_commit, all_, tx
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
_IPV6_CANDIDATE_RE = re.compile(
    r'(?<![0-9a-fA-F:])(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}(?:%[0-9A-Za-z._-]+)?(?![0-9a-fA-F:])'
)
_SDP_RE = re.compile(r'(?:^|\n)\s*(?:v=0|o=-|a=ice-|m=(?:video|audio)\b)', re.IGNORECASE)

# Segredos são mascarados (o restante do texto continua útil ao suporte).
_MASK = '[oculto]'
_MAX_SCAN_LEN = 2000
_SECRET_NAMES = (r'(?:token|secret|passwd|password|senha|pwd|api[_-]?key|apikey|credential|csrf|session[_-]?key'
                 r'|lp_session|npsso|passcode|pairing[_-]?code|recovery[_-]?code|private[_-]?key|hmac[_-]?keys?)')
# Palavras de diagnóstico que podem seguir "token:" ou "senha:" sem serem o segredo.
_STATUS_WORDS = frozenset((
    'expirado', 'expirada', 'inválido', 'inválida', 'invalido', 'invalida', 'ausente', 'incorreto', 'incorreta',
    'recusado', 'recusada', 'negado', 'negada', 'revogado', 'revogada', 'vazio', 'vazia', 'obrigatório',
    'obrigatória', 'ok', 'null', 'none', 'expired', 'invalid', 'missing', 'required',
))


def _mask_value(match: re.Match) -> str:
    value = match.group(2)
    quote = value[0] if value[0] in '"\'' else ''
    inner = value.strip('"\'')
    if inner.strip().lower() in _STATUS_WORDS:
        return match.group(0)
    closing = quote if quote and len(value) > 1 and value.endswith(quote) else ''
    return match.group(1) + quote + _MASK + closing


_SECRET_PATTERNS = (
    # Cabeçalhos de autorização e cookie: mascara o restante da linha.
    (re.compile(r'(?i)\b((?:(?:proxy-)?authorization|set-cookie|cookie|x-api-key|apikey)["\']?\s*[:=]\s*)([^\r\n]+)'),
     _mask_value),
    (re.compile(r'(?i)\b(bearer)(\s+)[A-Za-z0-9._~+/=-]{8,}'), r'\1\2' + _MASK),
    (re.compile(r'\b(Basic)(\s+)[A-Za-z0-9+/]{16,}={0,2}'), r'\1\2' + _MASK),
    # nome=valor / "nome": "valor com espaços" (inclui parâmetros de URL).
    (re.compile(r'(?i)(' + _SECRET_NAMES + r'[\w-]{0,20}["\']?\s*[:=]\s*)'
                r'("(?:\\.|[^"\\\r\n])*"?|\'(?:\\.|[^\'\\\r\n])*\'?|[^\s"\'&]*[^\s"\'&,;}.])'), _mask_value),
    # Senha embutida em URL (esquema://usuario:senha@host).
    (re.compile(r'(://[^\s/:@]{0,64}:)[^\s/@]+(?=@)'), r'\1' + _MASK),
    (re.compile(r'[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+'), _MASK),
    (re.compile(r'\beyJ[\w-]+\.[\w-]+\.[\w-]*'), _MASK),
    (re.compile(r'\b(?:sk-|sk_|pk_|rk_|whsec_|gh[pousr]_|github_pat_|sbp_|sb_secret_|xox[abprs]-|AIza|AKIA|APP_USR-'
                r'|TEST-\d|GOCSPX-|re_(?=[\w-]*[A-Z0-9]))[\w-]{8,}'), _MASK),
)
_LONG_TOKEN_RE = re.compile(r'[A-Za-z0-9_+=-]{32,}')
_UUID_RE = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
# Pedaço de código de erro ou nome: número, palavra com caixa regular ou sigla curta (PS5, H264).
_WORD_PART_RE = re.compile(r'\d*|[A-Z]?[a-z]+|[A-Z]+|[A-Za-z]{1,4}\d{1,4}')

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


def _contains_ipv6(val: str) -> bool:
    for match in _IPV6_CANDIDATE_RE.finditer(val):
        try:
            ipaddress.IPv6Address(match.group(0))
            return True
        except ValueError:
            continue
    return False


def _mask_long_token(match: re.Match) -> str:
    value = match.group(0)
    if _UUID_RE.fullmatch(value) or not (re.search(r'\d', value) and re.search(r'[A-Za-z]', value)):
        return value
    if all(_WORD_PART_RE.fullmatch(part) for part in re.split(r'[-_]', value)):
        return value
    return _MASK


def _mask_secrets(val: str) -> str:
    for pattern, replacement in _SECRET_PATTERNS:
        val = pattern.sub(replacement, val)
    return _LONG_TOKEN_RE.sub(_mask_long_token, val)


def _scan_window(val: str) -> str:
    """Limita o texto analisado sem deixar um endereço ou segredo cortado pela metade no fim."""
    s = val.strip()
    if len(s) <= _MAX_SCAN_LEN:
        return s
    head = s[:_MAX_SCAN_LEN]
    if not s[_MAX_SCAN_LEN].isspace():
        head = re.sub(r'\S+$', '', head)
    return head.rstrip()


def _safe_str(val: Any, max_len: int = 160) -> str | None:
    if not isinstance(val, str):
        return None
    s = _scan_window(val)
    if not s:
        return None
    # A checagem cobre tudo o que pode chegar à saída: o mascaramento encurta o texto antes do corte.
    if _IPV4_RE.search(s) or _contains_ipv6(s) or _SDP_RE.search(s):
        return None
    return _mask_secrets(s)[:max_len]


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

    if console_health:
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
    return is_supabase_configured() or settings.env in ('development', 'test')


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


def _is_missing_object(resp) -> bool:
    """Só a ausência do objeto conta como apagado; bucket ou configuração errados precisam continuar falhando."""
    if resp.status_code not in (400, 404):
        return False
    try:
        body = resp.json()
        error = str(body.get('error') or body.get('code') or '')
        message = str(body.get('message') or '')
    except (ValueError, AttributeError):
        return False
    if 'bucket' in f'{error} {message}'.lower():
        return False
    return error in ('not_found', 'NoSuchKey', 'Object not found') or message == 'Object not found'


def delete_object(storage_key: str) -> None:
    if is_supabase_configured():
        url = f"{settings.supabase_url}/storage/v1/object/{settings.supabase_support_bucket}/{storage_key}"
        try:
            resp = httpx.delete(url, headers=_supabase_headers(), timeout=15.0)
        except httpx.HTTPError as exc:
            log.warning('Erro de rede ao apagar anexo no Supabase Storage (key=%s)', storage_key)
            raise AppError(502, 'storage_error', 'Falha ao apagar anexo.') from exc
        if resp.status_code not in (200, 204) and not _is_missing_object(resp):
            log.warning('Falha ao apagar anexo no Supabase Storage (status=%s, key=%s)', resp.status_code, storage_key)
            raise AppError(502, 'storage_error', 'Falha ao apagar anexo.')
        return
    target = _local_path(storage_key)
    target.unlink(missing_ok=True)


def mark_purged(conn, attachment_id, now: datetime) -> None:
    """Passo 1 da remoção: o anexo deixa de ser servido. storage_key fica até o objeto ser apagado."""
    conn.execute('update support_attachments set purged_at=%s where id=%s and purged_at is null', (now, attachment_id))


def delete_marked_object(attachment_id, storage_key: str) -> bool:
    """Passos 2 e 3, só depois do commit da marcação. Repetível: falha mantém storage_key para nova tentativa."""
    delete_object(storage_key)
    with tx() as conn:
        res = conn.execute("update support_attachments set storage_key='' where id=%s and storage_key<>''",
                           (attachment_id,))
        return bool(res.rowcount)


def _try_delete_marked(attachment_id, storage_key: str) -> bool:
    try:
        return delete_marked_object(attachment_id, storage_key)
    except Exception:  # noqa: BLE001 — tenta novamente no próximo ciclo do worker
        log.warning('Falha ao expurgar anexo %s; tentará novamente no próximo ciclo.', attachment_id)
        return False


def purge_expired(now: datetime | None = None) -> int:
    """Remove anexos de chamados fechados há mais de N dias. Idempotente; falha em um item não impede os demais.

    Também retoma remoções já marcadas (purged_at) cujo objeto ainda não foi apagado (storage_key preenchida).
    """
    n = now or timeutil.now()
    with tx() as conn:
        days = int(get_settings(conn).get('support_attachment_retention_days', 5))
        cutoff = n - timedelta(days=days)
        rows = all_(
            conn,
            """select a.id, a.storage_key
                 from support_attachments a
                 join support_tickets t on t.id = a.ticket_id
                where a.storage_key <> ''
                  and (a.purged_at is not null
                       or (a.expires_at is not null and a.expires_at <= %s)
                       or (t.status = 'closed' and coalesce(t.closed_at, t.updated_at) <= %s))
                order by (a.purged_at is not null), a.created_at
                limit 200""",
            (n, cutoff),
        )
        for row in rows:
            mark_purged(conn, row['id'], n)
    return sum(_try_delete_marked(row['id'], row['storage_key']) for row in rows)


def purge_user_attachments(conn, user_id: str, now: datetime) -> int:
    """Marca os anexos do usuário (ou de chamados dele) e apaga os objetos só depois do commit (LGPD)."""
    rows = all_(
        conn,
        """select a.id, a.storage_key
             from support_attachments a
             join support_tickets t on t.id = a.ticket_id
            where (a.user_id = %s or t.user_id = %s)
              and a.storage_key <> ''
            for update of a""",
        (user_id, user_id),
    )
    for row in rows:
        mark_purged(conn, row['id'], now)
        after_commit(conn, lambda aid=row['id'], key=row['storage_key']: _try_delete_marked(aid, key))
    return len(rows)
