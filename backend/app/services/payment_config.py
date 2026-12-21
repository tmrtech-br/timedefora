"""Configuração privada do Mercado Pago; o chamador administra a transação."""
import base64
import binascii
import json
import os
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..config import settings
from ..core.db import one


class PaymentConfigError(RuntimeError):
    """Configuração de cifra inválida, sem incluir material sensível na mensagem."""


@dataclass(frozen=True)
class EffectivePaymentConfig:
    environment: str
    access_token: str = field(repr=False)
    webhook_secret: str = field(repr=False)
    token_source: str
    webhook_source: str


def _key(version: str) -> bytes:
    try:
        keys = json.loads(settings.payment_secrets_keys)
        encoded = keys[version]
        if not isinstance(encoded, str):
            raise ValueError
        key = base64.b64decode(encoded, validate=True)
        if len(key) != 32:
            raise ValueError
        return key
    except (ValueError, TypeError, KeyError, binascii.Error):
        raise PaymentConfigError('Chave mestra de pagamentos ausente ou inválida.') from None


def master_key_configured() -> bool:
    try:
        if not settings.payment_secrets_key_version:
            return False
        _key(settings.payment_secrets_key_version)
        return True
    except PaymentConfigError:
        return False


def _encrypt(value: str, version: str, name: str) -> str:
    nonce = os.urandom(12)
    data = AESGCM(_key(version)).encrypt(nonce, value.encode('utf-8'), name.encode('ascii'))
    return base64.b64encode(nonce + data).decode('ascii')


def _decrypt(value: str, version: str, name: str) -> str:
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) < 29:
            raise ValueError
        return AESGCM(_key(version)).decrypt(raw[:12], raw[12:], name.encode('ascii')).decode('utf-8')
    except (ValueError, TypeError, binascii.Error, UnicodeError, InvalidTag):
        raise PaymentConfigError('Não foi possível decifrar as credenciais de pagamento.') from None


def get_effective_mp_config(conn) -> EffectivePaymentConfig:
    row = one(conn, 'select mp_env, mp_access_token_enc, mp_webhook_secret_enc, key_version from payment_provider_config where id=1')
    if not row:
        raise PaymentConfigError('Configuração de pagamentos indisponível.')
    token = row['mp_access_token_enc']
    webhook = row['mp_webhook_secret_enc']
    version = row['key_version']
    return EffectivePaymentConfig(
        environment=row['mp_env'] if token else settings.mp_env,
        access_token=_decrypt(token, version, 'mp_access_token_enc') if token else settings.mp_access_token,
        webhook_secret=_decrypt(webhook, version, 'mp_webhook_secret_enc') if webhook else settings.mp_webhook_secret,
        token_source='tela' if token else ('env' if settings.mp_access_token else 'nenhuma'),
        webhook_source='tela' if webhook else ('env' if settings.mp_webhook_secret else 'nenhuma'),
    )


def store_credentials(conn, *, environment: str, access_token: str, webhook_secret: str | None, updated_by) -> None:
    """Persiste os valores após validação e autorização pelo chamador futuro.

    A linha é bloqueada para evitar perda de atualização. A versão única da linha
    exige recifrar também o segredo de webhook anterior durante rotação de chave.
    """
    if environment not in ('test', 'live') or not isinstance(access_token, str) or not access_token.strip():
        raise PaymentConfigError('Ambiente ou token de pagamentos inválido.')
    if webhook_secret is not None and (not isinstance(webhook_secret, str) or not webhook_secret.strip()):
        raise PaymentConfigError('Segredo de webhook inválido.')
    version = settings.payment_secrets_key_version
    if not master_key_configured():
        raise PaymentConfigError('Chave mestra de pagamentos ausente ou inválida.')
    row = one(conn, 'select mp_webhook_secret_enc, key_version from payment_provider_config where id=1 for update')
    if not row:
        raise PaymentConfigError('Configuração de pagamentos indisponível.')
    if webhook_secret is None and row['mp_webhook_secret_enc']:
        webhook_secret = _decrypt(row['mp_webhook_secret_enc'], row['key_version'], 'mp_webhook_secret_enc')
    conn.execute('''update payment_provider_config set mp_env=%s, mp_access_token_enc=%s,
        mp_webhook_secret_enc=%s, key_version=%s, updated_by=%s where id=1''',
        (environment, _encrypt(access_token, version, 'mp_access_token_enc'),
         _encrypt(webhook_secret, version, 'mp_webhook_secret_enc') if webhook_secret is not None else None,
         version, updated_by))
