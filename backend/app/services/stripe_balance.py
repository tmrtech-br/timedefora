"""Saldo somente leitura do Stripe (modo teste) para a Visão geral. Card 687 (somente superadmin).

Consulta GET /v1/balance via `stripe_provider` (apenas `sk_test_`/`rk_test_`, recusando `livemode=True`),
com cache curto de 60 s em memória e falha segura sem expor segredos ou detalhes externos."""
import hashlib
import logging
import threading
from datetime import timedelta

from ..core import timeutil
from ..core.errors import AppError
from . import stripe_provider

log = logging.getLogger(__name__)

CACHE_TTL = timedelta(seconds=60)
BALANCE_TIMEOUT_SECONDS = 5.0
LOCK_WAIT_SECONDS = 1.0

_cache_lock = threading.Lock()
_fetch_lock = threading.Lock()
_cache: dict = {}


def clear_cache() -> None:
    """Limpa o cache em memória (útil em testes)."""
    with _cache_lock:
        _cache.clear()


def _key_fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]


def _sum_brl(entries, *, optional: bool = False) -> int | None:
    if entries is None:
        if optional:
            return None
        raise ValueError('missing_balance_entries')
    if not isinstance(entries, list):
        raise ValueError('invalid_balance_entries')
    total = 0
    found_brl = False
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError('invalid_balance_entry')
        if str(item.get('currency') or '').lower() != 'brl':
            continue
        amount = item.get('amount')
        if type(amount) is not int:
            raise ValueError('invalid_balance_amount')
        total += amount
        found_brl = True
    if optional:
        return total if found_brl else None
    return total


def _parse_balance(body: dict | None) -> tuple[int, int, int | None]:
    if not isinstance(body, dict):
        raise ValueError('invalid_balance_body')
    if body.get('object') != 'balance' or body.get('livemode') is not False:
        raise ValueError('invalid_balance_mode')
    available_cents = _sum_brl(body.get('available'), optional=False)
    pending_cents = _sum_brl(body.get('pending'), optional=False)
    connect_reserved_cents = _sum_brl(body.get('connect_reserved'), optional=True)
    return int(available_cents or 0), int(pending_cents or 0), connect_reserved_cents


def _unavailable(now, payments_live: bool, *, cached: bool = False) -> dict:
    return {
        'status': 'unavailable',
        'mode': 'test',
        'payments_live': bool(payments_live),
        'currency': 'BRL',
        'available_cents': None,
        'pending_cents': None,
        'connect_reserved_cents': None,
        'cached': cached,
        'checked_at': now,
    }


def _cached_payload(fingerprint: str, now, payments_live: bool) -> dict | None:
    with _cache_lock:
        if (
            _cache.get('fingerprint') == fingerprint
            and _cache.get('checked_at') is not None
            and now - _cache['checked_at'] < CACHE_TTL
        ):
            result = dict(_cache['payload'])
            result['payments_live'] = bool(payments_live)
            result['cached'] = True
            return result
    return None


def get_balance(*, payments_live: bool = False) -> dict:
    """Retorna o saldo BRL (modo teste) com cache de 60 s e falha segura."""
    now = timeutil.now()
    key = stripe_provider.secret_key()
    if not key:
        return _unavailable(now, payments_live, cached=False)

    fingerprint = _key_fingerprint(key)
    hit = _cached_payload(fingerprint, now, payments_live)
    if hit is not None:
        return hit

    if not _fetch_lock.acquire(timeout=LOCK_WAIT_SECONDS):
        log.warning('Saldo Stripe (teste) indisponível. motivo=lock_timeout')
        return _unavailable(now, payments_live, cached=False)

    try:
        now = timeutil.now()
        hit = _cached_payload(fingerprint, now, payments_live)
        if hit is not None:
            return hit

        try:
            body = stripe_provider.StripeProvider().request(
                'GET', '/balance', timeout=BALANCE_TIMEOUT_SECONDS
            )
            available_cents, pending_cents, connect_reserved_cents = _parse_balance(body)
            payload = {
                'status': 'ok',
                'mode': 'test',
                'payments_live': bool(payments_live),
                'currency': 'BRL',
                'available_cents': available_cents,
                'pending_cents': pending_cents,
                'connect_reserved_cents': connect_reserved_cents,
                'cached': False,
                'checked_at': now,
            }
        except AppError as exc:
            http_status = exc.extra.get('http') if isinstance(exc.extra, dict) else None
            log.warning('Saldo Stripe (teste) indisponível. motivo=%s http=%s', exc.code, http_status)
            payload = _unavailable(now, payments_live, cached=False)
        except (ValueError, TypeError, KeyError) as exc:
            log.warning('Saldo Stripe (teste) indisponível. motivo=invalid_balance tipo=%s', type(exc).__name__)
            payload = _unavailable(now, payments_live, cached=False)
        except Exception as exc:
            log.warning('Saldo Stripe (teste) indisponível. motivo=unexpected tipo=%s', type(exc).__name__)
            payload = _unavailable(now, payments_live, cached=False)

        with _cache_lock:
            _cache.clear()
            _cache.update({'fingerprint': fingerprint, 'checked_at': now, 'payload': dict(payload)})
        return dict(payload)
    finally:
        _fetch_lock.release()
