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
        names = conn.execute('''select g.title, c.name from reservations r join games g on g.id=r.game_id
                                join consoles c on c.id=r.console_id where r.id=%s''', (ra,)).fetchone()
        game_title, console_name = names['title'], names['name']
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
        for row in (body['reservations'][0], body['sessions'][0]):
            assert row['game_title'] == game_title and row['console_name'] == console_name
        # card 575 (layout): o valor da reserva só sai para quem tem Financeiro
        assert ('total_cents' in body['reservations'][0]) == (api is admin)
        assert ('total_cents' in response.text) == (api is admin)
        if api is not admin:
            assert 'amount_cents' not in response.text
        else:
            assert len(body['payments']) == 1
    assert a.get(path).status_code == 403
    assert op.get('/admin/support/tickets/00000000-0000-0000-0000-000000000000').status_code == 404
    with tx() as conn:
        conn.execute("update consoles set name='PS5 Sala 1,50' where name=%s", (console_name,))
    assert op.get(path).json()['reservations'][0]['console_name'] == 'PS5 Sala 1,50'
    no_payments, no_payments_user = admin_api('suporte_sem_pagto', 'admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': no_payments_user['id'],
                                          'overrides': Jsonb({'action:GET:/admin/payments': False})})
    response = no_payments.get(path)
    assert response.json()['reservations'] and 'total_cents' not in response.text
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


def test_mascara_texto_livre_sem_impedir_atendimento(world):
    client = make_user('suporte_mensagens')
    text = 'Preciso de ajuda: R$ 30, 30 reais, 30,00 e RS30. Minha sessão caiu.'
    context = {'description': text, 'status': 'conectando', 'pagamentos': [{'total': 30}],
               'repasses': [12], 'amount_cents': 3000}
    with tx() as conn:
        ticket = insert(conn, 'support_tickets', {'user_id': client['id'], 'subject': 'Ajuda', 'technical_context': Jsonb(context)})
        insert(conn, 'support_messages', {'ticket_id': ticket['id'], 'author_user_id': client['id'], 'body': text})
    op, operator = admin_api('suporte_texto_op', 'operator')
    admin, _ = admin_api('suporte_texto_admin', 'admin')
    tid = ticket['id']
    for path in (f'/admin/support/tickets/{tid}', f'/support/tickets/{tid}'):
        masked = op.get(path)
        assert masked.status_code == 200, masked.text
        result = masked.json()
        assert result['messages'][0]['body'] == 'Preciso de ajuda: •••, •••, ••• e •••. Minha sessão caiu.'
        assert result['technical_context'] == {'description': result['messages'][0]['body'], 'status': 'conectando'}
        full = admin.get(path).json()
        assert full['messages'][0]['body'] == text
        assert full['technical_context'] == context
    admin_limited, admin_limited_user = admin_api('suporte_pagto_negado', 'admin')
    with tx() as conn:
        insert(conn, 'user_permissions', {'user_id': admin_limited_user['id'],
                                         'overrides': Jsonb({'action:GET:/admin/payments': False})})
    limited_detail = admin_limited.get(f'/admin/support/tickets/{tid}').json()
    assert 'payments' not in limited_detail
    assert limited_detail['messages'][0]['body'] == text
    posted = op.post(f'/admin/support/tickets/{tid}/messages', json={'body': 'Vou verificar R$ 30 e sua sessão.'})
    assert posted.status_code == 201
    assert posted.json()['body'] == 'Vou verificar ••• e sua sessão.'
    assert any(m['body'] == 'Vou verificar R$ 30 e sua sessão.'
               for m in admin.get(f'/admin/support/tickets/{tid}').json()['messages'])
    assert 'R$ 30' not in op.get('/admin/support/tickets').text
    updated = op.patch(f'/admin/support/tickets/{tid}', json={'status': 'in_progress'})
    assert updated.status_code == 200
    assert 'pagamentos' not in updated.text and 'R$ 30' not in updated.text
    with tx() as conn:
        own = insert(conn, 'support_tickets', {'user_id': operator['id'], 'subject': 'Ajuda R$ 30', 'technical_context': Jsonb(context)})
    assert 'R$ 30' not in op.get('/support/tickets').text
    assert 'R$ 30' not in op.get(f"/support/tickets/{own['id']}").text
    answer = op.post(f"/support/tickets/{own['id']}/messages", json={'body': text})
    assert answer.status_code == 201 and 'R$ 30' not in answer.text


def test_variantes_e_contexto_tecnico_na_api(world):
    client = make_user('suporte_variantes')
    text = '30reais | 1 real | 30 R$ | R$30mil | R$: 30 | RS$ 30 | BRL 30 | R$1,234.56 | R$ 1500.00 | 30.50'
    tech = 'fps 59,94, ping 1,50 ms, versão 10,15, PS4 2,00 GB e rs2000'
    with tx() as conn:
        ticket = insert(conn, 'support_tickets', {'user_id': client['id'], 'subject': 'Ajuda', 'technical_context': Jsonb({'descricao': tech})})
        insert(conn, 'support_messages', {'ticket_id': ticket['id'], 'author_user_id': client['id'], 'body': text})
    op, _ = admin_api('suporte_variantes_op', 'operator')
    admin, _ = admin_api('suporte_variantes_admin', 'admin')
    path = f"/admin/support/tickets/{ticket['id']}"
    result = op.get(path).json()
    assert result['messages'][0]['body'] == ' | '.join(['\u2022\u2022\u2022'] * 10)
    assert result['technical_context']['descricao'] == tech
    assert admin.get(path).json()['messages'][0]['body'] == text

