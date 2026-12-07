"""Testes negativos de segurança (somente ambiente de teste isolado).

Cobre: IDOR/autorização entre usuários, RBAC admin/owner/MFA, rate limit e
bloqueio de login/MFA, enumeração de usuários, CORS/CSRF/cabeçalhos,
validação de entrada e limites, upload/URL, X-Input-Token, webhook Mercado Pago
e atributos de cookies.
"""
import hashlib
import hmac
import time
import uuid

import pyotp

from app.core import timeutil
from app.core.db import insert, tx
from tests.conftest import Api, admin_api, at, login, make_user, reserve


def _activate_session(api: Api, world, freeze, *, username_prefix: str = 'sess'):
    """Cria reserva paga e inicia sessão simulada no cenário world."""
    freeze(at(2, 8, 5))
    r = reserve(api, world, 30, mode='queue')
    assert r.status_code == 201, r.text
    rid = r.json()['id']

    ck = api.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert ck.status_code == 200, ck.text
    pid = ck.json()['payment_id']

    pay = api.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'})
    assert pay.status_code == 200, pay.text

    jn = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert jn.status_code == 200, jn.text
    data = jn.json()
    return rid, data['session_id'], data['input_token']


# ------------------------------------------------------------------ 1. IDOR
def test_idor_reservation_and_session_isolation(world, freeze):
    u1 = make_user('jogador_a')
    u2 = make_user('jogador_b')
    api1 = login(u1)
    api2 = login(u2)

    rid, sid, token_a = _activate_session(api1, world, freeze)

    # Jogador B não pode ver, cancelar, testar rede ou entrar na sala de espera de A.
    assert api2.get(f'/reservations/{rid}').status_code == 404
    assert api2.get(f'/reservations/{rid}/waiting-room').status_code == 404
    assert api2.post(f'/reservations/{rid}/cancel', json={'reason': 'tentativa indevida'}).status_code == 404
    assert api2.post(f'/reservations/{rid}/network-test', json={'status': 'good'}).status_code == 404

    # Jogador B não pode ler, desconectar ou encerrar sessão de A.
    assert api2.get(f'/sessions/{sid}').status_code == 404
    assert api2.post(f'/sessions/{sid}/disconnect').status_code == 404
    assert api2.post(f'/sessions/{sid}/end').status_code == 404

    # Jogador B não pode revogar sessão de autenticação de A.
    a_sessions = api1.get('/me/sessions').json()
    assert a_sessions
    assert api2.delete(f"/me/sessions/{a_sessions[0]['id']}").status_code == 404

    # Token de entrada de A é aceito apenas para a sessão de A.
    bad_sid = str(uuid.uuid4())
    assert api2.post(
        f'/sessions/{bad_sid}/input',
        json={'command': {'type': 'button', 'name': 'cross', 'pressed': True}},
        headers={'X-Input-Token': token_a},
    ).status_code == 403


# ------------------------------------------------------------------ 2. RBAC
def test_admin_and_owner_routes_require_role_and_mfa():
    client_user = make_user('cliente_comum')
    client_api = login(client_user)

    for path in ('/admin/overview', '/admin/users', '/admin/payments'):
        assert client_api.get(path).status_code == 403

    assert client_api.get('/owner/consoles').status_code == 403

    # Operador sem MFA configurado não acessa /admin/*.
    op_user = make_user('operador_sem_mfa', roles=('client', 'operator'))
    op_api = login(op_user)
    r_no_mfa = op_api.get('/admin/overview')
    assert r_no_mfa.status_code == 403
    assert r_no_mfa.json()['code'] == 'mfa_setup_required'

    # Proprietário puro (sem papel client) não acessa rotas de jogador.
    owner_user = make_user('dono_puro', roles=('owner',))
    owner_api = login(owner_user)
    assert owner_api.get('/me/reservations').status_code == 403

    # Admin com MFA ativo consegue acessar normalmente (sanidade do teste).
    ok_admin, _ = admin_api('admin_mfa_ok')
    assert ok_admin.get('/admin/overview').status_code == 200


