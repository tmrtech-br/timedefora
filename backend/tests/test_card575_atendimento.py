"""Card 575: contexto do titular e restrição financeira no atendimento."""
from psycopg.types.json import Jsonb
from app.core.db import insert, tx
from conftest import admin_api, at, login, make_user, pay, reserve


def test_contexto_respeita_titular_e_permissoes(world, freeze):
    freeze(at(2, 8))
    client_a, client_b = make_user('suporte_a'), make_user('suporte_b')
    a, b = login(client_a), login(client_b)
    ra = reserve(a, world, 10, mode='scheduled', start_at=at(2, 9)).json()['id']
    rb = reserve(b, world, 10, mode='scheduled', start_at=at(2, 9, 30)).json()['id']
    assert pay(a, ra).status_code == 200
    assert pay(b, rb).status_code == 200
    with tx() as conn:
        ticket = insert(conn, 'support_tickets', {'user_id': client_a['id'], 'subject': 'Ajuda'})
        code_a = conn.execute('select code from reservations where id=%s', (ra,)).fetchone()['code']
        code_b = conn.execute('select code from reservations where id=%s', (rb,)).fetchone()['code']
        conn.execute('''insert into game_sessions(reservation_id, user_id, console_id, status, adapter_method, contract_starts_at, contract_ends_at)
                        select id, user_id, console_id, 'ended', 'simulated', starts_at, ends_at from reservations where id in (%s, %s)''', (ra, rb))
    path = f"/admin/support/tickets/{ticket['id']}"
    op, _ = admin_api('suporte_operador', 'operator')
    admin, _ = admin_api('suporte_admin', 'admin')
    restricted, user = admin_api('suporte_restrito', 'admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': user['id'], 'overrides': Jsonb({'menu:financeiro': False})})
    for api in (op, restricted, admin):
        response = api.get(path)
        assert response.status_code == 200, response.text
        body = response.json()
        assert [r['code'] for r in body['reservations']] == [code_a]
        assert code_b not in response.text
        assert len(body['sessions']) == 1
        assert ('payments' in body) == (api is admin)
        if api is not admin:
            assert 'amount_cents' not in response.text
        else:
            assert len(body['payments']) == 1
    assert a.get(path).status_code == 403
    assert op.get('/admin/support/tickets/00000000-0000-0000-0000-000000000000').status_code == 404
    limited, limited_user = admin_api('suporte_limite', 'admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': limited_user['id'], 'overrides': Jsonb({
            'menu:usuarios': False, 'menu:reservas': False, 'action:GET:/admin/sessions': False,
            'action:GET:/admin/payments': False,
        })})
    limited_body = limited.get(path).json()
    assert not {'reservations', 'sessions', 'payments'} & limited_body.keys()
    assert '***@' in limited_body['client']['email']
    with tx() as conn:
        conn.execute('update user_permissions set overrides=%s where user_id=%s',
                     (Jsonb({'menu:suporte': False}), limited_user['id']))
    assert limited.get(path).status_code == 403

