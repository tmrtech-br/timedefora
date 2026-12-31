"""Testes de segurança, isolamento, CSRF, webhooks, rate limit/bloqueio e concorrência."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import threading
import time
from uuid import uuid4

import pyotp

from app.config import settings
from app.core import timeutil
from app.core.db import tx
from conftest import add_pix, enrollment_payload, Api, admin_api, at, login, make_user, reserve


def test_isolamento_entre_usuarios_reserva_pagamento_sessao_chamado(world, freeze):
    alice = login(make_user('alice_iso'))
    bob = login(make_user('bob_iso'))

    # Reserva
    res = reserve(alice, world, 30)
    assert res.status_code == 201, res.text
    rid = res.json()['id']

    assert bob.get('/me/reservations').json() == []
    assert bob.get(f'/reservations/{rid}').status_code == 404
    assert bob.post(f'/reservations/{rid}/cancel', json={'reason': 'Tentativa indevida'}).status_code == 404
    assert bob.get(f'/reservations/{rid}/waiting-room').status_code == 404
    assert bob.post(f'/reservations/{rid}/network-test', json={'status': 'good'}).status_code == 404
    assert bob.post(f'/reservations/{rid}/checkout', json={'method': 'pix'}).status_code == 404

    # Pagamento
    chk = alice.post(f'/reservations/{rid}/checkout', json={'method': 'pix'})
    assert chk.status_code == 200, chk.text
    pid = chk.json()['payment_id']

    assert bob.get(f'/payments/{pid}').status_code == 404
    assert bob.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'}).status_code == 404

    # Confirma pagamento e inicia sessão no horário
    paid = alice.post(f'/payments/simulated/{pid}/notify', json={'outcome': 'approved'})
    assert paid.status_code == 200, paid.text
    freeze(at(2, 8, 0))

    assert bob.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 404
    joined = alice.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    sid = joined.json()['session_id']

    assert bob.get('/me/sessions-history').json() == []
    assert bob.get(f'/sessions/{sid}').status_code == 404
    assert bob.post(f'/sessions/{sid}/disconnect').status_code == 404
    assert bob.post(f'/sessions/{sid}/end').status_code == 404
    bad_input = bob.post(
        f'/sessions/{sid}/input',
        json={'command': {'type': 'button', 'name': 'cross'}},
        headers={'X-Input-Token': 'token-de-outro-usuario'},
    )
    assert bad_input.status_code == 403
    assert bad_input.json()['code'] == 'invalid_input_token'

    # Chamado de suporte
    t_resp = alice.post('/support/tickets', json={
        'subject': 'Dúvida na sessão',
        'category': 'geral',
        'message': 'Preciso de auxílio com a conta.',
    })
    assert t_resp.status_code == 201, t_resp.text
    tid = t_resp.json()['id']

    assert bob.get('/support/tickets').json() == []
    assert bob.get(f'/support/tickets/{tid}').status_code == 404
    assert bob.post(f'/support/tickets/{tid}/messages', json={'body': 'Intrusão'}).status_code == 404
    assert bob.delete(f'/support/tickets/{tid}').status_code == 404
    assert bob.post('/support/tickets', json={
        'subject': 'Reserva alheia',
        'category': 'sessao',
        'message': 'Tentando vincular reserva de outro usuário.',
        'reservation_id': rid,
        'technical_context': {'fps': 60},
    }).status_code == 404


def test_csrf_em_metodos_que_alteram_estado(world):
    api = login(make_user('csrf_user'))
    ticket = api.post('/support/tickets', json={
        'subject': 'Chamado CSRF',
        'category': 'geral',
        'message': 'Mensagem inicial para teste.',
    })
    assert ticket.status_code == 201, ticket.text
    tid = ticket.json()['id']

    # Cliente bruto mantém cookie de sessão, mas não envia X-CSRF-Token
    for method, path, payload in (
        ('POST', '/support/tickets', {'subject': 'Sem CSRF', 'category': 'geral', 'message': 'Teste'}),
        ('PATCH', '/me', {'full_name': 'Nome Alterado'}),
        ('PUT', f'/owner/consoles/{uuid4()}/connection', {'psn_account_id': str(uuid4())}),
        ('DELETE', f'/support/tickets/{tid}', None),
    ):
        r = api.c.request(method, path, json=payload)
        assert r.status_code == 403, (method, path, r.text)
        assert r.json()['code'] == 'csrf'

    # Token CSRF divergente também é recusado
    bad = api.c.post(
        '/support/tickets',
        json={'subject': 'Token errado', 'category': 'geral', 'message': 'Teste'},
        headers={'X-CSRF-Token': 'csrf-invalido'},
    )
    assert bad.status_code == 403
    assert bad.json()['code'] == 'csrf'

    # Origem fora da lista permitida é recusada mesmo com CSRF válido
    bad_origin = api.patch('/me', json={'full_name': 'Outro Nome'}, headers={'Origin': 'https://evil.example'})
    assert bad_origin.status_code == 403
    assert bad_origin.json()['code'] == 'bad_origin'

    # Com CSRF válido funciona normalmente
    ok = api.patch('/me', json={'full_name': 'Nome Válido'})
    assert ok.status_code == 200, ok.text


def test_console_proprietario_filtrado_por_dono(world):
    admin, _ = admin_api()
    owner_a = make_user('dono_a')
    owner_b = make_user('dono_b')
    for u in (owner_a, owner_b):
        assert admin.post(f"/admin/users/{u['id']}/roles", json={'role': 'owner', 'grant': True}).status_code == 200

    api_a = login(owner_a)
    api_b = login(owner_b)
    policy = api_a.get('/owner/terms').json()
    for api in (api_a, api_b):
        assert api.post('/owner/enrollment', json=enrollment_payload(policy)).status_code == 200
    with tx() as conn:
        for u in (owner_a, owner_b):
            add_pix(conn, u['id'])

    c_a = api_a.post('/owner/consoles', json={
        'code': 'PS5-A1', 'name': 'Console A', 'platform_code': 'PS5',
    })
    assert c_a.status_code == 201, c_a.text
    cid_a = c_a.json()['id']

    c_b = api_b.post('/owner/consoles', json={
        'code': 'PS5-B1', 'name': 'Console B', 'platform_code': 'PS5',
    })
    assert c_b.status_code == 201, c_b.text
    cid_b = c_b.json()['id']

    # Console da plataforma (sem dono) nunca aparece nem é acessível no portal do proprietário
    platform_cid = str(world['console']['id'])
    assert [row['id'] for row in api_a.get('/owner/consoles').json()] == [cid_a]
    assert [row['id'] for row in api_b.get('/owner/consoles').json()] == [cid_b]
    assert api_a.get(f'/owner/consoles/{platform_cid}/games').status_code == 404

    # Cada proprietário acessa apenas o próprio console
    assert api_a.get(f'/owner/consoles/{cid_a}/games').status_code == 200
    assert api_a.get(f'/owner/consoles/{cid_b}/games').status_code == 404
    assert api_a.put(f'/owner/consoles/{cid_b}/connection', json={'psn_account_id': str(uuid4())}).status_code == 404
    assert api_b.get(f'/owner/consoles/{cid_a}/games').status_code == 404


def test_webhook_assinatura_invalida_retorna_401():
    api = Api()
    payload = {'action': 'payment.updated', 'type': 'payment', 'data': {'id': '999001'}}

    # Sem cabeçalho x-signature
    r1 = api.post('/webhooks/mercadopago?data.id=999001&type=payment', json=payload, headers={'x-request-id': 'req-1'})
    assert r1.status_code == 401
    assert r1.json()['code'] == 'invalid_signature'

    # HMAC inválido
    now_ts = int(time.time())
    r2 = api.post(
        '/webhooks/mercadopago?data.id=999001&type=payment',
        json=payload,
        headers={'x-request-id': 'req-2', 'x-signature': f'ts={now_ts},v1=assinatura_invalida'},
    )
    assert r2.status_code == 401
    assert r2.json()['code'] == 'invalid_signature'

    # HMAC válido porém timestamp expirado (> 600s)
    old_ts = now_ts - 3600
    manifest = f'id:999001;request-id:req-3;ts:{old_ts};'
    sig = hmac.new(settings.mp_webhook_secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    r3 = api.post(
        '/webhooks/mercadopago?data.id=999001&type=payment',
        json=payload,
        headers={'x-request-id': 'req-3', 'x-signature': f'ts={old_ts},v1={sig}'},
    )
    assert r3.status_code == 401
    assert r3.json()['code'] == 'invalid_signature'

    with tx() as conn:
        rows = conn.execute(
            "select signature_valid, processing_status from webhook_events where provider='mercadopago'"
        ).fetchall()
    assert rows == []  # Assinaturas inválidas não podem persistir o payload recebido.


def test_limite_tentativas_login_e_mfa(freeze):
    # Bloqueio de conta após 8 falhas de login (MAX_FAILED_LOGINS = 8)
    user = make_user('lock_user')
    api = Api()
    for _ in range(8):
        r = api.post('/auth/login', json={'email': user['email'], 'password': 'SenhaErrada999'})
        assert r.status_code == 401
        assert r.json()['code'] == 'invalid_credentials'

    locked = api.post('/auth/login', json={'email': user['email'], 'password': user['password']})
    assert locked.status_code == 429
    assert locked.json()['code'] == 'account_locked'

    # Rate limit por e-mail (10 tentativas em 900s) para e-mail inexistente
    ghost_email = 'naoexiste_ratelimit@teste.com'
    for _ in range(10):
        r = api.post('/auth/login', json={'email': ghost_email, 'password': 'SenhaQualquer123'})
        assert r.status_code == 401
    rl = api.post('/auth/login', json={'email': ghost_email, 'password': 'SenhaQualquer123'})
    assert rl.status_code == 429

    # Bloqueio de MFA após 5 códigos inválidos (_mfa_attempt)
    _, admin_u = admin_api('mfa_lock_admin')
    with tx() as conn:
        from app.core import security
        row = conn.execute(
            'select totp_secret_enc from mfa_factors where user_id=%s and confirmed_at is not null and disabled_at is null',
            (admin_u['id'],),
        ).fetchone()
        secret = security.decrypt(row['totp_secret_enc'])

    staff_api = login(admin_u)
    for _ in range(4):
        r = staff_api.post('/auth/mfa/verify', json={'code': '000000'})
        assert r.status_code == 400
        assert r.json()['code'] == 'invalid_code'

    fifth = staff_api.post('/auth/mfa/verify', json={'code': '000000'})
    assert fifth.status_code == 429
    assert fifth.json()['code'] == 'mfa_locked'
    assert 'retry-after' in {k.lower() for k in fifth.headers}

    # Mesmo código TOTP válido é recusado enquanto durar o bloqueio
    freeze(timeutil.now().replace(second=0, microsecond=0))
    valid_code = pyotp.TOTP(secret).at(timeutil.now())
    blocked_valid = staff_api.post('/auth/mfa/verify', json={'code': valid_code})
    assert blocked_valid.status_code == 429
    assert blocked_valid.json()['code'] == 'mfa_locked'


def test_concorrencia_reservas_simultaneas_mesmo_console_horario(world):
    n_requests = 24
    apis = [login(make_user(f'conc_player_{i}')) for i in range(n_requests)]
    barrier = threading.Barrier(n_requests)
    payload = {
        'game_id': str(world['game']['id']),
        'minutes': 30,
        'mode': 'scheduled',
        'start_at': at(2, 8, 30).isoformat(),
        'console_id': str(world['console']['id']),
        'accept_policy': True,
    }

    def attempt(client: Api) -> int:
        barrier.wait(timeout=10)
        return client.post('/reservations', json=payload).status_code

    with ThreadPoolExecutor(max_workers=n_requests) as pool:
        statuses = list(pool.map(attempt, apis))

    assert all(code in (201, 409) for code in statuses), statuses
    assert statuses.count(201) == 1
    assert statuses.count(409) == n_requests - 1

    with tx() as conn:
        total = conn.execute(
            "select count(*) n from reservations where console_id=%s and status in ('pending_payment','confirmed','active')",
            (world['console']['id'],),
        ).fetchone()['n']
    assert total == 1
