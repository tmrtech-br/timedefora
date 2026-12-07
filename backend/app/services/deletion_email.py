"""Impedimento de reutilização: HMAC restrito, sem e-mail reversível ou backfill."""
import hashlib
import hmac
import json
import re

from ..config import settings
from ..core.errors import AppError, conflict


def normalize(email: str) -> str:
    return (email or '').strip().lower()


def _keys() -> dict[str, str]:
    try:
        keys = json.loads(settings.deletion_email_hmac_keys)
        if not isinstance(keys, dict) or not keys or settings.deletion_email_hmac_version not in keys:
            raise ValueError()
        if any(not re.fullmatch(r'[A-Za-z0-9_]{1,32}', v) or not isinstance(k, str)
               or len(k.encode()) < 32 or k == settings.secret_key for v, k in keys.items()):
            raise ValueError()
    except (ValueError, TypeError):
        raise AppError(503, 'deletion_key_unavailable', 'Serviço de proteção de identidade indisponível.') from None
    return keys


def fingerprints(email: str) -> dict[str, str]:
    keys = _keys()
    message = ('account-deletion-email|' + normalize(email)).encode()
    return {v: hmac.new(k.encode(), message, hashlib.sha256).hexdigest() for v, k in keys.items()}


def _check_versions(conn) -> None:
    keys = _keys()
    markers = {v: hmac.new(k.encode(), b'account-deletion-key-version', hashlib.sha256).hexdigest()
               for v, k in keys.items()}
    conn.execute('select pg_advisory_xact_lock(1052027)')
    rows = conn.execute('select key_version,key_check from deleted_email_key_versions').fetchall()
    if any(r['key_version'] not in markers or not hmac.compare_digest(markers[r['key_version']], r['key_check']) for r in rows):
        raise AppError(503, 'deletion_key_unavailable', 'Serviço de proteção de identidade indisponível.')
    for version, marker in markers.items():
        conn.execute('''insert into deleted_email_key_versions(key_version,key_check) values (%s,%s)
                        on conflict(key_version) do nothing''', (version, marker))


def lock_email(conn, email: str) -> None:
    # Mesmo lock em cadastro, OAuth e exclusão; não depende da versão da chave.
    conn.execute('select pg_advisory_xact_lock(hashtextextended(%s, 105))', (normalize(email),))


def assert_available(conn, email: str) -> None:
    lock_email(conn, email)
    _check_versions(conn)
    prints = fingerprints(email)
    versions = [r['key_version'] for r in conn.execute(
        'select distinct key_version from deleted_email_blocks').fetchall()]
    if any(v not in prints for v in versions):
        # Não remover uma chave antiga permite trocar versão sem tornar bloqueios ineficazes.
        raise AppError(503, 'deletion_key_unavailable', 'Serviço de proteção de identidade indisponível.')
    for version, digest in prints.items():
        if conn.execute('select 1 from deleted_email_blocks where key_version=%s and email_hmac=%s',
                        (version, digest)).fetchone():
            raise conflict('email_unavailable', 'Não foi possível utilizar este e-mail.')


def reserve(conn, email: str) -> None:
    lock_email(conn, email)
    _check_versions(conn)
    for version, digest in fingerprints(email).items():
        conn.execute('''insert into deleted_email_blocks(key_version,email_hmac) values (%s,%s)
                        on conflict (key_version,email_hmac) do nothing''', (version, digest))
