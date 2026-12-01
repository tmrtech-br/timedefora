"""Persistência, recuperação e concorrência de MFA no banco descartável da suíte."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pyotp

from app.core import timeutil
from app.core.context import actor_ip_var
from app.core.db import get_pool, tx
from app.core.errors import AppError
from app.services import auth
from conftest import admin_api, at, login


def test_mfa_failures_commit_once_and_block_all_routes(freeze):
    freeze(at(1, 10))
    api, user = admin_api('seg_admin')
    with tx() as conn:
        conn.execute('update auth_sessions set created_at=%s where user_id=%s', (timeutil.now(), user['id']))
    for route in ['/auth/mfa/verify', '/me/mfa/disable'] * 2:
        response = api.post(route, json={'code': 'incorreto'})
        assert response.status_code == 400
    response = api.post('/me/mfa/disable', json={'code': 'incorreto'})
    assert response.status_code == 429 and response.json()['retry_after'] == 900
    for route in ['/me/mfa/confirm', '/auth/mfa/verify', '/me/mfa/disable']:
        assert api.post(route, json={'code': 'incorreto'}).json()['code'] == 'mfa_locked'
    with get_pool().connection() as conn:
        buckets = conn.execute("select hits from rate_limit_buckets where bucket_key like 'mfa-fail:%'").fetchall()
        assert len(buckets) == 1 and buckets[0]['hits'] == 5
        assert conn.execute("select count(*) n from audit_logs where action='mfa.verification_failed'").fetchone()['n'] == 8
    freeze(at(1, 10, 15))
    assert api.post('/auth/mfa/verify', json={'code': 'incorreto'}).status_code == 400


def test_shared_proxy_ip_does_not_block_another_user(freeze):
    freeze(at(1, 10))
    a, _ = admin_api('seg_shared_a')
    for _ in range(5):
        a.post('/auth/mfa/verify', json={'code': 'incorreto'})
    b, _ = admin_api('seg_shared_b')  # Mesmo IP: inclusive a confirmação deve funcionar.
    assert b.post('/auth/mfa/verify', json={'code': 'incorreto'}).status_code == 400
    assert a.post('/auth/mfa/verify', json={'code': 'incorreto'},
                  headers={'X-Forwarded-For': '192.0.2.99'}).json()['code'] == 'mfa_locked'
    with get_pool().connection() as conn:
        assert not conn.execute("select 1 from rate_limit_buckets where bucket_key like 'mfa-fail:ip:%'").fetchone()


def test_concurrent_errors_do_not_lose_increments(freeze):
    freeze(at(1, 10))
    _, user = admin_api('seg_concurrent')
    def attempt(_):
        token = actor_ip_var.set('192.0.2.50')
        try:
            auth.mfa_verify_session(str(user['id']), 'unused-on-failure', 'incorreto')
        except AppError as exc:
            return exc.code
        finally:
            actor_ip_var.reset(token)
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(attempt, range(10)))
    assert results.count('invalid_code') == 4
    assert results.count('mfa_locked') == 6
    with get_pool().connection() as conn:
        row = conn.execute('select hits from rate_limit_buckets where bucket_key=%s',
                           (f"mfa-fail:user:{user['id']}",)).fetchone()
        assert row['hits'] == 5


def test_recovery_success_and_disable_requires_current_recent_mfa_session(freeze):
    freeze(at(1, 10))
    api, user = admin_api('seg_recent')
    pending = login(user)
    with tx() as conn:
        conn.execute('update auth_sessions set created_at=%s where user_id=%s', (timeutil.now(), user['id']))
        from app.core import security
        conn.execute('insert into mfa_recovery_codes(user_id,code_hash) values (%s,%s)',
                     (user['id'], security.hmac_hex('recovery', str(user['id']), 'SEG-RECOVERY')))
        factor = conn.execute('select totp_secret_enc from mfa_factors where user_id=%s', (user['id'],)).fetchone()
        secret = security.decrypt(factor['totp_secret_enc'])
    assert pending.post('/me/mfa/disable', json={'code': 'incorreto'}).json()['code'] == 'mfa_required'
    assert pending.post('/auth/mfa/verify', json={'code': 'SEG-RECOVERY'}).status_code == 200
    freeze(at(1, 10) + timedelta(seconds=601))
    response = api.post('/me/mfa/disable', json={'code': pyotp.TOTP(secret).at(timeutil.now())})
    assert response.json()['code'] == 'recent_login_required'
    fresh = login(user)
    with tx() as conn:
        # created_at usa now() do PostgreSQL; o relógio dos testes é congelado.
        conn.execute('update auth_sessions set created_at=%s where user_id=%s', (timeutil.now(), user['id']))
    assert fresh.post('/auth/mfa/verify', json={'code': pyotp.TOTP(secret).at(timeutil.now())}).status_code == 200
    freeze(at(1, 10, 11))  # Próximo passo TOTP: preserva a proteção contra replay.
    assert fresh.post('/me/mfa/disable', json={'code': pyotp.TOTP(secret).at(timeutil.now())}).status_code == 200
    with get_pool().connection() as conn:
        assert conn.execute("select count(*) n from audit_logs where action='mfa.disabled'").fetchone()['n'] == 1