# ------------------------------------------------------------------ 3. Rate limit / Brute Force
def test_login_lockout_and_mfa_rate_limit():
    u = make_user('alvo_brute', password='SenhaForte123')
    api = Api()

    # 8 falhas consecutivas acionam bloqueio da conta (429 account_locked).
    for _ in range(8):
        resp = api.post('/auth/login', json={'email': u['email'], 'password': 'SenhaErrada999'})
        assert resp.status_code == 401

    locked = api.post('/auth/login', json={'email': u['email'], 'password': 'SenhaForte123'})
    assert locked.status_code == 429
    assert locked.json()['code'] in ('account_locked', 'too_many_requests')

    # MFA: 5 tentativas inválidas acionam bloqueio temporário (429 mfa_locked).
    op = make_user('staff_mfa_lock', roles=('client', 'operator'))
    op_api = login(op)
    secret = op_api.post('/me/mfa/setup').json()['secret']
    for _ in range(4):
        r = op_api.post('/me/mfa/confirm', json={'code': '000000'})
        assert r.status_code == 400
    r5 = op_api.post('/me/mfa/confirm', json={'code': '000000'})
    assert r5.status_code == 429
    assert r5.json()['code'] == 'mfa_locked'

    # Mesmo código TOTP válido é recusado enquanto bloqueado.
    valid_code = pyotp.TOTP(secret).at(timeutil.now())
    assert op_api.post('/me/mfa/confirm', json={'code': valid_code}).status_code == 429


# ------------------------------------------------------------------ 4. Enumeração
def test_user_enumeration_responses_are_generic():
    u = make_user('usuario_real', password='SenhaForte123')
    api = Api()

    r_missing = api.post('/auth/login', json={'email': 'naoexiste@teste.com', 'password': 'SenhaForte123'})
    r_wrong = api.post('/auth/login', json={'email': u['email'], 'password': 'SenhaErrada123'})
    assert r_missing.status_code == r_wrong.status_code == 401
    assert r_missing.json()['code'] == r_wrong.json()['code'] == 'invalid_credentials'
    assert r_missing.json()['detail'] == r_wrong.json()['detail']

    f_missing = api.post('/auth/password/forgot', json={'email': 'naoexiste@teste.com'})
    f_real = api.post('/auth/password/forgot', json={'email': u['email']})
    assert f_missing.status_code == f_real.status_code == 200
    assert f_missing.json()['message'] == f_real.json()['message']


# ------------------------------------------------------------------ 5. CORS, CSRF, Headers
def test_cors_csrf_and_security_headers():
    u = make_user('cors_user')
    api = login(u)

    # Origem externa não permitida em método mutante -> 403 bad_origin.
    bad_origin = api.post('/me/sessions/revoke-others', headers={'Origin': 'https://evil.example'})
    assert bad_origin.status_code == 403
    assert bad_origin.json()['code'] == 'bad_origin'
    assert 'access-control-allow-origin' not in bad_origin.headers

    # Requisição mutante autenticada sem X-CSRF-Token -> 403 csrf.
    raw = api.c.post('/me/sessions/revoke-others')
    assert raw.status_code == 403
    assert raw.json()['code'] == 'csrf'

    # Cabeçalhos de segurança presentes na resposta.
    h = api.get('/health')
    assert h.status_code == 200
    assert h.headers.get('x-content-type-options') == 'nosniff'
    assert h.headers.get('x-frame-options') == 'DENY'
    assert h.headers.get('referrer-policy') == 'strict-origin-when-cross-origin'
    assert h.headers.get('cache-control') == 'no-store'


# ------------------------------------------------------------------ 6. Validação de entrada
def test_input_validation_sqli_and_max_lengths(world):
    api = Api()
    # Tentativa de SQLi em busca de catálogo não quebra nem expõe erro 500.
    r_sqli = api.get('/catalog/games', params={'q': "' OR '1'='1' -- ; DROP TABLE users;"})
    assert r_sqli.status_code == 200
    assert r_sqli.json() == []

    # Tamanhos acima do limite são rejeitados com 422.
    u = make_user('val_user')
    auth_api = login(u)
    too_long_name = 'A' * 121
    assert auth_api.patch('/me', json={'full_name': too_long_name}).status_code == 422

    too_long_subject = 'X' * 141
    r_ticket = auth_api.post('/support/tickets', json={
        'subject': too_long_subject,
        'category': 'geral',
        'message': 'teste de tamanho',
    })
    assert r_ticket.status_code == 422


