import base64
import json

import pytest

from app.config import settings
from app.core.db import one, tx
from app.services import payment_config as pc


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setattr(settings, 'mp_env', 'test')
    monkeypatch.setattr(settings, 'mp_access_token', 'env-token')
    monkeypatch.setattr(settings, 'mp_webhook_secret', 'env-webhook')
    monkeypatch.setattr(settings, 'payment_secrets_keys', '')
    monkeypatch.setattr(settings, 'payment_secrets_key_version', '')
    with tx() as conn:
        conn.execute('insert into payment_provider_config(id) values (1) on conflict do nothing')
        conn.execute('update payment_provider_config set mp_env=null, mp_access_token_enc=null, mp_webhook_secret_enc=null, key_version=null, updated_by=null where id=1')


def use_keys(monkeypatch, current='v1'):
    monkeypatch.setattr(settings, 'payment_secrets_keys', json.dumps({
        'v1': base64.b64encode(b'a' * 32).decode(), 'v2': base64.b64encode(b'b' * 32).decode()}))
    monkeypatch.setattr(settings, 'payment_secrets_key_version', current)


def test_fallback_and_missing_key_fail_closed(monkeypatch):
    with tx() as conn:
        cfg = pc.get_effective_mp_config(conn)
        assert (cfg.environment, cfg.access_token, cfg.webhook_secret, cfg.token_source) == ('test', 'env-token', 'env-webhook', 'env')
        assert not pc.master_key_configured()
        with pytest.raises(pc.PaymentConfigError):
            pc.store_credentials(conn, environment='live', access_token='screen-token', webhook_secret=None, updated_by=None)
        use_keys(monkeypatch)
        pc.store_credentials(conn, environment='live', access_token='screen-token', webhook_secret=None, updated_by=None)
        cfg = pc.get_effective_mp_config(conn)
        assert (cfg.environment, cfg.access_token, cfg.webhook_secret, cfg.token_source, cfg.webhook_source) == ('live', 'screen-token', 'env-webhook', 'tela', 'env')
        monkeypatch.setattr(settings, 'payment_secrets_keys', '')
        with pytest.raises(pc.PaymentConfigError):
            pc.get_effective_mp_config(conn)


def test_encryption_audit_and_rotation(monkeypatch):
    use_keys(monkeypatch)
    with tx() as conn:
        pc.store_credentials(conn, environment='test', access_token='secret-token', webhook_secret='secret-hook', updated_by=None)
        row = one(conn, 'select * from payment_provider_config where id=1')
        assert 'secret-token' not in row['mp_access_token_enc']
        assert 'secret-hook' not in row['mp_webhook_secret_enc']
        audit = one(conn, "select new_data from audit_logs where table_name='payment_provider_config' order by id desc limit 1")['new_data']
        assert audit['mp_access_token_enc'] == audit['mp_webhook_secret_enc'] == '[REDACTED]'
        with pytest.raises(pc.PaymentConfigError):
            pc._decrypt(row['mp_access_token_enc'], 'v1', 'mp_webhook_secret_enc')
        monkeypatch.setattr(settings, 'payment_secrets_key_version', 'v2')
        pc.store_credentials(conn, environment='live', access_token='new-token', webhook_secret=None, updated_by=None)
        cfg = pc.get_effective_mp_config(conn)
        assert (cfg.access_token, cfg.webhook_secret, cfg.environment) == ('new-token', 'secret-hook', 'live')
        assert 'new-token' not in repr(cfg)
        assert one(conn, 'select key_version from payment_provider_config where id=1')['key_version'] == 'v2'


def test_singleton_and_row_security():
    with tx() as conn:
        assert one(conn, "select relrowsecurity as enabled from pg_class where oid='public.payment_provider_config'::regclass")['enabled']
        assert not one(conn, "select has_table_privilege('public', 'public.payment_provider_config', 'select') as allowed")['allowed']
        with pytest.raises(Exception):
            with conn.transaction():
                conn.execute('insert into payment_provider_config(id) values (2)')
