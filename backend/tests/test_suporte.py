from app.core.db import one, tx

from conftest import admin_api, login, make_user


def test_remover_chamado_oculta_do_jogador_e_preserva_conversa_auditavel():
    player = make_user('jogador_suporte')
    api = login(player)
    other = login(make_user('outro_jogador'))
    staff, _ = admin_api(role='operator')
    created = api.post('/support/tickets', json={
        'subject': 'Ajuda com meu controle',
        'category': 'tecnico',
        'message': 'Meu controle não conecta.',
    })
    assert created.status_code == 201, created.text
    tid = created.json()['id']
    url = f'/support/tickets/{tid}'
    assert staff.post(f'{url}/messages', json={'body': 'Vamos conferir a conexão.'}).status_code == 201
    assert other.delete(url).status_code == 404
    assert api.get('/support/tickets').json()[0]['id'] == tid

    assert api.delete(url).status_code == 204
    assert api.delete(url).status_code == 204
    assert api.get('/support/tickets').json() == []
    assert api.get(url).status_code == 404
    assert api.post(f'{url}/messages', json={'body': 'Ainda preciso de ajuda.'}).status_code == 404
    assert api.get(f'/admin{url}').status_code == 403

    found = staff.get('/admin/support/tickets', params={'q': tid})
    assert found.status_code == 200, found.text
    assert [(row['id'], bool(row['hidden_by_user_at'])) for row in found.json()] == [(tid, True)]
    audited = staff.get(f'/admin{url}').json()
    assert [msg['body'] for msg in audited['messages']] == ['Meu controle não conecta.', 'Vamos conferir a conexão.']

    added = staff.post(f'/admin{url}/messages', json={'body': 'Verificação registrada no histórico.'})
    assert added.status_code == 201, added.text
    assert len(staff.get(f'/admin{url}').json()['messages']) == 3
    assert api.get('/support/tickets').json() == []
    with tx() as conn:
        event = one(conn, """select actor_user_id, count(*) as total from audit_logs
                             where action='support.ticket_hidden_by_user' and record_id=%s group by actor_user_id""", (tid,))
        assert event == {'actor_user_id': player['id'], 'total': 1}
        assert not one(conn, 'select 1 from notifications where dedupe_key=%s', (f"support:{added.json()['id']}",))


def test_chamado_no_painel_traz_dados_do_cliente_com_mascara_para_operador():
    """Card 503 (A10): a tela do chamado mostra o cliente; operador vê o mesmo mínimo da lista de usuários."""
    player = make_user('cliente_chamado')
    api = login(player)
    tid = api.post('/support/tickets', json={'subject': 'Sem imagem', 'category': 'tecnico', 'message': 'Tela preta.'}).json()['id']
    operator, _ = admin_api(username='operador_chamado', role='operator')
    boss, _ = admin_api(username='admin_chamado', role='admin')

    full = boss.get(f'/admin/support/tickets/{tid}').json()['client']
    assert full['username'] == 'cliente_chamado' and '***' not in full['email']

    masked = operator.get(f'/admin/support/tickets/{tid}').json()['client']
    assert masked['email'] == full['email'][:2] + '***@' + full['email'].split('@')[-1]
    assert masked['full_name'] == full['full_name'].split(' ')[0]
