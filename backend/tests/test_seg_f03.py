"""Rotas alternativas usam permissões efetivas e MFA carregados da sessão real."""
from psycopg.types.json import Jsonb

from app.core.db import insert, tx
from conftest import admin_api, login, make_user, pay, reserve


def test_cross_object_routes_require_mfa_and_effective_permission(world):
    owner = login(make_user('seg_owner'))
    reservation = reserve(owner, world, 10).json()
    assert pay(owner, reservation['id']).status_code == 200
    payment = owner.get(f"/reservations/{reservation['id']}").json()['payment']['id']
    ticket = owner.post('/support/tickets', json={'subject': 'Teste de acesso', 'category': 'geral',
                                                 'message': 'Mensagem inicial de teste.'}).json()
    with tx() as conn:
        r = conn.execute('select * from reservations where id=%s', (reservation['id'],)).fetchone()
        session = insert(conn, 'game_sessions', dict(reservation_id=r['id'], user_id=r['user_id'],
                         console_id=r['console_id'], adapter_method='simulated',
                         contract_starts_at=r['starts_at'], contract_ends_at=r['ends_at']))
    admin, user = admin_api('seg_staff')
    pending = login(user)
    routes = [
        ('GET', f"/reservations/{reservation['id']}", '/admin/reservations'),
        ('GET', f'/payments/{payment}', '/admin/payments'),
        ('GET', f"/support/tickets/{ticket['id']}", '/admin/support/tickets/{tid}'),
        ('POST', f"/support/tickets/{ticket['id']}/messages", '/admin/support/tickets/{tid}/messages'),
        ('GET', f"/sessions/{session['id']}", '/admin/sessions'),
    ]
    def call(api, method, path):
        return api.get(path) if method == 'GET' else api.post(path, json={'body': 'Resposta de teste.'})
    for method, path, permission in routes:
        assert call(pending, method, path).json()['code'] == 'mfa_required'
        with tx() as conn:
            conn.execute('''insert into user_permissions(user_id, overrides) values (%s,%s)
                            on conflict (user_id) do update set overrides=excluded.overrides''',
                         (user['id'], Jsonb({f'action:{method}:{permission}': False})))
        assert call(admin, method, path).status_code == 403
        # Titularidade não depende das permissões administrativas.
        assert call(owner, method, path).status_code in (200, 201)
        with tx() as conn:
            conn.execute('update user_permissions set overrides=%s where user_id=%s', (Jsonb({}), user['id']))
        assert call(admin, method, path).status_code in (200, 201)
