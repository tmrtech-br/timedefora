from app.core.db import one, tx

from conftest import login, make_user


def _ticket(api, **extra):
    return api.post('/support/tickets', json={
        'subject': 'Quero alugar meu console', 'category': 'aluguel',
        'message': 'Tenho uma dúvida sobre o aluguel.', **extra})


def test_chamado_de_aluguel_exige_declarar_a_leitura_dos_termos():
    api = login(make_user('quer_alugar'))

    refused = _ticket(api)
    assert refused.status_code == 400, refused.text
    assert 'termos' in refused.text.lower()
    assert api.get('/support/tickets').json() == []

    created = _ticket(api, read_owner_terms=True)
    assert created.status_code == 201, created.text
    assert created.json()['category'] == 'aluguel'
    with tx() as conn:
        terms = one(conn, "select id, version from policy_documents where kind='owner_terms' and is_current")
        event = one(conn, """select details from audit_logs
                             where action='support.owner_terms_read' and record_id=%s""", (created.json()['id'],))
    assert event['details'] == {'policy_id': str(terms['id']), 'version': terms['version']}


def test_declaracao_nao_e_exigida_nas_outras_categorias():
    api = login(make_user('outra_duvida'))
    created = api.post('/support/tickets', json={'subject': 'Dúvida geral', 'category': 'geral', 'message': 'Tudo bem por aí?'})
    assert created.status_code == 201, created.text


def test_horario_de_atendimento_e_publico():
    assert login(make_user('visitante_horario')).get('/features').json()['support_hours_text']
