"""Identidade estrita de bancada. Diagnósticos nunca incluem valores recebidos."""
import base64
import re
import logging
import threading
from contextvars import ContextVar
from functools import wraps
from inspect import iscoroutinefunction

CAPABILITY = 'strict_pairing_v1'
_protected_logs = ContextVar('protected_identity_logs', default=False)
_factory_lock = threading.Lock()
_factory_installed = False


def _install_log_redaction():
    # ContextVar is propagated to asyncio tasks; unprotected calls keep their logs.
    global _factory_installed
    with _factory_lock:
        if _factory_installed:
            return
        previous = logging.getLogRecordFactory()

        def factory(*args, **kwargs):
            record = previous(*args, **kwargs)
            if _protected_logs.get() and record.name.startswith(('pyremoteplay', 'remoteplay', 'httpx', 'httpcore')):
                record.msg, record.args = 'Diagnóstico de transporte protegido omitido.', ()
                record.exc_info = record.exc_text = record.stack_info = None
            return record

        logging.setLogRecordFactory(factory)
        _factory_installed = True


def guarded(fn):
    """Redact library logs and exception text only for protected operations."""
    if iscoroutinefunction(fn):
        @wraps(fn)
        async def wrapped(self, target, *args, **kwargs):
            if not enabled(target):
                return await fn(self, target, *args, **kwargs)
            _install_log_redaction()
            token = _protected_logs.set(True)
            try:
                return await fn(self, target, *args, **kwargs)
            except IdentityError:
                raise
            except Exception as exc:
                transport_failure(exc)
            finally:
                _protected_logs.reset(token)
    else:
        @wraps(fn)
        def wrapped(self, target, *args, **kwargs):
            if not enabled(target):
                return fn(self, target, *args, **kwargs)
            _install_log_redaction()
            token = _protected_logs.set(True)
            try:
                return fn(self, target, *args, **kwargs)
            except IdentityError:
                raise
            except Exception as exc:
                transport_failure(exc)
            finally:
                _protected_logs.reset(token)
    return wrapped


class IdentityError(ValueError):
    retryable = False


def transport_failure(exc):
    """Sanitize transport failures without turning them into identity refusals."""
    # Import at call time: links itself imports this module.
    from .links import LinkError, _copy_psn_diagnostics, _safe_psn_network_message
    error = LinkError(_safe_psn_network_message(exc) or 'Falha de transporte na conexão protegida de QA.')
    _copy_psn_diagnostics(exc, error)
    error.retryable = getattr(exc, 'retryable', not isinstance(exc, ValueError)) and not error.all_symmetric
    raise error from None


def reject(reason):
    raise IdentityError('Verificação de identidade: ' + reason + '.')


def account_id(value, *, encoded=False):
    try:
        if not isinstance(value, str) or not value:
            raise ValueError
        if encoded:
            raw = base64.b64decode(value, validate=True)
            if len(raw) != 8:
                raise ValueError
            number = int.from_bytes(raw, 'little')
        else:
            if not re.fullmatch(r'[0-9]{1,20}', value):
                raise ValueError
            number = int(value)
        if not 0 < number < 2**64:
            raise ValueError
        return str(number)
    except (ValueError, TypeError):
        reject('conta ausente ou inválida')


def device_id(value, kind='mac'):
    if isinstance(value, bytes):
        value = value.hex()
    if not isinstance(value, str):
        reject('aparelho ausente ou inválido')
    normalized = value.replace(':', '').replace('-', '').lower() if kind == 'mac' else value.lower()
    size = 12 if kind == 'mac' else 64
    if not re.fullmatch('[0-9a-f]{' + str(size) + '}', normalized):
        reject('aparelho ausente ou inválido')
    return normalized


def enabled(target):
    return getattr(target, 'protected_identity', False) is True


def expected(target):
    return account_id(getattr(target, 'expected_account_id', ''))


def check_mac(target, observed):
    if device_id(observed) != device_id(getattr(target, 'approved_mac', '')):
        reject('aparelho divergente da associação aprovada')


def select_user(target, profiles, *, registered=True):
    wanted = expected(target)
    matches = [user for user in profiles.users if account_id(user.id, encoded=True) == wanted]
    if len(matches) != 1:
        reject('conta esperada ausente ou ambígua')
    user = matches[0]
    if registered:
        mac = device_id(getattr(target, 'approved_mac', ''))
        hosts = [host for host in user.hosts if device_id(host.name) == mac]
        if len(hosts) != 1:
            reject('registro da conta esperada ausente ou ambíguo')
    return user