# ------------------------------------------------------------------ 7. Upload e URLs
def test_upload_validation_and_linked_account_url():
    u = make_user('upload_user')
    api = login(u)

    # Arquivo texto disfarçado de PNG é rejeitado.
    fake_png = api.c.post(
        '/me/avatar',
        files={'file': ('avatar.png', b'not-a-real-png-payload', 'image/png')},
        headers=api._h(),
    )
    assert fake_png.status_code == 400
    assert fake_png.json()['code'] == 'invalid_image'

    # Arquivo acima de 2 MB é rejeitado.
    oversized = b'\x89PNG\r\n\x1a\n' + (b'0' * (2 * 1024 * 1024 + 10))
    big = api.c.post(
        '/me/avatar',
        files={'file': ('big.png', oversized, 'image/png')},
        headers=api._h(),
    )
    assert big.status_code == 400
    assert big.json()['code'] == 'file_too_large'

    # URLs perigosas ou de rede interna são rejeitadas em contas vinculadas.
    for bad_url in (
        'javascript:alert(1)',
        'http://127.0.0.1:8000/admin',
        'https://evil.example/twitch.tv/user',
    ):
        r = api.post('/me/linked-accounts', json={'provider': 'twitch', 'public_url': bad_url})
        assert r.status_code == 422
        assert r.json()['code'] == 'invalid_url'


# ------------------------------------------------------------------ 8. X-Input-Token
def test_session_input_token_enforcement(world, freeze):
    u = make_user('token_user')
    api = login(u)
    _, sid, _ = _activate_session(api, world, freeze)

    # Sem X-Input-Token ou com token inválido -> 403 invalid_input_token.
    for hdr in ({}, {'X-Input-Token': 'token-forjado'}):
        r_in = api.post(
            f'/sessions/{sid}/input',
            json={'command': {'type': 'button', 'name': 'cross', 'pressed': True}},
            headers=hdr,
        )
        assert r_in.status_code == 403
        assert r_in.json()['code'] == 'invalid_input_token'

        r_cfg = api.get(f'/sessions/{sid}/webrtc-config', headers=hdr)
        assert r_cfg.status_code == 403
        assert r_cfg.json()['code'] == 'invalid_input_token'

        r_rtc = api.post(
            f'/sessions/{sid}/webrtc',
            json={'offer': {'type': 'offer', 'sdp': 'v=0\r\n'}},
            headers=hdr,
        )
        assert r_rtc.status_code == 403
        assert r_rtc.json()['code'] == 'invalid_input_token'


# ------------------------------------------------------------------ 9. Webhooks
def test_mercadopago_webhook_rejects_missing_invalid_and_stale_signatures():
    api = Api()
    payload = {'type': 'payment', 'action': 'payment.updated', 'data': {'id': '123456'}}

    # Sem assinatura -> 401.
    r_none = api.post('/webhooks/mercadopago', json=payload)
    assert r_none.status_code == 401
    assert r_none.json()['code'] == 'invalid_signature'

    # Assinatura inválida -> 401.
    r_bad = api.post(
        '/webhooks/mercadopago',
        json=payload,
        headers={'x-request-id': 'req-1', 'x-signature': f'ts={int(time.time())},v1={"0" * 64}'},
    )
    assert r_bad.status_code == 401

    # Assinatura com timestamp expirado (> 600s) mesmo com HMAC válido -> 401.
    stale_ts = int(time.time()) - 1200
    manifest = f'id:123456;request-id:req-2;ts:{stale_ts};'
    sig = hmac.new(b'whsec-test', manifest.encode(), hashlib.sha256).hexdigest()
    r_stale = api.post(
        '/webhooks/mercadopago',
        json=payload,
        headers={'x-request-id': 'req-2', 'x-signature': f'ts={stale_ts},v1={sig}'},
    )
    assert r_stale.status_code == 401

    # Payload acima de 64 KiB -> 413.
    oversized = {'type': 'payment', 'data': {'id': '1', 'blob': 'x' * (70 * 1024)}}
    r_big = api.post('/webhooks/mercadopago', json=oversized)
    assert r_big.status_code == 413


# ------------------------------------------------------------------ 10. Cookies
def test_session_cookies_attributes():
    u = make_user('cookie_user', password='SenhaForte123')
    api = Api()
    r = api.post('/auth/login', json={'email': u['email'], 'password': 'SenhaForte123'})
    assert r.status_code == 200

    set_cookies = r.headers.get_list('set-cookie')
    session_hdr = next(c for c in set_cookies if c.startswith('lp_session='))
    csrf_hdr = next(c for c in set_cookies if c.startswith('lp_csrf='))

    assert 'HttpOnly' in session_hdr
    assert 'SameSite=lax' in session_hdr.lower().replace('samesite=lax', 'SameSite=lax')
    assert 'HttpOnly' not in csrf_hdr
    assert 'samesite=lax' in csrf_hdr.lower()
